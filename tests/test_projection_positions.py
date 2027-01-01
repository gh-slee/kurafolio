"""Literal positions oracles from ANL-008's approved Build plan, G05--G09."""
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
import json
from pathlib import Path
import subprocess
import sys
import unittest

from kurafolio.ingestion.codec import encode
from kurafolio.market.contract import DelayClass, FxRate, Listing, Quote
from kurafolio.projection.accepted import ProjectionUnavailable, _closed
from kurafolio.projection.model import (
    AcceptedState, Account, ActivityFact, ClosedAccount, ClosedAccountResult, CryptoQuote,
    FxTable, HoldingsHead, Instrument, Leg, Money, PositionFact, ValuationInputs,
    calculation_id, to_document,
)
from kurafolio.projection.positions import calculate

D = Decimal
NOW = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
TIME = {'tag': 'date_only', 'token': '2026-01-15', 'zone': None}
EXCHANGE = Account('exchange', '1', 'crypto', 'exchange', 'Synthetic exchange')
BROKER = Account('broker', '1', 'investment', 'brokerage', 'Synthetic broker')
BTC = Instrument('btc', '1', 'CRYPTO', None, None, None, 'BTC', 'bitcoin', None)
A = Instrument('a', '1', 'SECURITY', 'USD', 'DEMO-A', 'XNYS', None, None, None)
B = Instrument('b', '1', 'SECURITY', 'CAD', 'DEMO-B', 'XTSE', None, None, None)
CASH = Instrument('cad', '1', 'CASH', 'CAD', None, None, None, None, None)


def buy(name, quantity, cost='700', account=EXCHANGE, instrument=BTC, **changes):
    fact = ActivityFact(name, name + '-r1', True, False, 'BUY', 'completed', (),
                        account, (Leg(account, instrument, D(quantity), 'ACQUISITION'),),
                        None if cost is None else Money(D(cost), 'CAD'), False, TIME)
    return replace(fact, **changes)


def sale(quantity, account=EXCHANGE, **changes):
    fact = buy('sale', quantity, account=account, kind='SELL',
               legs=(Leg(account, BTC, -D(quantity), 'OTHER'),))
    return replace(fact, **changes)


def position(name, instrument=A, quantity='10', value='1000', cost='800', currency='USD', **changes):
    fact = PositionFact(name, BROKER, instrument, D(quantity),
                        None if value is None else Money(D(value), currency),
                        None if cost is None else Money(D(cost), currency), None, TIME, ())
    return replace(fact, **changes)


def head(positions, account=BROKER, coverage='partial'):
    return HoldingsHead('head-' + account.id, account, {'kind': 'all'}, 'snapshot',
                        TIME, coverage, tuple(positions))


def state(activities=(), holdings=(), closed_accounts=()):
    return AcceptedState('tenant', 'portfolio', 2, 1, tuple(holdings), tuple(activities),
                         tuple(closed_accounts))


def fx_table(keys=('USD', 'CAD', 'TWD')):
    keys = set(keys)
    rates = []
    if {'USD', 'CAD'} <= keys:
        rates.append(FxRate('USD', 'CAD', D('1.4'), NOW.date(), 'boc'))
    if {'TWD', 'CAD'} <= keys:
        rates.append(FxRate('TWD', 'CAD', D('0.04375'), NOW.date(), 'boc'))
    if {'USD', 'TWD'} <= keys:
        rates.append(FxRate('USD', 'TWD', D('32'), NOW.date(), 'cbc'))
    return FxTable(tuple(rates))


def inputs():
    return ValuationInputs(NOW, ('CAD', 'USD', 'TWD'),
        fx_table(),
        {Listing.of('XNYS', 'DEMO-A'): Quote(Listing.of('XNYS', 'DEMO-A'), D(100), 'USD',
                                           NOW, 'fixture', DelayClass.END_OF_DAY, NOW)},
        {'BTC': CryptoQuote('BTC', D(60000), 'USD', NOW, 'fixture')})


def pin(key_digest, revision_id):
    return {'key_digest': key_digest, 'revision_id': revision_id}


def closure_row(account, *pins, token='2026-01-14T10:00:00+00:00', closed_at=None, version=None):
    return {'id': 'closure-' + token, 'account_id': account.id,
            'account_version': account.version if version is None else version,
            'heads_bytes': encode(list(pins)),
            'closing_time_bytes': encode({'tag': 'instant', 'token': token, 'zone': 'UTC'}),
            'closed_at': datetime.fromisoformat(token) if closed_at is None else closed_at}


def purchases():
    return (buy('x', '0.010'), buy('y', '0.020', '1500'))


def securities():
    return (head((position('a'), position('b', B, '8', '800', '600', 'CAD'))),)


class ProjectionPositionsTests(unittest.TestCase):
    def calc(self, activities=None, holdings=(), valuation=None):
        return calculate(state(purchases() if activities is None else activities, holdings),
                         inputs() if valuation is None else valuation)

    def test_mkt_009c_crypto_gain_pairs_match_calculate_rules(self):
        """MKT-009C item 10: crypto_gain_pairs selects exactly counted gain conversions."""
        from kurafolio.projection.positions import crypto_gain_pairs
        quotes = {'BTC': CryptoQuote('BTC', D(60000), 'USD', NOW, 'fixture')}
        self.assertEqual(crypto_gain_pairs(state(purchases()), quotes), (('USD', 'CAD'),))
        other_btc = replace(BTC, id='other-btc', symbol='BTC', network='ethereum')
        other = buy('other', '.010', '700', instrument=other_btc)
        self.assertEqual(crypto_gain_pairs(state((other,)), quotes), (('USD', 'CAD'),))
        sold = state((buy('x', '.010', '700'), sale('.005')))
        self.assertEqual(crypto_gain_pairs(sold, quotes), ())
        krw = replace(A, id='krw', currency='KRW', ticker='DEMO-KRW', mic='XTSE')
        held = (head((position('krw', krw, '100', '1000', '800', 'KRW'),)),)
        self.assertEqual(crypto_gain_pairs(state((), held), quotes), ())
        self.assertEqual(crypto_gain_pairs(state(purchases()), {}), ())

    def test_ac_anl_008_01_fixed_oracle(self):
        """AC-ANL-008-01: literal G05 purchase oracle."""
        result = self.calc()
        item, = result.positions
        self.assertEqual(item.quantity, D('0.030'))
        self.assertEqual(item.values, {'USD': D(1800), 'CAD': D(2520), 'TWD': D(57600)})
        self.assertEqual(result.crypto.btc_equivalent_quantity, D('0.030'))
        self.assertEqual(result.crypto.purchases_counted, 2)
        self.assertEqual(result.classes['crypto'].complete_total['CAD'], D(2520))
        self.assertEqual(result.total.complete_total['CAD'], D(2520))
        self.assertIn('acquisitions_assumed_held', result.assumptions)

    def test_ac_anl_008_02_transfer_and_balance(self):
        """AC-ANL-008-02: G06 transfer and balance do not add holdings."""
        transfer = buy('transfer', '.030', kind='TRANSFER')
        balance = position('balance', BTC, '.030', account=EXCHANGE)
        result = self.calc((*purchases(), transfer), (head((balance,), EXCHANGE),))
        self.assertEqual(result.crypto.btc_equivalent_quantity, D('.030'))
        self.assertEqual(result.total.complete_total['CAD'], D(2520))
        self.assertEqual(result.crypto.excluded['not_acquisition'], 1)
        self.assertEqual(result.crypto.excluded['balance_observation'], 1)

    def test_ac_anl_008_02_independent_and_mirror(self):
        """AC-ANL-008-02: independent adds once; mirrors add nothing."""
        other = replace(EXCHANGE, id='other')
        independent = buy('independent', '.005', account=other)
        result = self.calc((*purchases(), independent))
        self.assertEqual(result.crypto.btc_equivalent_quantity, D('.035'))
        self.assertEqual(result.total.complete_total,
                         {'USD': D(2100), 'CAD': D(2940), 'TWD': D(67200)})
        mirrored = buy('mirror', '.010', account=other, mirror=True)
        result = self.calc((*purchases(), mirrored))
        self.assertEqual(result.crypto.btc_equivalent_quantity, D('.030'))
        self.assertEqual(result.crypto.excluded['mirror'], 1)

    def test_ac_anl_008_02_sales(self):
        """AC-ANL-008-02: same-account sales reduce quantity, retain purchase cost."""
        result = self.calc((*purchases(), sale('.005')))
        item, = result.positions
        self.assertEqual(item.quantity, D('.025'))
        self.assertEqual(item.values, {'USD': D(1500), 'CAD': D(2100), 'TWD': D(48000)})
        self.assertTrue(result.crypto.sales_counted)
        self.assertEqual(result.crypto.sales_counted_count, 1)
        self.assertEqual(item.cost, Money(D(2200), 'CAD'))
        self.assertIsNone(item.unrealized_gain)
        self.assertIn('sales_counted', item.codes)
        self.assertIn('sales_counted', result.assumptions)

    def test_ac_anl_008_02_excess_sales_and_account_boundary(self):
        """AC-ANL-008-02: negative quantity remains unknown and account-scoped."""
        for sold in (sale('.040'), sale('.005', replace(EXCHANGE, id='other'))):
            with self.subTest(account=sold.source_account.id):
                result = self.calc((*purchases(), sold))
                self.assertIn('sales_exceed_purchases', {gap.code for gap in result.gaps})
                self.assertIsNone(result.crypto.btc_equivalent_quantity)
                self.assertIsNone(result.total.complete_total['CAD'])
                if sold.source_account.id == 'other':
                    known = next(p for p in result.positions if p.account_id == 'exchange')
                    self.assertEqual(known.quantity, D('.030'))
                else:
                    self.assertIsNone(result.positions[0].quantity)
                    self.assertIsNone(result.positions[0].value)

    def test_ac_anl_008_02_eligibility_correction_and_funding(self):
        """AC-ANL-008-02: only active supported completed acquisitions count."""
        excluded = (buy('pending', '.1', status='pending'), buy('cancelled', '.1', status='cancelled'),
                    buy('unsupported', '.1', unsupported_reasons=('shape',)), buy('void', '.1', active=False))
        result = self.calc((*purchases(), *excluded))
        self.assertEqual(result.crypto.btc_equivalent_quantity, D('.030'))
        for code in ('pending', 'cancelled', 'unsupported', 'void'):
            self.assertEqual(result.crypto.excluded[code], 1)
        self.assertEqual(self.calc((buy('correction', '.012'), purchases()[1])).crypto.btc_equivalent_quantity,
                         D('.032'))
        result = self.calc((buy('funding', '1000', kind='FUNDING', instrument=CASH),))
        self.assertEqual(result.classes['cash'].position_count, 0)
        self.assertEqual(result.positions, ())

    def test_ac_anl_008_03_g07_security_and_combined_totals(self):
        """AC-ANL-008-03: independent G07 literals, with display rounding separate."""
        for activities, cad, usd18, twd18, shown in (
            ((), '2200', '1571.428571428571428571', '50285.714285714285714286', ('1571.43', '50285.71')),
            (purchases(), '4720', '3371.428571428571428571', '107885.714285714285714286', ('3371.43', '107885.71')),
        ):
            with self.subTest(cad=cad):
                result = self.calc(activities, securities())
                self.assertEqual(result.classes['securities'].complete_total['CAD'], D(2200))
                total = result.total.complete_total
                self.assertEqual(total['CAD'], D(cad))
                self.assertEqual(total['USD'].quantize(D('.000000000000000001')), D(usd18))
                self.assertEqual(total['TWD'].quantize(D('.000000000000000001')), D(twd18))
                self.assertEqual(tuple(format(total[c].quantize(D('.01'), rounding=ROUND_HALF_UP), 'f')
                                       for c in ('USD', 'TWD')), shown)
                self.assertIn('missing_from_newer_snapshot_is_sold', result.assumptions)

    def test_ac_anl_008_03_cash_class_and_security_bitcoin(self):
        """AC-ANL-008-03: observed cash and Bitcoin securities retain their classes."""
        cash = position('cash', CASH, '50', cost=None)
        result = self.calc(holdings=(head((*securities()[0].positions, cash)),))
        self.assertEqual(result.classes['cash'].complete_total['CAD'], D(50))
        self.assertEqual(result.total.complete_total['CAD'], D(4770))
        cash_result = next(p for p in result.positions if p.asset_class == 'cash')
        self.assertEqual(cash_result.value_basis, 'par')
        self.assertEqual(cash_result.cost_status, 'not_applicable')
        bitcoin_security = replace(A, id='bitcoin-security', ticker='BTC')
        etf = replace(A, id='bitcoin-etf', ticker='DEMO-ETF')
        result = self.calc((), (head((position('btc-security', bitcoin_security), position('etf', etf))),))
        self.assertEqual(result.classes['securities'].position_count, 2)
        self.assertEqual(result.classes['crypto'].position_count, 0)

    def test_ac_anl_008_03_liquid_and_broker_crypto(self):
        """AC-ANL-008-03: LBTC uses BTC 1:1; broker coins remain crypto."""
        lbtc = replace(BTC, id='lbtc', symbol='LBTC', network='liquid')
        result = self.calc((*purchases(), buy('liquid', '.003', instrument=lbtc)))
        self.assertEqual(result.crypto.btc_equivalent_quantity, D('.033'))
        liquid = next(p for p in result.positions if p.instrument_id == 'lbtc')
        self.assertEqual(liquid.values['USD'], D(180))
        self.assertEqual(liquid.values['CAD'], D(252))
        self.assertIn('valued_as_btc_equivalent', liquid.codes)
        result = self.calc((), (head((position('broker-coin', BTC, '.001'),)),))
        self.assertEqual(result.classes['crypto'].complete_total['CAD'], D(84))

    def test_ac_anl_008_03_no_report_or_file_dependency(self):
        """AC-ANL-008-03: isolated import and calculation never read report artifacts."""
        source = str(Path(__file__).resolve().parents[1] / 'src')
        code = '''import sys
sys.path.insert(0, SOURCE)
from kurafolio.projection.positions import calculate
from kurafolio.market.contract import FxRate
from kurafolio.projection.model import (AcceptedState, Account, ActivityFact, CryptoQuote,
    FxTable, HoldingsHead, Instrument, Leg, Money, PositionFact, ValuationInputs)
from datetime import datetime, timezone
from decimal import Decimal as D
import builtins
assert not any(name in sys.modules for name in ('kurafolio.source_report', 'kurafolio.source_valuation', 'kurafolio.source_projection', 'kurafolio.reporting', 'kurafolio.workbook', 'kurafolio.publishing'))
def refuse(*args, **kwargs): raise AssertionError('file read')
builtins.open = refuse
at = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
time = {'tag': 'date_only', 'token': '2026-01-15', 'zone': None}
broker = Account('broker', '1', 'investment', 'brokerage', 'Synthetic broker')
exchange = Account('exchange', '1', 'crypto', 'exchange', 'Synthetic exchange')
a = Instrument('a', '1', 'SECURITY', 'USD', 'DEMO-A', 'XNYS', None, None, None)
b = Instrument('b', '1', 'SECURITY', 'CAD', 'DEMO-B', 'XTSE', None, None, None)
btc = Instrument('btc', '1', 'CRYPTO', None, None, None, 'BTC', 'bitcoin', None)
positions = (PositionFact('a-r1', broker, a, D(10), Money(D(1000), 'USD'),
                         Money(D(800), 'USD'), None, time, ()),
             PositionFact('b-r1', broker, b, D(8), Money(D(800), 'CAD'),
                         Money(D(600), 'CAD'), None, time, ()))
head = HoldingsHead('head', broker, {'tag': 'all', 'category': None, 'instrument_ids': []},
                    'snapshot', time, 'partial', positions)
buy = ActivityFact('buy', 'buy-r1', True, False, 'BUY', 'completed', (), exchange,
                   (Leg(exchange, btc, D('.030'), 'ACQUISITION'),),
                   Money(D(2200), 'CAD'), False, time)
state = AcceptedState('t', 'p', 2, 1, (head,), (buy,))
inputs = ValuationInputs(at, ('CAD', 'USD', 'TWD'),
    FxTable((FxRate('USD', 'CAD', D('1.4'), at.date(), 'boc'), FxRate('TWD', 'CAD', D('0.04375'), at.date(), 'boc'), FxRate('USD', 'TWD', D('32'), at.date(), 'cbc'))),
    {}, {'BTC': CryptoQuote('BTC', D(60000), 'USD', at, 'fixture')})
result = calculate(state, inputs)
assert len(result.positions) == 3
assert result.crypto.btc_equivalent_quantity == D('.030')
assert result.total.complete_total['CAD'] == D(4720)
assert not any(name in sys.modules for name in ('kurafolio.source_report', 'kurafolio.source_valuation', 'kurafolio.source_projection', 'kurafolio.reporting', 'kurafolio.workbook', 'kurafolio.publishing'))
'''.replace('SOURCE', repr(source))
        subprocess.run([sys.executable, '-I', '-c', code], check=True, capture_output=True, text=True)

    def test_ac_anl_008_04_unknown_value_and_fx(self):
        """AC-ANL-008-04: G09 unknown is never a zero subtotal."""
        missing_b = replace(securities()[0].positions[1], market_value=None)
        result = self.calc(holdings=(head((securities()[0].positions[0], missing_b)),))
        self.assertEqual(result.classes['securities'].known_subtotal['CAD'], D(1400))
        self.assertIsNone(result.classes['securities'].complete_total['CAD'])
        self.assertEqual(result.total.known_subtotal['CAD'], D(3920))
        self.assertIsNone(result.total.complete_total['CAD'])
        self.assertEqual(result.total.unknown_value_count, 1)
        self.assertIn('value_unavailable', {g.code for g in result.gaps})
        missing = next(item for item in result.positions if item.instrument_id == 'b')
        self.assertIsNone(missing.value)
        self.assertEqual(missing.values, {'CAD': None, 'USD': None, 'TWD': None})
        self.assertEqual(result.total.known_subtotal['USD'], D(2800))
        self.assertIsNone(result.total.complete_total['USD'])
        valuation = inputs()
        valuation = replace(valuation, fx=fx_table(('USD', 'CAD')))
        result = self.calc(holdings=securities(), valuation=valuation)
        self.assertTrue(all(p.values['TWD'] is None for p in result.positions))
        self.assertIsNone(result.total.known_subtotal['TWD'])
        self.assertEqual(result.total.complete_total['CAD'], D(4720))

    def test_ac_anl_008_04_cost_and_gain(self):
        """AC-ANL-008-04: G08 purchase cost and source-native security gain."""
        result = self.calc()
        self.assertEqual(result.positions[0].cost, Money(D(2200), 'CAD'))
        self.assertEqual(result.positions[0].unrealized_gain, Money(D(320), 'CAD'))
        result = self.calc((purchases()[0], buy('missing-cost', '.020', cost=None)))
        self.assertIsNone(result.positions[0].cost)
        self.assertIsNone(result.positions[0].unrealized_gain)
        self.assertEqual(result.positions[0].cost_status, 'unavailable')
        self.assertIn('cost_unavailable', {gap.code for gap in result.gaps})
        demo = position('demo-b', replace(B, currency='USD'), '5', '125', '100', 'USD',
                        cost_cad=Money(D(150), 'CAD'))
        result = self.calc((), (head((demo,)),))
        self.assertEqual(result.positions[0].unrealized_gain, Money(D(25), 'USD'))
        self.assertEqual(result.positions[0].gain_values['CAD'], D(35))
        self.assertEqual(result.positions[0].book_cost_cad, Money(D(150), 'CAD'))
        result = self.calc((), (head((replace(demo, cost_native=None),)),))
        self.assertIsNone(result.positions[0].cost)
        self.assertIsNone(result.positions[0].unrealized_gain)
        self.assertIn('cost_unavailable', {gap.code for gap in result.gaps})

    def test_ac_anl_008_04_unsupported_and_quotes(self):
        """AC-ANL-008-04: unsupported shapes, mismatched or missing quotes fail closed."""
        unsupported = replace(B, id='unsupported', kind='UNSUPPORTED')
        result = self.calc((), (head((position('short', quantity='-3', unsupported_reasons=('signed_position',)),
                                     position('unsupported', unsupported))),))
        self.assertEqual(result.total.position_count, 2)
        self.assertIsNone(result.total.complete_total['CAD'])
        self.assertTrue({'valuation_not_implemented', 'unsupported_position'} <= {g.code for g in result.gaps})
        valuation = inputs()
        mismatch = replace(valuation.security_quotes[Listing.of('XNYS', 'DEMO-A')], currency='CAD')
        result = self.calc((), securities(), replace(valuation, security_quotes={mismatch.listing: mismatch}))
        self.assertIsNone(next(p for p in result.positions if p.instrument_id == 'a').value)
        self.assertIn('quote_currency_mismatch', {g.code for g in result.gaps})
        result = self.calc(valuation=replace(inputs(), crypto_quotes={}))
        self.assertEqual(result.positions[0].quantity, D('.030'))
        self.assertIsNone(result.positions[0].value)
        self.assertIn('quote_unavailable', {g.code for g in result.gaps})
        self.assertEqual(result.positions[0].values, {'CAD': None, 'USD': None, 'TWD': None})
        for total in (result.classes['crypto'], result.total):
            self.assertEqual(total.known_subtotal, {'CAD': None, 'USD': None, 'TWD': None})
            self.assertEqual(total.complete_total, {'CAD': None, 'USD': None, 'TWD': None})
            self.assertEqual(total.unknown_value_count, 1)

    def test_ac_anl_008_04_unbuildable_listing_uses_source_value(self):
        """AC-ANL-008-04: admitted free-text tickers must not abort a calculation."""
        for ticker in ('BRK B', 'A' * 25):
            for source_value in ('125', None):
                with self.subTest(ticker=ticker, source_value=source_value):
                    instrument = replace(A, ticker=ticker)
                    fact = position('free-text', instrument, '5', source_value, '100')
                    result = self.calc((), (head((fact,)),))
                    item, = result.positions
                    if source_value is None:
                        self.assertIsNone(item.value)
                        self.assertIn('value_unavailable', {gap.code for gap in result.gaps})
                        self.assertIsNone(result.total.complete_total['CAD'])
                    else:
                        self.assertEqual(item.value, Money(D(125), 'USD'))
                        self.assertEqual(item.value_basis, 'source_reported')
                        self.assertEqual(item.value_as_of, TIME['token'])
                        self.assertIn('source_reported_value', item.codes)
                        self.assertEqual(result.total.complete_total['CAD'], D(175))
                        self.assertEqual(result.gaps, ())

    def test_ac_anl_008_04_sale_only_cost_has_gap(self):
        """AC-ANL-008-04: unavailable cost is accompanied by its fixed gap code."""
        result = self.calc((sale('.005'),))
        item, = result.positions
        self.assertIsNone(item.cost)
        self.assertEqual(item.cost_status, 'unavailable')
        self.assertTrue({'cost_unavailable', 'sales_exceed_purchases'} <= {gap.code for gap in result.gaps})

    def test_ac_anl_008_04_corporate_action_and_partial_coverage(self):
        """AC-ANL-008-04: narrow corporate-action guard and decided partial-head rule."""
        action = buy('action', '1', instrument=A, kind='CORPORATE_ACTION', account=BROKER)
        result = self.calc((action,), securities())
        self.assertIsNone(next(p for p in result.positions if p.instrument_id == 'a').value)
        self.assertIn('corporate_action_unresolved', {g.code for g in result.gaps})
        partial = self.calc((), securities())
        complete = self.calc((), (replace(securities()[0], coverage_status='complete'),))
        self.assertIn('missing_from_newer_snapshot_is_sold', partial.assumptions)
        self.assertNotIn('missing_from_newer_snapshot_is_sold', complete.assumptions)
        self.assertEqual(partial.total.complete_total['CAD'], D(2200))
        self.assertEqual(partial.gaps, complete.gaps)

    def test_ac_anl_008_04_sale_shape_zero_fees_mixed_cost(self):
        """AC-ANL-008-04: remaining documented negative cases preserve unknowns."""
        malformed = sale('.005', legs=())
        result = self.calc((*purchases(), malformed))
        self.assertIn('sale_shape_unsupported', {g.code for g in result.gaps})
        self.assertIsNone(result.classes['crypto'].complete_total['CAD'])
        self.assertIsNone(result.total.complete_total['CAD'])
        result = self.calc((*purchases(), sale('.030')))
        self.assertEqual(result.positions[0].quantity, 0)
        self.assertEqual(result.positions[0].value.amount, 0)
        result = self.calc((replace(purchases()[0], has_crypto_fee=True), purchases()[1]))
        self.assertIn('crypto_fees_not_deducted', result.assumptions)
        mixed = replace(purchases()[1], acquisition_cost=Money(D(1500), 'USD'))
        result = self.calc((purchases()[0], mixed))
        self.assertIsNone(result.positions[0].cost)
        self.assertIn('cost_currency_mixed', {g.code for g in result.gaps})

    def test_ac_anl_008_01_to_04_document_identity_and_precision(self):
        """AC-ANL-008-01 AC-ANL-008-02 AC-ANL-008-03 AC-ANL-008-04."""
        accepted = state(purchases(), securities())
        valuation = inputs()
        original = calculate(accepted, valuation)
        document = to_document(original)
        self.assertEqual(document, to_document(calculate(accepted, valuation)))
        self.assertNotIn('float', {type(x).__name__ for x in self.walk(document)})
        text = json.dumps(document).lower()
        for forbidden in ('custody', 'wallet', 'opening', 'self-custod'):
            self.assertNotIn(forbidden, text)
        self.assertEqual(document['crypto']['basis'], 'acquisitions_assumed_held')
        changed_quote = replace(valuation, crypto_quotes={'BTC': replace(valuation.crypto_quotes['BTC'], price=D(61000))})
        changed = calculate(accepted, changed_quote)
        self.assertNotEqual(original.calculation_id, changed.calculation_id)
        self.assertEqual(original.crypto.btc_equivalent_quantity, changed.crypto.btc_equivalent_quantity)
        self.assertNotEqual(original.calculation_id,
                            calculate(replace(accepted, accepted_generation=3), valuation).calculation_id)

    def test_ac_anl_008_02_04_tracked_zero_without_quote(self):
        """AC-ANL-008-02 AC-ANL-008-04: Decision 12 literal zero oracle."""
        closed = (*purchases(), sale('.030'))
        no_quote = replace(inputs(), crypto_quotes={})
        zero_values = {'CAD': D(0), 'USD': D(0), 'TWD': D(0)}
        for valuation in (no_quote, replace(no_quote, fx=None),
                          replace(no_quote, fx=fx_table(('USD',)))):
            with self.subTest(fx=valuation.fx):
                result = self.calc(closed, valuation=valuation)
                item, = result.positions
                self.assertEqual(item.quantity, D(0))
                self.assertIsNone(item.value)
                self.assertIsNone(item.value_basis)
                self.assertIsNone(item.value_as_of)
                self.assertEqual(item.values, zero_values)
                self.assertEqual(result.gaps, ())
                self.assertEqual(item.cost, Money(D(2200), 'CAD'))
                self.assertEqual(item.cost_status, 'known')
                self.assertIsNone(item.unrealized_gain)
                self.assertTrue(all(value is None for value in item.gain_values.values()))
                self.assertEqual(item.codes, ('sales_counted',))
                self.assertEqual(result.crypto.purchases_counted, 2)
                self.assertTrue(result.crypto.sales_counted)
                self.assertEqual(result.crypto.sales_counted_count, 1)
                self.assertEqual(result.crypto.btc_equivalent_quantity, D(0))
                self.assertEqual(result.assumptions, ('acquisitions_assumed_held', 'sales_counted'))
                for total in (result.classes['crypto'], result.total):
                    self.assertEqual(total.known_subtotal, zero_values)
                    self.assertEqual(total.complete_total, zero_values)
                    self.assertEqual(total.native_known, {})
                    self.assertEqual(total.unknown_value_count, 0)
                if valuation.fx is None:
                    self.assertIsNone(result.fx_as_of)
                    self.assertIsNone(result.fx_source)

    def test_ac_anl_008_04_zero_quote_and_holdings_boundaries(self):
        """AC-ANL-008-04: quoted zero needs FX; a holdings zero still needs a quote."""
        closed = (*purchases(), sale('.030'))
        result = self.calc(closed)
        item, = result.positions
        self.assertEqual(item.value, Money(D(0), 'USD'))
        self.assertEqual(item.value_basis, 'quote')
        self.assertEqual(item.value_as_of, NOW.isoformat())
        self.assertEqual(item.values, {'CAD': D(0), 'USD': D(0), 'TWD': D(0)})
        self.assertEqual(result.gaps, ())
        valuation = inputs()
        valuation = replace(valuation, fx=fx_table(('USD', 'CAD')))
        result = self.calc(closed, valuation=valuation)
        self.assertEqual(result.positions[0].values, {'CAD': D(0), 'USD': D(0), 'TWD': None})
        self.assertEqual([gap.code for gap in result.gaps], ['fx_unavailable'])
        self.assertIsNone(result.classes['crypto'].complete_total['TWD'])
        broker_zero = position('broker-zero', BTC, '0')
        result = self.calc((), (head((broker_zero,)),), replace(inputs(), crypto_quotes={}))
        self.assertIn('quote_unavailable', {gap.code for gap in result.gaps})
        self.assertTrue(all(value is None for value in result.positions[0].values.values()))
        self.assertEqual(result.total.unknown_value_count, 1)

    def test_ac_anl_008_03_04_zero_aggregate_and_independent_unknown(self):
        """AC-ANL-008-03 AC-ANL-008-04: zero does not hide another unknown."""
        closed = (*purchases(), sale('.030'))
        no_quote = replace(inputs(), crypto_quotes={})
        result = self.calc(closed, securities(), no_quote)
        self.assertEqual(result.classes['securities'].complete_total['CAD'], D(2200))
        self.assertEqual(result.classes['crypto'].complete_total, {'CAD': D(0), 'USD': D(0), 'TWD': D(0)})
        self.assertEqual(result.total.complete_total['CAD'], D(2200))
        self.assertEqual(result.total.complete_total['USD'].quantize(D('.000000000000000001')),
                         D('1571.428571428571428571'))
        self.assertEqual(result.total.complete_total['TWD'].quantize(D('.01'), rounding=ROUND_HALF_UP), D('50285.71'))
        self.assertFalse({'quote_unavailable', 'fx_unavailable'} & {gap.code for gap in result.gaps})
        independent = buy('independent', '.005', account=replace(EXCHANGE, id='other'))
        result = self.calc((*closed, independent), valuation=no_quote)
        zero, unknown = result.positions
        self.assertEqual(zero.values, {'CAD': D(0), 'USD': D(0), 'TWD': D(0)})
        self.assertEqual(unknown.quantity, D('.005'))
        self.assertTrue(all(value is None for value in unknown.values.values()))
        self.assertEqual([(gap.code, gap.account_id) for gap in result.gaps], [('quote_unavailable', 'other')])
        self.assertEqual(result.classes['crypto'].known_subtotal, {'CAD': D(0), 'USD': D(0), 'TWD': D(0)})
        self.assertTrue(all(value is None for value in result.classes['crypto'].complete_total.values()))
        self.assertEqual(result.classes['crypto'].unknown_value_count, 1)

    def test_ac_anl_008_03_04_signed_cash_totals(self):
        """AC-ANL-008-03 AC-ANL-008-04: Decision 13 signed-cash literal oracles."""
        signed = position('signed-cash', CASH, '-50', '-50', None, 'CAD',
                          unsupported_reasons=('signed_position',))
        for extra, cash_values, cad, usd, twd in (
            ((), {'CAD': None, 'USD': None, 'TWD': None}, '4720',
             '3371.428571428571428571', '107885.714285714285714286'),
            ((position('usd-cash', replace(CASH, id='usd', currency='USD'), '100', '100', None),),
             {'CAD': D(140), 'USD': D(100), 'TWD': D(3200)}, '4860',
             '3471.428571428571428571', '111085.714285714285714286'),
        ):
            with self.subTest(extra=bool(extra)):
                holdings = (head((*securities()[0].positions, signed, *extra)),)
                result = self.calc(holdings=holdings)
                item = next(p for p in result.positions if p.instrument_id == 'cad')
                self.assertEqual(item.quantity, D(-50))
                self.assertEqual(signed.market_value, Money(D(-50), 'CAD'))
                self.assertIsNone(item.value)
                self.assertIsNone(item.value_basis)
                self.assertIsNone(item.value_as_of)
                self.assertTrue(all(v is None for v in item.values.values()))
                self.assertIsNone(item.cost)
                self.assertEqual(item.cost_status, 'not_applicable')
                self.assertIsNone(item.unrealized_gain)
                self.assertTrue(all(v is None for v in item.gain_values.values()))
                self.assertEqual(item.codes, ())
                self.assertEqual([(g.code, g.account_id, g.instrument_id) for g in result.gaps],
                                 [('valuation_not_implemented', 'broker', 'cad')])
                cash = result.classes['cash']
                self.assertEqual(cash.position_count, 1 + len(extra))
                self.assertEqual(cash.known_subtotal, cash_values)
                self.assertTrue(all(v is None for v in cash.complete_total.values()))
                self.assertEqual(cash.unknown_value_count, 1)
                self.assertEqual(cash.native_known, {'USD': D(100)} if extra else {})
                self.assertEqual(result.classes['securities'].complete_total['CAD'], D(2200))
                self.assertEqual(result.classes['crypto'].complete_total['CAD'], D(2520))
                self.assertEqual(result.total.known_subtotal['CAD'], D(cad))
                self.assertEqual(result.total.known_subtotal['USD'].quantize(D('.000000000000000001')), D(usd))
                self.assertEqual(result.total.known_subtotal['TWD'].quantize(D('.000000000000000001')), D(twd))
                self.assertTrue(all(v is None for v in result.total.complete_total.values()))
                self.assertEqual(result.total.unknown_value_count, 1)
                document = to_document(result)
                self.assertEqual(next(p['quantity'] for p in document['positions'] if p['instrument_id'] == 'cad'), '-50')

    def test_ac_anl_008_04_signed_cash_without_fx(self):
        """AC-ANL-008-04: unvalued cash never attempts FX conversion."""
        usd = replace(CASH, id='usd', currency='USD')
        signed = position('signed-usd', usd, '-100', '-100', None,
                          unsupported_reasons=('signed_position',))
        result = self.calc((), (head((signed,)),), replace(inputs(), fx=None))
        self.assertEqual([g.code for g in result.gaps], ['valuation_not_implemented'])
        for total in (result.classes['cash'], result.total):
            self.assertTrue(all(v is None for v in total.known_subtotal.values()))
            self.assertTrue(all(v is None for v in total.complete_total.values()))
            self.assertEqual(total.unknown_value_count, 1)
            self.assertEqual(total.native_known, {})

    def test_ac_anl_008_04_signed_crypto_oracles(self):
        """AC-ANL-008-04: signed BTC/LBTC never net down tracked acquisitions."""
        for instrument in (BTC, replace(BTC, id='lbtc', symbol='LBTC', network='liquid')):
            for quoted in (True, False):
                with self.subTest(symbol=instrument.symbol, quoted=quoted):
                    signed = position('signed-coin', instrument, '-0.010', '-600', None,
                                      unsupported_reasons=('signed_position',))
                    valuation = inputs() if quoted else replace(inputs(), crypto_quotes={})
                    result = self.calc(holdings=(head((signed,)),), valuation=valuation)
                    item = next(p for p in result.positions if p.account_id == 'broker')
                    self.assertEqual(item.quantity, D('-0.010'))
                    self.assertTrue(item.btc_equivalent)
                    self.assertIsNone(item.value)
                    self.assertIsNone(item.value_basis)
                    self.assertIsNone(item.value_as_of)
                    self.assertTrue(all(v is None for v in item.values.values()))
                    self.assertIsNone(item.cost)
                    self.assertEqual(item.cost_status, 'unavailable')
                    self.assertIsNone(item.unrealized_gain)
                    self.assertTrue(all(v is None for v in item.gain_values.values()))
                    self.assertEqual(item.codes, ())
                    self.assertEqual({g.code for g in result.gaps if g.account_id == 'broker'},
                                     {'valuation_not_implemented', 'cost_unavailable'})
                    crypto = result.classes['crypto']
                    self.assertEqual(crypto.position_count, 2)
                    self.assertEqual(crypto.known_subtotal, {'CAD': D(2520), 'USD': D(1800), 'TWD': D(57600)}
                                     if quoted else {'CAD': None, 'USD': None, 'TWD': None})
                    self.assertTrue(all(v is None for v in crypto.complete_total.values()))
                    self.assertEqual(crypto.unknown_value_count, 1 if quoted else 2)
                    self.assertEqual(crypto.native_known, {'USD': D(1800)} if quoted else {})
                    self.assertIsNone(result.crypto.btc_equivalent_quantity)
                    self.assertTrue(all(v is None for v in result.total.complete_total.values()))
                    self.assertIn('acquisitions_assumed_held', result.assumptions)
                    self.assertEqual({g.code for g in result.gaps if g.account_id == 'exchange'},
                                     set() if quoted else {'quote_unavailable'})

    def test_ac_anl_008_02_04_signed_exclusions_and_supported_zero(self):
        """AC-ANL-008-02 AC-ANL-008-04: Decision 13 does not change exclusions or supported zero."""
        balance = position('signed-balance', BTC, '-0.010', cost=None, account=EXCHANGE,
                           unsupported_reasons=('signed_position',))
        result = self.calc(holdings=(head((balance,), EXCHANGE),))
        self.assertEqual(result.crypto.excluded['balance_observation'], 1)
        self.assertEqual(result.crypto.btc_equivalent_quantity, D('.030'))
        self.assertEqual(result.classes['crypto'].complete_total['CAD'], D(2520))
        self.assertEqual(result.gaps, ())
        funding = replace(BROKER, id='funding', role='funding')
        signed_cash = position('funding-cash', CASH, '-50', cost=None, account=funding,
                               unsupported_reasons=('signed_position',))
        result = self.calc((), (head((signed_cash,), funding),))
        self.assertEqual(result.positions, ())
        self.assertEqual(result.gaps, ())
        self.assertEqual(result.classes['cash'].position_count, 0)
        zero = position('zero-cash', CASH, '-0.0000', cost=None)
        result = self.calc((), (head((*securities()[0].positions, zero)),))
        item = next(p for p in result.positions if p.instrument_id == 'cad')
        self.assertEqual(item.value, Money(D(0), 'CAD'))
        self.assertEqual(item.value_basis, 'par')
        self.assertEqual(result.classes['cash'].complete_total, {'CAD': D(0), 'USD': D(0), 'TWD': D(0)})
        self.assertEqual(result.total.complete_total['CAD'], D(2200))
        self.assertEqual(result.gaps, ())

    def test_ac_anl_008_04_reasons_guard_precedes_all_valuation(self):
        """AC-ANL-008-04: positive/negative reason-bearing holdings never look up quotes."""
        class NoQuoteLookup(dict):
            def get(self, *args):
                raise AssertionError('unsupported holding looked up a quote')
        valuation = replace(inputs(), security_quotes=NoQuoteLookup(), crypto_quotes=NoQuoteLookup(), fx=None)
        for instrument, quantity, cost in ((CASH, '50', None), (BTC, '.010', None),
                                           (A, '-3', '800'), (BTC, '-.010', '125')):
            with self.subTest(kind=instrument.kind, quantity=quantity, cost=cost):
                signed = position('reason-bearing', instrument, quantity, cost=cost,
                                  unsupported_reasons=('signed_position',))
                result = self.calc((), (head((signed,)),), valuation)
                item, = result.positions
                self.assertEqual(item.quantity, D(quantity))
                self.assertIsNone(item.value)
                self.assertTrue(all(v is None for v in item.values.values()))
                self.assertEqual(item.codes, ())
                self.assertEqual({g.code for g in result.gaps}, {'valuation_not_implemented', 'cost_unavailable'}
                                 if instrument.kind == 'CRYPTO' and cost is None else {'valuation_not_implemented'})
                if instrument.kind == 'CASH':
                    self.assertEqual(item.cost_status, 'not_applicable')
                elif cost is not None:
                    self.assertEqual(item.cost, Money(D(cost), 'USD'))
                    self.assertEqual(item.cost_status, 'known')
                if instrument.kind == 'CRYPTO':
                    self.assertIsNone(result.crypto.btc_equivalent_quantity)
        unsupported = replace(BTC, kind='UNSUPPORTED')
        result = self.calc((), (head((position('unsupported', unsupported, '-.010', cost=None,
                                             unsupported_reasons=('signed_position',)),)),), valuation)
        self.assertEqual(result.positions[0].asset_class, 'unsupported')
        self.assertEqual([gap.code for gap in result.gaps], ['unsupported_position'])

    def test_ac_anl_008_04_tracked_zero_with_signed_cash(self):
        """AC-ANL-008-04: Decision 12 zero stays known beside a Decision 13 holding."""
        signed = position('signed-cash', CASH, '-50', cost=None, unsupported_reasons=('signed_position',))
        result = self.calc((*purchases(), sale('.030')), (head((signed,)),), replace(inputs(), crypto_quotes={}))
        self.assertEqual(result.classes['crypto'].complete_total, {'CAD': D(0), 'USD': D(0), 'TWD': D(0)})
        self.assertEqual(result.total.known_subtotal, {'CAD': D(0), 'USD': D(0), 'TWD': D(0)})
        self.assertTrue(all(v is None for v in result.total.complete_total.values()))
        self.assertEqual(result.total.unknown_value_count, 1)
        self.assertEqual([g.code for g in result.gaps], ['valuation_not_implemented'])

    def test_ac_mkt_009b_08_split_flag_excludes_old_quantity_until_newer_import(self):
        """AC-MKT-009B-08: G19 split flag blocks the misleading price until a newer import."""
        from datetime import datetime, timezone
        splt = replace(A, id='splt', ticker='SPLT', mic='XNYS')
        listing = Listing.of('XNYS', 'SPLT')
        flag = datetime(2026, 11, 6, 21, tzinfo=timezone.utc)
        quote = Quote(listing, D(50), 'USD', flag, 'fixture', DelayClass.DELAYED, flag)
        valuation = replace(inputs(), security_quotes={listing: quote},
                            split_flags={listing: flag})
        old = {'tag': 'date_only', 'token': '2026-11-05', 'zone': None}
        holding = head((position('splt', splt, '10', '1000.00', '800', 'USD', observed_at=old),),
                       BROKER, 'complete')
        result = calculate(state((), (holding,)), valuation)
        item, = result.positions
        self.assertIsNone(item.value)
        self.assertIsNone(item.value_basis)
        self.assertEqual([gap.code for gap in result.gaps], ['corporate_action_unresolved'])
        self.assertIsNone(result.classes['securities'].complete_total['USD'])
        self.assertIsNone(result.classes['securities'].known_subtotal['USD'])
        newer = {'tag': 'date_only', 'token': '2026-11-07', 'zone': None}
        newer_holding = head((position('splt', splt, '20', '2000.00', '1600', 'USD',
                                       observed_at=newer),), BROKER, 'complete')
        priced = calculate(state((), (newer_holding,)), valuation)
        self.assertEqual(priced.positions[0].value, Money(D(1000), 'USD'))
        self.assertEqual(priced.positions[0].value_basis, 'quote')
        self.assertEqual(priced.gaps, ())
        self.assertEqual(priced.classes['securities'].complete_total['USD'], D(1000))

    def test_ac_mkt_009b_03_calculation_id_hashes_split_flags_only_when_present(self):
        """AC-MKT-009B-03: empty split flags leave every calculation ID unchanged."""
        from datetime import datetime, timezone
        listing = Listing.of('XNYS', 'DEMO-A')
        base = inputs()
        empty = replace(base, split_flags={})
        self.assertEqual(calculation_id(state(), base), calculation_id(state(), empty))
        flagged = replace(base, split_flags={
            listing: datetime(2026, 11, 6, 21, tzinfo=timezone.utc)})
        self.assertNotEqual(calculation_id(state(), base), calculation_id(state(), flagged))

    def test_ac_anl_008_04_supported_revisions(self):
        """AC-ANL-008-04: later migrations must explicitly preserve the reader contract."""
        from kurafolio.projection.accepted import SUPPORTED_REVISIONS
        versions = Path(__file__).resolve().parents[1] / 'src/kurafolio/persistence/migrations/versions'
        revisions = tuple(p.stem for p in sorted(versions.glob('*.py')) if p.stem >= '0004_ingestion')
        missing = set(revisions) - set(SUPPORTED_REVISIONS)
        message = ' '.join(f'Add {rev} to SUPPORTED_REVISIONS in src/kurafolio/projection/accepted.py after confirming it leaves READ_TABLES, wl_pg.accounts, wl_pg.instruments and the financial reader grants unchanged; otherwise stop and ask.' for rev in sorted(missing))
        self.assertEqual(SUPPORTED_REVISIONS, revisions, message)

    def test_ac_anl_112_01_closed_account_output_and_document(self):
        """AC-ANL-112-01: closed account reaches output and document; funding is omitted."""
        closing = {'tag': 'instant', 'token': '2026-01-14T10:00:00+00:00', 'zone': 'UTC'}
        funding = replace(BROKER, id='funding', role='funding')
        result = calculate(state(closed_accounts=(
            ClosedAccount(BROKER, closing, ('head-q1', 'head-q2')),
            ClosedAccount(funding, closing, ('head-funding',)),
        )), inputs())
        self.assertEqual(result.closed_accounts, (
            ClosedAccountResult('broker', 'Synthetic broker', closing['token'],
                                ('head-q1', 'head-q2')),
        ))
        self.assertEqual(to_document(result)['closed_accounts'], [{
            'account_id': 'broker', 'label': 'Synthetic broker',
            'closed_at': closing['token'], 'key_digests': ['head-q1', 'head-q2'],
        }])

    def test_ac_anl_112_08_closure_does_not_change_activity_purchases(self):
        """AC-ANL-112-08: crypto purchases from activity files still count when an account is closed."""
        closing = {'tag': 'instant', 'token': '2026-01-14T10:00:00+00:00', 'zone': 'UTC'}
        opened = self.calc(purchases(), ())
        closed = calculate(state(purchases(), (), (
            ClosedAccount(EXCHANGE, closing, ('head-exchange',)),
        )), inputs())
        self.assertEqual(opened.crypto.btc_equivalent_quantity, D('.030'))
        self.assertEqual(closed.crypto.btc_equivalent_quantity, opened.crypto.btc_equivalent_quantity)
        self.assertEqual(closed.total.complete_total['CAD'], D(2520))
        self.assertEqual(closed.closed_accounts[0].account_id, 'exchange')

    def test_ac_anl_112_07_no_closures_preserves_literals_and_ids(self):
        """AC-ANL-112-07: no closures keeps literal totals, gaps and calculation ID.

        The literal expected calculation ID came from running this synthetic state
        and inputs against the origin/main code, not this branch's code.
        """
        accepted = state(purchases(), securities())
        explicit = replace(accepted, closed_accounts=())
        result = calculate(accepted, inputs())
        expected_id = 'bfbe61341186869e2d5df8ca251504efa517b52b0471cffee6ee47e2e1eee0f6'
        self.assertEqual(result.closed_accounts, ())
        self.assertEqual(calculation_id(accepted, inputs()), expected_id)
        self.assertEqual(calculation_id(explicit, inputs()), expected_id)
        self.assertEqual(result.classes['securities'].complete_total['CAD'], D(2200))
        self.assertEqual(result.classes['crypto'].complete_total['CAD'], D(2520))
        self.assertEqual(result.total.complete_total['CAD'], D(4720))
        self.assertEqual(result.gaps, ())
        from kurafolio.projection.accepted import BEFORE_CLOSURES, SUPPORTED_REVISIONS
        self.assertEqual(BEFORE_CLOSURES, frozenset((
            '0004_ingestion', '0005_invite_status', '0006_user_preferences')))
        self.assertEqual(BEFORE_CLOSURES,
                         frozenset(SUPPORTED_REVISIONS[:SUPPORTED_REVISIONS.index('0007_account_closures')]))

    def test_ac_anl_112_01_closed_helper_active_and_inactive_pins(self):
        """AC-ANL-112-01 AC-ANL-112-02: active pins close heads; inactive pins are not errors."""
        q = replace(BROKER, id='q', label='Synthetic Q')
        accounts = {(q.id, q.version): q}
        revisions = {'r0': {}, 'r1': {}, 'r2': {}}
        heads = {'q1': ('q', 'r1'), 'q2': ('q', 'r2')}
        snapshot_pins = {('q1', 'r0'), ('q1', 'r1'), ('q2', 'r1'), ('q2', 'r2')}
        closing = {'tag': 'instant', 'token': '2026-01-14T10:00:00+00:00', 'zone': 'UTC'}
        keys, listed = _closed([closure_row(q, pin('q1', 'r1'))], heads, revisions, accounts,
                               snapshot_pins)
        self.assertEqual(keys, {'q1'})
        self.assertEqual(listed, (ClosedAccount(q, closing, ('q1',)),))
        keys, listed = _closed([closure_row(q, pin('q1', 'r0'))], heads, revisions, accounts,
                               snapshot_pins)
        self.assertEqual((keys, listed), (set(), ()))
        keys, listed = _closed(
            [closure_row(q, pin('q1', 'r1'), pin('q2', 'r1'))], heads, revisions, accounts,
            snapshot_pins)
        self.assertEqual(keys, {'q1'})
        self.assertEqual(listed[0].key_digests, ('q1',))

    def test_ac_anl_112_02_closed_helper_two_closures_one_head_and_account_times(self):
        """AC-ANL-112-01 AC-ANL-112-02: multiple closures deduplicate heads and pick the closing time shown."""
        q = replace(BROKER, id='q', label='Synthetic Q')
        accounts = {(q.id, q.version): q}
        revisions = {'r1': {}, 'r2': {}, 'r3': {}}
        heads = {'q1': ('q', 'r1'), 'q2': ('q', 'r2')}
        snapshot_pins = {('q1', 'r1'), ('q2', 'r2'), ('q2', 'r3')}
        same_head = _closed([
            closure_row(q, pin('q1', 'r1'), token='2026-01-14T10:00:00+00:00'),
            closure_row(q, pin('q1', 'r1'), token='2026-01-15T10:00:00+00:00'),
        ], heads, revisions, accounts, snapshot_pins)
        self.assertEqual(same_head[0], {'q1'})
        self.assertEqual(len(same_head[1]), 1)
        self.assertEqual(same_head[1][0].key_digests, ('q1',))
        self.assertEqual(same_head[1][0].closing_time['token'], '2026-01-14T10:00:00+00:00')
        second_row_new_head = _closed([
            closure_row(q, pin('q1', 'r1'), token='2026-01-14T10:00:00+00:00'),
            closure_row(q, pin('q1', 'r1'), pin('q2', 'r2'), token='2026-01-15T10:00:00+00:00'),
        ], heads, revisions, accounts, snapshot_pins)
        self.assertEqual(second_row_new_head[0], {'q1', 'q2'})
        self.assertEqual(len(second_row_new_head[1]), 1)
        self.assertEqual(second_row_new_head[1][0].key_digests, ('q1', 'q2'))
        self.assertEqual(second_row_new_head[1][0].closing_time['token'],
                         '2026-01-15T10:00:00+00:00')
        first_row_both_heads = _closed([
            closure_row(q, pin('q1', 'r1'), pin('q2', 'r2'), token='2026-01-15T10:00:00+00:00'),
            closure_row(q, pin('q1', 'r1'), token='2026-01-14T10:00:00+00:00'),
        ], heads, revisions, accounts, snapshot_pins)
        self.assertEqual(first_row_both_heads[0], {'q1', 'q2'})
        self.assertEqual(len(first_row_both_heads[1]), 1)
        self.assertEqual(first_row_both_heads[1][0].key_digests, ('q1', 'q2'))
        self.assertEqual(first_row_both_heads[1][0].closing_time['token'],
                         '2026-01-15T10:00:00+00:00')
        moved_heads = {'q1': ('q', 'r1'), 'q2': ('q', 'r3')}
        moved_q2 = _closed([
            closure_row(q, pin('q1', 'r1'), token='2026-01-14T10:00:00+00:00'),
            closure_row(q, pin('q1', 'r1'), pin('q2', 'r2'), token='2026-01-15T10:00:00+00:00'),
        ], moved_heads, revisions, accounts, snapshot_pins)
        self.assertEqual(moved_q2[0], {'q1'})
        self.assertEqual(len(moved_q2[1]), 1)
        self.assertEqual(moved_q2[1][0].key_digests, ('q1',))
        self.assertEqual(moved_q2[1][0].closing_time['token'], '2026-01-14T10:00:00+00:00')
        different_times = _closed([
            closure_row(q, pin('q2', 'r2'), token='2026-01-16T10:00:00+00:00'),
            closure_row(q, pin('q1', 'r1'), token='2026-01-14T10:00:00+00:00'),
        ], heads, revisions, accounts, snapshot_pins)
        self.assertEqual(different_times[0], {'q1', 'q2'})
        self.assertEqual(len(different_times[1]), 1)
        self.assertEqual(different_times[1][0].key_digests, ('q1', 'q2'))
        self.assertEqual(different_times[1][0].closing_time['token'], '2026-01-16T10:00:00+00:00')

    def test_ac_anl_112_01_closed_helper_same_closed_at_and_account_order(self):
        """AC-ANL-112-01: equal closing times keep the first row; listed accounts sort by ID."""
        q = replace(BROKER, id='q', label='Synthetic Q')
        p = replace(BROKER, id='p', label='Synthetic P')
        accounts = {(q.id, q.version): q, (p.id, p.version): p}
        revisions = {'r1': {}, 'r2': {}}
        heads = {'p1': ('p', 'r1'), 'q1': ('q', 'r1'), 'q2': ('q', 'r2')}
        snapshot_pins = {('p1', 'r1'), ('q1', 'r1'), ('q2', 'r2')}
        same = datetime(2026, 1, 14, 10, tzinfo=timezone.utc)
        keys, listed = _closed([
            closure_row(q, pin('q1', 'r1'), token='2026-01-14T10:00:00+00:00', closed_at=same),
            closure_row(q, pin('q2', 'r2'), token='2026-01-15T10:00:00+00:00', closed_at=same),
        ], heads, revisions, accounts, snapshot_pins)
        self.assertEqual(keys, {'q1', 'q2'})
        self.assertEqual(listed[0].closing_time['token'], '2026-01-14T10:00:00+00:00')
        keys, listed = _closed([
            closure_row(q, pin('q1', 'r1')),
            closure_row(p, pin('p1', 'r1')),
        ], heads, revisions, accounts, snapshot_pins)
        self.assertEqual(keys, {'p1', 'q1'})
        self.assertEqual([entry.account.id for entry in listed], ['p', 'q'])

    def test_ac_anl_112_06_closed_helper_failures(self):
        """AC-ANL-112-06: unresolvable closure pins fail with the existing projection codes."""
        q = replace(BROKER, id='q', label='Synthetic Q')
        p = replace(BROKER, id='p', label='Synthetic P')
        accounts = {(q.id, q.version): q, (p.id, p.version): p}
        revisions = {'r1': {}}
        heads = {'q1': ('q', 'r1'), 'p1': ('p', 'r1')}
        snapshot_pins = {('q1', 'r1'), ('p1', 'r1')}
        cases = (
            ('unknown head', closure_row(q, pin('missing', 'r1')), 'projection_head_inconsistent'),
            ('other account head', closure_row(q, pin('p1', 'r1')), 'projection_head_inconsistent'),
            ('unknown revision', closure_row(q, pin('q1', 'missing')), 'projection_reference_missing'),
            ('unknown account version', closure_row(q, pin('q1', 'r1'), version='missing'),
             'projection_reference_missing'),
        )
        for label, row, code in cases:
            with self.subTest(case=label):
                with self.assertRaises(ProjectionUnavailable) as caught:
                    _closed([row], heads, revisions, accounts, snapshot_pins)
                self.assertEqual(caught.exception.code, code)

    def test_ac_anl_112_06_closed_helper_snapshot_pin_membership(self):
        """AC-ANL-112-06: every pin must match a snapshot head written by an accepted plan."""
        q = replace(BROKER, id='q', label='Synthetic Q')
        p = replace(BROKER, id='p', label='Synthetic P')
        accounts = {(q.id, q.version): q, (p.id, p.version): p}
        revisions = {'r1': {}, 'r2': {}, 'r3': {}, 'r4': {}, 'record': {}}
        heads = {'q1': ('q', 'r2'), 'p1': ('p', 'r3')}
        snapshot_pins = {('q1', 'r1'), ('q1', 'r2'), ('p1', 'r3'), ('q2', 'r4')}
        for label, revision_id in (
            ("another account's snapshot", 'r3'),
            ('non-snapshot record', 'record'),
            ('same account other scope', 'r4'),
        ):
            with self.subTest(case=label):
                with self.assertRaises(ProjectionUnavailable) as caught:
                    _closed([closure_row(q, pin('q1', revision_id))], heads, revisions,
                            accounts, snapshot_pins)
                self.assertEqual(caught.exception.code, 'projection_head_inconsistent')
        with self.assertRaises(ProjectionUnavailable) as caught:
            _closed([closure_row(q, pin('q1', 'r2'), pin('q1', 'r3'))], heads, revisions,
                    accounts, snapshot_pins)
        self.assertEqual(caught.exception.code, 'projection_head_inconsistent')
        keys, listed = _closed([closure_row(q, pin('q1', 'r1'))], heads, revisions,
                               accounts, snapshot_pins)
        self.assertEqual((keys, listed), (set(), ()))
        keys, listed = _closed([closure_row(q, pin('q1', 'r2'))], heads, revisions,
                               accounts, snapshot_pins)
        self.assertEqual(keys, {'q1'})
        self.assertEqual(listed[0].key_digests, ('q1',))

    def test_ac_anl_112_06_closed_helper_shared_snapshot_closes_only_owner_head(self):
        """AC-ANL-112-06: one snapshot shared by P and Q closes only Q's pinned head."""
        q = replace(BROKER, id='q', label='Synthetic Q')
        p = replace(BROKER, id='p', label='Synthetic P')
        accounts = {(q.id, q.version): q, (p.id, p.version): p}
        revisions = {'r1': {}}
        heads = {'p1': ('p', 'r1'), 'q1': ('q', 'r1')}
        keys, listed = _closed([closure_row(q, pin('q1', 'r1'))], heads, revisions,
                               accounts, {('p1', 'r1'), ('q1', 'r1')})
        self.assertEqual(keys, {'q1'})
        self.assertEqual([(entry.account.id, entry.key_digests) for entry in listed],
                         [('q', ('q1',))])

    @classmethod
    def walk(cls, value):
        yield value
        if isinstance(value, dict):
            for k, v in value.items():
                yield k
                yield from cls.walk(v)
        elif isinstance(value, list):
            for item in value:
                yield from cls.walk(item)


if __name__ == '__main__':
    unittest.main()
