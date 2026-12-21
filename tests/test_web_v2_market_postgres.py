"""Market routes, stored prices and split status on disposable PostgreSQL 18."""
from datetime import datetime, timezone
from decimal import Decimal
import os
import unittest

from kurafolio.market.contract import DelayClass, Listing, Quote
from kurafolio.market.fake import FakeQuoteProvider
from kurafolio.persistence.context import TenantContext
from tests import test_projection_positions as pure
from tests import test_web_v2_analysis as analysis_fixture
from tests.test_market_postgres import MarketPostgresMixin, identity

UTC = timezone.utc


class TimedProvider(FakeQuoteProvider):
    def __init__(self, prices, as_of):
        super().__init__()
        self.prices = prices
        self.as_of = as_of

    def fetch_latest(self, listings):
        self.latest_calls.append(tuple(listings))
        answer = {}
        for listing in listings:
            price, currency = self.prices[listing]
            answer[listing] = Quote(listing, Decimal(price), currency, self.as_of, self.name,
                                   self.delay_class, self.as_of)
        return answer


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL acceptance')
class WebMarketPostgresTests(MarketPostgresMixin, unittest.TestCase):
    def assert_amount(self, value, expected):
        self.assertIsNotNone(value)
        if isinstance(value, dict):
            value = value['amount']
        self.assertEqual(Decimal(value), Decimal(expected))

    def test_ac_mkt_009b_03_stored_bitcoin_drives_generation_change(self):
        """AC-MKT-009B-03: stored BTC 60000 to 61000 changes values and calculation generation only."""
        self.seed_user('U', analysis_fixture.securities(), analysis_fixture.purchases())
        self.insert_quote('XNYS:DEMO-A', 'security', 'XNYS', 'DEMO-A', Decimal('100'), 'USD',
                          datetime(2026, 11, 5, 21, tzinfo=UTC), source='Synthetic store')
        early = datetime(2026, 11, 5, 22, tzinfo=UTC)
        self.insert_quote('CRYPTO:BTC-USD', 'crypto', None, 'BTC', Decimal('60000'), 'USD',
                          early, source='Synthetic stored')
        for currency, crypto, total in (
            ('CAD', '2520', '4720'), ('USD', '1800', None), ('TWD', '57600', None),
        ):
            document = self.report('U', 'crypto', currency)
            self.assert_amount(document['value']['complete_total'], crypto)
            if total is not None:
                self.assert_amount(self.report('U', 'total', currency)['value']['complete_total'], total)
        before_crypto = self.report('U', 'crypto', 'CAD')
        before_total = self.report('U', 'total', 'CAD')
        self.assertEqual(before_crypto['crypto']['btc_equivalent_quantity'], '0.030')
        self.assert_amount(before_crypto['references']['btc']['price'], '60000')
        self.assertEqual(before_crypto['references']['btc']['source'], 'Synthetic stored')
        later = datetime(2026, 11, 6, 22, tzinfo=UTC)
        self.insert_quote('CRYPTO:BTC-USD', 'crypto', None, 'BTC', Decimal('61000'), 'USD',
                          later, source='Synthetic stored')
        after_crypto = {currency: self.report('U', 'crypto', currency)
                        for currency in ('CAD', 'USD', 'TWD')}
        after_total = {currency: self.report('U', 'total', currency)
                       for currency in ('CAD', 'USD', 'TWD')}
        for currency, expected in (('CAD', '2562'), ('USD', '1830'), ('TWD', '58560')):
            self.assert_amount(after_crypto[currency]['value']['complete_total'], expected)
        self.assert_amount(after_total['CAD']['value']['complete_total'], '4762')
        self.assertEqual(after_crypto['CAD']['crypto']['btc_equivalent_quantity'], '0.030')
        self.assertEqual(after_total['CAD']['fact_generation'], before_total['fact_generation'])
        self.assertNotEqual(after_total['CAD']['calculation_id'], before_total['calculation_id'])
        self.assertNotEqual(after_crypto['CAD']['calculation_id'], before_crypto['calculation_id'])
        btc = after_crypto['CAD']['references']['btc']
        self.assert_amount(btc['price'], '61000')
        self.assertEqual(btc['price']['currency'], 'USD')
        self.assertEqual(btc['as_of'], '2026-11-06T22:00:00.000000Z')
        self.assertEqual(btc['source'], 'Synthetic stored')

    def test_ac_mkt_009b_05_import_fallback_and_unavailable_asset(self):
        """AC-MKT-009B-05: import fallback with its date; G09 partial total with one unknown row."""
        veqt, _ = self.instruments()
        date_token = {'tag': 'date_only', 'token': '2026-11-05', 'zone': None}
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100.00', '3000',
                                        observed_at=date_token),), pure.BROKER, 'complete'),))
        document = self.report('U', 'securities', 'CAD')
        row = next(item for item in document['rows'] if item['instrument']['ticker'] == 'VEQT')
        self.assert_amount(row['value'], '4100.00')
        self.assertEqual(row['value']['currency'], 'CAD')
        self.assertEqual(row['value_basis'], 'source_reported')
        self.assertEqual(row['value_as_of'], '2026-11-05')
        self.assertIn('source_reported_value', row['codes'])
        self.assertIsNone(document['references']['btc']['price'])

    def test_ac_mkt_009b_05_g09_unknown_holding_leaves_total_partial(self):
        """AC-MKT-009B-05: G09 leaves complete_total null and reports value_unavailable."""
        from dataclasses import replace
        aaa = replace(pure.A, id='aaa', ticker='AAA', mic='XNYS', currency='USD')
        bbb = replace(pure.A, id='bbb', ticker='BBB', mic='XTSE', currency='CAD')
        self.seed_user('U', (pure.head((
            self.position('aaa', aaa, '10', '1000', '800', currency='USD'),
            self.position('bbb', bbb, '8', None, '600', currency='CAD'),
        ), pure.BROKER, 'complete'),), analysis_fixture.purchases())
        self.insert_quote('XNYS:AAA', 'security', 'XNYS', 'AAA', Decimal('100'), 'USD',
                          datetime(2026, 11, 5, 21, tzinfo=UTC))
        self.insert_quote('CRYPTO:BTC-USD', 'crypto', None, 'BTC', Decimal('60000'), 'USD',
                          datetime(2026, 11, 5, 22, tzinfo=UTC))
        total = self.report('U', 'total', 'CAD')['value']
        self.assertEqual(total['status'], 'partial')
        self.assert_amount(total['known_subtotal'], '3920')
        self.assertIsNone(total['complete_total'])
        self.assertEqual((total['counted_count'], total['position_count']), (2, 3))
        self.assertIn('value_unavailable', total['reasons'])
        document = self.report('U', 'total', 'CAD')
        self.assertTrue(all(row['value'] is None or Decimal(row['value']['amount']) != 0
                            for row in document['rows']))
        self.assertEqual(next(row for row in document['rows']
                              if row['instrument']['ticker'] == 'BBB')['value'], None)

    def test_ac_mkt_009b_06_refresh_requests_join_and_rate_limit(self):
        """AC-MKT-009B-06: 202 queued/joined share round and time; recent after a round."""
        veqt, _ = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),),),))
        client = self.client('U')
        csrf = client.get('/api/v2/auth/csrf').json()['csrf_token']
        headers = {'Origin': self.settings.origin, 'X-CSRF-Token': csrf}
        unavailable = client.post('/api/v2/market/refresh', json={}, headers=headers)
        self.assertEqual(unavailable.status_code, 200)
        self.assertEqual(unavailable.json(),
                         {'outcome': 'unavailable', 'round': None, 'checked_at': None, 'running': False})
        self.assertFalse(client.get('/api/v2/market/status').json()['refresh_available'])
        store = self.new_store()
        holder = identity()
        acquired = store.acquire(holder, {'manual_min_seconds': 60})
        self.assertTrue(acquired['leader'])
        answers = [client.post('/api/v2/market/refresh', json={}, headers=headers)
                   for _ in range(3)]
        self.assertEqual([response.status_code for response in answers], [202, 202, 202])
        bodies = [response.json() for response in answers]
        self.assertEqual([body['outcome'] for body in bodies], ['queued', 'joined', 'joined'])
        self.assertEqual({body['round'] for body in bodies}, {'1'})
        self.assertEqual({body['checked_at'] for body in bodies}, {bodies[0]['checked_at']})
        self.assertTrue(all(body['running'] for body in bodies))
        provider = FakeQuoteProvider()
        runner, _ = self.runner(provider=provider, holder=holder, store=store)
        before_calls = len(provider.latest_calls)
        ticked = runner.tick()
        self.assertEqual(ticked['round'], 1)
        self.assertEqual(len(provider.latest_calls), before_calls + 1)
        recent = client.post('/api/v2/market/refresh', json={}, headers=headers)
        self.assertEqual(recent.status_code, 200)
        recent_body = recent.json()
        self.assertEqual(recent_body['outcome'], 'recent')
        self.assertEqual(recent_body['round'], '1')
        self.assertEqual(recent_body['checked_at'], bodies[0]['checked_at'])
        with self.owner.engine.begin() as conn:
            from kurafolio.persistence.context import execute
            execute(conn, "UPDATE wl_market.runner SET manual_accepted_at="
                    "manual_accepted_at - interval '61 seconds' WHERE id=1")
        queued = client.post('/api/v2/market/refresh', json={}, headers=headers)
        self.assertEqual(queued.status_code, 202)
        self.assertEqual(queued.json()['outcome'], 'queued')
        self.assertEqual(int(queued.json()['round']), 2)
        status = client.get('/api/v2/market/status').json()
        self.assertTrue(status['refresh_available'])
        self.assertTrue(status['running'])
        self.assertEqual(status['completed_round'], '1')

    def test_ac_mkt_009b_08_split_jump_marks_needs_newer_import_and_excludes_value(self):
        """AC-MKT-009B-08: G19 split-consistent jump marks unresolved until a newer import."""
        from dataclasses import replace
        from kurafolio.projection.accepted import read_accepted_state
        from kurafolio.persistence.context import execute
        splt = replace(pure.A, id='splt', ticker='SPLT', mic='XNYS', currency='USD')
        date_old = {'tag': 'date_only', 'token': '2026-11-05', 'zone': None}
        self.seed_user('U', (pure.head((self.position('splt', splt, '10', '1000.00', '800',
                                         currency='USD', observed_at=date_old),),
                                      pure.BROKER, 'complete'),))
        self.insert_quote('XNYS:SPLT', 'security', 'XNYS', 'SPLT', Decimal('100'), 'USD',
                          datetime(2026, 11, 5, 21, tzinfo=UTC), source='Synthetic stored')
        provider = TimedProvider({Listing('XNYS', 'SPLT'): ('50', 'USD')},
                                 datetime(2026, 11, 6, 21, tzinfo=UTC))
        runner, store = self.runner(provider=provider)
        result = runner.tick()
        self.assertEqual(result['quotes'], 1)
        self.assertEqual(result['split_flags'], 1)
        with self.owner.engine.begin() as conn:
            flag = execute(conn, "SELECT listing_key,before_as_of,after_as_of,factor_token"
                           " FROM wl_market.split_flags").mappings().one()
            quotes = execute(conn, "SELECT price,price_token,as_of FROM wl_market.quotes"
                             " WHERE listing_key='XNYS:SPLT' ORDER BY as_of").mappings().all()
        self.assertEqual((flag['listing_key'], flag['before_as_of'], flag['after_as_of'],
                          flag['factor_token']), ('XNYS:SPLT', datetime(2026, 11, 5, 21, tzinfo=UTC),
                                                 datetime(2026, 11, 6, 21, tzinfo=UTC), '2'))
        self.assertEqual([str(row['price']) for row in quotes], ['100', '50'])
        document = self.report('U', 'securities', 'USD')
        row, = document['rows']
        self.assertIsNone(row['value'])
        self.assertIn('corporate_action_unresolved', row['gaps'])
        self.assertIsNone(document['value']['complete_total'])
        self.assertIsNone(document['value']['known_subtotal'])
        self.assertNotIn('"500"', __import__('json').dumps(document))
        status = self.client('U').get('/api/v2/market/status').json()
        item, = status['listings']
        self.assertTrue(item['needs_newer_import'])
        self.assertEqual(item['reason'], 'corporate_action_unresolved')
        # Newer import 20 units at date-only 2026-11-07 is valued at the stored quote.
        date_new = {'tag': 'date_only', 'token': '2026-11-07', 'zone': None}
        self.seed_user('V', (pure.head((self.position('splt-new', splt, '20', '2000.00', '1600',
                                         currency='USD', observed_at=date_new),),
                                      pure.BROKER, 'complete'),))
        newer = self.report('V', 'securities', 'USD')
        newer_row, = newer['rows']
        self.assert_amount(newer_row['value'], '1000')
        self.assertEqual(newer_row['value_basis'], 'quote')
        self.assertEqual(newer_row['gaps'], [])
        newer_status = self.client('V').get('/api/v2/market/status').json()
        self.assertFalse(newer_status['listings'][0]['needs_newer_import'])

    def test_ac_mkt_009b_09_status_is_scoped_and_unheld_price_change_does_not_leak(self):
        """AC-MKT-009B-09: each status lists only the user's holdings; VTI change leaves U unchanged."""
        veqt, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('u-veqt', veqt, '100', '4100', '3000'),),),))
        self.seed_user('V', (pure.head((self.position('v-vti', vti, '10', '2800', '2000'),),),))
        provider = FakeQuoteProvider()
        runner, _ = self.runner(provider=provider)
        runner.tick()
        u_status = self.client('U').get('/api/v2/market/status').json()
        v_status = self.client('V').get('/api/v2/market/status').json()
        self.assertEqual([item['key'] for item in u_status['listings']], ['XTSE:VEQT'])
        self.assertEqual([item['key'] for item in v_status['listings']], ['ARCX:VTI'])
        self.assertEqual(u_status['listings'][0]['status'], 'fresh')
        self.assert_amount(u_status['listings'][0]['price'], '41.27')
        before = self.report('U', 'securities', 'CAD')
        self.insert_quote('ARCX:VTI', 'security', 'ARCX', 'VTI', Decimal('300'), 'USD',
                          datetime(2026, 11, 7, 21, tzinfo=UTC), source='Synthetic store')
        after = self.report('U', 'securities', 'CAD')
        self.assertEqual(after['calculation_id'], before['calculation_id'])
        self.assertEqual(after['value'], before['value'])


if __name__ == '__main__':
    unittest.main()
