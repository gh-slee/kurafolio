"""Build scoped V2 analysis responses from accepted positions."""
from collections import OrderedDict, defaultdict
from dataclasses import dataclass, replace
from datetime import timezone
from decimal import Decimal, localcontext
from threading import Lock

from fastapi import Query, Request
from pydantic import ValidationError

from kurafolio.persistence.context import RequestDatabase
from kurafolio.persistence.errors import PersistenceError
from kurafolio.persistence.identity import IdentityError

from kurafolio.projection.accepted import ProjectionUnavailable, read_accepted_state
from kurafolio.projection.entities import read_current_entities
from kurafolio.projection.held import held_listings, observed_before
from kurafolio.projection.model import Money, ValuationInputs, calculation_id
from kurafolio.market import fx_paths
from kurafolio.market.contract import Listing
from kurafolio.market.currencies import DISPLAY_CURRENCIES, FX_SOURCE_NAMES
from kurafolio.projection.positions import (ARITHMETIC, btc_equivalent, calculate,
                                           convert_money, counted_activities,
                                           crypto_gain_pairs, used_rates)
from kurafolio.projection.references import NoReferences, ReferenceSnapshot, usable_rates
from .fx_rates import resolve_rates

from . import schemas
from .auth import RequestError

SCOPES = ('securities', 'crypto', 'total')
ROUTE_MODELS = {'securities': schemas.SecuritiesAnalysis, 'crypto': schemas.CryptoAnalysis,
                'total': schemas.TotalAnalysis}
_LINES = {
    'securities': ('securities', 'cash'),
    'crypto': ('crypto',),
    'total': ('securities', 'cash', 'crypto'),
}
_ASSUMPTIONS = {
    'securities': {'missing_from_newer_snapshot_is_sold'},
    'crypto': {'acquisitions_assumed_held', 'sales_counted', 'crypto_fees_not_deducted'},
}
_ACCOUNT_IDENTITY = ('role', 'category')
_INSTRUMENT_FIELDS = ('kind', 'currency', 'ticker', 'mic', 'symbol', 'network')
_INSTRUMENT_IDENTITY = (*_INSTRUMENT_FIELDS, 'settlement_identity')


@dataclass(frozen=True, slots=True)
class _Row:
    document: dict
    value: Decimal | None
    cost: Decimal | None
    gain: Decimal | None
    gain_currency_differs: bool


def _decimal(value):
    return None if value is None else format(value, 'f')


def _amount(money):
    return None if money is None else {'amount': _decimal(money.amount), 'currency': money.currency}


def _timestamp(value):
    return value.astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')


def _pinned_entities(state):
    accounts, instruments = defaultdict(dict), defaultdict(dict)

    def add_account(account):
        accounts[account.id][account.version] = account

    def add_instrument(instrument):
        instruments[instrument.id][instrument.version] = instrument

    for head in state.holdings:
        add_account(head.account)
        for position in head.positions:
            add_account(position.account)
            add_instrument(position.instrument)
    for activity in state.activities:
        add_account(activity.source_account)
        for leg in activity.legs:
            add_account(leg.account)
            add_instrument(leg.instrument)
    return accounts, instruments


def _shown_entity(entity_id, current, pinned, identity_fields):
    versions = pinned.get(entity_id, {})
    shown = current.get(entity_id)
    if shown is None:
        if len(versions) != 1:
            raise ProjectionUnavailable('projection_reference_missing')
        shown, = versions.values()
    identity = tuple(getattr(shown, field) for field in identity_fields)
    for version in versions.values():
        if any(getattr(version, field) != value for field, value in zip(identity_fields, identity)):
            raise ProjectionUnavailable('projection_head_inconsistent')
    return shown


def _position_rows(calculation, state, entities, scope, currency, fx):
    accounts, instruments = _pinned_entities(state)
    holdings = {(position.account.id, position.instrument.id)
                for head in state.holdings for position in head.positions
                if position.instrument.kind != 'CRYPTO' or position.account.role != 'crypto'}
    position_gaps = defaultdict(set)
    for gap in calculation.gaps:
        position_gaps[gap.account_id, gap.instrument_id].add(gap.code)
    for item in calculation.positions:
        if item.asset_class not in _LINES[scope] and not (
            item.asset_class == 'unsupported' and scope != 'crypto'
        ):
            continue
        account = _shown_entity(item.account_id, entities.accounts, accounts, _ACCOUNT_IDENTITY)
        instrument = _shown_entity(item.instrument_id, entities.instruments, instruments,
                                   _INSTRUMENT_IDENTITY)
        value = item.values[currency]
        cost = convert_money(item.cost, currency, fx) if item.cost is not None else None
        gain = item.gain_values[currency]
        gaps = position_gaps[item.account_id, item.instrument_id]
        if item.cost is not None and cost is None:
            gaps.add('fx_unavailable')
        gain_currency_differs = ((item.account_id, item.instrument_id) in holdings
                                 and item.unrealized_gain is None
                                 and item.value is not None and item.cost is not None
                                 and item.value.currency != item.cost.currency)
        yield _Row({
            'asset_class': item.asset_class,
            'account': {field: getattr(account, field)
                        for field in ('id', 'label', *_ACCOUNT_IDENTITY)},
            'instrument': {field: getattr(instrument, field)
                           for field in ('id', *_INSTRUMENT_FIELDS)},
            'quantity': _decimal(item.quantity),
            'btc_equivalent': item.btc_equivalent,
            'value': _amount(item.value),
            'value_converted': _decimal(value),
            'value_basis': item.value_basis,
            'value_as_of': item.value_as_of,
            'cost': _amount(item.cost),
            'cost_converted': _decimal(cost),
            'cost_status': item.cost_status,
            'book_cost_cad': _amount(item.book_cost_cad),
            'unrealized_gain': _amount(item.unrealized_gain),
            'unrealized_gain_converted': _decimal(gain),
            'codes': list(item.codes),
            'gaps': sorted(gaps),
        }, value, cost, gain, gain_currency_differs)


def _figure(known, complete, counted, count, reasons):
    status = ('available' if complete is not None else
              'partial' if known is not None else 'unavailable')
    if status != 'available' and not reasons:
        raise ValueError('Incomplete analysis figure has no reason')
    return {'status': status, 'known_subtotal': _decimal(known), 'complete_total': _decimal(complete),
            'counted_count': counted, 'position_count': count, 'reasons': sorted(set(reasons))}


def _empty_figure(scope):
    reason = 'no_eligible_acquisitions' if scope == 'crypto' else 'no_positions'
    return _figure(None, None, 0, 0, [reason])


def _sum_figure(items, scope):
    if not items:
        return _empty_figure(scope)
    known = [amount for amount, _ in items if amount is not None]
    reasons = {reason for amount, gaps in items if amount is None for reason in gaps}
    subtotal = sum(known, Decimal(0)) if known else None
    complete = subtotal if len(known) == len(items) else None
    return _figure(subtotal, complete, len(known), len(items), reasons)


def _value_figure(rows, result, currency, scope, gaps=()):
    if not rows:
        return _empty_figure(scope)
    reasons = {reason for row in rows if row.value is None for reason in row.document['gaps']}
    return _figure(result.known_subtotal[currency], result.complete_total[currency],
                   sum(row.value is not None for row in rows), len(rows), reasons.union(gaps))


def _gain_reasons(row):
    document = row.document
    reasons = set(document['gaps'])
    if 'sales_counted' in document['codes']:
        reasons.add('sales_counted')
    if row.gain_currency_differs:
        reasons.add('value_cost_currency_differs')
    return reasons


def _references(snapshot, used=()):
    quote = snapshot.btc
    btc = ({'status': 'available', 'price': _amount(Money(quote.price, 'USD')),
            'as_of': _timestamp(quote.as_of), 'source': quote.source} if quote is not None else
           {'status': 'unavailable', 'price': None, 'as_of': None, 'source': None})
    fx = [{'base': rate.base, 'quote': rate.quote, 'rate': _decimal(rate.rate),
           'effective_date': rate.effective_date.isoformat(),
           'source': FX_SOURCE_NAMES.get(rate.source, rate.source)}
          for rate in used]
    return {'btc': btc, 'fx': fx}


def _btc_purchases(purchases, rows):
    """BUY items whose (account, instrument) is a BTC-equivalent crypto row."""
    btc_positions = {(row.document['account']['id'], row.document['instrument']['id'])
                     for row in rows if row.document['btc_equivalent']}
    return [activity for activity in purchases
            if (activity.account_id, activity.instrument_id) in btc_positions]


def _purchase_rate(purchases, rows):
    btc = _btc_purchases(purchases, rows)
    costs = [activity.cost for activity in btc if activity.cost is not None]
    currencies = {cost.currency for cost in costs}
    quantity = sum((activity.quantity for activity in btc), Decimal(0))
    reasons = []
    if quantity <= 0:
        reasons.append('no_eligible_acquisitions')
    if len(costs) != len(btc):
        reasons.append('cost_unavailable')
    if len(currencies) > 1:
        reasons.append('cost_currency_mixed')
    if len({activity.economic_group_id for activity in btc}) != len(btc):
        reasons.append('cost_allocation_unresolved')
    if reasons:
        return {'status': 'unavailable', 'rate': None, 'reasons': sorted(reasons)}
    currency, = currencies
    amount = sum((cost.amount for cost in costs), Decimal(0)) / quantity
    return {'status': 'available', 'rate': _amount(Money(amount, currency)), 'reasons': []}


def _crypto_detail(calculation, rows, counted, currency, fx):
    summary = calculation.crypto
    purchases = [item for item in counted if item.kind == 'BUY']
    btc = _btc_purchases(purchases, rows)
    spending = []
    for activity in purchases:
        if activity.cost is None:
            spending.append((None, ['cost_unavailable']))
        else:
            converted = convert_money(activity.cost, currency, fx)
            spending.append((converted, ['fx_unavailable'] if converted is None else []))
    return {
        'basis': summary.basis,
        'state': 'tracked' if rows else 'no_eligible_acquisitions',
        'btc_equivalent_quantity': _decimal(summary.btc_equivalent_quantity) if rows else None,
        'btc_equivalent_purchased_quantity': (
            _decimal(sum((item.quantity for item in btc), Decimal(0))) if btc else None),
        'purchases_counted': summary.purchases_counted,
        'sales_counted': summary.sales_counted,
        'sales_counted_count': summary.sales_counted_count,
        'excluded': dict(summary.excluded),
        'activities': [
            {'economic_group_id': item.economic_group_id, 'kind': item.kind,
             'account_id': item.account_id, 'instrument_id': item.instrument_id,
             'quantity': _decimal(item.quantity), 'cost': _amount(item.cost),
             'occurred_at': item.occurred_at['token'], 'has_crypto_fee': item.has_crypto_fee}
            for item in counted
        ],
        'spending': _sum_figure(spending, 'crypto'),
        'purchase_rate': _purchase_rate(purchases, rows),
    }


def build_document(calculation, state, snapshot, scope, currency, entities, counted=None) -> dict:
    """Assemble the contract without fetching references or rounding for display."""
    with localcontext(ARITHMETIC):
        fx = snapshot.inputs(currency).fx
        rows = list(_position_rows(calculation, state, entities, scope, currency, fx))
        if scope == 'crypto' and counted is None:
            counted = counted_activities(state)
        by_class = defaultdict(list)
        for row in rows:
            by_class[row.document['asset_class']].append(row)
        used_currencies = set()
        for row in rows:
            doc = row.document
            if doc['value'] is not None:
                used_currencies.add(doc['value']['currency'])
            if doc['cost'] is not None:
                used_currencies.add(doc['cost']['currency'])
            if doc['unrealized_gain'] is not None:
                used_currencies.add(doc['unrealized_gain']['currency'])
        if scope == 'crypto' and counted:
            for activity in counted:
                if activity.cost is not None:
                    used_currencies.add(activity.cost.currency)
        used = used_rates(used_currencies, currency, fx)
        snapshot_inputs = snapshot.inputs(currency)
        native_fx = snapshot_inputs.native_fx
        if native_fx is not None:
            extra = {}
            for row in rows:
                document = row.document
                if (document['unrealized_gain'] is not None
                        and document['value'] is not None
                        and document['cost'] is not None
                        and document['value']['currency'] != document['cost']['currency']):
                    legs = fx_paths.path(document['value']['currency'],
                                         document['cost']['currency'])
                    for source, base, quote, _ in legs or ():
                        rate = native_fx.lookup(source, base, quote)
                        if rate is not None:
                            extra[(source, base, quote)] = rate
            if extra:
                used_map = {(r.source, r.base, r.quote): r for r in used}
                used_map.update(extra)
                used = tuple(used_map[key] for key in sorted(used_map))
        unscoped_gaps = [(gap.code, gap.account_id, gap.instrument_id)
                         for gap in calculation.gaps
                         if gap.instrument_id is None and scope in ('crypto', 'total')]
        gaps = set(unscoped_gaps)
        for row in rows:
            doc = row.document
            gaps.update((code, doc['account']['id'], doc['instrument']['id']) for code in doc['gaps'])
        crypto_reasons = {code for code, _, _ in unscoped_gaps}
        lines = []
        for name in _LINES[scope]:
            result = calculation.classes[name]
            line_reasons = crypto_reasons if name == 'crypto' else ()
            lines.append({'asset_class': name,
                          'value': _value_figure(by_class[name], result, currency, name, line_reasons),
                          'native_known': [_amount(Money(amount, native))
                                           for native, amount in sorted(result.native_known.items())]})
        if unsupported := by_class['unsupported']:
            reasons = {code for row in unsupported for code in row.document['gaps']}
            lines.append({'asset_class': 'unsupported', 'native_known': [],
                          'value': _figure(None, None, 0, len(unsupported), reasons)})
        cost_rows = [row for row in rows if row.document['cost_status'] != 'not_applicable']
        assumptions = (calculation.assumptions if scope == 'total' else
                       [code for code in calculation.assumptions if code in _ASSUMPTIONS[scope]])
        document = {
            'scope': scope,
            'contract_version': 1,
            'calculation_id': calculation.calculation_id,
            'fact_generation': {'accepted': str(calculation.accepted_generation),
                                'mapping': str(calculation.mapping_generation)},
            'valuation_time': _timestamp(calculation.valuation_time),
            'report_currency': currency,
            'references': _references(snapshot, used),
            'value': (_value_figure(rows, calculation.total, currency, scope, crypto_reasons)
                      if scope == 'total' else lines[0]['value']),
            'cost': _sum_figure([(row.cost, row.document['gaps']) for row in cost_rows], scope),
            'unrealized_gain': _sum_figure([(row.gain, _gain_reasons(row)) for row in cost_rows], scope),
            'lines': lines,
            'rows': [row.document for row in rows],
            'observations': [{'account_id': observation.account_id, 'observed_at': observation.observed_at,
                              'coverage_status': observation.coverage_status,
                              'position_count': observation.position_count}
                             for observation in calculation.observations],
            'assumptions': list(assumptions),
            'gaps': [{'code': code, 'account_id': account, 'instrument_id': instrument}
                     for code, account, instrument in sorted(
                         gaps, key=lambda gap: tuple(value or '' for value in gap))],
        }
        if scope == 'crypto':
            if counted is None:
                counted = counted_activities(state)
            document['crypto'] = _crypto_detail(calculation, by_class['crypto'], counted, currency, fx)
        return document


def _uses_btc_quote(instrument):
    return (instrument.kind == 'CRYPTO'
            and (btc_equivalent(instrument) or instrument.symbol == 'BTC'))


def _crypto_quote_currency(instrument, snapshot):
    if not _uses_btc_quote(instrument) or snapshot.btc is None:
        return None
    return snapshot.btc.currency


def _needs_crypto_quote(state):
    for head in state.holdings:
        if head.account.role == 'funding':
            continue
        for fact in head.positions:
            instrument = fact.instrument
            if instrument.kind == 'CRYPTO' and fact.account.role == 'crypto':
                continue
            if fact.unsupported_reasons or instrument.kind != 'CRYPTO':
                continue
            if _uses_btc_quote(instrument):
                return True
    instruments = {leg.instrument.id: leg.instrument
                   for fact in state.activities for leg in fact.legs}
    for item in counted_activities(state):
        instrument = instruments.get(item.instrument_id)
        if instrument is not None and _uses_btc_quote(instrument):
            return True
    return False


def _held_currencies(state, snapshot, stored, held=None):
    currencies = set()
    corporate_actions = {leg.instrument.id for fact in state.activities
                         if fact.active and not fact.mirror and fact.kind == 'CORPORATE_ACTION'
                         for leg in fact.legs}
    for head in state.holdings:
        if head.account.role == 'funding':
            continue
        for fact in head.positions:
            instrument = fact.instrument
            if instrument.kind == 'CRYPTO' and fact.account.role == 'crypto':
                continue
            if instrument.kind != 'CASH' and fact.cost_native is not None:
                currencies.add(fact.cost_native.currency)
            if fact.unsupported_reasons or instrument.kind == 'UNSUPPORTED':
                continue
            if instrument.kind == 'CASH':
                if instrument.currency:
                    currencies.add(instrument.currency)
            elif instrument.kind == 'CRYPTO':
                currency = _crypto_quote_currency(instrument, snapshot)
                if currency:
                    currencies.add(currency)
            elif instrument.kind == 'SECURITY':
                if instrument.id in corporate_actions:
                    continue
                listing = None
                if instrument.mic is not None and instrument.ticker is not None:
                    try:
                        listing = Listing.of(instrument.mic, instrument.ticker)
                    except ValueError:
                        listing = None
                stored_listing = (stored is not None and listing is not None
                                  and (held is None or listing in held.securities))
                quote = stored.securities.get(listing) if stored_listing else None
                flag = stored.splits.get(listing) if stored_listing else None
                if flag is not None and observed_before(fact.observed_at, flag):
                    continue
                if quote is not None:
                    if quote.currency == instrument.currency:
                        currencies.add(quote.currency)
                elif fact.market_value is not None:
                    currencies.add(fact.market_value.currency)
    for activity in counted_activities(state):
        if activity.kind == 'BUY' and activity.cost is not None:
            currencies.add(activity.cost.currency)
    if _needs_crypto_quote(state) and snapshot.btc is not None:
        currencies.add(snapshot.btc.currency)
    return currencies


@dataclass(frozen=True, slots=True)
class Pin:
    calculation_id: str
    currency: str
    snapshot: ReferenceSnapshot
    inputs: ValuationInputs
    accepted_generation: int
    mapping_generation: int
    incarnation: str
    restore_epoch: int


class AnalysisService:
    """Read one scoped snapshot and cache only validated response documents."""

    def __init__(self, database_of, references, *, market=None, cache_entries=64, pin_entries=256):
        self._database_of = database_of
        self._references = references
        self._market = market
        self._no_references = NoReferences()
        self._cache_entries = cache_entries
        self._cache = OrderedDict()
        self._cache_lock = Lock()
        self._pin_entries = pin_entries
        self._pins = OrderedDict()
        self._pin_lock = Lock()

    @staticmethod
    def _owner_key(principal):
        context = principal.context
        return (principal.user_id, context.tenant_id, context.portfolio_id)

    def _record_pin(self, owner, identifier, currency, snapshot, inputs, state, incarnation, restore_epoch):
        pin = Pin(identifier, currency, snapshot, inputs, state.accepted_generation,
                  state.mapping_generation, incarnation, restore_epoch)
        key = (*owner, identifier)
        with self._pin_lock:
            self._pins[key] = pin
            self._pins.move_to_end(key)
            if len(self._pins) > self._pin_entries:
                self._pins.popitem(last=False)

    def pin(self, principal, calculation_id: str) -> Pin | None:
        key = (*self._owner_key(principal), calculation_id)
        with self._pin_lock:
            pin = self._pins.get(key)
            if pin is not None:
                self._pins.move_to_end(key)
            return pin

    @staticmethod
    def _read_error(error):
        if isinstance(error, ProjectionUnavailable):
            if error.code in ('restore_required', 'projection_schema_unsupported'):
                return IdentityError()
            if error.code in ('projection_reference_missing', 'projection_head_inconsistent'):
                return RequestError('analysis_unavailable', 503)
            return RequestError('internal_error', 500)
        if isinstance(error, PersistenceError):
            return IdentityError()
        return RequestError('internal_error', 500)

    def read(self, principal, scope: str, currency: str) -> dict:
        try:
            snapshot = self._references.snapshot()
        except Exception:
            snapshot = self._no_references.snapshot()
        try:
            return self._read(principal, scope, currency, snapshot)
        except (ProjectionUnavailable, PersistenceError, ValidationError) as error:
            raise self._read_error(error) from None

    def _read(self, principal, scope, currency, snapshot):
        context = principal.context
        database = RequestDatabase(self._database_of(), principal)
        day = snapshot.valuation_time.astimezone(timezone.utc).date()
        with database.transaction(context, readonly=True) as unit:
            state = read_accepted_state(unit.connection, context)
            entities = read_current_entities(unit.connection, context)
            held = held_listings(state)
            stored = self._market.read(unit.connection, held) if self._market is not None else None
            fx_reader = getattr(self._market, 'fx', None)
            stored_fx = fx_reader(unit.connection, day) if callable(fx_reader) else None
            incarnation, restore_epoch = unit.incarnation, unit.epoch
        live = snapshot.btc
        if stored is not None and held.btc and stored.btc is not None:
            if stored.btc_current or live is None:
                snapshot = replace(snapshot, btc=stored.btc)
        required = set()
        for native in _held_currencies(state, snapshot, stored, held):
            legs = fx_paths.path(native, currency)
            if legs:
                required.update((source, base, quote)
                                for source, base, quote, _ in legs)
        quotes = {'BTC': snapshot.btc} if snapshot.btc is not None else {}
        for value_currency, cost_currency in crypto_gain_pairs(state, quotes):
            legs = fx_paths.path(value_currency, cost_currency)
            if legs:
                required.update((source, base, quote)
                                for source, base, quote, _ in legs)
        resolved = resolve_rates(self._references, snapshot, stored_fx, required,
                                 day, snapshot.valuation_time)
        snapshot = replace(snapshot, fx=resolved.rates)
        inputs = snapshot.inputs(currency)
        if stored is not None:
            securities = {listing: quote for listing, quote in stored.securities.items()
                          if listing in held.securities}
            splits = {listing: instant for listing, instant in stored.splits.items()
                      if listing in held.securities}
            inputs = replace(inputs, security_quotes=securities, split_flags=splits)
        identifier = calculation_id(state, inputs)
        key = (principal.user_id, context.tenant_id, context.portfolio_id,
               incarnation, restore_epoch, scope, currency, state.accepted_generation,
               state.mapping_generation, identifier)
        owner = self._owner_key(principal)
        with self._cache_lock:
            if key in self._cache:
                self._cache.move_to_end(key)
                validated = self._cache[key]
            else:
                validated = None
        if validated is not None:
            self._record_pin(owner, identifier, currency, snapshot, inputs, state, incarnation, restore_epoch)
            return validated
        calculation = calculate(state, inputs)
        document = build_document(calculation, state, snapshot, scope, currency, entities,
                                  counted_activities(state))
        validated = ROUTE_MODELS[scope].model_validate(document).model_dump()
        with self._cache_lock:
            self._cache[key] = validated
            self._cache.move_to_end(key)
            if len(self._cache) > self._cache_entries:
                self._cache.popitem(last=False)
        self._record_pin(owner, identifier, currency, snapshot, inputs, state, incarnation, restore_epoch)
        return validated

    def pinned_documents(self, principal, pin: Pin) -> dict[str, dict]:
        """Rebuild all scoped documents from the facts and inputs behind one pin."""
        context = principal.context
        try:
            database = RequestDatabase(self._database_of(), principal)
            with database.transaction(context, readonly=True) as unit:
                state = read_accepted_state(unit.connection, context)
                entities = read_current_entities(unit.connection, context)
                incarnation, restore_epoch = unit.incarnation, unit.epoch
            if ((state.accepted_generation, state.mapping_generation,
                 incarnation, restore_epoch)
                    != (pin.accepted_generation, pin.mapping_generation,
                        pin.incarnation, pin.restore_epoch)):
                raise RequestError('export_calculation_expired', 409)
            inputs = pin.inputs
            if calculation_id(state, inputs) != pin.calculation_id:
                raise RequestError('export_calculation_expired', 409)
            calculation = calculate(state, inputs)
            counted = counted_activities(state)
            documents = {}
            for scope in SCOPES:
                document = build_document(calculation, state, pin.snapshot, scope,
                                          pin.currency, entities, counted)
                documents[scope] = ROUTE_MODELS[scope].model_validate(document).model_dump()
            return documents
        except RequestError:
            raise
        except (ProjectionUnavailable, PersistenceError, ValidationError) as error:
            raise self._read_error(error) from None


def install_routes(app, service_of, errors) -> None:
    def handler(scope):
        def read(request: Request, currency: schemas.ReportCurrency = Query()):
            return service_of(request).read(request.state.principal, scope, currency)
        return read

    for scope in SCOPES:
        app.add_api_route(f'/api/v2/analysis/{scope}', handler(scope), methods=['GET'],
                          response_model=ROUTE_MODELS[scope], responses=errors)
