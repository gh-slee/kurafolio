"""Fixed acceptance oracles for the versioned V2 analysis contract."""
from contextlib import contextmanager, redirect_stderr
from dataclasses import replace
from decimal import Decimal, localcontext
import importlib.util
from io import StringIO
import json
from pathlib import Path
import re
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch
from uuid import UUID

if not all(importlib.util.find_spec(name) for name in ('fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional Web dependencies required')

from kurafolio.persistence.errors import PersistenceError
from kurafolio.projection.accepted import ProjectionUnavailable, UNAVAILABLE_CODES
from kurafolio.projection.entities import CurrentEntities
from kurafolio.projection.positions import ARITHMETIC, calculate
from kurafolio.projection.references import FixedReferences, FxRate, ReferenceSnapshot
from kurafolio.web_v2 import schemas
from kurafolio.web_v2.analysis import AnalysisService, build_document
from tests import test_projection_positions as fixture
from tests.test_web_v2_imports import FakeAuth

D = Decimal
DECIMAL_PATTERN = re.compile(r'^-?(0|[1-9][0-9]*)(\.[0-9]+)?$')


def id_(number):
    return str(UUID(int=number, version=4))


BROKER = replace(fixture.BROKER, id=id_(1))
EXCHANGE = replace(fixture.EXCHANGE, id=id_(2))
BTC = replace(fixture.BTC, id=id_(3))
A = replace(fixture.A, id=id_(4))
B = replace(fixture.B, id=id_(5))
ETF = replace(A, id=id_(6), ticker='DEMO-BTC-ETF')
EMPTY_ENTITIES = CurrentEntities({}, {})
MODELS = {'securities': schemas.SecuritiesAnalysis, 'crypto': schemas.CryptoAnalysis,
          'total': schemas.TotalAnalysis}


def purchase(number, qty, cost='700', account=EXCHANGE, **changes):
    return fixture.buy(id_(number), qty, cost, account, BTC, **changes)


def securities(*, missing_value=False, etf=False, broker=BROKER):
    rows = [
        fixture.position('a', A, account=broker),
        fixture.position('b', B, '8', None if missing_value else '800', '600', 'CAD', account=broker),
    ]
    if etf:
        rows.append(fixture.position('etf', ETF, '1', '100', '100', 'CAD', account=broker))
    return (fixture.head(rows, broker),)


def purchases():
    return purchase(10, '0.010'), purchase(11, '0.020', '1500')


def snapshot(*, quote=True, cad=True, twd=True):
    now = fixture.NOW
    rates = []
    if cad:
        rates.append(FxRate('USD', 'CAD', D('1.4'), now.date(), 'boc'))
    if twd:
        rates.append(FxRate('TWD', 'CAD', D('0.04375'), now.date(), 'boc'))
        rates.append(FxRate('USD', 'TWD', D('32'), now.date(), 'cbc'))
    return ReferenceSnapshot(now, fixture.inputs().crypto_quotes['BTC'] if quote else None,
                             tuple(rates))


ORACLE_RATES = (
    ('boc', 'USD', 'CAD', '1.40'), ('boc', 'TWD', 'CAD', '0.04375'),
    ('boc', 'EUR', 'CAD', '1.50'), ('boc', 'GBP', 'CAD', '1.80'),
    ('boc', 'JPY', 'CAD', '0.0090'), ('boc', 'AUD', 'CAD', '0.90'),
    ('boc', 'CHF', 'CAD', '1.60'), ('boc', 'HKD', 'CAD', '0.18'),
    ('boc', 'SGD', 'CAD', '1.05'), ('boc', 'CNY', 'CAD', '0.20'),
    ('boc', 'KRW', 'CAD', '0.0010'),
    ('ecb', 'EUR', 'USD', '1.08'), ('ecb', 'EUR', 'GBP', '0.84'),
    ('ecb', 'EUR', 'JPY', '170'), ('ecb', 'EUR', 'AUD', '1.65'),
    ('ecb', 'EUR', 'CHF', '0.93'), ('ecb', 'EUR', 'HKD', '8.4'),
    ('ecb', 'EUR', 'SGD', '1.4'), ('ecb', 'EUR', 'CNY', '7.6'),
    ('ecb', 'EUR', 'KRW', '1500'),
    ('cbc', 'USD', 'TWD', '32'),
)
G07 = {
    'CAD': ('2200.00', '2520.00', '4720.00'),
    'USD': ('1571.43', '1800.00', '3371.43'),
    'TWD': ('50285.71', '57600.00', '107885.71'),
    'EUR': ('1459.26', '1666.67', '3125.93'),
    'GBP': ('1222.22', '1400.00', '2622.22'),
    'JPY': ('246296', '283333', '529630'),
    'AUD': ('2416.67', '2750.00', '5166.67'),
    'CHF': ('1361.11', '1550.00', '2911.11'),
    'HKD': ('12222.22', '14000.00', '26222.22'),
    'SGD': ('2058.20', '2333.33', '4391.53'),
    'CNY': ('11037.04', '12666.67', '23703.70'),
    'KRW': ('2188889', '2500000', '4688889'),
}
CRYPTO_GAIN_MINOR = {
    'CAD': '320.00', 'USD': '228.57', 'TWD': '7314.29', 'EUR': '213.33',
    'GBP': '177.78', 'JPY': '35556', 'AUD': '355.56', 'CHF': '200.00',
    'HKD': '1777.78', 'SGD': '304.76', 'CNY': '1600.00', 'KRW': '320000',
}


class EmptyFxMarket:
    """Service-level empty FX store for request-time fallback tests."""
    def __init__(self, stored=()):
        from kurafolio.market.store import StoredFx
        self.stored = StoredFx(tuple(stored), {})

    def read(self, connection, held):
        return None

    def fx(self, connection, day):
        return self.stored


class LiveOracleReferences:
    """Live references stub that answers only the sources requested."""
    def __init__(self, snapshot=None, live=None):
        self.snapshot_value = snapshot or ReferenceSnapshot(
            fixture.NOW, fixture.inputs().crypto_quotes['BTC'], ())
        self.live = oracle_rates() if live is None else tuple(live)
        self.calls = []

    def snapshot(self):
        return self.snapshot_value

    def rates(self, sources, now):
        return self._answer(sources)[0]

    def rates_with_outcomes(self, sources, now):
        return self._answer(sources)

    def _answer(self, sources):
        names = (sources,) if isinstance(sources, str) else tuple(sources)
        self.calls.append(tuple(names))
        allowed = set(names)
        rates = tuple(rate for rate in self.live if rate.source in allowed)
        outcomes = {name: ('ok' if any(rate.source == name for rate in rates)
                           else 'no_data') for name in names}
        return rates, outcomes




def oracle_rates(*, skip=()):
    from kurafolio.market.contract import FxRate
    day = __import__('datetime').date(2026, 1, 9)
    return tuple(FxRate(base, quote, D(rate), day, source)
                 for source, base, quote, rate in ORACLE_RATES
                 if (source, base, quote) not in skip)


def oracle_snapshot(*, skip=(), quote=True):
    return ReferenceSnapshot(fixture.NOW,
                             fixture.inputs().crypto_quotes['BTC'] if quote else None,
                             oracle_rates(skip=skip))


def document(scope, currency, holdings=(), activities=(), reference=None, entities=EMPTY_ENTITIES,
             generations=(2, 1)):
    state = replace(fixture.state(activities, holdings), tenant_id=id_(201), portfolio_id=id_(202),
                    accepted_generation=generations[0], mapping_generation=generations[1])
    reference = snapshot() if reference is None else reference
    result = calculate(state, reference.inputs(currency))
    response = build_document(result, state, reference, scope, currency, entities)
    return MODELS[scope].model_validate(response).model_dump(), result


class AnalysisDocumentTests(unittest.TestCase):
    def amount(self, value, expected):
        self.assertIsNotNone(value)
        self.assertRegex(value, DECIMAL_PATTERN)
        parsed = D(value)
        if expected.find('.') > 0 and len(expected.split('.')[1]) == 18:
            with localcontext(ARITHMETIC):
                parsed = parsed.quantize(D('1E-18'))
        self.assertEqual(parsed, D(expected))

    def figures(self, doc, *expected):
        for key, literal in zip(('value', 'cost', 'unrealized_gain'), expected, strict=True):
            figure = doc[key]
            self.assertEqual(figure['status'], 'available')
            self.amount(figure['known_subtotal'], literal)
            self.amount(figure['complete_total'], literal)
            self.assertEqual(figure['reasons'], [])

    def unavailable(self, figure, *reasons):
        self.assertEqual(figure['status'], 'unavailable')
        self.assertIsNone(figure['known_subtotal'])
        self.assertIsNone(figure['complete_total'])
        self.assertEqual(figure['reasons'], list(reasons))

    def test_ac_01_only_securities_and_empty_crypto(self):
        """AC-ANL-012A-01: source-reported totals and an empty crypto scope."""
        for currency, value, cost, gain in (
            ('CAD', '2200', '1720', '480'),
            ('USD', '1571.428571428571428571', '1228.571428571428571429', '342.857142857142857143'),
            ('TWD', '50285.714285714285714286', '39314.285714285714285714', '10971.428571428571428571'),
        ):
            with self.subTest(currency=currency):
                doc, _ = document('securities', currency, securities())
                self.figures(doc, value, cost, gain)
                row = next(row for row in doc['rows'] if row['instrument']['id'] == A.id)
                self.assertEqual(row['value_basis'], 'source_reported')
                self.assertIn('source_reported_value', row['codes'])
                total, _ = document('total', currency, securities())
                self.assertEqual(total['value'], doc['value'])
                lines = {line['asset_class']: line['value'] for line in total['lines']}
                self.unavailable(lines['crypto'], 'no_eligible_acquisitions')
                self.unavailable(lines['cash'], 'no_positions')
                crypto, _ = document('crypto', currency, securities())
                self.unavailable(crypto['value'], 'no_eligible_acquisitions')
                self.assertEqual(crypto['crypto']['state'], 'no_eligible_acquisitions')
                self.assertIsNone(crypto['crypto']['btc_equivalent_quantity'])
                self.assert_no_decimal_zero(crypto)
                encoded = json.dumps(crypto).lower()
                for banned in ('custody', 'wallet', 'opening', 'self-custod'):
                    self.assertNotIn(banned, encoded)

    def assert_no_decimal_zero(self, value):
        if isinstance(value, dict):
            for item in value.values():
                self.assert_no_decimal_zero(item)
        elif isinstance(value, list):
            for item in value:
                self.assert_no_decimal_zero(item)
        elif isinstance(value, float):
            self.fail('Decimal amount arrived as a float')
        elif isinstance(value, str) and DECIMAL_PATTERN.fullmatch(value):
            self.assertNotEqual(D(value), 0)

    def test_ac_01_no_accepted_root(self):
        """AC-ANL-012A-01: an absent root produces typed empty documents."""
        for scope, reason in (('securities', 'no_positions'), ('total', 'no_positions'),
                              ('crypto', 'no_eligible_acquisitions')):
            doc, _ = document(scope, 'CAD', generations=(0, 0))
            self.unavailable(doc['value'], reason)
            self.assertEqual(doc['fact_generation']['accepted'], '0')

    def test_ac_02_combined_and_unrounded(self):
        """AC-ANL-012A-02: fixed G07 figures and unrounded JSON decimal strings."""
        for currency, value, cost, gain, btc_value, btc_cost, btc_gain in (
            ('CAD', '4720', '3920', '800', '2520', '2200', '320'),
            ('USD', '3371.428571428571428571', '2800.000000000000000000',
             '571.428571428571428571', '1800', '1571.428571428571428571', '228.571428571428571429'),
            ('TWD', '107885.714285714285714286', '89600.000000000000000000',
             '18285.714285714285714286', '57600', '50285.714285714285714286', '7314.285714285714285714'),
        ):
            with self.subTest(currency=currency):
                total, calculated = document('total', currency, securities(), purchases())
                self.figures(total, value, cost, gain)
                for field in ('known_subtotal', 'complete_total'):
                    self.assertEqual(total['value'][field], format(getattr(calculated.total, field)[currency], 'f'))
                if currency == 'USD':
                    for key in ('value', 'unrealized_gain'):
                        self.assertGreater(len(total[key]['complete_total'].split('.')[1]), 18)
                crypto, _ = document('crypto', currency, securities(), purchases())
                self.figures(crypto, btc_value, btc_cost, btc_gain)
                detail = crypto['crypto']
                self.assertEqual(detail['btc_equivalent_quantity'], '0.030')
                self.assertEqual(detail['state'], 'tracked')
                self.assertEqual(detail['spending']['counted_count'], 2)
                self.assertEqual(detail['spending']['position_count'], 2)
                self.amount(detail['spending']['known_subtotal'], btc_cost)
                self.amount(detail['purchase_rate']['rate']['amount'], '73333.333333333333333333')
                self.assertEqual(detail['purchase_rate']['rate']['currency'], 'CAD')

    def test_ac_02_ignored_exchange_events_and_security_etf(self):
        """AC-ANL-012A-02: transfers, mirrors and balance snapshots do not add Bitcoin."""
        transfer = purchase(12, '0.030', kind='TRANSFER')
        mirror = purchase(13, '0.010', mirror=True)
        balance = fixture.position('balance', BTC, '0.030', account=EXCHANGE)
        holdings = (*securities(), fixture.head((balance,), EXCHANGE))
        total, _ = document('total', 'CAD', holdings, (*purchases(), transfer, mirror))
        self.amount(total['value']['complete_total'], '4720')
        crypto, _ = document('crypto', 'CAD', holdings, (*purchases(), transfer, mirror))
        for code in ('not_acquisition', 'balance_observation', 'mirror'):
            self.assertEqual(crypto['crypto']['excluded'][code], 1)
        total, _ = document('total', 'CAD', securities(etf=True), purchases())
        self.amount(total['value']['complete_total'], '4820')
        self.amount(total['lines'][0]['value']['complete_total'], '2300')
        self.amount(total['lines'][2]['value']['complete_total'], '2520')
        etf = next(row for row in total['rows'] if row['instrument']['id'] == ETF.id)
        self.assertEqual(etf['asset_class'], 'securities')

    def test_ac_02_tracked_zero_keeps_null_native_value(self):
        """AC-ANL-012A-02: reported sales can leave a tracked zero without a quote."""
        sale = purchase(12, '0.030', kind='SELL',
                        legs=(fixture.Leg(EXCHANGE, BTC, D('-0.030'), 'OTHER'),))
        doc, _ = document('crypto', 'CAD', activities=(*purchases(), sale), reference=snapshot(quote=False))
        self.assertEqual(doc['value']['status'], 'available')
        self.assertEqual(doc['value']['complete_total'], '0')
        self.assertIsNone(doc['rows'][0]['value'])
        self.assertEqual(doc['rows'][0]['value_converted'], '0')
        self.assertEqual(doc['crypto']['state'], 'tracked')
        self.assertEqual(doc['crypto']['btc_equivalent_quantity'], '0.000')
        self.assertTrue(doc['crypto']['sales_counted'])

    def test_ac_03_unsupported_sale_remains_a_gap_when_crypto_is_empty(self):
        """AC-ANL-012A-03: an uncountable sale does not imply a zero holding."""
        sale = purchase(12, '0.030', kind='SELL', legs=())
        doc, _ = document('crypto', 'CAD', activities=(sale,))
        self.unavailable(doc['value'], 'no_eligible_acquisitions')
        self.assertEqual(doc['crypto']['state'], 'no_eligible_acquisitions')
        self.assertIsNone(doc['crypto']['btc_equivalent_quantity'])
        self.assertFalse(doc['crypto']['sales_counted'])
        self.assertEqual(doc['rows'], [])
        self.assertEqual(doc['gaps'], [{
            'code': 'sale_shape_unsupported',
            'account_id': EXCHANGE.id,
            'instrument_id': None,
        }])

    def test_ac_03_missing_value_keeps_only_known_subtotal(self):
        """AC-ANL-012A-03: G09 leaves one unknown row and no complete total."""
        holdings = securities(missing_value=True)
        doc, _ = document('securities', 'CAD', holdings, purchases())
        self.amount(doc['value']['known_subtotal'], '1400')
        self.assertEqual(doc['value']['status'], 'partial')
        self.assertEqual(doc['value']['reasons'], ['value_unavailable'])
        row = next(row for row in doc['rows'] if row['instrument']['id'] == B.id)
        self.assertIsNone(row['value'])
        self.assertIn('value_unavailable', row['gaps'])
        for currency, known in (('CAD', '3920'), ('USD', '2800'), ('TWD', '89600')):
            total, _ = document('total', currency, holdings, purchases())
            self.assertIsNone(total['value']['complete_total'])
            self.amount(total['value']['known_subtotal'], known)

    def test_ac_03_missing_fx_is_per_currency_and_row(self):
        """AC-ANL-012A-03: absent FX does not mark rows valid in another currency."""
        for currency, known in (('CAD', '4720'), ('USD', '3371.428571428571428571')):
            doc, _ = document('total', currency, securities(), purchases(), snapshot(twd=False))
            self.amount(doc['value']['complete_total'], known)
            self.assertNotIn('fx_unavailable', json.dumps(doc))
        twd, _ = document('total', 'TWD', securities(), purchases(), snapshot(twd=False))
        self.unavailable(twd['value'], 'fx_unavailable')
        self.assertTrue(all('fx_unavailable' in row['gaps'] for row in twd['rows']))
        for currency, known in (('CAD', '800'), ('USD', '2800')):
            doc, _ = document('total', currency, securities(), purchases(), snapshot(cad=False))
            self.amount(doc['value']['known_subtotal'], known)
            self.assertEqual(doc['value']['reasons'], ['fx_unavailable'])
            self.assertIsNone(doc['value']['complete_total'])
            if currency == 'USD':
                self.assertEqual([row['instrument']['id'] for row in doc['rows']
                                  if row['value_converted'] is None], [B.id])

    def test_ac_03_missing_btc_quote_and_missing_purchase_cost(self):
        """AC-ANL-012A-03: quote failure keeps quantity and unknown cost keeps spending coverage."""
        missing_quote = snapshot(quote=False)
        crypto, _ = document('crypto', 'CAD', securities(), purchases(), missing_quote)
        self.unavailable(crypto['value'], 'quote_unavailable')
        self.assertEqual(crypto['crypto']['btc_equivalent_quantity'], '0.030')
        self.assertEqual(crypto['crypto']['state'], 'tracked')
        self.assertEqual(crypto['references']['btc']['status'], 'unavailable')
        total, _ = document('total', 'CAD', securities(), purchases(), missing_quote)
        self.amount(total['value']['known_subtotal'], '2200')
        self.assertIsNone(total['value']['complete_total'])
        crypto, _ = document('crypto', 'CAD', activities=(purchases()[0], purchase(11, '0.020', None)))
        self.unavailable(crypto['cost'], 'cost_unavailable')
        detail = crypto['crypto']
        self.assertEqual(detail['spending']['status'], 'partial')
        self.amount(detail['spending']['known_subtotal'], '700')
        self.assertEqual(detail['spending']['counted_count'], 1)
        self.assertEqual(detail['spending']['position_count'], 2)
        self.assertEqual(detail['purchase_rate'],
                         {'status': 'unavailable', 'rate': None, 'reasons': ['cost_unavailable']})

    def test_ac_03_broker_crypto_cost_currency_differs_from_quote(self):
        """AC-ANL-012A-03: an observed holding can lack a gain when its currencies differ."""
        holding = fixture.position('broker-btc', BTC, '0.010', None, '700', 'CAD', account=BROKER)
        doc, _ = document('crypto', 'CAD', (fixture.head((holding,), BROKER),))
        self.amount(doc['value']['complete_total'], '840')
        self.amount(doc['cost']['complete_total'], '700')
        self.unavailable(doc['unrealized_gain'], 'value_cost_currency_differs')
        self.assertIsNone(doc['rows'][0]['unrealized_gain'])

    def test_ac_01_current_label_and_missing_mapping_fallback(self):
        """AC-ANL-012A-01: resolved metadata affects labels but cannot change amounts."""
        renamed = replace(EXCHANGE, label='New', version='2')
        mixed = (purchases()[0], purchase(11, '0.020', '1500', account=renamed))
        current = CurrentEntities({EXCHANGE.id: renamed}, {BTC.id: BTC})
        doc, _ = document('crypto', 'CAD', activities=mixed, entities=current)
        row, = doc['rows']
        self.assertEqual(row['account']['label'], 'New')
        self.figures(doc, '2520', '2200', '320')
        self.assertIsNone(row['instrument']['ticker'])
        self.assertEqual(document('crypto', 'CAD', activities=purchases())[0]['rows'][0]['account']['label'],
                         EXCHANGE.label)
        empty_label = CurrentEntities({EXCHANGE.id: replace(renamed, label='')}, {})
        empty_doc, _ = document('crypto', 'CAD', activities=mixed, entities=empty_label)
        self.assertEqual(empty_doc['rows'][0]['account']['label'], '')
        for response in (doc, empty_doc):
            for row in response['rows']:
                with self.assertRaises(ValueError):
                    UUID(row['account']['label'])
        with self.assertRaises(ProjectionUnavailable) as caught:
            document('crypto', 'CAD', activities=mixed)
        self.assertEqual(caught.exception.code, 'projection_reference_missing')

    def test_ac_01_inconsistent_current_metadata_is_refused(self):
        """AC-ANL-012A-01: the display row cannot contradict its pinned identity."""
        for current in (CurrentEntities({EXCHANGE.id: replace(EXCHANGE, role='funding')}, {}),
                        CurrentEntities({}, {BTC.id: replace(BTC, kind='SECURITY')})):
            with self.assertRaises(ProjectionUnavailable) as caught:
                document('crypto', 'CAD', activities=purchases(), entities=current)
            self.assertEqual(caught.exception.code, 'projection_head_inconsistent')

    def test_ac_01_purchased_quantity_in_every_currency(self):
        """AC-ANL-115-01: counted BTC purchases sum to their exact quantity."""
        for currency in ('CAD', 'USD', 'TWD'):
            with self.subTest(currency=currency):
                doc, _ = document('crypto', currency, activities=purchases())
                detail = doc['crypto']
                self.assertEqual(detail['btc_equivalent_purchased_quantity'], '0.030')
                self.assertEqual(detail['btc_equivalent_quantity'], '0.030')

    def test_ac_02_purchased_quantity_ignores_counted_sales(self):
        """AC-ANL-115-02: sales reduce the tracked quantity, not the purchased total."""
        for sold, tracked in (('0.005', '0.025'), ('0.040', None), ('0.030', '0.000')):
            with self.subTest(sold=sold):
                sale = purchase(12, sold, kind='SELL',
                                legs=(fixture.Leg(EXCHANGE, BTC, -D(sold), 'OTHER'),))
                doc, _ = document('crypto', 'CAD', activities=(*purchases(), sale))
                detail = doc['crypto']
                self.assertEqual(detail['btc_equivalent_purchased_quantity'], '0.030')
                self.assertEqual(detail['btc_equivalent_quantity'], tracked)
                self.assertTrue(detail['sales_counted'])
                if tracked is None:
                    self.assertIn('sales_exceed_purchases',
                                  [gap['code'] for gap in doc['gaps']])

    def test_ac_03_only_btc_equivalent_counted_buys_add_quantity(self):
        """AC-ANL-115-03: LBTC counts and transfers, mirrors, observations and other coins do not."""
        lbtc = replace(BTC, id=id_(21), symbol='LBTC', network='liquid')
        lbtc_buy = fixture.buy(id_(12), '0.020', '1500', EXCHANGE, lbtc)
        pair = (purchases()[0], lbtc_buy)
        doc, _ = document('crypto', 'CAD', activities=pair)
        self.assertEqual(doc['crypto']['btc_equivalent_purchased_quantity'], '0.030')

        eth = replace(BTC, id=id_(22), symbol='ETH', network='ethereum')
        ethereum_buy = fixture.buy(id_(13), '1.5', '700', EXCHANGE, eth)
        balance = fixture.position('balance', BTC, '0.030', account=EXCHANGE)
        broker_btc = fixture.position('broker-btc', BTC, '0.010', None, '700', 'CAD',
                                      account=BROKER)
        holdings = (fixture.head((balance,), EXCHANGE), fixture.head((broker_btc,), BROKER))
        doc, _ = document('crypto', 'CAD', holdings, (
            *pair, ethereum_buy, purchase(14, '0.030', kind='TRANSFER'),
            purchase(15, '0.010', mirror=True), purchase(16, '0.010', status='pending')))
        detail = doc['crypto']
        self.assertEqual(detail['btc_equivalent_purchased_quantity'], '0.030')
        self.assertEqual(detail['excluded']['not_acquisition'], 1)
        self.assertEqual(detail['excluded']['balance_observation'], 1)
        self.assertEqual(detail['excluded']['mirror'], 1)
        self.assertEqual(detail['excluded']['pending'], 1)

        unvalued = fixture.position('broker-btc', BTC, '0.010', None, '700', 'CAD',
                                    account=BROKER, unsupported_reasons=('synthetic',))
        doc, _ = document('crypto', 'CAD', (fixture.head((unvalued,), BROKER),), purchases())
        self.assertIsNone(doc['crypto']['btc_equivalent_quantity'])
        self.assertEqual(doc['crypto']['btc_equivalent_purchased_quantity'], '0.030')

    def test_ac_04_split_purchase_legs_are_not_double_counted(self):
        """AC-ANL-115-04: each acquisition leg adds its own quantity once."""
        split = fixture.buy(id_(30), '0.030', '2100', EXCHANGE, BTC, legs=(
            fixture.Leg(EXCHANGE, BTC, D('0.010'), 'ACQUISITION'),
            fixture.Leg(BROKER, BTC, D('0.020'), 'ACQUISITION')))
        doc, _ = document('crypto', 'CAD', activities=(split,))
        detail = doc['crypto']
        self.assertEqual(len(detail['activities']), 2)
        self.assertEqual({item['economic_group_id'] for item in detail['activities']}, {id_(30)})
        self.assertEqual(detail['btc_equivalent_purchased_quantity'], '0.030')

    def test_ac_05_no_btc_equivalent_purchase_is_null(self):
        """AC-ANL-115-05: a missing purchase is null, never zero."""
        empty, _ = document('crypto', 'CAD')
        self.assertIsNone(empty['crypto']['btc_equivalent_purchased_quantity'])
        self.assertEqual(empty['crypto']['state'], 'no_eligible_acquisitions')

        broker_btc = fixture.position('broker-btc', BTC, '0.010', None, '700', 'CAD',
                                      account=BROKER)
        held, _ = document('crypto', 'CAD', (fixture.head((broker_btc,), BROKER),))
        self.assertEqual(held['crypto']['state'], 'tracked')
        self.assertIsNone(held['crypto']['btc_equivalent_purchased_quantity'])

        eth = replace(BTC, id=id_(31), symbol='ETH', network='ethereum')
        coin, _ = document('crypto', 'CAD',
                           activities=(fixture.buy(id_(32), '1.5', '700', EXCHANGE, eth),))
        self.assertEqual(coin['crypto']['state'], 'tracked')
        self.assertIsNone(coin['crypto']['btc_equivalent_purchased_quantity'])


ROOT = Path(__file__).resolve().parents[1]
ROUTES = [f'/api/v2/analysis/{scope}' for scope in MODELS]
FIXED_SCHEMA = ROOT / 'tests/fixtures/web_v2/analysis-openapi.json'


class MarketFxAnalysisTests(unittest.TestCase):
    def rounded(self, value, code):
        from kurafolio.market.currencies import round_minor
        self.assertIsNotNone(value)
        return round_minor(D(value), code)

    def test_ac_mkt_009c_01_g07_all_three_endpoints_for_cad_usd_twd(self):
        """AC-MKT-009C-01: G07 CAD, USD and TWD figures on securities, crypto and total."""
        reference = oracle_snapshot()
        for currency, (sec_expected, btc_expected, total_expected) in (
                (code, G07[code]) for code in ('CAD', 'USD', 'TWD')):
            with self.subTest(currency=currency):
                sec_doc, _ = document('securities', currency, securities(), purchases(), reference)
                crypto_doc, _ = document('crypto', currency, securities(), purchases(), reference)
                total_doc, _ = document('total', currency, securities(), purchases(), reference)
                self.assertEqual(self.rounded(sec_doc['value']['complete_total'], currency),
                                 D(sec_expected))
                self.assertEqual(self.rounded(crypto_doc['value']['complete_total'], currency),
                                 D(btc_expected))
                self.assertEqual(self.rounded(total_doc['value']['complete_total'], currency),
                                 D(total_expected))
                self.assertEqual(total_doc['report_currency'], currency)
                self.assertEqual(total_doc['value']['reasons'], [])
                rates = {(row['base'], row['quote'], row['source'])
                         for row in total_doc['references']['fx']}
                if currency == 'CAD':
                    self.assertEqual(rates, {('USD', 'CAD', 'Bank of Canada')})
                else:
                    self.assertTrue({('USD', 'CAD', 'Bank of Canada')} <= rates)

    def test_ac_mkt_009c_02_nine_additional_currencies_and_native_amounts(self):
        """AC-MKT-009C-02: the nine other oracle rows and unchanged native amounts."""
        reference = oracle_snapshot()
        baseline = document('total', 'CAD', securities(), purchases(), reference)[0]
        native_baseline = [(row['instrument']['id'], row['quantity'], row['value'], row['cost'],
                            row['unrealized_gain']) for row in baseline['rows']]
        for currency, (sec_expected, btc_expected, total_expected) in (
                (code, G07[code]) for code in
                ('EUR', 'GBP', 'JPY', 'AUD', 'CHF', 'HKD', 'SGD', 'CNY', 'KRW')):
            with self.subTest(currency=currency):
                sec_doc, _ = document('securities', currency, securities(), purchases(), reference)
                crypto_doc, _ = document('crypto', currency, securities(), purchases(), reference)
                total_doc, _ = document('total', currency, securities(), purchases(), reference)
                self.assertEqual(self.rounded(sec_doc['value']['complete_total'], currency),
                                 D(sec_expected))
                self.assertEqual(self.rounded(crypto_doc['value']['complete_total'], currency),
                                 D(btc_expected))
                self.assertEqual(self.rounded(total_doc['value']['complete_total'], currency),
                                 D(total_expected))
                self.assertEqual([(row['instrument']['id'], row['quantity'], row['value'],
                                   row['cost'], row['unrealized_gain'])
                                  for row in total_doc['rows']], native_baseline)
                for row in total_doc['references']['fx']:
                    self.assertEqual(row['effective_date'], '2026-01-09')
        for currency in ('CAD', 'USD', 'TWD'):
            with self.subTest(native_currency=currency):
                total_doc, _ = document('total', currency, securities(), purchases(), reference)
                self.assertEqual([(row['instrument']['id'], row['quantity'], row['value'],
                                   row['cost'], row['unrealized_gain'])
                                  for row in total_doc['rows']], native_baseline)

    def test_ac_mkt_009c_02_references_list_only_rates_used_in_scope(self):
        """AC-MKT-009C-02: securities omits the crypto gain rate; total includes it."""
        securities_doc, _ = document('securities', 'TWD', securities(), purchases(),
                                     oracle_snapshot())
        keys = {(row['source'], row['base'], row['quote'])
                for row in securities_doc['references']['fx']}
        self.assertEqual(keys, {('Bank of Canada', 'TWD', 'CAD'),
                                ('Central Bank of the Republic of China (Taiwan)', 'USD', 'TWD')})
        self.assertNotIn(('Bank of Canada', 'USD', 'CAD'), keys)
        total_doc, _ = document('total', 'TWD', securities(), purchases(), oracle_snapshot())
        total_keys = {(row['source'], row['base'], row['quote'])
                      for row in total_doc['references']['fx']}
        self.assertEqual(total_keys, keys | {('Bank of Canada', 'USD', 'CAD')})

    def test_ac_mkt_009c_02_changed_ecb_krw_rate_leaves_cad_calculation_id(self):
        """AC-MKT-009C-02: rates outside quotes_for(CAD) do not change a CAD calculation_id."""
        from kurafolio.market.contract import FxRate
        from dataclasses import replace
        original = oracle_snapshot()
        changed = tuple(rate if (rate.source, rate.base, rate.quote) != ('ecb', 'EUR', 'KRW')
                        else replace(rate, rate=D('1600')) for rate in original.fx)
        before, _ = document('total', 'CAD', securities(), purchases(), original)
        after, _ = document('total', 'CAD', securities(), purchases(),
                            replace(original, fx=changed))
        self.assertEqual(before['calculation_id'], after['calculation_id'])
        self.assertEqual(before['value'], after['value'])
        self.assertEqual(before['references'], after['references'])

    def test_ac_mkt_009c_02_gain_pairs_govern_calculation_id(self):
        """AC-MKT-009C-02 item 10: only actual gain-pair legs change the ID."""
        krw = replace(A, id=id_(7), currency='KRW', ticker='DEMO-KRW', mic='XTSE')
        holdings = (fixture.head((fixture.position(
            'krw', krw, '100', '1000', '800', 'KRW', account=BROKER),), BROKER),)
        base = oracle_snapshot()
        changed_krw = replace(base, fx=tuple(
            replace(rate, rate=D('1600')) if (rate.source, rate.base, rate.quote) == ('ecb', 'EUR', 'KRW')
            else rate for rate in base.fx))
        cad_before, _ = document('total', 'CAD', holdings, purchases(), base)
        cad_after, _ = document('total', 'CAD', holdings, purchases(), changed_krw)
        self.assertEqual(cad_before['calculation_id'], cad_after['calculation_id'])
        changed_boc = replace(base, fx=tuple(
            replace(rate, rate=D('1.50')) if (rate.source, rate.base, rate.quote) == ('boc', 'USD', 'CAD')
            else rate for rate in base.fx))
        twd_before, _ = document('total', 'TWD', holdings, purchases(), base)
        twd_after, _ = document('total', 'TWD', holdings, purchases(), changed_boc)
        self.assertNotEqual(twd_before['calculation_id'], twd_after['calculation_id'])

    def test_ac_mkt_009c_01_source_names_are_literals_in_api_and_export(self):
        """AC-MKT-009C-01 item 11: API and export print the three provider names."""
        from kurafolio.analysis_export.render import render_export
        eur = replace(A, id=id_(9), currency='EUR', ticker='DEMO-EUR', mic='XTSE')
        holdings = (fixture.head((
            fixture.position('a', A, '10', '1000', '800', 'USD', account=BROKER),
            fixture.position('b', B, '8', '800', '600', 'CAD', account=BROKER),
            fixture.position('e', eur, '10', '1000', '800', 'EUR', account=BROKER),
        ), BROKER),)
        reference = oracle_snapshot()
        sec_doc, _ = document('securities', 'TWD', holdings, purchases(), reference)
        crypto_doc, _ = document('crypto', 'TWD', holdings, purchases(), reference)
        total_doc, _ = document('total', 'TWD', holdings, purchases(), reference)
        expected = {
            ('Bank of Canada', 'TWD', 'CAD'),
            ('Bank of Canada', 'USD', 'CAD'),
            ('European Central Bank', 'EUR', 'USD'),
            ('Central Bank of the Republic of China (Taiwan)', 'USD', 'TWD'),
        }
        self.assertEqual({(row['source'], row['base'], row['quote'])
                          for row in total_doc['references']['fx']}, expected)
        documents = {'securities': sec_doc, 'crypto': crypto_doc, 'total': total_doc}
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'markdown'
            target.mkdir()
            rendered = render_export(documents, 'markdown', 'en-CA', target)
            text = (target / rendered.name).read_text(encoding='utf-8')
        for name in ('Bank of Canada', 'European Central Bank',
                     'Central Bank of the Republic of China (Taiwan)'):
            self.assertIn(name, text)

    def test_ac_mkt_009c_03_missing_usd_twd_and_boc_jpy_paths(self):
        """AC-MKT-009C-03: missing one leg leaves only that conversion unknown."""
        no_twd = oracle_snapshot(skip={('cbc', 'USD', 'TWD')})
        twd, _ = document('total', 'TWD', securities(), purchases(), no_twd)
        self.assertIsNone(twd['value']['complete_total'])
        self.assertEqual(self.rounded(twd['value']['known_subtotal'], 'TWD'), D('18285.71'))
        self.assertIn('fx_unavailable', {gap['code'] for gap in twd['gaps']})
        for currency, expected in (('CAD', '4720.00'), ('USD', '3371.43')):
            doc, _ = document('total', currency, securities(), purchases(), no_twd)
            self.assertEqual(self.rounded(doc['value']['complete_total'], currency),
                             D(expected))
            self.assertEqual(doc['value']['reasons'], [])
        no_jpy = oracle_snapshot(skip={('boc', 'JPY', 'CAD')})
        jpy, _ = document('total', 'JPY', securities(), purchases(), no_jpy)
        self.assertIsNone(jpy['value']['complete_total'])
        self.assertEqual(self.rounded(jpy['value']['known_subtotal'], 'JPY'), D('440741'))
        self.assertIn('fx_unavailable', {gap['code'] for gap in jpy['gaps']})
        # Range check: the ECB EUR/JPY rate is still present but is not a second path.

    def test_ac_mkt_009c_03_g09_unknown_holding_keeps_known_total(self):
        """AC-MKT-009C-03: G09 known CAD 3920.00 with one unknown asset."""
        doc, _ = document('total', 'CAD', securities(missing_value=True), purchases(),
                          oracle_snapshot())
        self.assertEqual(self.rounded(doc['value']['known_subtotal'], 'CAD'), D('3920.00'))
        self.assertIsNone(doc['value']['complete_total'])
        self.assertEqual(doc['value']['counted_count'], 2)
        self.assertEqual(doc['value']['position_count'], 3)

    def test_ac_mkt_009c_03_request_time_and_no_references(self):
        """AC-MKT-009C-03: stored-free live fill and no-reference degradation."""
        from kurafolio.projection.references import NoReferences
        from types import SimpleNamespace

        class Mutable:
            def snapshot(self):
                return ReferenceSnapshot(fixture.NOW, fixture.inputs().crypto_quotes['BTC'], ())

            def rates_with_outcomes(self, sources, now):
                self.calls.append(tuple(sources))
                return oracle_rates(), {name: 'ok' for name in sources}

            calls = []

        references = Mutable()
        service = AnalysisService(lambda: object(), references)
        unit = SimpleNamespace(connection=object(), incarnation='first', epoch=0)

        @contextmanager
        def transaction(context, *, readonly):
            yield unit

        state = fixture.state(purchases(), securities())
        with patch('kurafolio.web_v2.analysis.RequestDatabase') as database, \
                patch('kurafolio.web_v2.analysis.read_accepted_state', return_value=state), \
                patch('kurafolio.web_v2.analysis.read_current_entities', return_value=EMPTY_ENTITIES):
            database.return_value.transaction.side_effect = transaction
            principal = SimpleNamespace(user_id=id_(100),
                                        context=SimpleNamespace(tenant_id=id_(101),
                                                                portfolio_id=id_(102)))
            doc = service.read(principal, 'total', 'CAD')
        self.assertEqual(self.rounded(doc['value']['complete_total'], 'CAD'), D('4720.00'))
        self.assertTrue(references.calls)
        no_refs = AnalysisService(lambda: object(), NoReferences())
        self.assertIsNone(no_refs._no_references.snapshot().btc)
        self.assertEqual(NoReferences().rates(['boc'], fixture.NOW), ())

    def test_ac_mkt_009c_04_saturday_reference_snapshot(self):
        """AC-MKT-009C-04: a Saturday uses Friday's rate and shows Friday's date."""
        from datetime import date, timezone
        from kurafolio.market.contract import FxRate
        saturday = fixture.NOW.replace(year=2026, month=1, day=10,
                                       tzinfo=timezone.utc)
        rates = (FxRate('USD', 'CAD', D('1.40'), date(2026, 1, 9), 'boc'),
                 FxRate('USD', 'CAD', D('1.50'), date(2026, 1, 12), 'boc'))
        reference = ReferenceSnapshot(saturday, fixture.inputs().crypto_quotes['BTC'], rates)
        doc, _ = document('total', 'CAD', securities(), purchases(), reference)
        self.assertEqual(self.rounded(doc['value']['complete_total'], 'CAD'), D('4720.00'))
        self.assertEqual([(row['base'], row['quote'], row['rate'], row['effective_date'],
                           row['source']) for row in doc['references']['fx']],
                         [('USD', 'CAD', '1.40', '2026-01-09', 'Bank of Canada')])


class AnalysisServiceTests(unittest.TestCase):
    def setUp(self):
        self.state = fixture.state((), securities())
        self.unit = SimpleNamespace(connection=object(), incarnation='first', epoch=0)
        self.context = SimpleNamespace(tenant_id=id_(101), portfolio_id=id_(102))
        self.principal = SimpleNamespace(user_id=id_(100), context=self.context)
        self.database = self.start_patch('RequestDatabase')
        self.accepted = self.start_patch('read_accepted_state', return_value=self.state)
        self.entities = self.start_patch('read_current_entities', return_value=EMPTY_ENTITIES)
        self.database.return_value.transaction.side_effect = self.transaction
        self.service = AnalysisService(lambda: object(), FixedReferences(snapshot()))

    def start_patch(self, name, **kwargs):
        patcher = patch(f'kurafolio.web_v2.analysis.{name}', **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    @contextmanager
    def transaction(self, context, *, readonly):
        self.assertTrue(readonly)
        yield self.unit

    def test_ac_04_cache_is_scoped_by_principal_currency_generations_and_realm(self):
        """AC-ANL-012A-04: a matching generation never allows cross-principal reuse."""
        build = self.start_patch('build_document', wraps=build_document)
        read = self.service.read
        first = read(self.principal, 'total', 'CAD')
        self.assertIs(read(self.principal, 'total', 'CAD'), first)
        self.assertEqual(build.call_count, 1)
        second = read(SimpleNamespace(user_id=id_(103), context=self.context), 'total', 'CAD')
        self.assertIsNot(second, first)
        read(self.principal, 'total', 'USD')
        self.accepted.return_value = replace(self.state, accepted_generation=3)
        read(self.principal, 'total', 'CAD')
        self.accepted.return_value = replace(self.accepted.return_value, mapping_generation=9)
        read(self.principal, 'total', 'CAD')
        self.unit.incarnation = 'replacement'
        read(self.principal, 'total', 'CAD')
        self.unit.epoch = 1
        read(self.principal, 'total', 'CAD')
        self.assertEqual(build.call_count, 7)
        self.accepted.assert_called_with(self.unit.connection, self.context)
        self.entities.assert_called_with(self.unit.connection, self.context)

    def test_ac_04_errors_are_bounded_and_failed_documents_are_not_cached(self):
        """AC-ANL-012A-04: a failed scoped read cannot populate the cache."""
        expected = {
            'restore_required': (503, 'instance_not_ready'),
            'projection_schema_unsupported': (503, 'instance_not_ready'),
            'projection_reference_missing': (503, 'analysis_unavailable'),
            'projection_head_inconsistent': (503, 'analysis_unavailable'),
            'projection_snapshot_required': (500, 'internal_error'),
            'projection_scope_mismatch': (500, 'internal_error'),
        }
        self.assertEqual(set(expected), UNAVAILABLE_CODES)
        for code, status in expected.items():
            with self.subTest(code=code):
                self.accepted.side_effect = ProjectionUnavailable(code)
                self.assert_read_error(status)
        self.accepted.side_effect = PersistenceError('invalid_context')
        self.assert_read_error((503, 'instance_not_ready'))
        self.accepted.side_effect = None
        build = self.start_patch('build_document', side_effect=(
            ProjectionUnavailable('projection_reference_missing'), {},
            document('total', 'CAD', securities())[0],
        ))
        self.assert_read_error((503, 'analysis_unavailable'))
        self.assert_read_error((500, 'internal_error'))
        self.service.read(self.principal, 'total', 'CAD')
        self.service.read(self.principal, 'total', 'CAD')
        self.assertEqual(build.call_count, 3)

    def assert_read_error(self, status):
        from kurafolio.persistence.identity import IdentityError
        from kurafolio.web_v2.auth import RequestError
        with self.assertRaises((RequestError, IdentityError)) as caught:
            self.service.read(self.principal, 'total', 'CAD')
        self.assertEqual((caught.exception.status, caught.exception.code), status)

    def test_ac_mkt_009b_03_unheld_stored_price_does_not_change_calculation(self):
        """AC-MKT-009B-03: stored prices for listings the user does not hold are ignored."""
        from datetime import datetime, timezone
        from kurafolio.market.contract import DelayClass, Listing, Quote
        from kurafolio.market.store import StoredPrices
        from kurafolio.projection.model import CryptoQuote
        self.accepted.return_value = fixture.state((), securities())
        listing = Listing.of('ARCX', 'VTI')
        moment = datetime(2026, 11, 6, 21, tzinfo=timezone.utc)
        stored = StoredPrices(
            securities={listing: Quote(listing, D(999), 'USD', moment, 'Synthetic stored',
                                       DelayClass.DELAYED, moment)},
            btc=CryptoQuote('BTC', D(61000), 'USD', moment, 'Synthetic stored'),
            splits={listing: moment}, btc_current=True)
        service = AnalysisService(lambda: object(), FixedReferences(snapshot()),
                                  market=SimpleNamespace(read=lambda connection, held: stored))
        baseline = self.service.read(self.principal, 'total', 'CAD')
        candidate = service.read(self.principal, 'total', 'CAD')
        self.assertEqual(candidate, baseline)
        self.assertEqual(candidate['calculation_id'], baseline['calculation_id'])
        self.assertEqual(candidate['references']['btc']['price']['amount'], '60000')

    def test_ac_03_failed_references_degrade_to_availability_gaps(self):
        """AC-ANL-012A-03: a failed provider still permits a read of accepted facts."""
        class BrokenReferences:
            def snapshot(self):
                raise OSError('synthetic failure')
        self.accepted.return_value = fixture.state(purchases(), ())
        service = AnalysisService(lambda: object(), BrokenReferences())
        result = service.read(self.principal, 'crypto', 'CAD')
        self.assertEqual(result['references']['btc']['status'], 'unavailable')
        self.assertEqual(result['value']['reasons'], ['quote_unavailable'])


class AnalysisServiceFxFixTests(unittest.TestCase):
    def setUp(self):
        self.state = fixture.state((), securities())
        self.unit = SimpleNamespace(connection=object(), incarnation='first', epoch=0)
        self.context = SimpleNamespace(tenant_id=id_(101), portfolio_id=id_(102))
        self.principal = SimpleNamespace(user_id=id_(100), context=self.context)
        self.database = patch('kurafolio.web_v2.analysis.RequestDatabase').start()
        self.addCleanup(patch.stopall)
        self.accepted = patch('kurafolio.web_v2.analysis.read_accepted_state',
                              return_value=self.state).start()
        self.entities = patch('kurafolio.web_v2.analysis.read_current_entities',
                              return_value=EMPTY_ENTITIES).start()
        self.database.return_value.transaction.side_effect = self.transaction

    @contextmanager
    def transaction(self, context, *, readonly):
        self.assertTrue(readonly)
        yield self.unit

    def native_rows(self, doc):
        return [(row['instrument']['id'], row['quantity'], row['value'], row['cost'],
                 row['unrealized_gain']) for row in doc['rows']]

    def crypto_row(self, doc):
        return next(row for row in doc['rows'] if row['asset_class'] == 'crypto')

    def assert_crypto_gain(self, doc, currency):
        from kurafolio.market.currencies import round_minor
        row = self.crypto_row(doc)
        self.assertIsNotNone(row['unrealized_gain'])
        self.assertEqual(row['unrealized_gain']['currency'], 'CAD')
        self.assertEqual(D(row['unrealized_gain']['amount']), D('320'))
        self.assertIsNotNone(row['unrealized_gain_converted'])
        self.assertEqual(round_minor(D(row['unrealized_gain_converted']), currency),
                         D(CRYPTO_GAIN_MINOR[currency]))

    def test_ac_mkt_009c_03_request_time_gain_all_currencies_and_native_unchanged(self):
        """AC-MKT-009C-03: empty store live rates keep native amounts and gain in all currencies."""
        from kurafolio.market.currencies import DISPLAY_CURRENCIES
        self.accepted.return_value = fixture.state(purchases(), securities())
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        docs = {currency: service.read(self.principal, 'total', currency)
                for currency in DISPLAY_CURRENCIES}
        baseline = self.native_rows(docs['CAD'])
        for currency in DISPLAY_CURRENCIES:
            with self.subTest(currency=currency):
                self.assertEqual(self.native_rows(docs[currency]), baseline)
                self.assert_crypto_gain(docs[currency], currency)
        self.assertTrue(references.calls)

    def test_ac_mkt_009c_03_missing_boc_usd_cad_only_fetches_boc(self):
        """AC-MKT-009C-03: only boc USD/CAD missing from the store fetches only boc."""
        from kurafolio.market.currencies import DISPLAY_CURRENCIES
        self.accepted.return_value = fixture.state(purchases(), securities())
        stored = oracle_rates(skip={('boc', 'USD', 'CAD')})
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references,
                                  market=EmptyFxMarket(stored))
        for currency in DISPLAY_CURRENCIES:
            with self.subTest(currency=currency):
                doc = service.read(self.principal, 'total', currency)
                self.assert_crypto_gain(doc, currency)
        self.assertEqual(len(references.calls), len(DISPLAY_CURRENCIES))
        self.assertTrue(all(call == ('boc',) for call in references.calls), references.calls)

    def test_ac_mkt_009c_03_pinned_export_from_request_time_rates(self):
        """AC-MKT-009C-03: a pinned export keeps request-time rates after they change."""
        from kurafolio.analysis_export.render import render_export
        self.accepted.return_value = fixture.state(purchases(), securities())
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'total', 'TWD')
        self.assert_crypto_gain(doc, 'TWD')
        pin = service.pin(self.principal, doc['calculation_id'])
        self.assertIsNotNone(pin)
        references.live = oracle_rates(skip={('boc', 'USD', 'CAD'),
                                             ('cbc', 'USD', 'TWD')})
        documents = service.pinned_documents(self.principal, pin)
        self.assertEqual(documents['total']['value'], doc['value'])
        self.assertEqual(documents['total']['references'], doc['references'])
        self.assert_crypto_gain(documents['total'], 'TWD')
        keys = {(row['source'], row['base'], row['quote'])
                for row in documents['total']['references']['fx']}
        self.assertIn(('Bank of Canada', 'USD', 'CAD'), keys)
        with TemporaryDirectory() as directory:
            target = Path(directory) / 'markdown'
            target.mkdir()
            rendered = render_export(documents, 'markdown', 'en-CA', target)
            text = (target / rendered.name).read_text(encoding='utf-8')
        self.assertIn('USD / CAD', text)
        self.assertIn('1.4', text)

    def test_ac_mkt_009c_03_symbol_btc_other_network_uses_same_gain_legs(self):
        """AC-MKT-009C-03 item 10: symbol BTC on another network requests its gain legs."""
        from kurafolio.market.currencies import round_minor
        other = replace(BTC, id=id_(8), symbol='BTC', network='ethereum')
        activity = fixture.buy('other-btc', '0.010', '700', EXCHANGE, other)
        self.accepted.return_value = fixture.state((activity,), ())
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'total', 'TWD')
        row = next(row for row in doc['rows'] if row['asset_class'] == 'crypto')
        self.assertIsNotNone(row['unrealized_gain'])
        self.assertEqual(row['unrealized_gain']['currency'], 'CAD')
        self.assertEqual(D(row['unrealized_gain']['amount']), D('140'))
        self.assertIsNotNone(row['unrealized_gain_converted'])
        self.assertEqual(round_minor(D(row['unrealized_gain_converted']), 'TWD'), D('3200'))
        self.assertTrue(any('boc' in call for call in references.calls), references.calls)

    def test_ac_mkt_009c_04_eth_only_calls_no_fx_source_for_cad(self):
        """MKT-009C B3: a portfolio holding only ETH needs no BTC quote rate for CAD."""
        eth = replace(BTC, id=id_(31), symbol='ETH', network='ethereum')
        activity = fixture.buy(id_(32), '1', '700', EXCHANGE, eth)
        self.accepted.return_value = fixture.state((activity,), ())
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'total', 'CAD')
        self.assertEqual(doc['rows'][0]['instrument']['symbol'], 'ETH')
        self.assertEqual(references.calls, [])

    def test_ac_mkt_009c_04_voided_foreign_btc_purchase_calls_no_fx_source(self):
        """MKT-009C B3: an excluded foreign-cost purchase needs no request-time rate."""
        from kurafolio.projection.model import Money
        voided = replace(
            fixture.buy(id_(33), '0.010', '700', EXCHANGE, BTC),
            active=False, acquisition_cost=Money(D('700'), 'USD'))
        self.accepted.return_value = fixture.state((voided,), ())
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'total', 'CAD')
        self.assertIsNone(doc['value']['complete_total'])
        self.assertEqual(references.calls, [])

    def test_ac_mkt_009c_04_counted_foreign_purchase_still_requests_its_legs(self):
        """MKT-009C B3: a counted purchase with a foreign cost still requests its FX leg."""
        from kurafolio.projection.model import Money
        purchase = replace(
            fixture.buy(id_(34), '0.010', '700', EXCHANGE, BTC),
            acquisition_cost=Money(D('700'), 'USD'))
        self.accepted.return_value = fixture.state((purchase,), ())
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'total', 'CAD')
        self.assertIsNotNone(doc['rows'][0]['cost_converted'])
        self.assertEqual(references.calls, [('boc',)])

    def test_ac_mkt_009c_04_position_cost_currency_needs_fx(self):
        """MKT-009C N1/B: a foreign position cost needs its FX rate and conversion."""
        from kurafolio.projection.model import Money
        position = replace(
            fixture.position('cost-fx', B, '10', None, None, account=BROKER),
            market_value=Money(D('800'), 'CAD'), cost_native=Money(D('600'), 'USD'))
        self.accepted.return_value = fixture.state((), (fixture.head((position,), BROKER),))
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'securities', 'CAD')
        row = next(row for row in doc['rows'] if row['instrument']['id'] == B.id)
        self.assertEqual(references.calls, [('boc',)])
        self.assertEqual(D(row['cost_converted']), D('840'))

    def test_ac_mkt_009c_04_cash_currency_needs_fx(self):
        """MKT-009C N1/B: foreign cash needs its FX rate and conversion."""
        usd_cash = replace(fixture.CASH, id=id_(35), currency='USD')
        position = fixture.position('cash-fx', usd_cash, '10', None, None, account=BROKER)
        self.accepted.return_value = fixture.state((), (fixture.head((position,), BROKER),))
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'total', 'CAD')
        row = next(row for row in doc['rows'] if row['instrument']['id'] == usd_cash.id)
        self.assertEqual(references.calls, [('boc',)])
        self.assertEqual(D(row['value_converted']), D('14'))
        self.assertEqual(D(doc['value']['complete_total']), D('14'))

    def test_ac_mkt_009c_04_stored_quote_currency_needs_fx(self):
        """MKT-009C N1/B: a stored security quote currency needs its FX rate."""
        from kurafolio.market.contract import DelayClass, Listing, Quote
        from kurafolio.market.store import StoredFx, StoredPrices
        from kurafolio.projection.model import Money
        listing = Listing.of('XNYS', 'DEMO-A')
        quote = Quote(listing, D(100), 'USD', fixture.NOW, 'Synthetic stored',
                      DelayClass.DELAYED, fixture.NOW)
        stored = StoredPrices(securities={listing: quote}, btc=None, splits={})
        class Market:
            def read(self, connection, held):
                return stored
            def fx(self, connection, day):
                return StoredFx((), {})
        position = replace(
            fixture.position('quote-fx', A, '10', None, None, account=BROKER),
            market_value=Money(D('1000'), 'CAD'), cost_native=Money(D('600'), 'CAD'))
        self.accepted.return_value = fixture.state((), (fixture.head((position,), BROKER),))
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=Market())
        doc = service.read(self.principal, 'securities', 'CAD')
        row = next(row for row in doc['rows'] if row['instrument']['id'] == A.id)
        self.assertEqual(references.calls, [('boc',)])
        self.assertEqual(D(row['value_converted']), D('1400'))

    def test_ac_mkt_009c_04_source_reported_value_currency_needs_fx(self):
        """MKT-009C N1/B: a source-reported value currency needs its FX rate."""
        from kurafolio.projection.model import Money
        position = replace(
            fixture.position('reported-fx', A, '10', None, None, account=BROKER),
            market_value=Money(D('800'), 'USD'), cost_native=Money(D('600'), 'CAD'))
        self.accepted.return_value = fixture.state((), (fixture.head((position,), BROKER),))
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'securities', 'CAD')
        row = next(row for row in doc['rows'] if row['instrument']['id'] == A.id)
        self.assertEqual(references.calls, [('boc',)])
        self.assertEqual(D(row['value_converted']), D('1120'))

    def test_ac_mkt_009c_04_btc_quote_currency_needs_fx(self):
        """MKT-009C N1/B: the BTC quote currency needs its FX rate for a sold group."""
        from kurafolio.projection.model import Leg
        buy = purchase(37, '0.010', '700')
        sale = fixture.buy(id_(38), '0.005', '0', EXCHANGE, BTC, kind='SELL',
                           legs=(Leg(EXCHANGE, BTC, -D('0.005'), 'OTHER'),))
        self.accepted.return_value = fixture.state((buy, sale), ())
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        doc = service.read(self.principal, 'crypto', 'CAD')
        row = next(row for row in doc['rows'] if row['asset_class'] == 'crypto')
        self.assertEqual(references.calls, [('boc',)])
        self.assertEqual(D(row['value_converted']), D('420'))

    def test_ac_mkt_009c_04_required_rates_reproduce_all_documents(self):
        """MKT-009C N1/B: required rates alone reproduce every synthetic document."""
        import random
        from kurafolio.market import fx_paths
        from kurafolio.market.contract import DelayClass, Listing, Quote
        from kurafolio.market.currencies import DISPLAY_CURRENCIES
        from kurafolio.market.store import StoredPrices
        from kurafolio.projection.held import held_listings
        from kurafolio.projection.model import Leg, Money
        from kurafolio.projection.positions import crypto_gain_pairs
        from kurafolio.web_v2.analysis import _held_currencies
        rng = random.Random(20261230)
        next_id = [400]
        def new_id():
            next_id[0] += 1
            return id_(next_id[0])
        eth = replace(BTC, id=id_(303), symbol='ETH', network='ethereum')
        def make_state(holdings=(), activities=()):
            heads = (fixture.head(tuple(holdings), BROKER),) if holdings else ()
            return replace(fixture.state(tuple(activities), heads),
                           tenant_id=id_(201), portfolio_id=id_(202),
                           accepted_generation=2, mapping_generation=1)
        def buy_fact(name, quantity, cost_currency='CAD', instrument=BTC):
            fact = fixture.buy(name, quantity, '700', EXCHANGE, instrument)
            return replace(fact, acquisition_cost=Money(D('700'), cost_currency))
        def sale_fact(name, quantity, instrument=BTC):
            return fixture.buy(
                name, quantity, '0', EXCHANGE, instrument, kind='SELL',
                legs=(Leg(EXCHANGE, instrument, -D(quantity), 'OTHER'),))
        def render(state, snapshot, stored, scope, currency):
            held = held_listings(state)
            inputs = snapshot.inputs(currency)
            if stored is not None:
                inputs = replace(
                    inputs,
                    security_quotes={listing: quote for listing, quote in stored.securities.items()
                                     if listing in held.securities},
                    split_flags={listing: instant for listing, instant in stored.splits.items()
                                 if listing in held.securities})
            calculation = calculate(state, inputs)
            response = build_document(calculation, state, snapshot, scope, currency,
                                      EMPTY_ENTITIES)
            return MODELS[scope].model_validate(response).model_dump()

        curated = []
        cost_position = replace(
            fixture.position('p-cost', B, '10', None, None, account=BROKER),
            market_value=Money(D('800'), 'CAD'), cost_native=Money(D('600'), 'USD'))
        curated.append((make_state((cost_position,)), None))
        usd_cash = replace(fixture.CASH, id=id_(301), currency='USD')
        cash_position = fixture.position('p-cash', usd_cash, '10', None, None, account=BROKER)
        curated.append((make_state((cash_position,)), None))
        listing = Listing.of('XNYS', 'DEMO-A')
        stored_quote = StoredPrices(
            securities={listing: Quote(listing, D(100), 'USD', fixture.NOW,
                                       'Synthetic stored', DelayClass.DELAYED, fixture.NOW)},
            btc=None, splits={})
        quoted_position = replace(
            fixture.position('p-quote', A, '10', None, None, account=BROKER),
            market_value=Money(D('1000'), 'CAD'), cost_native=Money(D('600'), 'CAD'))
        curated.append((make_state((quoted_position,)), stored_quote))
        reported_position = replace(
            fixture.position('p-reported', A, '10', None, None, account=BROKER),
            market_value=Money(D('800'), 'USD'), cost_native=Money(D('600'), 'CAD'))
        curated.append((make_state((reported_position,)), None))
        curated.append((make_state(
            (), (buy_fact(id_(401), '0.010'), sale_fact(id_(402), '0.005'))), None))

        def random_state():
            holdings, quotes, activities = [], {}, []
            for number in range(rng.randint(0, 2)):
                kind = rng.choice(('security', 'cash', 'crypto'))
                if kind == 'security':
                    instrument = rng.choice((A, B))
                    position = replace(
                        fixture.position(f'rs-{number}', instrument, '10', None, None, account=BROKER),
                        market_value=Money(D(rng.choice(('100', '400', '800'))),
                                           rng.choice(('CAD', 'USD', 'EUR', 'TWD'))),
                        cost_native=Money(D(rng.choice(('50', '200', '600'))),
                                          rng.choice(('CAD', 'USD', 'EUR', 'TWD'))))
                    holdings.append(position)
                    if rng.random() < 0.5:
                        key = Listing.of(instrument.mic, instrument.ticker)
                        currency = (instrument.currency if rng.random() < 0.7
                                    else rng.choice(('CAD', 'USD', 'EUR')))
                        quotes[key] = Quote(
                            key, D(rng.choice(('50', '100'))), currency, fixture.NOW,
                            'Synthetic stored', DelayClass.DELAYED, fixture.NOW)
                elif kind == 'cash':
                    cash = replace(fixture.CASH, id=new_id(),
                                   currency=rng.choice(('CAD', 'USD', 'EUR', 'TWD', 'KRW')))
                    holdings.append(fixture.position(
                        f'rc-{number}', cash, rng.choice(('5', '10')), None, None,
                        account=BROKER))
                else:
                    crypto = rng.choice((BTC, eth, replace(BTC, id=new_id(), symbol='BTC',
                                                           network='ethereum')))
                    position = fixture.position(
                        f'rh-{number}', crypto, rng.choice(('0.010', '0.020')), None, None,
                        account=BROKER)
                    holdings.append(replace(position, cost_native=Money(
                        D(rng.choice(('100', '300'))), rng.choice(('CAD', 'USD', 'EUR')))))
            for number in range(rng.randint(0, 2)):
                instrument = rng.choice((BTC, eth, replace(BTC, id=new_id(), symbol='BTC',
                                                           network='ethereum')))
                name = new_id()
                fact = fixture.buy(name, rng.choice(('0.010', '0.020')), '700',
                                   EXCHANGE, instrument)
                fact = replace(fact, acquisition_cost=Money(
                    D(rng.choice(('400', '700'))), rng.choice(('CAD', 'USD', 'EUR', 'TWD'))))
                choice = rng.random()
                if choice < 0.25:
                    fact = replace(fact, active=False)
                elif choice < 0.5:
                    fact = replace(fact, kind='SELL', acquisition_cost=None,
                                   legs=(Leg(EXCHANGE, instrument, -D('0.005'), 'OTHER'),))
                activities.append(fact)
            stored = StoredPrices(securities=quotes, btc=None, splits={}) if quotes else None
            return make_state(holdings, activities), stored

        states = curated + [random_state() for _ in range(6)]
        all_rates = oracle_rates()
        btc = fixture.inputs().crypto_quotes['BTC']
        for index, (state, stored) in enumerate(states):
            held = held_listings(state)
            full = ReferenceSnapshot(fixture.NOW, btc, all_rates)
            naturals = _held_currencies(state, full, stored, held)
            gain_pairs = crypto_gain_pairs(state, {'BTC': btc})
            for currency in DISPLAY_CURRENCIES:
                required = set()
                for native in naturals:
                    for source, base, quote, _ in fx_paths.path(native, currency) or ():
                        required.add((source, base, quote))
                for value_currency, cost_currency in gain_pairs:
                    for source, base, quote, _ in fx_paths.path(value_currency, cost_currency) or ():
                        required.add((source, base, quote))
                limited = tuple(rate for rate in all_rates
                                if (rate.source, rate.base, rate.quote) in required)
                narrow = ReferenceSnapshot(fixture.NOW, btc, limited)
                for scope in MODELS:
                    with self.subTest(state=index, currency=currency, scope=scope):
                        with_all = render(state, full, stored, scope, currency)
                        with_required = render(state, narrow, stored, scope, currency)
                        with_all.pop('calculation_id')
                        with_required.pop('calculation_id')
                        self.assertEqual(with_required, with_all)

    def test_ac_mkt_009c_03_waiting_reader_timeout_is_fx_unavailable(self):
        """MKT-009C B1/B3: an analysis request that gives up on a fetch leaves only FX missing."""
        from concurrent.futures import ThreadPoolExecutor
        from datetime import date, timedelta
        from threading import Event
        from kurafolio.market.contract import FxBatch, FxRate
        from kurafolio.projection.references import LiveReferences
        self.accepted.return_value = fixture.state(purchases(), securities())
        baseline_service = AnalysisService(
            lambda: object(), FixedReferences(oracle_snapshot()), market=EmptyFxMarket())
        baseline = baseline_service.read(self.principal, 'total', 'TWD')
        entered = Event()
        release = Event()
        class Boc:
            name = 'boc'
            def fetch(self, day):
                return FxBatch('boc', (
                    FxRate('USD', 'CAD', D('1.40'), date(2026, 1, 9), 'boc'),
                    FxRate('TWD', 'CAD', D('0.04375'), date(2026, 1, 9), 'boc'),
                ), 'https://example.invalid/boc', fixture.NOW, 'a' * 64)
        class Cbc:
            name = 'cbc'
            def fetch(self, day):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('synthetic fetch wait')
                return FxBatch('cbc', (FxRate('USD', 'TWD', D('32'), date(2026, 1, 9), 'cbc'),),
                               'https://example.invalid/cbc', fixture.NOW, 'a' * 64)
        def btc_fetch(url, timeout):
            start = int(fixture.NOW.timestamp()) - 360
            return f'[[{start}, 1, 2, 3, 60000, 4]]'.encode()
        references = LiveReferences(fetch=btc_fetch, clock=lambda: fixture.NOW,
                                    fx_sources=(Boc(), Cbc()), timeout=0.05)
        references.snapshot()
        service = AnalysisService(lambda: object(), references, market=EmptyFxMarket())
        with ThreadPoolExecutor(3) as pool:
            owner = pool.submit(references.rates_with_outcomes, ['cbc'], fixture.NOW)
            try:
                self.assertTrue(entered.wait(3))
                request = pool.submit(service.read, self.principal, 'total', 'TWD')
                try:
                    document = request.result(timeout=2)
                except TimeoutError:
                    self.fail('analysis request waited past the fetch start limit')
            finally:
                release.set()
            owner.result(timeout=5)
        self.assertIsNone(document['value']['complete_total'])
        self.assertIn('fx_unavailable', {gap['code'] for gap in document['gaps']})
        for left, right in zip(document['rows'], baseline['rows']):
            self.assertEqual(
                (left['instrument']['id'], left['quantity'], left['value'],
                 left['cost'], left['unrealized_gain']),
                (right['instrument']['id'], right['quantity'], right['value'],
                 right['cost'], right['unrealized_gain']))

    def test_ac_mkt_009c_04_securities_only_fetches_no_unused_quote_currency(self):
        """AC-MKT-009C-04: a securities-only response does not fetch the BTC quote currency."""
        self.accepted.return_value = fixture.state(
            (), (fixture.head((fixture.position('b', B, '8', '800', '600', 'CAD',
                                                account=BROKER),), BROKER),))
        references = LiveOracleReferences()
        service = AnalysisService(lambda: object(), references)
        doc = service.read(self.principal, 'total', 'CAD')
        self.assertEqual(doc['value']['complete_total'], '800')
        self.assertEqual(references.calls, [])


class AnalysisHttpTests(unittest.TestCase):
    def client(self, profile='ingestion', *, authenticated=True):
        from fastapi.testclient import TestClient
        from kurafolio.web_v2.api import create_app
        settings = SimpleNamespace(schema_profile=profile, origin='http://localhost',
                                   host='localhost', secure=False, cookie_name='session')
        with patch('kurafolio.web_v2.api.Auth', FakeAuth):
            app = create_app(settings, references=FixedReferences(snapshot()))
        client = TestClient(app, base_url=settings.origin)
        self.addCleanup(client.close)
        if authenticated:
            client.cookies.set('session', 'x' * 43)
        return client, app

    def assert_error(self, response, expected):
        self.assertEqual((response.status_code, response.json()['error']['code']), expected)

    def test_ac_mkt_009c_05_missing_or_unknown_currency_is_typed_validation_error(self):
        """AC-MKT-009C-05: absent, unlisted, lowercase, empty or repeated currency gives 422."""
        client, app = self.client()
        calls = []

        def read(principal, scope, currency):
            calls.append((scope, currency))
            return document(scope, 'CAD', securities())[0] | {'report_currency': 'CAD'}

        app.state.analysis = SimpleNamespace(read=read)
        for query in ('currency=SEK', 'currency=cad', 'currency=XXX', 'currency=',
                      'currency=CAD&currency=USD', 'currency=EUR'):
            with self.subTest(query=query):
                response = client.get('/api/v2/analysis/securities?' + query)
                if query == 'currency=EUR':
                    self.assertEqual(response.status_code, 200, response.text)
                    self.assertEqual(calls[-1], ('securities', 'EUR'))
                else:
                    self.assert_error(response, (422, 'invalid_input'))
        self.assertEqual([call for call in calls if call[1] != 'EUR'], [])
        response = client.get('/api/v2/analysis/total')
        self.assert_error(response, (422, 'invalid_input'))

    def test_ac_04_profile_session_and_query_boundary(self):
        """AC-ANL-012A-04: scope overrides never reach the service."""
        client, app = self.client()
        calls = []

        def read(principal, scope, currency):
            calls.append((principal.user_id, scope, currency))
            return document(scope, currency, securities())[0]

        app.state.analysis = SimpleNamespace(read=read)
        for query in ('', 'currency=CAD&currency=USD', 'currency=cad', 'currency=SEK',
                      'currency=CAD&' + 'portfolio_id=' + id_(88),
                      'currency=CAD&' + 'user_id=' + id_(89),
                      'currency=CAD&' + 'tenant_id=' + id_(90), 'currency=CAD&other=0'):
            self.assert_error(client.get('/api/v2/analysis/securities?' + query),
                              (422, 'invalid_input'))
        self.assertEqual(calls, [])
        client.cookies.clear()
        self.assert_error(client.get('/api/v2/analysis/securities'), (401, 'authentication_required'))
        self.assertEqual(calls, [])
        client.cookies.set('session', 'x' * 43)
        for route in ROUTES:
            response = client.get(route + '?currency=CAD')
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(response.headers['cache-control'], 'no-store, private')
        self.assertEqual(len(calls), 3)
        self.assertNotIn('admit', [call[0] for call in app.state.auth.calls])

    def test_ac_03_no_reference_fetch_refused_outside_ingestion(self):
        """AC-ANL-012A-03: the reference flag belongs only to the ingestion profile."""
        from kurafolio.web_v2.__main__ import main

        args = ['serve', '--identity-file', 'synthetic-identity', '--financial-file',
                'synthetic-runtime', '--key-file', 'synthetic-key', '--origin',
                'http://localhost', '--host', 'localhost', '--port', '8888',
                '--no-reference-fetch']
        for profile in ('identity', 'sources'):
            with self.subTest(profile=profile), redirect_stderr(StringIO()) as stderr:
                with self.assertRaises(SystemExit) as caught:
                    main([*args, '--schema-profile', profile])
                self.assertEqual(caught.exception.code, 2)
                self.assertIn('--no-reference-fetch requires --schema-profile ingestion',
                              stderr.getvalue())

    def test_ac_05_ingestion_only_openapi_matches_export(self):
        """AC-ANL-012A-05 AC-ANL-115-06: analysis paths and schemas match the export."""
        from fastapi import FastAPI
        from kurafolio.ingestion.contracts import ROUTES as IMPORT_ROUTES
        frozen = json.loads(FIXED_SCHEMA.read_text())
        import_only = FastAPI()
        schemas.install_import_openapi(import_only,
            [route for route in IMPORT_ROUTES if route['request'] != 'RAW_BINARY'])
        import_names = set(import_only.openapi()['components']['schemas'])
        self.assertTrue(import_names.isdisjoint(frozen['components']['schemas']))
        for profile in ('ingestion', 'sources', 'identity'):
            client, _ = self.client(profile)
            live = client.get('/api/v2/openapi.json').json()
            if profile == 'ingestion':
                for path in ROUTES:
                    self.assertEqual(live['paths'][path], frozen['paths'][path])
                for name, schema in frozen['components']['schemas'].items():
                    self.assertEqual(live['components']['schemas'][name], schema)
            else:
                for path in ROUTES:
                    self.assertNotIn(path, live['paths'])
                    self.assert_error(client.get(path + '?currency=CAD'), (404, 'not_found'))

    def test_ac_05_frozen_export_and_decimal_type_contract(self):
        """AC-ANL-012A-05 AC-ANL-115-06: fixed field sets and explicit decimal string schemas."""
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'schema.json'
            subprocess.run([sys.executable, str(ROOT / 'scripts/export_web_v2_analysis_schema.py'),
                            '--output', str(output)], check=True, capture_output=True)
            self.assertEqual(output.read_bytes(), FIXED_SCHEMA.read_bytes())
        frozen = json.loads(FIXED_SCHEMA.read_text())
        self.assertEqual(set(frozen['paths']), set(ROUTES))
        for path in ROUTES:
            self.assertEqual(set(frozen['paths'][path]), {'get'})
            parameters = frozen['paths'][path]['get']['parameters']
            self.assertEqual(len(parameters), 1)
            parameter, = parameters
            self.assertEqual((parameter['name'], parameter['required'], parameter['in']),
                             ('currency', True, 'query'))
            self.assertEqual(parameter['schema']['enum'], ['CAD', 'USD', 'TWD', 'EUR', 'GBP', 'JPY', 'AUD', 'CHF', 'HKD', 'SGD', 'CNY', 'KRW'])

        base = ('contract_version calculation_id fact_generation valuation_time report_currency '
                'references value cost unrealized_gain lines rows observations assumptions gaps scope')
        expected_properties = {
            'Amount': 'amount currency',
            'FactGeneration': 'accepted mapping',
            'Figure': 'status known_subtotal complete_total counted_count position_count reasons',
            'AnalysisAccount': 'id label category role',
            'AnalysisInstrument': 'id kind currency ticker mic symbol network',
            'AnalysisRow': ('asset_class account instrument quantity btc_equivalent value '
                            'value_converted value_basis value_as_of cost cost_converted cost_status '
                            'book_cost_cad unrealized_gain unrealized_gain_converted codes gaps'),
            'ClassLine': 'asset_class value native_known',
            'Observation': 'account_id observed_at coverage_status position_count',
            'GapItem': 'code account_id instrument_id',
            'BtcReference': 'status price as_of source',
            'FxReference': 'base quote rate effective_date source',
            'References': 'btc fx',
            'SecuritiesAnalysis': base,
            'TotalAnalysis': base,
            'CryptoAnalysis': base + ' crypto',
            'CountedActivityRow': ('economic_group_id kind account_id instrument_id quantity cost '
                                   'occurred_at has_crypto_fee'),
            'PurchaseRate': 'status rate reasons',
            'CryptoDetail': ('basis state btc_equivalent_quantity btc_equivalent_purchased_quantity '
                             'purchases_counted sales_counted sales_counted_count excluded activities '
                             'spending purchase_rate'),
            'Error': 'error',
            'ErrorDetail': 'code message request_id',
        }
        schemas_by_name = frozen['components']['schemas']
        self.assertEqual(set(schemas_by_name), set(expected_properties))
        integer_fields = {'contract_version', 'counted_count', 'position_count',
                          'purchases_counted', 'sales_counted_count', 'additionalProperties'}
        for name, fields in expected_properties.items():
            with self.subTest(component=name):
                self.assertEqual(set(schemas_by_name[name]['properties']), set(fields.split()))
                self.assertFalse(schemas_by_name[name]['additionalProperties'])
                self.walk_types(schemas_by_name[name], integer_fields)

        decimal_fields = {
            'Amount': 'amount',
            'Figure': 'known_subtotal complete_total',
            'AnalysisRow': 'quantity value_converted cost_converted unrealized_gain_converted',
            'FxReference': 'rate',
            'CountedActivityRow': 'quantity',
            'CryptoDetail': 'btc_equivalent_quantity btc_equivalent_purchased_quantity',
        }
        for name, fields in decimal_fields.items():
            for field in fields.split():
                property_ = schemas_by_name[name]['properties'][field]
                typed = property_['anyOf'][0] if 'anyOf' in property_ else property_
                self.assertEqual(typed['type'], 'string')
                self.assertEqual(typed['pattern'], DECIMAL_PATTERN.pattern)

    def walk_types(self, value, integer_fields, parent=None):
        if isinstance(value, list):
            for item in value:
                self.walk_types(item, integer_fields, parent)
        elif isinstance(value, dict):
            self.assertNotEqual(value.get('type'), 'number')
            if value.get('type') == 'integer':
                self.assertIn(parent, integer_fields)
            for key, item in value.items():
                self.walk_types(item, integer_fields, key)
