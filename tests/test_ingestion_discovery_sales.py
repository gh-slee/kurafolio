"""PLG-105: the V2 evidence projection reads a sale as a canonical SELL.

Covers AC-PLG-105-01, 02, 05, 06 and the admission part of 08, and holds the
positions helper that the PostgreSQL acceptance test also uses.
"""
from copy import deepcopy
from datetime import datetime
from decimal import Decimal
import inspect
import json
from pathlib import Path
import unittest

from test_source_builtin import fixture as example

from kurafolio import source_v2 as parser
from kurafolio.data_sources.compatibility_v1 import builtin_descriptors, import_descriptors
from kurafolio.data_sources.contract_v1 import installation_id, primitive
from kurafolio.ingestion import discovery
from kurafolio.ingestion.codec import decode, digest, encode
from kurafolio.ingestion.contracts import IngestionError
from kurafolio.ingestion.discovery import admit_parser2
from kurafolio.projection.model import Account, ActivityFact, Instrument, Leg, Money
from kurafolio.projection.positions import calculate
from kurafolio.source_builtin import (BULL_FORMAT, BULL_FORMAT_V2, BullBitcoinOrders, BullBitcoinOrdersV2,
                                      import_registrations, registrations)
import tests.test_projection_positions as pure

ROOT = Path(__file__).resolve().parents[1]
ORACLE = json.loads((ROOT / 'tests/fixtures/ingestion/oracle.json').read_text())
FIXTURES = ROOT / 'tests/fixtures/bull_sales'
WITH_SALES = (FIXTURES / 'orders-with-sales.csv').read_bytes()
LIFECYCLE = (FIXTURES / 'orders-sale-lifecycle.csv').read_bytes()
D = Decimal


def fixture(name):
    return deepcopy(ORACLE[name])


def staged_bull(raw, *, v2=True, selected=None, descriptors=None, adapter_class=None, alias='synthetic-bull', pin=True):
    """Normalize `raw` and return the admission inputs, like `builtin()` in test_ingestion_discovery."""
    if v2:
        descriptors = descriptors or import_descriptors
        adapter = adapter_class() if adapter_class else BullBitcoinOrdersV2()
        target = 'kurafolio.source_builtin:import_registrations'
    else:
        descriptors = descriptors or builtin_descriptors
        adapter = adapter_class() if adapter_class else BullBitcoinOrders()
        target = 'kurafolio.source_builtin:registrations'
    selected = selected or adapter.info.export_versions[0]
    desc = next(d for d in descriptors(package_distribution='kurafolio', package_version='0.1.0',
        artifact_sha256='1' * 64, execution_image_digest='2' * 64, entry_point_target=target)
        if d.provider_id == 'bullbitcoin')
    frozen = parser.ParseContext(datetime.fromisoformat('2025-02-01T12:00:00+00:00'),
        '70000000-0000-4000-8000-000000000001', account_alias=alias, format_selection=selected if pin else None)
    profile = {'version': 1, 'installation_id': installation_id(desc), 'image_digest': desc.execution_image_digest,
        'wrapper_sha256': '3' * 64, 'distribution': 'kurafolio',
        'entry_point': 'kurafolio.ingestion.runner_child:main', 'projection': 'parser2-minimal-v1',
        'format_versions': [selected], 'identity_policy': 'provider_scoped_stable'}
    profile['profile_digest'] = digest(profile)
    context = {'version': 1, 'job_id': '90000000-0000-4000-8000-000000000001',
        'member_id': '20000000-0000-4000-8000-000000000001', 'fence': '1',
        'installation_id': installation_id(desc), 'image_digest': desc.execution_image_digest,
        'wrapper_profile_digest': profile['profile_digest'], 'format_version': selected,
        'payload_kind': 'parser_v2', 'parser_context': primitive(frozen)}
    batch = adapter.normalize(raw, export_version=selected, context=frozen)
    payload = parser.canonical_json(batch).encode()
    return {'raw': raw, 'payload': payload, 'context': context, 'descriptor': primitive(desc), 'profile': profile}


def admit(parts, *, payload=None, context=None):
    return admit_parser2(parts['raw'], parts['payload'] if payload is None else payload,
        encode(parts['context'] if context is None else context), parts['descriptor'], parts['profile'])


def edited(parts, change):
    data = json.loads(parts['payload'])
    change(data)
    return encode(data)


def positions_facts(minimal, records=None):
    """ANL-008 facts for a projected minimal, built as projection/accepted.py reads typed rows."""
    accounts = {a['local_id']: Account('acct-' + a['local_id'], '1', a['role'],
        'exchange' if a['role'] == 'crypto' else 'cash', 'Synthetic exchange' if a['role'] == 'crypto' else 'Synthetic CAD')
        for a in minimal['accounts']}
    assets = {a['local_id']: Instrument('asset-' + a['local_id'], '1', a['kind'],
        a['currency'] if a['kind'] == 'CASH' else None, None, None, a['symbol'], a['network'], None)
        for a in minimal['assets']}

    def money(value):
        return None if value is None else Money(D(value['amount']), value['currency'])

    facts = []
    for index, record in enumerate(minimal['records'] if records is None else records):
        legs = tuple(Leg(accounts[leg['account_local_id']], assets[leg['asset_local_id']],
                         D(leg['quantity']), leg['role']) for leg in record['legs'])
        facts.append(ActivityFact(f'g{index}', f'r{index}', True, False, record['kind'], record['status'],
            tuple(record['support']['reasons']), accounts[record['source_account_local_id']], legs,
            money(record['acquisition_cost']), False, record['event_time']))
    return tuple(facts)


def positions(minimal, records=None):
    return calculate(pure.state(positions_facts(minimal, records)), pure.inputs())


class SaleProjectionTests(unittest.TestCase):
    def setUp(self):
        self.parts = staged_bull(WITH_SALES)
        self.minimal = decode(admit(self.parts))

    def test_ac_01_the_projected_minimal_is_the_planned_table(self):
        """AC-PLG-105-01"""
        minimal = self.minimal
        self.assertEqual([('0', 'synthetic-bull', 'crypto'), ('1', 'synthetic-bull:cad', 'funding')],
                         [(a['local_id'], a['source_account_key'], a['role']) for a in minimal['accounts']])
        self.assertEqual([('0', 'CAD', 'CASH', None), ('1', 'LBTC', 'CRYPTO', 'liquid'), ('2', 'BTC', 'CRYPTO', 'bitcoin')],
                         [(a['local_id'], a['symbol'], a['kind'], a['network']) for a in minimal['assets']])
        expected = [
            ('BUY', [('1', '0', '-300', 'PAYMENT'), ('0', '1', '0.003', 'ACQUISITION')], {'amount': '300', 'currency': 'CAD'}),
            ('SELL', [('0', '1', '-0.001', 'PAYMENT'), ('1', '0', '110', 'OTHER')], None),
            ('SELL', [('0', '2', '-0.0015', 'PAYMENT'), ('1', '0', '165', 'OTHER')], None),
            ('BUY', [('1', '0', '-500', 'PAYMENT'), ('0', '2', '0.005', 'ACQUISITION')], {'amount': '500', 'currency': 'CAD'}),
        ]
        self.assertEqual(4, len(minimal['records']))
        for record, (kind, legs, cost) in zip(minimal['records'], expected):
            self.assertEqual(kind, record['kind'])
            self.assertEqual('completed', record['status'])
            self.assertEqual(legs, [(l['account_local_id'], l['asset_local_id'], l['quantity'], l['role'])
                                    for l in record['legs']])
            self.assertEqual(cost, record['acquisition_cost_cad'])
            if kind == 'SELL':
                self.assertIsNone(record['acquisition_cost'])
                self.assertIsNone(record['fees'])
                self.assertIsNone(record['cash_flow'])
                self.assertNotIn('ACQUISITION', [l['role'] for l in record['legs']])
        sale = minimal['records'][2]
        self.assertEqual('sale', sale['source_type'])
        self.assertEqual('2025-01-04T12:01:00+00:00', sale['event_time']['token'])
        self.assertEqual(('Sell Bitcoin', 'Market Order'),
                         (sale['lifecycle']['source_type'], sale['lifecycle']['source_subtype']))
        self.assertEqual({'asset_local_id': '2', 'quantity': '0.0015', 'method': 'Bitcoin On-Chain'},
                         sale['lifecycle']['payin'])
        self.assertEqual({'asset_local_id': '0', 'quantity': '165', 'method': 'CAD Balance'},
                         sale['lifecycle']['payout'])
        self.assertEqual('supported_shape', sale['support']['classification'])
        provenance = minimal['provenance']
        self.assertEqual((BULL_FORMAT_V2, BULL_FORMAT_V2, '0.1.0'),
            (provenance['export_version'], provenance['format_selection'], provenance['adapter_version']))
        self.assertEqual('unknown', minimal['membership']['status'])
        self.assertEqual([('crypto_transactions', '0', 'partial')],
                         [(c['kind'], c['account_local_id'], c['status']) for c in minimal['coverage']])
        self.assertEqual(('2025-01-02T12:01:00+00:00', '2025-01-05T12:01:00+00:00'),
            (minimal['coverage'][0]['time']['start']['token'], minimal['coverage'][0]['time']['end']['token']))
        self.assertEqual([], minimal['snapshots'])

    def test_ac_02_pending_and_cancelled_sales_are_not_completed_sales(self):
        """AC-PLG-105-02"""
        minimal = decode(admit(staged_bull(LIFECYCLE)))
        pending, cancelled = minimal['records']
        self.assertEqual(('SELL', 'pending', '2025-01-06T12:00:00+00:00', None),
            (pending['kind'], pending['status'], pending['event_time']['token'], pending['lifecycle']['completed_at']))
        self.assertEqual([('PAYMENT', '-0.002'), ('OTHER', '220')], [(l['role'], l['quantity']) for l in pending['legs']])
        self.assertEqual(('SELL', 'cancelled'), (cancelled['kind'], cancelled['status']))
        self.assertEqual([('PAYMENT', '-0.0025'), ('OTHER', '275')], [(l['role'], l['quantity']) for l in cancelled['legs']])

    def test_ac_01_the_merged_positions_calculation_counts_the_sales_as_sales(self):
        """AC-PLG-105-01, AC-PLG-105-02: ANL-008 reads the projected SELL as a sale, never a purchase."""
        result = positions(self.minimal)
        self.assertEqual((2, True, 2, D('0.0055'), ()),
            (result.crypto.purchases_counted, result.crypto.sales_counted, result.crypto.sales_counted_count,
             result.crypto.btc_equivalent_quantity, result.gaps))
        crypto = {(p.account_id, p.instrument_id): p for p in result.positions if p.asset_class == 'crypto'}
        self.assertEqual({('acct-0', 'asset-2'): D('0.0035'), ('acct-0', 'asset-1'): D('0.002')},
                         {key: item.quantity for key, item in crypto.items()})
        for item in crypto.values():
            self.assertIn('sales_counted', item.codes)

    def test_ac_02_pending_and_cancelled_sales_are_excluded_by_the_positions_calculation(self):
        """AC-PLG-105-02"""
        result = positions(decode(admit(staged_bull(LIFECYCLE))))
        self.assertEqual((1, 1, 0, 0), (result.crypto.excluded['pending'], result.crypto.excluded['cancelled'],
                                        result.crypto.purchases_counted, result.crypto.sales_counted_count))
        self.assertEqual([], [p for p in result.positions if p.asset_class == 'crypto'])

    def test_ac_05_an_edited_sale_payload_is_unsupported_evidence(self):
        """AC-PLG-105-05: shapes the generic sale rule does not read are refused, not skipped."""
        def sale(data):
            return next(r for r in data['records'] if r['type'] == 'sale')

        def three_legs(data):
            sale(data)['legs'].append(deepcopy(sale(data)['legs'][0]))

        def two_crypto_legs(data):
            leg = sale(data)['legs'][1]
            leg['asset'] = deepcopy(sale(data)['legs'][0]['asset'])

        def positive_crypto(data):
            leg = sale(data)['legs'][0]
            leg['quantity'] = leg['quantity'].lstrip('-')

        def negative_cash(data):
            sale(data)['legs'][1]['quantity'] = '-' + sale(data)['legs'][1]['quantity']

        def cost(data):
            sale(data)['acquisition_cost'] = {'amount': '165', 'currency': 'CAD'}

        def cost_cad(data):
            sale(data)['acquisition_cost_cad'] = {'amount': '165', 'currency': 'CAD'}

        def payin_quantity(data):
            sale(data)['lifecycle']['payin']['quantity'] = '0.0016'

        def payout_quantity(data):
            sale(data)['lifecycle']['payout']['quantity'] = '166'

        def payin_asset(data):
            sale(data)['lifecycle']['payin']['asset'] = sale(data)['lifecycle']['payout']['asset']

        for change, field in ((three_legs, '$.records[].legs'), (two_crypto_legs, '$.records[].legs'),
                              (positive_crypto, '$.records[].legs'), (negative_cash, '$.records[].legs'),
                              (cost, '$.records[].acquisition_cost'), (cost_cad, '$.records[].acquisition_cost'),
                              (payin_quantity, '$.records[].lifecycle'), (payout_quantity, '$.records[].lifecycle'),
                              (payin_asset, '$.records[].lifecycle')):
            with self.subTest(change=change.__name__), self.assertRaises(IngestionError) as refused:
                admit(self.parts, payload=edited(self.parts, change))
            self.assertEqual(('import_evidence_unsupported', field), (refused.exception.code, refused.exception.field))

    def test_ac_06_the_sale_rule_accepts_a_generic_provider_and_names_none(self):
        """AC-PLG-105-06: the oracle's synthetic provider projects to one SELL with the same quantity tokens."""
        data = fixture('parser2.json')
        record = data['records'][0]
        crypto_leg, cash_leg = deepcopy(record['legs'][1]), deepcopy(record['legs'][0])
        crypto_leg['quantity'], cash_leg['quantity'] = '-0.01000000', '700.00'
        record.update(type='sale', legs=[crypto_leg, cash_leg], acquisition_cost=None, acquisition_cost_cad=None)
        record['lifecycle']['source_type'] = 'sale'
        payin, payout = record['lifecycle']['payin'], record['lifecycle']['payout']
        record['lifecycle']['payin'] = {'asset': payout['asset'], 'method': payout['method'], 'quantity': '0.01000000'}
        record['lifecycle']['payout'] = {'asset': payin['asset'], 'method': payin['method'], 'quantity': '700.00'}
        result = decode(admit_parser2(fixture('trade.csv').encode(), encode(data),
            encode(fixture('child-context-parser2.json')), fixture('descriptor-parser2.json'),
            fixture('wrapper-parser2.json')))
        row, = result['records']
        self.assertEqual('SELL', row['kind'])
        self.assertEqual([('PAYMENT', '-0.01000000'), ('OTHER', '700.00')], [(l['role'], l['quantity']) for l in row['legs']])
        self.assertIsNone(row['acquisition_cost'])

    def test_ac_06_the_discovery_module_names_no_provider_format_or_asset(self):
        """AC-PLG-105-06"""
        source = inspect.getsource(discovery).lower()
        for word in ('bull', 'bitcoin', 'lbtc', 'liquid', 'wealthsimple', 'cad balance'):
            self.assertNotIn(word, source)

    def test_ac_06_no_output_field_claims_a_wallet_total_opening_or_cash_balance(self):
        """AC-PLG-105-06"""
        minimal = self.minimal
        self.assertEqual([], minimal['snapshots'])
        self.assertEqual([], [r for r in minimal['records'] if r['record_type'] == 'position'])
        self.assertNotIn('FUNDING', [r['kind'] for r in minimal['records']])
        self.assertEqual('unknown', minimal['membership']['status'])
        self.assertEqual({'partial'}, {c['status'] for c in minimal['coverage']})
        self.assertTrue(all(r['cash_flow'] is None for r in minimal['records'] if r['kind'] == 'SELL'))

        def keys(value):
            if isinstance(value, dict):
                for key, item in value.items():
                    yield key
                    yield from keys(item)
            elif isinstance(value, list):
                for item in value:
                    yield from keys(item)

        for key in keys(minimal):
            for word in ('balance', 'opening', 'wallet_total'):
                self.assertNotIn(word, key)


class CatalogAdmissionTests(unittest.TestCase):
    def test_ac_08_the_v1_descriptor_cannot_admit_a_v2_context(self):
        """AC-PLG-105-08: a v1 installation does not select the v2 format."""
        v1 = staged_bull(example('bull-orders.csv'), v2=False)
        context = dict(v1['context'], format_version=BULL_FORMAT_V2)
        with self.assertRaises(IngestionError) as refused:
            admit(v1, context=context)
        self.assertEqual('import_stale', refused.exception.code)

    def test_ac_08_the_old_adapters_payload_is_refused_under_the_v2_descriptor(self):
        """AC-PLG-105-08: a payload that names the v1 export version is not v2 evidence."""
        v2_parts = staged_bull(example('bull-orders.csv'), pin=False)
        old = staged_bull(example('bull-orders.csv'), v2=False, selected=BULL_FORMAT, pin=False)
        with self.assertRaises(IngestionError) as refused:
            admit(v2_parts, payload=old['payload'])
        self.assertEqual('import_evidence_unsupported', refused.exception.code)

    def test_ac_08_both_installations_admit_a_file_without_sells(self):
        """AC-PLG-105-08, AC-PLG-105-03: only the adapter-selection provenance differs."""
        old = decode(admit(staged_bull(example('bull-orders.csv'), v2=False)))
        new = decode(admit(staged_bull(example('bull-orders.csv'))))
        self.assertEqual(old['records'], new['records'])
        self.assertEqual(old['accounts'], new['accounts'])
        self.assertEqual(old['coverage'], new['coverage'])
        self.assertEqual(BULL_FORMAT, old['provenance']['export_version'])
        self.assertEqual(BULL_FORMAT_V2, new['provenance']['export_version'])


if __name__ == '__main__':
    unittest.main()
