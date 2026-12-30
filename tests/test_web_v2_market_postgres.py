"""Market routes, stored prices and split status on disposable PostgreSQL 18."""
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import importlib.util
import io
import os
from pathlib import Path
import tempfile
import time
import unittest

if not all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'psycopg', 'fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional PostgreSQL and Web dependencies required')

from kurafolio.market.contract import DelayClass, Listing, Quote
from kurafolio.market.fake import FakeQuoteProvider
from kurafolio.persistence.context import TenantContext
from tests import test_projection_positions as pure
from tests import test_web_v2_analysis as analysis_fixture
from tests import test_account_closures_postgres as account_fixture
from tests.test_web_v2_currencies import EXPECTED_CURRENCY_NAMES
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

    def set_live_btc(self, price=None):
        from dataclasses import replace
        from kurafolio.projection.model import CryptoQuote
        from kurafolio.projection.references import FixedReferences
        snapshot = analysis_fixture.snapshot(quote=False)
        if price is not None:
            snapshot = replace(snapshot, btc=CryptoQuote(
                'BTC', Decimal(price), 'USD',
                datetime(2026, 11, 6, 21, tzinfo=UTC), 'Synthetic live'))
        self.app.state.analysis._references = FixedReferences(snapshot)

    def move_btc_age(self, seconds):
        from kurafolio.persistence.context import execute
        with self.owner.engine.begin() as conn:
            execute(conn, "UPDATE wl_market.quotes SET "
                    "as_of=as_of - CAST(:seconds AS integer) * interval '1 second',"
                    " fetched_at=fetched_at - CAST(:seconds AS integer) * interval '1 second',"
                    " recorded_at=recorded_at - CAST(:seconds AS integer) * interval '1 second'"
                    " WHERE listing_key='CRYPTO:BTC-USD'", seconds=seconds)
            return execute(conn, "SELECT as_of FROM wl_market.quotes"
                           " WHERE listing_key='CRYPTO:BTC-USD'").scalar_one()

    def test_o1_stored_bitcoin_age_cutoff(self):
        """O1: stored BTC is current within 2x the interval; older uses live then stored."""
        from kurafolio.market.refresh_config import RefreshSettings
        self.seed_user('U', analysis_fixture.securities(), analysis_fixture.purchases())
        self.insert_quote('XNYS:DEMO-A', 'security', 'XNYS', 'DEMO-A', Decimal('100'), 'USD',
                          datetime(2026, 11, 5, 21, tzinfo=UTC), source='Synthetic store')
        self.insert_quote('CRYPTO:BTC-USD', 'crypto', None, 'BTC', Decimal('60000'), 'USD',
                          datetime.now(UTC), source='Synthetic stored')
        self.move_btc_age(60)
        self.set_live_btc('59000')
        within = self.report('U', 'crypto', 'CAD')
        self.assert_amount(within['value']['complete_total'], '2520')
        self.assert_amount(within['references']['btc']['price'], '60000')
        self.assertEqual(within['references']['btc']['source'], 'Synthetic stored')

        stored_as_of = self.move_btc_age(640).astimezone(UTC)
        old_live = self.report('U', 'crypto', 'CAD')
        self.assert_amount(old_live['value']['complete_total'], '2478')
        self.assert_amount(old_live['references']['btc']['price'], '59000')
        self.assertEqual(old_live['references']['btc']['source'], 'Synthetic live')

        self.set_live_btc(None)
        old_stored = self.report('U', 'crypto', 'CAD')
        self.assert_amount(old_stored['value']['complete_total'], '2520')
        self.assert_amount(old_stored['references']['btc']['price'], '60000')
        self.assertEqual(old_stored['references']['btc']['source'], 'Synthetic stored')
        self.assertEqual(old_stored['references']['btc']['as_of'],
                         stored_as_of.strftime('%Y-%m-%dT%H:%M:%S.%fZ'))

        self.move_btc_age(200)
        self.set_live_btc('59000')
        holder = identity()
        runner, store = self.runner(settings=RefreshSettings(btc_interval_seconds=600),
                                    holder=holder)
        acquired = store.acquire(holder,
                                 {'manual_min_seconds': 60, 'btc_interval_seconds': 600})
        self.assertTrue(acquired['leader'])
        moved = self.report('U', 'crypto', 'CAD')
        self.assert_amount(moved['value']['complete_total'], '2520')
        self.assert_amount(moved['references']['btc']['price'], '60000')
        self.assertEqual(moved['references']['btc']['source'], 'Synthetic stored')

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
        acquired = store.acquire(holder, {'manual_min_seconds': 60, 'btc_interval_seconds': 300})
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

    def test_ac_rpt_013a_02_pinned_export_keeps_stored_prices(self):
        """AC-RPT-013A-02: export pinned before new stored prices keeps 4127 and withheld SPLT."""
        from tests.test_web_v2_exports import parse_ods, parse_xlsx
        veqt = self.instruments()[0]
        from dataclasses import replace
        splt = replace(pure.A, id='splt', ticker='SPLT', mic='XNYS', currency='USD')
        observed = {'tag': 'date_only', 'token': '2026-11-05', 'zone': 'America/New_York'}
        self.seed_user('U', (pure.head((
            self.position('u-veqt', veqt, '100', '4100', '3000', observed_at=observed),
            self.position('u-splt', splt, '10', '1000', '800', observed_at=observed),
        ), pure.BROKER, 'complete'),))
        self.insert_quote('XTSE:VEQT', 'security', 'XTSE', 'VEQT', Decimal('41.27'), 'CAD',
                          datetime(2026, 11, 5, 21, tzinfo=UTC), source='Synthetic store')
        self.insert_quote('XNYS:SPLT', 'security', 'XNYS', 'SPLT', Decimal('100'), 'USD',
                          datetime(2026, 11, 5, 21, tzinfo=UTC), source='Synthetic store')
        self.insert_quote('XNYS:SPLT', 'security', 'XNYS', 'SPLT', Decimal('50'), 'USD',
                          datetime(2026, 11, 6, 15, tzinfo=UTC), source='Synthetic store')
        with self.owner.engine.begin() as conn:
            from kurafolio.persistence.context import execute
            execute(conn, """
                INSERT INTO wl_market.split_flags(listing_key,before_as_of,after_as_of,factor_token,detected_at)
                VALUES('XNYS:SPLT',:before,:after,'2',pg_catalog.clock_timestamp())
            """, before=datetime(2026, 11, 5, 21, tzinfo=UTC),
                after=datetime(2026, 11, 6, 15, tzinfo=UTC))
        before = self.report('U', 'securities', 'CAD')
        calculation_id = before['calculation_id']
        veqt_row = next(row for row in before['rows']
                        if row['instrument']['ticker'] == 'VEQT')
        splt_row = next(row for row in before['rows']
                        if row['instrument']['ticker'] == 'SPLT')
        self.assert_amount(veqt_row['value'], '4127')
        self.assertIsNone(splt_row['value'])
        self.assertIn('corporate_action_unresolved', splt_row['gaps'])
        # New prices after the pin: VEQT 42.00 and a newer SPLT jump.
        self.insert_quote('XTSE:VEQT', 'security', 'XTSE', 'VEQT', Decimal('42.00'), 'CAD',
                          datetime(2026, 11, 7, 21, tzinfo=UTC), source='Synthetic store')
        self.insert_quote('XNYS:SPLT', 'security', 'XNYS', 'SPLT', Decimal('25'), 'USD',
                          datetime(2026, 11, 9, 15, tzinfo=UTC), source='Synthetic store')
        with self.owner.engine.begin() as conn:
            from kurafolio.persistence.context import execute
            execute(conn, """
                INSERT INTO wl_market.split_flags(listing_key,before_as_of,after_as_of,factor_token,detected_at)
                VALUES('XNYS:SPLT',:before,:after,'2',pg_catalog.clock_timestamp())
            """, before=datetime(2026, 11, 6, 15, tzinfo=UTC),
                after=datetime(2026, 11, 9, 15, tzinfo=UTC))
        client = self.clients['U']
        headers = {'Origin': self.settings.origin,
                   'X-CSRF-Token': client.get('/api/v2/auth/csrf').json()['csrf_token']}
        outputs = {}
        for fmt in ('markdown', 'xlsx', 'ods', 'pdf'):
            response = client.post('/api/v2/exports', headers=headers, json={
                'calculation_id': calculation_id, 'format': fmt,
                'currency': 'CAD', 'locale': 'en-CA'})
            self.assertEqual(response.status_code, 202, response.text)
            job_id = response.json()['id']
            deadline = time.monotonic() + 20
            while True:
                job_response = client.get('/api/v2/exports/' + job_id)
                self.assertEqual(job_response.status_code, 200, job_response.text)
                job = job_response.json()
                if job['status'] in ('succeeded', 'failed'):
                    break
                self.assertLess(time.monotonic(), deadline, 'Timed out waiting for export job')
                time.sleep(0.05)
            self.assertEqual(job['status'], 'succeeded', job)
            downloaded = client.get('/api/v2/exports/' + job_id + '/file')
            self.assertEqual(downloaded.status_code, 200)
            outputs[fmt] = downloaded.content

        gap = 'A corporate action is unresolved.'
        markdown = outputs['markdown'].decode('utf-8')
        self.assertIn(calculation_id, markdown)
        veqt_lines = [line for line in markdown.splitlines() if 'VEQT' in line and '|' in line]
        self.assertTrue(veqt_lines and all('4,127.00' in line for line in veqt_lines), veqt_lines)
        splt_lines = [line for line in markdown.splitlines() if 'SPLT' in line and '|' in line]
        self.assertTrue(any('Unavailable' in line and gap in line for line in splt_lines), splt_lines)
        self.assertNotIn('4,200.00', markdown)

        def check_grid(grids, fmt):
            texts = []
            numbers = []
            v_eq = False
            s_plt = False
            for grid in grids.values():
                for row_number in {row for row, _ in grid}:
                    cells = [(column, kind, value) for (row, column), (kind, value)
                             in grid.items() if row == row_number]
                    row_texts = [value for _, kind, value in cells if kind == 'text']
                    row_numbers = [Decimal(value) for _, kind, value in cells
                                   if kind == 'number' and value not in (None, '')]
                    texts.extend(row_texts)
                    numbers.extend(row_numbers)
                    if 'VEQT' in row_texts and Decimal('4127') in row_numbers:
                        v_eq = True
                    if ('SPLT' in row_texts and 'Unavailable' in row_texts
                            and gap in row_texts):
                        s_plt = True
            self.assertIn(calculation_id, texts, fmt)
            self.assertIn('VEQT', texts, fmt)
            self.assertIn('SPLT', texts, fmt)
            self.assertIn('Unavailable', texts, fmt)
            self.assertIn(gap, texts, fmt)
            self.assertIn(Decimal('4127'), numbers, fmt)
            self.assertNotIn(Decimal('4200'), numbers, fmt)
            self.assertTrue(v_eq, fmt)
            self.assertTrue(s_plt, fmt)

        with tempfile.TemporaryDirectory(prefix='synthetic-market-export-') as directory:
            for fmt, parser in (('xlsx', parse_xlsx), ('ods', parse_ods)):
                path = Path(directory) / ('export.' + fmt)
                path.write_bytes(outputs[fmt])
                check_grid(parser(path)[0], fmt)
        from pypdf import PdfReader
        pdf_text = ' '.join(page.extract_text() or ''
                            for page in PdfReader(io.BytesIO(outputs['pdf'])).pages)
        compact = ' '.join(pdf_text.split())
        squashed = ''.join(compact.split())
        self.assertIn(calculation_id, pdf_text)
        self.assertIn('VEQT1004,127.00', squashed)
        self.assertIn('SPLT10Unavailable', squashed)
        self.assertIn(gap, compact)
        self.assertNotIn('4,200.00', squashed)

        after = self.report('U', 'securities', 'CAD')
        self.assertNotEqual(after['calculation_id'], calculation_id)
        after_veqt = next(row for row in after['rows']
                          if row['instrument']['ticker'] == 'VEQT')
        self.assert_amount(after_veqt['value'], '4200')
        after_splt = next(row for row in after['rows']
                          if row['instrument']['ticker'] == 'SPLT')
        self.assertIsNone(after_splt['value'])
        self.assertIn('corporate_action_unresolved', after_splt['gaps'])

    def test_ac_mkt_009b_08_one_jump_one_instant_across_later_quotes(self):
        """AC-MKT-009B-08: later quotes on the same jump keep the first jump instant."""
        from dataclasses import replace
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.market.refresh import RefreshRunner
        from kurafolio.market.refresh_config import RefreshSettings
        from kurafolio.market.service import QuoteService
        from kurafolio.market.store import MarketStore
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import execute
        splt = replace(pure.A, id='splt', ticker='SPLT', mic='XNYS', currency='USD')
        old_date = {'tag': 'date_only', 'token': '2026-11-05', 'zone': 'America/New_York'}
        instant = {'tag': 'instant', 'token': '2026-11-06T17:00:00+00:00',
                   'zone': None, 'fractional_digits': 0}
        old_head = replace(
            pure.head((self.position('splt-old', splt, '10', '1000', '800',
                                     observed_at=old_date),), pure.BROKER, 'complete'),
            snapshot_revision_id='snapshot-old', observed_at=old_date)
        new_head = replace(
            old_head, snapshot_revision_id='snapshot-new', observed_at=instant,
            positions=(self.position('splt-new', splt, '20', '2000', '1600',
                                     observed_at=instant),))
        with self.owner.engine.begin() as conn:
            self.seed(conn, self.contexts['U'], (new_head,), old_heads=(old_head,))
            revisions = execute(conn, "SELECT latest_revision_id::text AS new_rev,"
                                " complete_base_revision_id::text AS old_rev"
                                " FROM wl_ingestion.snapshot_heads").mappings().one()
            execute(conn, "UPDATE wl_ingestion.snapshot_heads SET latest_revision_id=CAST(:old AS uuid)",
                    old=revisions['old_rev'])
            execute(conn, """
                INSERT INTO wl_market.quotes(listing_key,kind,mic,symbol,price,price_token,currency,
                    as_of,fetched_at,source,delay_class,evidence_sha256,round,recorded_at)
                VALUES('XNYS:SPLT','security','XNYS','SPLT',CAST('100' AS numeric),'100','USD',
                    :as_of,:as_of,'Synthetic stored','delayed',NULL,1,pg_catalog.clock_timestamp())
            """, as_of=datetime(2026, 11, 5, 21, tzinfo=UTC))
        options = dict(conninfo_to_dict(self.configs['runtime'].conninfo),
                       user=self.market_role, password='example-market-only')
        market_config = PostgresConfig(make_conninfo(**options), pool_size=1)
        store = MarketStore.from_config(market_config, lease_seconds=60)
        self.addCleanup(store.close)
        listing = Listing('XNYS', 'SPLT')
        provider = TimedProvider({listing: ('50', 'USD')}, datetime(2026, 11, 6, 15, tzinfo=UTC))
        service = QuoteService(provider, cache_seconds=0, clock=lambda: datetime.now(UTC))
        runner = RefreshRunner(store, service, RefreshSettings(),
                               btc_fetch=lambda *_: (_ for _ in ()).throw(
                                   AssertionError('Bitcoin fetch must not run')),
                               request_budget=30)
        first = runner.tick()
        self.assertEqual((first['quotes'], first['split_flags']), (1, 1))

        def observe():
            document = self.report('U', 'securities', 'USD')
            row, = document['rows']
            status = self.clients['U'].get('/api/v2/market/status').json()
            return document, row, status['listings'][0]

        document, row, item = observe()
        self.assertIsNone(row['value'])
        self.assertIn('corporate_action_unresolved', row['gaps'])
        self.assertTrue(item['needs_newer_import'])
        self.assertEqual(item['reason'], 'corporate_action_unresolved')

        with self.owner.engine.begin() as conn:
            execute(conn, "UPDATE wl_ingestion.snapshot_heads SET latest_revision_id=CAST(:new AS uuid)",
                    new=revisions['new_rev'])
            execute(conn, "UPDATE wl_ingestion.roots SET accepted_generation=accepted_generation+1")
        document, row, item = observe()
        self.assertEqual(Decimal(row['value']['amount']), Decimal('1000'))
        self.assertEqual(row['value_basis'], 'quote')
        self.assertEqual(row['gaps'], [])
        self.assertFalse(item['needs_newer_import'])
        self.assertIsNone(item['reason'])

        def manual_tick(price, as_of):
            provider.prices = {listing: (price, 'USD')}
            provider.as_of = as_of
            with self.owner.engine.begin() as conn:
                execute(conn, "UPDATE wl_market.runner SET manual_round=next_round,"
                        " next_round=next_round+1, manual_accepted_at=pg_catalog.clock_timestamp()"
                        " WHERE id=1")
            return runner.tick()

        second = manual_tick('50.50', datetime(2026, 11, 6, 19, tzinfo=UTC))
        self.assertEqual((second['quotes'], second['split_flags']), (1, 1))
        document, row, item = observe()
        self.assertEqual(Decimal(row['value']['amount']), Decimal('1010'))
        self.assertEqual(row['value_basis'], 'quote')
        self.assertEqual(row['gaps'], [])
        self.assertFalse(item['needs_newer_import'])
        self.assertIsNone(item['reason'])

        third = manual_tick('51', datetime(2026, 11, 6, 21, tzinfo=UTC))
        self.assertEqual((third['quotes'], third['split_flags']), (1, 1))
        document, row, item = observe()
        self.assertEqual(Decimal(row['value']['amount']), Decimal('1020'))
        self.assertEqual(row['value_basis'], 'quote')
        self.assertEqual(row['gaps'], [])
        self.assertFalse(item['needs_newer_import'])
        self.assertIsNone(item['reason'])

        with self.owner.engine.begin() as conn:
            flags = execute(conn, "SELECT listing_key,before_as_of,after_as_of"
                            " FROM wl_market.split_flags ORDER BY after_as_of").mappings().all()
        self.assertEqual(len(flags), 3)
        self.assertEqual([row['listing_key'] for row in flags], ['XNYS:SPLT'] * 3)
        self.assertEqual([row['before_as_of'] for row in flags],
                         [datetime(2026, 11, 5, 21, tzinfo=UTC)] * 3)
        self.assertEqual([row['after_as_of'] for row in flags],
                         [datetime(2026, 11, 6, 15, tzinfo=UTC),
                          datetime(2026, 11, 6, 19, tzinfo=UTC),
                          datetime(2026, 11, 6, 21, tzinfo=UTC)])


    def set_references(self, references):
        self.app.state.analysis._references = references
        self.app.state.currencies._references = references

    def insert_oracle_fx(self, *, skip=(), future=False):
        from kurafolio.persistence.context import execute
        with self.owner.engine.begin() as conn:
            for rate in analysis_fixture.oracle_rates():
                if (rate.source, rate.base, rate.quote) in skip:
                    continue
                execute(conn, """
                    INSERT INTO wl_market.fx_rates(source,base,quote,effective_date,rate,rate_token,
                        source_url,fetched_at,evidence_sha256,recorded_at)
                    VALUES(:source,:base,:quote,:day,CAST(:token AS numeric),:token,:url,:fetched,
                        :evidence,pg_catalog.clock_timestamp())
                """, source=rate.source, base=rate.base, quote=rate.quote,
                    day=rate.effective_date, token=format(rate.rate, 'f'),
                    url='https://example.invalid/' + rate.source,
                    fetched=datetime(2026, 1, 9, 22, tzinfo=UTC), evidence='a' * 64)
            if future:
                execute(conn, """
                    INSERT INTO wl_market.fx_rates(source,base,quote,effective_date,rate,rate_token,
                        source_url,fetched_at,evidence_sha256,recorded_at)
                    VALUES('boc','USD','CAD','2026-01-12',1.50,'1.50',
                        'https://example.invalid/boc',:fetched,:evidence,pg_catalog.clock_timestamp())
                """, fetched=datetime(2026, 1, 12, 22, tzinfo=UTC), evidence='b' * 64)

    def test_ac_mkt_009c_01_06_g07_all_currencies_and_currencies_route_postgres(self):
        """AC-MKT-009C-01/02/06: G07 over HTTP at 0012 and the twelve-item currencies route."""
        from decimal import ROUND_HALF_UP
        from kurafolio.market.currencies import CURRENCY_NAMES, DISPLAY_CURRENCIES, MINOR_DIGITS
        self.seed_user('U', analysis_fixture.securities(), analysis_fixture.purchases())
        self.set_references(analysis_fixture.FixedReferences(analysis_fixture.oracle_snapshot()))
        # AC-01: CAD, USD and TWD on every analysis endpoint that reports the amount.
        for currency in ('CAD', 'USD', 'TWD'):
            sec_expected, btc_expected, total_expected = analysis_fixture.G07[currency]
            quantum = Decimal(1).scaleb(-MINOR_DIGITS[currency])
            for scope, expected in (('securities', sec_expected), ('crypto', btc_expected),
                                    ('total', total_expected)):
                with self.subTest(currency=currency, scope=scope):
                    response = self.client('U').get(f'/api/v2/analysis/{scope}?currency={currency}')
                    self.assertEqual(response.status_code, 200, response.text)
                    document = response.json()
                    amount = document['value']['complete_total']
                    self.assertIsNotNone(amount, document['value'])
                    self.assertEqual(Decimal(amount).quantize(quantum, rounding=ROUND_HALF_UP),
                                     Decimal(expected))
        # AC-02: the nine additional currencies on the total endpoint.
        for currency, (_, _, expected) in analysis_fixture.G07.items():
            if currency in ('CAD', 'USD', 'TWD'):
                continue
            with self.subTest(currency=currency):
                response = self.client('U').get(f'/api/v2/analysis/total?currency={currency}')
                self.assertEqual(response.status_code, 200, response.text)
                quantum = Decimal(1).scaleb(-MINOR_DIGITS[currency])
                self.assertEqual(
                    Decimal(response.json()['value']['complete_total']).quantize(
                        quantum, rounding=ROUND_HALF_UP), Decimal(expected))
        with self.owner.engine.begin() as conn:
            from kurafolio.persistence.context import execute
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_rates').scalar_one(), 0)
        # AC-06: all twelve currencies are available with names, digits and the oracle date.
        response = self.client('U').get('/api/v2/currencies')
        self.assertEqual(response.status_code, 200, response.text)
        items = response.json()['items']
        self.assertEqual([item['code'] for item in items], list(DISPLAY_CURRENCIES))
        for item in items:
            self.assertEqual(item['names'], EXPECTED_CURRENCY_NAMES[item['code']])
            self.assertEqual(item['digits'], MINOR_DIGITS[item['code']])
            self.assertEqual((item['status'], item['rate_date'], item['reason']),
                             ('available', '2026-01-09', None))

    def test_ac_mkt_009c_04_stored_oracle_saturday_and_currencies(self):
        """AC-MKT-009C-04/06: stored Friday rate used on Saturday; future row ignored."""
        from dataclasses import replace
        from kurafolio.market.contract import FxRate
        from kurafolio.projection.references import ReferenceSnapshot
        self.seed_user('U', analysis_fixture.securities())
        saturday = datetime(2026, 1, 10, 12, tzinfo=UTC)
        self.insert_oracle_fx(future=True)
        self.set_references(analysis_fixture.FixedReferences(
            ReferenceSnapshot(saturday, None, ())))
        response = self.client('U').get('/api/v2/analysis/securities?currency=CAD')
        self.assertEqual(response.status_code, 200, response.text)
        document = response.json()
        self.assertEqual(Decimal(document['value']['complete_total']), Decimal('2200'))
        self.assertEqual([(r['base'], r['quote'], r['rate'], r['effective_date'], r['source'])
                          for r in document['references']['fx']],
                         [('USD', 'CAD', '1.40', '2026-01-09', 'Bank of Canada')])
        # Currencies route uses the same stored Friday rate and reports its date.
        currencies = self.client('U').get('/api/v2/currencies')
        self.assertEqual(currencies.status_code, 200, currencies.text)
        by_code = {item['code']: item for item in currencies.json()['items']}
        self.assertEqual((by_code['CAD']['status'], by_code['CAD']['rate_date']), ('available', '2026-01-09'))
        self.assertEqual((by_code['TWD']['status'], by_code['TWD']['rate_date']), ('available', '2026-01-09'))

    def test_ac_mkt_009c_03_empty_store_live_g07_and_store_stays_empty(self):
        """AC-MKT-009C-03/01: empty store fills G07 from request-time rates without writing."""
        from decimal import ROUND_HALF_UP
        from kurafolio.market.currencies import MINOR_DIGITS
        from kurafolio.projection.references import ReferenceSnapshot
        self.seed_user('U', analysis_fixture.securities(), analysis_fixture.purchases())
        base = replace(analysis_fixture.oracle_snapshot(), fx=())
        class LiveStub:
            def __init__(self):
                self.calls = []
            def snapshot(self):
                return base
            def rates_with_outcomes(self, sources, now):
                names = (sources,) if isinstance(sources, str) else tuple(sources)
                self.calls.append(tuple(names))
                return analysis_fixture.oracle_rates(), {name: 'ok' for name in names}
        live = LiveStub()
        self.set_references(live)
        for currency in ('CAD', 'USD', 'TWD'):
            with self.subTest(currency=currency):
                response = self.client('U').get(f'/api/v2/analysis/total?currency={currency}')
                self.assertEqual(response.status_code, 200, response.text)
                expected = analysis_fixture.G07[currency][2]
                quantum = Decimal(1).scaleb(-MINOR_DIGITS[currency])
                self.assertEqual(
                    Decimal(response.json()['value']['complete_total']).quantize(
                        quantum, rounding=ROUND_HALF_UP), Decimal(expected))
        self.assertTrue(live.calls)
        self.assertTrue(all(source in ('boc', 'cbc')
                            for call in live.calls for source in call))
        with self.owner.engine.begin() as conn:
            from kurafolio.persistence.context import execute
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_rates').scalar_one(), 0)
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_checks').scalar_one(), 0)

    def test_ac_mkt_009c_04_request_time_rates_and_60_second_failure_cache(self):
        """AC-MKT-009C-04: stored rate wins; only missing source called; live failure cached 60s."""
        from dataclasses import replace
        from datetime import timedelta
        from urllib.parse import urlparse
        from kurafolio.projection.references import LiveReferences, NoReferences
        self.seed_user('U', analysis_fixture.securities(), analysis_fixture.purchases())
        # Stored rates cover everything except CBC USD/TWD: only that source is called.
        self.insert_oracle_fx(skip={('cbc', 'USD', 'TWD')})
        snapshot = replace(analysis_fixture.oracle_snapshot(), fx=())
        class Recording:
            calls = []
            def snapshot(self):
                return snapshot
            def rates_with_outcomes(self, sources, now):
                names = (sources,) if isinstance(sources, str) else tuple(sources)
                self.calls.append(tuple(names))
                return analysis_fixture.oracle_rates(), {name: 'ok' for name in names}
        recording = Recording()
        self.set_references(recording)
        response = self.client('U').get('/api/v2/analysis/total?currency=TWD')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(Decimal(response.json()['value']['complete_total']).quantize(
            Decimal('0.01'), rounding=__import__('decimal').ROUND_HALF_UP), Decimal('107885.71'))
        self.assertEqual(recording.calls, [('cbc',)])
        # A stored rate is not replaced by a changed live rate.
        from kurafolio.market.contract import FxRate
        stored_usd = next(r for r in analysis_fixture.oracle_rates()
                          if (r.source, r.base, r.quote) == ('boc', 'USD', 'CAD'))
        changed = tuple(replace(r, rate=Decimal('9.99'), effective_date=stored_usd.effective_date)
                        if (r.source, r.base, r.quote) == ('boc', 'USD', 'CAD') else r
                        for r in analysis_fixture.oracle_rates())
        class Changed:
            calls = []
            def snapshot(self):
                return snapshot
            def rates_with_outcomes(self, sources, now):
                names = (sources,) if isinstance(sources, str) else tuple(sources)
                self.calls.append(tuple(names))
                return changed, {name: 'ok' for name in names}
        self.set_references(Changed())
        response = self.client('U').get('/api/v2/analysis/securities?currency=CAD')
        self.assertEqual(response.status_code, 200, response.text)
        document = response.json()
        self.assertEqual(Decimal(document['value']['complete_total']), Decimal('2200'))
        self.assertEqual([r['rate'] for r in document['references']['fx']], ['1.40'])
        # With NoReferences stored rates are still used but no live call or fetch happens.
        with self.owner.engine.begin() as conn:
            from kurafolio.persistence.context import execute
            execute(conn, "DELETE FROM wl_market.fx_rates WHERE source='cbc'")
        no_refs = NoReferences(clock=lambda: pure.NOW)
        self.set_references(no_refs)
        before = None
        with self.owner.engine.begin() as conn:
            before = execute(conn, 'SELECT count(*) FROM wl_market.fx_rates').scalar_one()
        response = self.client('U').get('/api/v2/analysis/total?currency=TWD')
        self.assertEqual(response.status_code, 200, response.text)
        twd = response.json()
        self.assertIsNone(twd['value']['complete_total'])
        self.assertIn('fx_unavailable', {gap['code'] for gap in twd['gaps']})
        with self.owner.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_rates').scalar_one(), before)
        # A live provider failure is cached for 60 seconds: a second read calls nothing new.
        with self.owner.engine.begin() as conn:
            execute(conn, 'DELETE FROM wl_market.fx_rates')
        calls = []
        fixed_now = pure.NOW
        def fetch(url, timeout):
            host = urlparse(url).hostname
            calls.append(host)
            if host == 'api.exchange.coinbase.com':
                start = int((fixed_now - timedelta(minutes=6)).timestamp())
                return f'[[{start}, 1, 2, 3, 60000, 4]]'.encode()
            return b'not a source response'
        live = LiveReferences(fetch=fetch, clock=lambda: fixed_now)
        self.set_references(live)
        first = self.client('U').get('/api/v2/analysis/total?currency=TWD')
        self.assertEqual(first.status_code, 200, first.text)
        # Without FX every foreign value is unavailable, but the request is served with gaps.
        self.assertIsNone(first.json()['value']['complete_total'])
        first_counts = {host: calls.count(host) for host in set(calls)}
        second = self.client('U').get('/api/v2/analysis/total?currency=TWD')
        self.assertEqual(second.status_code, 200, second.text)
        self.assertEqual({host: calls.count(host) for host in set(calls)}, first_counts)
        self.assertIn('www.cbc.gov.tw', first_counts)
        self.assertIn('www.bankofcanada.ca', first_counts)

@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL acceptance')
class NewerImportMarketPostgresTests(account_fixture.ClosureImportPostgresTests):
    """T1: the AC-08 newer import uses U's own portfolio through gateway and worker."""

    def setUp(self):
        import uuid
        from kurafolio.ingestion.worker import ImportWorker
        from kurafolio.ingestion.worker_sql import WorkerSQL
        from psycopg.conninfo import make_conninfo
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database
        f = self.fixture = self.fixture_type()
        self.addCleanup(f.doCleanups)
        f.setUp()
        auth = f.app.state.auth
        self.principal = auth.resolve(f.client.cookies.get(f.settings.cookie_name))
        self.gateway = auth.imports
        worker = Database(PostgresConfig(make_conninfo(**(f.admin_target | {
            'user': f.worker_role, 'password': 'example-worker-only'})), pool_size=1),
            schema_mode='ingestion')
        self.addCleanup(worker.close)
        self.sql = WorkerSQL(worker, f.worker_id)
        self.basis_seconds = 0.0
        journal = f.path / ('market-journal-' + uuid.uuid4().hex)
        journal.mkdir(mode=0o700)
        self.journal = journal
        self.worker_type = ImportWorker

    def confirm(self, review, plan, operation=None):
        from kurafolio.ingestion.codec import digest
        import uuid
        f = self.fixture
        return f.client.post(f"/api/v2/import-previews/{review['id']}/confirm",
                             json={'operation_id': operation or str(uuid.uuid4()),
                                   'preview_digest': digest(plan)},
                             headers=f.headers)

    def splt_minimal(self, quantity, value, date_token):
        from tests.test_account_closures_postgres import holdings_minimal
        from kurafolio.ingestion.codec import validate
        minimal = holdings_minimal('SPLT-' + date_token['token'] + '-' + str(quantity),
                                   [[('P', 'all', ('SPLT',))]])
        minimal['assets'][0].update(mic='XNYS', currency='USD', ticker='SPLT',
                                    source_descriptor='Synthetic SPLT')
        record = minimal['records'][0]
        record.update(quantity=str(quantity), as_of=date_token, exchange='XNYS',
                      market_value={'amount': str(value), 'currency': 'USD'},
                      unit_price={'amount': '100', 'currency': 'USD'},
                      cost_native={'amount': format(Decimal(value) * Decimal('0.8'), 'f'),
                                   'currency': 'USD'},
                      cost_cad={'amount': format(Decimal(value) * Decimal('1.12'), 'f'),
                                'currency': 'CAD'})
        minimal['snapshots'][0]['as_of'] = date_token
        minimal['coverage'][0]['time'] = {'tag': 'point', 'at': date_token}
        return validate(minimal, 'Minimal')

    def test_ac_mkt_009b_08_split_jump_and_newer_import_in_own_portfolio(self):
        """AC-MKT-009B-08, T1: stored split excludes the old import until U's newer import."""
        from dataclasses import replace
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.market.fake import FakeQuoteProvider
        from kurafolio.market.refresh import RefreshRunner
        from kurafolio.market.refresh_config import RefreshSettings
        from kurafolio.market.service import QuoteService
        from kurafolio.market.store import MarketStore
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.projection.references import FixedReferences
        f = self.fixture
        old_date = {'tag': 'date_only', 'token': '2026-11-05', 'zone': 'America/New_York'}
        new_date = {'tag': 'date_only', 'token': '2026-11-07', 'zone': 'America/New_York'}
        old_minimal = self.splt_minimal(10, 1000, old_date)
        mapped, evidence, _, _ = self.paid(old_minimal, existing={})
        f.app.state.analysis._references = FixedReferences(analysis_fixture.snapshot(quote=False))
        with f.owner.engine.begin() as conn:
            f.execute(conn, """
                INSERT INTO wl_market.quotes(listing_key,kind,mic,symbol,price,price_token,currency,
                    as_of,fetched_at,source,delay_class,evidence_sha256,round,recorded_at)
                VALUES('XNYS:SPLT','security','XNYS','SPLT',CAST('100' AS numeric),'100','USD',
                    :as_of,:as_of,'Synthetic stored','delayed',NULL,1,pg_catalog.clock_timestamp())
            """, as_of=datetime(2026, 11, 5, 21, tzinfo=UTC))
        options = dict(conninfo_to_dict(f.configs['runtime'].conninfo),
                       user=f.market_role, password='example-market-only')
        market_config = PostgresConfig(make_conninfo(**options), pool_size=1)
        store = MarketStore.from_config(market_config, lease_seconds=60)
        self.addCleanup(store.close)
        provider = TimedProvider({Listing('XNYS', 'SPLT'): ('50', 'USD')},
                                 datetime(2026, 11, 6, 21, tzinfo=UTC))
        service = QuoteService(provider, cache_seconds=0,
                               clock=lambda: datetime.now(UTC))
        runner = RefreshRunner(store, service, RefreshSettings(),
                               btc_fetch=lambda *_: (_ for _ in ()).throw(
                                   AssertionError('Bitcoin fetch must not run')),
                               request_budget=30)
        result = runner.tick()
        self.assertEqual(result['quotes'], 1)
        self.assertEqual(result['split_flags'], 1)
        with f.owner.engine.begin() as conn:
            flag = f.execute(conn, "SELECT listing_key,before_as_of,after_as_of,factor_token"
                             " FROM wl_market.split_flags").mappings().one()
            quotes = f.execute(conn, "SELECT price,price_token,as_of FROM wl_market.quotes"
                               " WHERE listing_key='XNYS:SPLT' ORDER BY as_of").mappings().all()
        self.assertEqual((flag['listing_key'], flag['before_as_of'], flag['after_as_of'],
                          flag['factor_token']), ('XNYS:SPLT', datetime(2026, 11, 5, 21, tzinfo=UTC),
                                                 datetime(2026, 11, 6, 21, tzinfo=UTC), '2'))
        self.assertEqual([str(row['price']) for row in quotes], ['100', '50'])
        document = f.client.get('/api/v2/analysis/securities?currency=USD').json()
        row, = document['rows']
        self.assertIsNone(row['value'])
        self.assertIn('corporate_action_unresolved', row['gaps'])
        self.assertIsNone(document['value']['complete_total'])
        self.assertIsNone(document['value']['known_subtotal'])
        status = f.client.get('/api/v2/market/status').json()
        item, = status['listings']
        self.assertTrue(item['needs_newer_import'])
        self.assertEqual(item['reason'], 'corporate_action_unresolved')
        self.after_evidence(evidence)
        new_minimal = self.splt_minimal(20, 2000, new_date)
        mapped_new, _, _, _ = self.paid(new_minimal, existing=mapped)
        self.assertEqual(set(mapped_new), set(mapped))
        newer = f.client.get('/api/v2/analysis/securities?currency=USD').json()
        newer_row, = newer['rows']
        self.assertEqual(Decimal(newer_row['value']['amount']), Decimal('1000'))
        self.assertEqual(newer_row['value_basis'], 'quote')
        self.assertEqual(newer_row['gaps'], [])
        newer_status = f.client.get('/api/v2/market/status').json()
        self.assertFalse(newer_status['listings'][0]['needs_newer_import'])


for _inherited_test in dir(account_fixture.ClosureImportPostgresTests):
    if _inherited_test.startswith('test_'):
        setattr(NewerImportMarketPostgresTests, _inherited_test, None)


if __name__ == '__main__':
    unittest.main()
