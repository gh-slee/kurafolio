"""Pure accepted-position calculator with injected prices and exchange rates."""
from collections import defaultdict
from datetime import datetime, time, timezone
from decimal import (Context, Decimal, DivisionByZero, InvalidOperation, Overflow,
                     ROUND_HALF_EVEN, localcontext)

from kurafolio.market import fx_paths
from kurafolio.market.contract import Listing
from .held import observed_before
from .model import (AcceptedState, ActivityFact, Calculation, ClassResult,
                    ClosedAccountResult, CountedActivity, CryptoSummary, EXCLUDED_CODES,
                    FxTable, Gap, Leg, Money, ObservationResult, PositionResult,
                    calculation_id)

ARITHMETIC = Context(prec=120, rounding=ROUND_HALF_EVEN,
                     traps=[InvalidOperation, DivisionByZero, Overflow])
_ARITHMETIC = ARITHMETIC
_ZERO = Decimal(0)


def _time_token(value):
    return value['token']


def btc_equivalent(instrument):
    return (instrument.symbol == 'BTC' and instrument.network == 'bitcoin'
            or instrument.symbol == 'LBTC' and instrument.network == 'liquid')


_btc_equivalent = btc_equivalent


def convert_money(money: Money, currency: str, fx: FxTable | None) -> Decimal | None:
    """Convert along the one directed path for this pair, or return None."""
    if money.currency == currency:
        return money.amount
    if fx is None:
        return None
    legs = fx_paths.path(money.currency, currency)
    if legs is None:
        return None
    value = money.amount
    with localcontext(ARITHMETIC):
        for source, base, quote, operation in legs:
            rate = fx.lookup(source, base, quote)
            if rate is None:
                return None
            if operation == "multiply":
                value = value * rate.rate
            else:
                value = value / rate.rate
    return value


def used_rates(currencies, target: str, fx: FxTable | None):
    """Return the distinct FxRate values that conversions to ``target`` used."""
    if fx is None:
        return ()
    found = {}
    for currency in sorted(set(currencies)):
        legs = fx_paths.path(currency, target)
        if not legs:
            continue
        for source, base, quote, _ in legs:
            rate = fx.lookup(source, base, quote)
            if rate is not None:
                found[(source, base, quote)] = rate
    return tuple(found[key] for key in sorted(found))


def _classify(fact: ActivityFact) -> tuple[str | None, tuple[Leg, ...]]:
    if not fact.active:
        return 'void', ()
    if fact.mirror:
        return 'mirror', ()
    if fact.kind not in ('BUY', 'SELL'):
        code = 'unsupported' if fact.kind in ('CORPORATE_ACTION', 'UNSUPPORTED') else 'not_acquisition'
        return code, ()
    if fact.status in ('pending', 'cancelled'):
        return fact.status, ()
    if fact.status != 'completed' or fact.unsupported_reasons:
        return 'unsupported', ()
    eligible = tuple(leg for leg in fact.legs if leg.instrument.kind == 'CRYPTO' and (
        leg.quantity > 0 and leg.role == 'ACQUISITION' if fact.kind == 'BUY'
        else leg.quantity < 0 and leg.role != 'FEE'))
    if not eligible:
        return ('non_crypto_purchase' if fact.kind == 'BUY' else 'sale_shape_unsupported'), ()
    return None, eligible


def _legs_by_position(legs):
    groups = defaultdict(list)
    for leg in legs:
        groups[(leg.account.id, leg.instrument.id)].append(leg)
    return groups


def counted_activities(state: AcceptedState) -> tuple[CountedActivity, ...]:
    """Return the grouped BUY and SELL legs the calculator counts."""
    result = []
    with localcontext(ARITHMETIC):
        for fact in sorted(state.activities, key=lambda item: item.economic_group_id):
            excluded, eligible = _classify(fact)
            if excluded is not None:
                continue
            cost = fact.acquisition_cost if fact.kind == 'BUY' else None
            for (account_id, instrument_id), legs in sorted(_legs_by_position(eligible).items()):
                quantity = sum((leg.quantity for leg in legs), _ZERO)
                result.append(CountedActivity(fact.economic_group_id, fact.kind, account_id,
                    instrument_id, quantity, cost, fact.occurred_at, fact.has_crypto_fee))
    return tuple(result)


def _add_crypto_group(groups, fact, eligible):
    for key, legs in _legs_by_position(eligible).items():
        group = groups.setdefault(key, {
            'account': legs[0].account, 'instrument': legs[0].instrument,
            'purchased': _ZERO, 'sold': _ZERO, 'costs': [], 'sales': False,
        })
        quantity = sum((leg.quantity for leg in legs), _ZERO)
        if fact.kind == 'BUY':
            group['purchased'] += quantity
            group['costs'].append(fact.acquisition_cost)
        else:
            group['sold'] -= quantity
            group['sales'] = True


def crypto_gain_pairs(state: AcceptedState, quotes):
    """Return native value-to-cost pairs for counted crypto gains."""
    if not quotes:
        return ()
    groups = {}
    for fact in sorted(state.activities, key=lambda item: item.economic_group_id):
        excluded, eligible = _classify(fact)
        if excluded is not None:
            continue
        _add_crypto_group(groups, fact, eligible)
    pairs = set()
    for group in groups.values():
        if group['sales']:
            continue
        quantity = group['purchased'] - group['sold']
        if quantity < 0:
            continue
        costs = group['costs']
        if not costs or any(cost is None for cost in costs):
            continue
        currencies = {cost.currency for cost in costs}
        if len(currencies) != 1:
            continue
        instrument = group['instrument']
        quote = quotes.get('BTC' if _btc_equivalent(instrument) else instrument.symbol)
        if quote is None:
            continue
        quote_currency = quote if isinstance(quote, str) else getattr(quote, 'currency', None)
        if not quote_currency:
            continue
        cost_currency = next(iter(currencies))
        if quote_currency != cost_currency:
            pairs.add((quote_currency, cost_currency))
    return tuple(sorted(pairs))


def calculate(state, inputs) -> Calculation:
    """Calculate without fetching, persisting, logging values or reading files."""
    with localcontext(_ARITHMETIC):
        return _calculate(state, inputs)


def _calculate(state, inputs):
    gaps = set()
    assumptions = set()
    excluded = dict.fromkeys(EXCLUDED_CODES, 0)
    positions = []
    unquoted_zeros = set()
    unvalued_btc_holding = False
    observations = []
    sale_shape_gap = False
    purchases_counted = 0
    sales_counted_count = 0

    def gap(code, account=None, instrument=None):
        gaps.add((code, account, instrument))

    def convert(money, currency, account, instrument):
        if money is None:
            return None
        converted = convert_money(money, currency, inputs.fx)
        if converted is None:
            gap('fx_unavailable', account, instrument)
        return converted

    def result(asset_class, account, instrument, quantity, value, basis, as_of,
               cost, book_cost=None, codes=(), gain=None, cost_status=None, btc=False, known_zero=False):
        values = {currency: (_ZERO if known_zero else convert(value, currency, account.id, instrument.id))
                  for currency in inputs.report_currencies}
        gains = {currency: convert(gain, currency, account.id, instrument.id)
                 for currency in inputs.report_currencies}
        position = PositionResult(asset_class, account.id, instrument.id, quantity, btc,
            value, basis, as_of, values, cost,
            cost_status or ('known' if cost is not None else 'unavailable'),
            book_cost, gain, gains, tuple(sorted(codes)))
        if known_zero:
            unquoted_zeros.add(id(position))
        return position

    def crypto_value(account, instrument, quantity, *, tracked=False):
        btc = _btc_equivalent(instrument)
        codes = set()
        if btc and instrument.symbol == 'LBTC':
            codes.add('valued_as_btc_equivalent')
        if quantity is None:
            return None, None, btc, codes
        quote = inputs.crypto_quotes.get('BTC' if btc else instrument.symbol)
        if quote is None:
            if not (tracked and quantity == 0):
                gap('quote_unavailable', account.id, instrument.id)
            return None, None, btc, codes
        return Money(quantity * quote.price, quote.currency), quote.as_of.isoformat(), btc, codes

    corporate_actions = {leg.instrument.id for fact in state.activities
                         if fact.active and not fact.mirror and fact.kind == 'CORPORATE_ACTION'
                         for leg in fact.legs}
    for head in sorted(state.holdings, key=lambda item: item.key_digest):
        if head.account.role == 'funding':
            continue
        observations.append(ObservationResult(head.account.id, head.key_digest,
            _time_token(head.observed_at), head.coverage_status, len(head.positions)))
        if head.coverage_status != 'complete':
            assumptions.add('missing_from_newer_snapshot_is_sold')
        for fact in sorted(head.positions, key=lambda item: item.revision_id):
            account, instrument = fact.account, fact.instrument
            if instrument.kind == 'CRYPTO' and account.role == 'crypto':
                excluded['balance_observation'] += 1
                continue
            asset_class = {'SECURITY': 'securities', 'CASH': 'cash',
                           'CRYPTO': 'crypto', 'UNSUPPORTED': 'unsupported'}[instrument.kind]
            cost = None if instrument.kind == 'CASH' else fact.cost_native
            cost_status = ('not_applicable' if instrument.kind == 'CASH' else
                           'known' if cost is not None else 'unavailable')
            gain, value, basis, as_of = None, None, None, None
            btc = instrument.kind == 'CRYPTO' and _btc_equivalent(instrument)
            codes = set()
            if instrument.kind == 'UNSUPPORTED':
                gap('unsupported_position', account.id, instrument.id)
            else:
                if cost is None and instrument.kind != 'CASH':
                    gap('cost_unavailable', account.id, instrument.id)
                if fact.unsupported_reasons:
                    gap('valuation_not_implemented', account.id, instrument.id)
                    if btc:
                        unvalued_btc_holding = True
                elif instrument.kind == 'CASH':
                    value = Money(fact.quantity, instrument.currency)
                    basis, as_of = 'par', _time_token(fact.observed_at)
                elif instrument.kind == 'CRYPTO':
                    value, as_of, btc, codes = crypto_value(account, instrument, fact.quantity)
                    basis = 'quote' if value is not None else None
                elif instrument.id in corporate_actions:
                    gap('corporate_action_unresolved', account.id, instrument.id)
                else:
                    try:
                        listing = Listing.of(instrument.mic, instrument.ticker)
                    except ValueError:
                        # Admission accepts broader source tickers than the quote contract.
                        listing, quote = None, None
                    else:
                        quote = inputs.security_quotes.get(listing)
                    flag = inputs.split_flags.get(listing) if listing is not None else None
                    if flag is not None and observed_before(fact.observed_at, flag):
                        gap('corporate_action_unresolved', account.id, instrument.id)
                    elif quote is not None:
                        if quote.currency != instrument.currency:
                            gap('quote_currency_mismatch', account.id, instrument.id)
                        else:
                            value = Money(fact.quantity * quote.price, quote.currency)
                            basis, as_of = 'quote', quote.as_of.isoformat()
                    elif fact.market_value is not None:
                        value = fact.market_value
                        basis, as_of = 'source_reported', _time_token(fact.observed_at)
                        codes.add('source_reported_value')
                    else:
                        gap('value_unavailable', account.id, instrument.id)
                if value is not None and cost is not None and value.currency == cost.currency:
                    gain = Money(value.amount - cost.amount, cost.currency)
            positions.append(result(asset_class, account, instrument, fact.quantity, value,
                basis, as_of, cost, fact.cost_cad, codes, gain, cost_status, btc))

    groups = {}
    for fact in sorted(state.activities, key=lambda item: item.economic_group_id):
        code, eligible = _classify(fact)
        if code is not None:
            if code == 'sale_shape_unsupported':
                gap(code, fact.source_account.id)
                sale_shape_gap = True
            else:
                excluded[code] += 1
            continue
        if fact.has_crypto_fee:
            assumptions.add('crypto_fees_not_deducted')
        if fact.kind == 'BUY':
            purchases_counted += 1
        else:
            sales_counted_count += 1
            assumptions.add('sales_counted')
        # One activity may list several acquisition legs in the same position.
        _add_crypto_group(groups, fact, eligible)

    for _, group in sorted(groups.items()):
        account, instrument = group['account'], group['instrument']
        quantity = group['purchased'] - group['sold']
        if quantity < 0:
            quantity = None
            gap('sales_exceed_purchases', account.id, instrument.id)
        value, as_of, btc, codes = crypto_value(account, instrument, quantity, tracked=True)
        cost, gain = None, None
        costs = group['costs']
        if not costs or any(cost is None for cost in costs):
            gap('cost_unavailable', account.id, instrument.id)
        elif len({cost.currency for cost in costs}) > 1:
            gap('cost_currency_mixed', account.id, instrument.id)
        elif costs:
            cost = Money(sum((cost.amount for cost in costs), _ZERO), costs[0].currency)
        if group['sales']:
            codes.add('sales_counted')
        elif cost is not None and value is not None:
            table = inputs.native_fx if inputs.native_fx is not None else inputs.fx
            converted = convert_money(value, cost.currency, table)
            if converted is None:
                gap('fx_unavailable', account.id, instrument.id)
            else:
                gain = Money(converted - cost.amount, cost.currency)
        positions.append(result('crypto', account, instrument, quantity, value,
            'quote' if value is not None else None, as_of, cost, codes=codes, gain=gain, btc=btc,
            known_zero=quantity == 0 and value is None))

    positions = tuple(sorted(positions, key=lambda item: (item.asset_class, item.account_id, item.instrument_id)))
    crypto_positions = [item for item in positions if item.asset_class == 'crypto']
    if crypto_positions:
        assumptions.add('acquisitions_assumed_held')
    btc_quantities = [item.quantity for item in crypto_positions if item.btc_equivalent]
    btc_quantity = None if unvalued_btc_holding or None in btc_quantities else sum(btc_quantities, _ZERO)

    def aggregate(scope, incomplete=False):
        known, complete = {}, {}
        native = defaultdict(lambda: _ZERO)
        for item in scope:
            if item.value is not None:
                native[item.value.currency] += item.value.amount
        for currency in inputs.report_currencies:
            values = [item.values[currency] for item in scope if item.values[currency] is not None]
            known[currency] = sum(values, _ZERO) if values or not scope else None
            complete[currency] = known[currency] if len(values) == len(scope) and not incomplete else None
        return ClassResult(len(scope), sum(item.value is None and id(item) not in unquoted_zeros for item in scope),
                           known, complete, dict(sorted(native.items())))

    classes = {name: aggregate([item for item in positions if item.asset_class == name],
                               sale_shape_gap and name == 'crypto')
               for name in ('securities', 'cash', 'crypto')}
    fx_rates = inputs.fx.rates if inputs.fx else ()
    fx_as_of = (datetime.combine(min(rate.effective_date for rate in fx_rates),
                                 time.min, timezone.utc) if fx_rates else None)
    fx_source = '; '.join(sorted({rate.source for rate in fx_rates})) if fx_rates else None
    closed_accounts = tuple(
        ClosedAccountResult(item.account.id, item.account.label, item.closing_time['token'],
                            item.key_digests)
        for item in sorted(state.closed_accounts, key=lambda entry: entry.account.id)
        if item.account.role != 'funding')
    return Calculation(calculation_id(state, inputs), state.tenant_id, state.portfolio_id,
        state.accepted_generation, state.mapping_generation, inputs.valuation_time,
        inputs.report_currencies, fx_as_of, fx_source, positions, tuple(observations), classes,
        aggregate(positions, sale_shape_gap), CryptoSummary('acquisitions_assumed_held',
            btc_quantity, purchases_counted, bool(sales_counted_count), sales_counted_count, excluded),
        tuple(Gap(*item) for item in sorted(gaps, key=lambda item: tuple(value or '' for value in item))),
        tuple(sorted(assumptions)), closed_accounts)
