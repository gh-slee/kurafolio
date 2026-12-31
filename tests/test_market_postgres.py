"""Opt-in PostgreSQL acceptance for market storage, refresh, migration and grants."""
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch
from uuid import UUID

if not all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'psycopg', 'fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional PostgreSQL and Web dependencies required')

from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError

from kurafolio.market.contract import DelayClass, Listing, Quote
from kurafolio.market.fake import FakeQuoteProvider, NEW_YORK, TORONTO, ORACLE_AS_OF, ORACLE_FETCHED_AT
from kurafolio.market.refresh import RefreshRunner
from kurafolio.market.refresh_config import RefreshSettings
from kurafolio.market.service import QuoteService
from kurafolio.market.store import MarketError, MarketStore
from kurafolio.persistence.config import PostgresConfig
from kurafolio.persistence.context import Database, TenantContext, execute
from kurafolio.persistence.errors import PersistenceError
from kurafolio.projection.accepted import read_accepted_state
from kurafolio.projection.held import held_listings
from kurafolio.web_v2.api import create_app
from kurafolio.web_v2.config import Settings
from tests import test_postgres_import_routes as harness
from tests import test_projection_accepted_postgres as accepted_fixture
from tests import test_projection_positions as pure
from tests import test_web_v2_analysis as analysis_fixture


def identity():
    return str(UUID(int=UUID(bytes=os.urandom(16)).int, version=4))


def _create_engine(options):
    return create_engine("postgresql+psycopg://", connect_args=options, pool_size=1,
                         max_overflow=0, pool_timeout=5, hide_parameters=True, echo=False)


class MarketPostgresMixin:
    @classmethod
    def setUpClass(cls):
        harness.ImportRoutesPostgresTests.setUpClass.__func__(cls)

    @classmethod
    def seed(cls, conn, context, holdings, activities=(), *, old_heads=(), append=False):
        return accepted_fixture.ProjectionAcceptedPostgresTests.seed.__func__(
            cls, conn, context, holdings, activities, old_heads=old_heads,
            mapping_rows=True, append=append)

    def provision_database(self, *, with_market=True, scale=True, fx=True, prefix='wl_market_'):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from pwdlib import PasswordHash
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.market_migration import migrate_market
        from kurafolio.persistence.scale_migration import migrate_import_scale
        from kurafolio.persistence.streams_migration import migrate_competing_streams
        from kurafolio.persistence.fx_migration import migrate_market_fx
        from kurafolio.persistence.preferences_migration import migrate_preferences
        from kurafolio.persistence.closure_migration import migrate_account_closures
        from kurafolio.persistence.source_migration import migrate_sources
        from kurafolio.persistence.validator_migration import migrate_bounded_validators
        from kurafolio.ingestion.codec import encode

        dbname = prefix + identity().replace('-', '')[:12]
        admin = dict(self.admin, autocommit=True)
        with psycopg.connect(**admin) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(dbname), sql.Identifier(self.fixture['migration_role'])))
        configs = {kind: PostgresConfig(make_conninfo(**dict(conninfo_to_dict(
            PostgresConfig.from_secret_file(self.path / (kind + '.conninfo')).conninfo),
            dbname=dbname)), pool_size=1) for kind in ('migration', 'runtime', 'identity')}
        owner = Database(configs['migration'], schema_mode='sources')
        catalog = CatalogSnapshot(1, '0', (), (), ())
        key_digest = hashlib.sha256(self.key).hexdigest()
        migrate_sources(owner, self.fixture['runtime_role'], self.fixture['identity_role'],
                        key_digest, catalog)
        contexts = {name: TenantContext(identity(), identity()) for name in ('U', 'V', 'W')}
        user_password = 'Synthetic market password 123'
        password_hash = PasswordHash.recommended().hash(user_password)
        with owner.engine.begin() as conn:
            for name, context in zip(('SyntheticAlpha', 'SyntheticBeta', 'SyntheticGamma'), contexts.values()):
                values = {'t': context.tenant_id, 'p': context.portfolio_id}
                execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', **values)
                execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)', **values)
                execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,
                    argon_hash,credential_incarnation,credential_epoch,created_at)
                    SELECT :t,:p,:username,:username_key,:password,
                        incarnation,restore_epoch,clock_timestamp() FROM wl_pg.instance_state WHERE id=1""",
                        **values, username=name, username_key=name.lower(), password=password_hash)
            execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,'
                    'admin_user_id=:admin WHERE id=1', admin=contexts['U'].tenant_id)
            execute(conn, 'UPDATE wl_pg.instance_state SET ready=true WHERE id=1')
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role)
        migrate_ingestion(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                          key_digest, catalog)
        migrate_invite_status(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                              key_digest, catalog)
        migrate_preferences(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                            key_digest, catalog)
        migrate_account_closures(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                                 key_digest, catalog)
        migrate_bounded_validators(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                                   key_digest, catalog)
        if with_market:
            migrate_market(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                           self.market_role, key_digest, catalog)
            if scale:
                migrate_import_scale(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                                     self.market_role, key_digest, catalog)
                migrate_competing_streams(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                                          self.market_role, key_digest, catalog)
                if fx:
                    migrate_market_fx(owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                                      self.market_role, key_digest, catalog)
        descriptor = encode({'plugin_id': 'synthetic.market', 'provider_id': 'synthetic.market',
                             'adapter_id': 'synthetic.market'})
        installation = hashlib.sha256(descriptor).hexdigest()
        with owner.engine.begin() as conn:
            execute(conn, 'UPDATE wl_pg.instance_state SET ready=true WHERE id=1')
            execute(conn, """INSERT INTO wl_sources.installations VALUES(
                :id,'synthetic.market','synthetic.market','synthetic.market',:body,now())""",
                id=installation, body=descriptor)
            if not with_market:
                execute(conn, "INSERT INTO wl_ingestion.instance_state VALUES"
                              "(1,convert_to('[]','UTF8'),encode(sha256(convert_to('[]','UTF8')),'hex'),"
                              "repeat('a',64),false)")
                execute(conn, "UPDATE wl_ingestion.instance_state SET ready=true WHERE id=1")
        return {
            'dbname': dbname, 'configs': configs, 'owner': owner, 'contexts': contexts,
            'catalog': catalog, 'key_digest': key_digest, 'password': user_password,
            'installation': installation, 'descriptor': descriptor,
        }

    def setUp(self):
        self.bind_fixture(self.provision_database())

    def bind_fixture(self, data):
        self.fixture_data = data
        self.dbname = self.fixture_data['dbname']
        self.configs = self.fixture_data['configs']
        self.owner = self.fixture_data['owner']
        self.addCleanup(self.owner.close)
        self.contexts = self.fixture_data['contexts']
        self.catalog = self.fixture_data['catalog']
        self.key_digest = self.fixture_data['key_digest']
        self.password = self.fixture_data['password']
        type(self).installation = self.fixture_data['installation']
        self.runtime = Database(self.configs['runtime'], schema_mode='ingestion')
        self.addCleanup(self.runtime.close)
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        runtime_options = conninfo_to_dict(self.configs['runtime'].conninfo)
        market_options = dict(runtime_options, user=self.market_role, password='example-market-only')
        self.market_config = PostgresConfig(make_conninfo(**market_options), pool_size=1)
        self.settings = Settings(self.configs['identity'], self.configs['runtime'], self.key,
                                 'http://localhost', schema_profile='ingestion',
                                 source_catalog=self.catalog, worker_role=self.worker_role,
                                 market_role=self.market_role)
        self.app = create_app(self.settings, references=analysis_fixture.FixedReferences(
            analysis_fixture.snapshot(quote=False)))
        self.clients = {}
        from fastapi.testclient import TestClient
        from kurafolio.web_v2.auth import digest
        for name, context in self.contexts.items():
            client = TestClient(self.app, base_url=self.settings.origin)
            client.__enter__()
            self.addCleanup(client.__exit__, None, None, None)
            username = {'U': 'SyntheticAlpha', 'V': 'SyntheticBeta', 'W': 'SyntheticGamma'}[name]
            token = client.get('/api/v2/auth/csrf').json()['csrf_token']
            response = client.post('/api/v2/auth/login',
                json={'username': username, 'password': self.password},
                headers={'Origin': self.settings.origin, 'X-CSRF-Token': token})
            self.assertEqual(response.status_code, 200, response.text)
            self.clients[name] = client
        self.entities = {}

    def seed_user(self, name, holdings, activities=()):
        with self.owner.engine.begin() as conn:
            self.entities[name] = self.seed(conn, self.contexts[name], holdings, activities)
        return self.entities[name]

    def new_store(self, *, lease_seconds=60):
        store = MarketStore.from_config(self.market_config, lease_seconds=lease_seconds)
        self.addCleanup(store.close)
        return store

    def role_engine(self, role, configs=None):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        configs = self.configs if configs is None else configs
        if role == 'gateway':
            options = conninfo_to_dict(configs['identity'].conninfo)
        elif role == 'runtime':
            options = conninfo_to_dict(configs['runtime'].conninfo)
        elif role == 'market':
            options = dict(conninfo_to_dict(configs['runtime'].conninfo),
                           user=self.market_role, password='example-market-only')
        elif role == 'worker':
            options = dict(conninfo_to_dict(configs['runtime'].conninfo),
                           user=self.worker_role, password='example-worker-only')
        else:
            raise ValueError(role)
        engine = _create_engine(options)
        self.addCleanup(engine.dispose)
        return engine

    def queue_manual(self):
        with self.owner.engine.begin() as conn:
            execute(conn, 'UPDATE wl_market.runner SET manual_round=next_round,'
                    ' next_round=next_round+1, manual_accepted_at=pg_catalog.clock_timestamp()'
                    ' WHERE id=1')

    def insert_quote(self, key, kind, mic, symbol, price, currency, as_of,
                     fetched_at=None, source='Synthetic store', delay_class='delayed', round_value=1,
                     database=None):
        token = format(price, 'f') if isinstance(price, Decimal) else str(price)
        fetched_at = as_of if fetched_at is None else fetched_at
        with (self.owner if database is None else database).engine.begin() as conn:
            execute(conn, """
                INSERT INTO wl_market.quotes(listing_key,kind,mic,symbol,price,price_token,currency,
                    as_of,fetched_at,source,delay_class,evidence_sha256,round,recorded_at)
                VALUES(:key,:kind,:mic,:symbol,CAST(:price AS numeric),:token,:currency,:as_of,
                    :fetched_at,:source,:delay_class,NULL,:round,pg_catalog.clock_timestamp())
            """, key=key, kind=kind, mic=mic, symbol=symbol, price=token, token=token,
                currency=currency, as_of=as_of, fetched_at=fetched_at, source=source,
                delay_class=delay_class, round=round_value)

    def runner(self, *, provider=None, btc_fetch=None, settings=None, holder=None, store=None,
               request_budget=None):
        store = store or self.new_store(lease_seconds=60)
        service = QuoteService(provider, cache_seconds=0, clock=lambda: datetime.now(timezone.utc))
        def no_btc(fetch_url, timeout):
            raise AssertionError('Bitcoin fetch must not run')
        runner = RefreshRunner(store, service, settings or RefreshSettings(), holder=holder,
                               btc_fetch=btc_fetch or no_btc,
                               request_budget=(service.limiter.max_requests
                                               if request_budget is None else request_budget))
        return runner, store

    def instruments(self):
        from tests.test_projection_positions import Account, Instrument
        veqt = replace(pure.A, id='veqt', ticker='VEQT', mic='XTSE', currency='CAD')
        vti = replace(pure.A, id='vti', ticker='VTI', mic='ARCX', currency='USD')
        return veqt, vti

    def position(self, name, instrument, quantity='100', value=None, cost=None, currency=None,
                 observed_at=None, account=pure.BROKER):
        fact = pure.position(name, instrument, quantity, value, cost,
                             instrument.currency if currency is None else currency, account=account)
        if observed_at is not None:
            fact = replace(fact, observed_at=observed_at)
        return fact

    def client(self, name):
        return self.clients[name]

    def report(self, name, scope, currency):
        response = self.clients[name].get(f'/api/v2/analysis/{scope}?currency={currency}')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL acceptance')
class MarketPostgresTests(MarketPostgresMixin, unittest.TestCase):
    def test_ac_mkt_009b_01_one_round_stores_each_listing_once(self):
        """AC-MKT-009B-01: one fake-provider round stores both listings and fresh checks."""
        veqt, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),
                                        self.position('vti', vti, '10', '2800', '2000')),),))
        provider = FakeQuoteProvider()
        runner, _ = self.runner(provider=provider)
        result = runner.tick()
        self.assertTrue(result['leader'])
        self.assertEqual(result['round'], 1)
        self.assertEqual(result['quotes'], 2)
        with self.owner.engine.begin() as conn:
            quotes = execute(conn, "SELECT listing_key,kind,mic,symbol,price,price_token,currency,"
                "as_of,fetched_at,source,delay_class,round FROM wl_market.quotes ORDER BY listing_key").mappings().all()
        self.assertEqual([row['listing_key'] for row in quotes], ['ARCX:VTI', 'XTSE:VEQT'])
        expected = {
            'ARCX:VTI': ('security', 'ARCX', 'VTI', Decimal('287.15'), 'USD'),
            'XTSE:VEQT': ('security', 'XTSE', 'VEQT', Decimal('41.27'), 'CAD'),
        }
        for row in quotes:
            kind, mic, symbol, price, currency = expected[row['listing_key']]
            self.assertEqual((row['kind'], row['mic'], row['symbol'], row['price'], row['currency']),
                             (kind, mic, symbol, price, currency))
            self.assertEqual(row['as_of'], ORACLE_AS_OF)
            self.assertEqual(row['fetched_at'], ORACLE_FETCHED_AT)
            self.assertEqual(row['source'], 'Synthetic fake')
            self.assertEqual(row['delay_class'], 'delayed')
            self.assertEqual(row['round'], 1)
        with self.owner.engine.begin() as conn:
            checks = execute(conn, "SELECT listing_key,status,reason,stale_since,round"
                             " FROM wl_market.checks ORDER BY listing_key").mappings().all()
            users = execute(conn, "SELECT id::text FROM wl_identity.users").scalars().all()
            rows_text = [str(dict(row)) for row in quotes] + [str(dict(row)) for row in checks]
        self.assertEqual([(row['listing_key'], row['status'], row['reason'], row['stale_since'],
                           row['round']) for row in checks],
                         [('ARCX:VTI', 'fresh', None, None, 1),
                          ('XTSE:VEQT', 'fresh', None, None, 1)])
        for user_id in users + [self.contexts['U'].tenant_id, self.contexts['U'].portfolio_id]:
            self.assertFalse(any(user_id in text for text in rows_text))

    def test_ac_mkt_009b_02_two_users_holding_one_listing_share_one_request(self):
        """AC-MKT-009B-02: one upstream request for a listing two users hold."""
        veqt, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('vti', vti, '10', '2800', '2000'),),),))
        self.seed_user('V', (pure.head((self.position('vti', vti, '5', '1400', '1000'),),),))
        provider = FakeQuoteProvider()
        runner, _ = self.runner(provider=provider)
        result = runner.tick()
        self.assertTrue(result['leader'])
        tuples = [call for call in provider.latest_calls if NEW_YORK in call]
        self.assertEqual(len(tuples), 1)
        self.assertEqual(tuples[0].count(NEW_YORK), 1)
        with self.owner.engine.begin() as conn:
            count = execute(conn, "SELECT count(*) FROM wl_market.quotes").scalar_one()
        self.assertEqual(count, 1)

    def test_ac_mkt_009b_04_failure_keeps_last_price_marked_stale(self):
        """AC-MKT-009B-04: a failed check stores no quote and marks the row stale."""
        veqt, _ = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),),),))
        provider = FakeQuoteProvider()
        runner, store = self.runner(provider=provider)
        first = runner.tick()
        self.assertEqual((first['round'], first['quotes']), (1, 1))
        before = self.report('U', 'securities', 'CAD')
        before_row = next(row for row in before['rows'] if row['instrument']['ticker'] == 'VEQT')
        self.assertEqual(Decimal(before_row['value']['amount']), Decimal('4127'))
        self.assertEqual(before_row['value_basis'], 'quote')
        self.assertEqual(before_row['value_as_of'], '2026-11-06T20:45:00+00:00')
        before_id = before['calculation_id']
        self.queue_manual()
        provider.fail_with = 'provider_error'
        second = runner.tick()
        self.assertEqual((second['round'], second['quotes']), (2, 0))
        with self.owner.engine.begin() as conn:
            checks = execute(conn, "SELECT status,reason,last_checked_at,stale_since FROM wl_market.checks"
                             " WHERE listing_key='XTSE:VEQT'").mappings().one()
            quotes = execute(conn, "SELECT count(*) FROM wl_market.quotes").scalar_one()
        self.assertEqual(quotes, 1)
        self.assertEqual((checks['status'], checks['reason']), ('stale', 'provider_error'))
        self.assertEqual(checks['stale_since'], checks['last_checked_at'])
        after = self.report('U', 'securities', 'CAD')
        after_row = next(row for row in after['rows'] if row['instrument']['ticker'] == 'VEQT')
        self.assertEqual(Decimal(after_row['value']['amount']), Decimal('4127'))
        self.assertEqual(after_row['value_basis'], 'quote')
        self.assertEqual(after_row['value_as_of'], '2026-11-06T20:45:00+00:00')
        self.assertEqual(after['calculation_id'], before_id)
        status = self.client('U').get('/api/v2/market/status').json()
        item, = [row for row in status['listings'] if row['key'] == 'XTSE:VEQT']
        self.assertEqual((item['status'], item['reason'], item['needs_newer_import']),
                         ('stale', 'provider_error', False))
        self.assertEqual(Decimal(item['price']['amount']), Decimal('41.27'))
        self.assertEqual(item['price']['currency'], 'CAD')
        expected_checked = checks['last_checked_at'].astimezone(timezone.utc).strftime('%Y-%m-%dT%H:%M:%S.%fZ')
        self.assertEqual(item['checked_at'], expected_checked)
        self.assertNotIn(Decimal('0'), [Decimal(row['value']['amount']) for row in after['rows']
                                        if row['value'] is not None])

    def test_ac_mkt_009b_04_never_priced_listing_is_unavailable(self):
        """AC-MKT-009B-04: a listing that never had a price is unavailable with its reason."""
        veqt, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('vti', vti, '10', '2800', '2000'),),),))
        provider = FakeQuoteProvider()
        provider.no_data.add(NEW_YORK)
        runner, _ = self.runner(provider=provider)
        result = runner.tick()
        self.assertEqual(result['quotes'], 0)
        with self.owner.engine.begin() as conn:
            checks = execute(conn, "SELECT status,reason,stale_since FROM wl_market.checks"
                             " WHERE listing_key='ARCX:VTI'").mappings().one()
        self.assertEqual((checks['status'], checks['reason'], checks['stale_since']),
                         ('unavailable', 'no_data', None))
        status = self.client('U').get('/api/v2/market/status').json()
        item, = status['listings']
        self.assertEqual((item['status'], item['reason'], item['price']), ('unavailable', 'no_data', None))

    def test_ac_mkt_009b_07_two_runners_start_at_once_only_one_fetches(self):
        """AC-MKT-009B-07: the lease lets only one of two simultaneous runners fetch."""
        _, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('vti', vti, '10', '2800', '2000'),),),))
        provider = FakeQuoteProvider()
        barrier = threading.Barrier(2)
        results = []
        errors = []
        def work():
            runner, _ = self.runner(provider=provider)
            barrier.wait()
            try:
                results.append(runner.tick())
            except Exception as error:
                errors.append(error)
        threads = [threading.Thread(target=work) for _ in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        self.assertEqual(errors, [])
        leaders = [item for item in results if item.get('leader')]
        nonleaders = [item for item in results if not item.get('leader')]
        self.assertEqual(len(leaders), 1)
        self.assertEqual(len(nonleaders), 1)
        self.assertEqual(nonleaders[0], {'leader': False})
        self.assertEqual(leaders[0]['round'], 1)
        self.assertEqual(len(provider.latest_calls), 1)
        with self.owner.engine.begin() as conn:
            self.assertEqual(execute(conn, "SELECT count(*) FROM wl_market.quotes").scalar_one(), 1)

    def test_ac_mkt_009b_07_expired_lease_drops_old_token_and_keeps_manual_round(self):
        """AC-MKT-009B-07: an expired lease fences the old runner and keeps the pending manual round."""
        veqt, _ = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),),),))
        store_a, store_b = self.new_store(), self.new_store()
        holder_a, holder_b = identity(), identity()
        acquired_a = store_a.acquire(holder_a, {'manual_min_seconds': 60, 'btc_interval_seconds': 300})
        self.assertEqual(acquired_a['token'], 1)
        runtime_engine = self.role_engine('runtime')
        with runtime_engine.begin() as conn:
            queued = conn.execute(text('SELECT wl_market.request_refresh_v1()')).scalar_one()
        self.assertEqual(queued['outcome'], 'queued')
        self.assertEqual(queued['round'], 1)
        started_a = store_a.begin(holder_a, acquired_a['token'])
        self.assertEqual((started_a['round'], started_a['kind']), (1, 'manual'))
        with self.owner.engine.begin() as conn:
            execute(conn, "UPDATE wl_market.runner SET lease_expires_at="
                    "pg_catalog.clock_timestamp() - interval '1 second' WHERE id=1")
        acquired_b = store_b.acquire(holder_b, {'manual_min_seconds': 60, 'btc_interval_seconds': 300})
        self.assertTrue(acquired_b['leader'])
        self.assertEqual(acquired_b['token'], acquired_a['token'] + 1)
        started_b = store_b.begin(holder_b, acquired_b['token'])
        self.assertEqual((started_b['round'], started_b['kind']), (1, 'manual'))
        quote_item = {
            'key': 'XTSE:VEQT', 'kind': 'security', 'mic': 'XTSE', 'symbol': 'VEQT',
            'outcome': 'quote', 'price': '41.27', 'currency': 'CAD',
            'as_of': '2026-11-06T20:45:00.000000Z', 'fetched_at': '2026-11-06T21:00:00.000000Z',
            'source': 'Synthetic fake', 'delay_class': 'delayed', 'evidence_sha256': None,
        }
        with self.assertRaises(MarketError) as caught:
            store_a.finish(holder_a, acquired_a['token'], 1, [quote_item])
        self.assertEqual(caught.exception.code, 'market_lease_lost')
        with self.owner.engine.begin() as conn:
            count = execute(conn, "SELECT count(*) FROM wl_market.quotes").scalar_one()
            runner = execute(conn, "SELECT manual_round, running_round, running_kind, token"
                             " FROM wl_market.runner WHERE id=1").mappings().one()
        self.assertEqual(count, 0)
        self.assertEqual((runner['manual_round'], runner['running_round'], runner['running_kind'],
                          runner['token']), (1, 1, 'manual', acquired_b['token']))
        finished = store_b.finish(holder_b, acquired_b['token'], 1, [])
        self.assertEqual(finished['quotes'], 0)
        with self.owner.engine.begin() as conn:
            cleared = execute(conn, "SELECT manual_round, completed_round FROM wl_market.runner"
                              " WHERE id=1").mappings().one()
        self.assertEqual((cleared['manual_round'], cleared['completed_round']), (None, 1))

    # helpers for report
    def client(self, name):
        return self.clients[name]

    def report(self, name, scope, currency):
        response = self.clients[name].get(f'/api/v2/analysis/{scope}?currency={currency}')
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def pg_tools(self):
        tools = self.path / ('tools-' + identity().replace('-', '')[:8])
        tools.mkdir()
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\nexec docker exec -i '
                               '-e PGHOST -e PGPORT -e PGDATABASE -e PGUSER -e PGPASSWORD -e PGSSLMODE '
                               '-e PGCLIENTENCODING ' + self.fixture['container'] + ' ' + name + ' "$@"\n')
            wrapper.chmod(0o700)
        return tools

    def fx_item(self, source='boc', base='USD', quote='CAD', rate='1.40',
                effective='2026-01-09', *, fetched='2026-01-09T22:00:00.000000Z',
                url='https://www.bankofcanada.ca/valet/observations/group/FX_RATES_DAILY/json',
                evidence='a' * 64):
        return {'source': source, 'status': 'fresh', 'source_url': url,
                'fetched_at': fetched, 'evidence_sha256': evidence,
                'rates': [{'base': base, 'quote': quote, 'rate': rate,
                           'effective_date': effective}]}

    def fx_failed(self, source='boc', reason='provider_error'):
        return {'source': source, 'status': 'failed', 'reason': reason}

    def acquire_fx_lease(self, store=None):
        store = store or self.new_store()
        holder = identity()
        acquired = store.acquire(holder, {'manual_min_seconds': 60, 'btc_interval_seconds': 300})
        self.assertTrue(acquired['leader'])
        return store, holder, acquired['token']

    def insert_fx_rate(self, source, base, quote, day, token, *, fetched=None,
                       url='https://example.invalid/fx', evidence='b' * 64, database=None):
        from kurafolio.persistence.context import execute
        with (self.owner if database is None else database).engine.begin() as conn:
            execute(conn, """
                INSERT INTO wl_market.fx_rates(source,base,quote,effective_date,rate,rate_token,
                    source_url,fetched_at,evidence_sha256,recorded_at)
                VALUES(:source,:base,:quote,:day,CAST(:token AS numeric),:token,:url,:fetched,
                    :evidence,pg_catalog.clock_timestamp())
            """, source=source, base=base, quote=quote, day=day, token=token, url=url,
                fetched=fetched or datetime(2026, 1, 9, 22, tzinfo=timezone.utc),
                evidence=evidence)

    def insert_fx_check(self, source, status, reason, checked, success=None, *, database=None):
        from kurafolio.persistence.context import execute
        with (self.owner if database is None else database).engine.begin() as conn:
            execute(conn, """
                INSERT INTO wl_market.fx_checks(source,status,reason,last_checked_at,last_success_at)
                VALUES(:source,:status,:reason,:checked,:success)
                ON CONFLICT(source) DO UPDATE SET status=EXCLUDED.status, reason=EXCLUDED.reason,
                    last_checked_at=EXCLUDED.last_checked_at, last_success_at=EXCLUDED.last_success_at
            """, source=source, status=status, reason=reason, checked=checked, success=success)

    def test_ac_mkt_009c_04_fx_store_rules_rls_and_record_function(self):
        """AC-MKT-009C-04/07: record_fx_v1 validates leases, pairs and payloads; first rate wins."""
        from sqlalchemy.exc import DBAPIError
        from kurafolio.persistence.context import execute
        store, holder, token = self.acquire_fx_lease()
        result = store.record_fx(holder, token, [self.fx_item(rate='1.40')])
        self.assertTrue(result['ok'])
        self.assertEqual(result['rates'], 1)
        self.assertEqual(store.fx_checks()['boc']['status'], 'fresh')
        self.assertEqual(store.fx_newest_dates()['boc'], date(2026, 1, 9))
        # The first stored value for a date stays; the check is still refreshed.
        result = store.record_fx(holder, token, [self.fx_item(rate='1.50')])
        self.assertEqual(result['rates'], 0)
        with self.owner.engine.begin() as conn:
            row = execute(conn, "SELECT rate, rate_token, source_url, evidence_sha256"
                          " FROM wl_market.fx_rates").one()
        self.assertEqual((row[0], row[1]), (Decimal('1.40'), '1.40'))
        # A failed item updates only the check and keeps earlier rates.
        result = store.record_fx(holder, token, [self.fx_failed('boc', 'provider_error')])
        self.assertTrue(result['ok'])
        self.assertEqual(store.fx_checks()['boc']['status'], 'failed')
        self.assertEqual(store.fx_checks()['boc']['reason'], 'provider_error')
        self.assertEqual(store.fx_newest_dates()['boc'], date(2026, 1, 9))
        with self.owner.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_rates').scalar_one(), 1)
        # A second successful item stores digits and reports fresh again.
        result = store.record_fx(holder, token, [
            self.fx_item('ecb', 'EUR', 'USD', '1.08', '2026-01-09',
                         url='https://api.frankfurter.dev/v2/rates'),
            self.fx_item('cbc', 'USD', 'TWD', '32', '2026-01-09',
                         url='https://www.cbc.gov.tw/tw/mp-1.html'),
        ])
        self.assertEqual(result['rates'], 2)
        self.assertEqual(store.fx_checks()['boc']['status'], 'failed')
        self.assertEqual(store.fx_checks()['ecb']['status'], 'fresh')
        self.assertEqual(store.fx_checks()['cbc']['status'], 'fresh')
        self.assertEqual(set(store.fx_checks()), {'boc', 'ecb', 'cbc'})
        # Stale token/lease writes nothing.
        with self.assertRaises(MarketError) as caught:
            store.record_fx(holder, token + 1, [self.fx_item('ecb', 'EUR', 'GBP', '0.84',
                                                             '2026-01-10')])
        self.assertEqual(caught.exception.code, 'market_lease_lost')
        for bad in (
            [],
            [self.fx_item(), self.fx_item(), self.fx_item(), self.fx_item()],
            [{**self.fx_item(), 'extra': 1}],
            [self.fx_item(quote='EUR')],
            [self.fx_item(source='cbc', base='EUR', quote='TWD', rate='32')],
            [self.fx_item(source='ecb', base='USD', quote='EUR', rate='1.08')],
            [self.fx_item(rate='0')],
            [self.fx_item(rate='-1')],
            [self.fx_item(rate='NaN')],
            [{**self.fx_item(), 'rates': []}],
            [{**self.fx_item(), 'rates': [
                {'base': 'USD', 'quote': 'CAD', 'rate': '1.4',
                 'effective_date': '2026-01-09'} for _ in range(201)]}],
            [{**self.fx_item(), 'source_url': 'x' * 1025}],
            [{**self.fx_failed(), 'reason': 'BAD'}],
            [{**self.fx_failed(), 'extra': 1}],
            [dict(self.fx_item(), source_url='x' * 1000) | {'padding': 'x' * 262000}],
        ):
            with self.subTest(bad=str(bad)[:80]):
                with self.assertRaises(MarketError) as caught:
                    store.record_fx(holder, token, bad)
                self.assertEqual(caught.exception.code, 'invalid_results')
        # Direct writes are refused for both read-only roles; runtime cannot execute record_fx_v1.
        for role in ('runtime', 'market'):
            engine = self.role_engine(role)
            with engine.begin() as conn:
                self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_rates').scalar_one(), 3)
                self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_checks').scalar_one(), 3)
            for statement in (
                "INSERT INTO wl_market.fx_rates(source,base,quote,effective_date,rate,rate_token,"
                "source_url,fetched_at,evidence_sha256,recorded_at) VALUES("
                "'boc','USD','CAD','2026-01-08',1.2,'1.2','https://x',now(),'" + 'c' * 64 + "',now())",
                "UPDATE wl_market.fx_rates SET rate=2",
                "DELETE FROM wl_market.fx_rates",
                "INSERT INTO wl_market.fx_checks(source,status,reason,last_checked_at,last_success_at)"
                " VALUES('boc','fresh',NULL,now(),now())",
                "UPDATE wl_market.fx_checks SET status='failed'",
                "DELETE FROM wl_market.fx_checks",
            ):
                with self.assertRaises(DBAPIError) as error, engine.begin() as conn:
                    execute(conn, statement)
                self.assertEqual(error.exception.orig.sqlstate, '42501')
        runtime_engine = self.role_engine('runtime')
        with self.assertRaises(DBAPIError) as error, runtime_engine.begin() as conn:
            execute(conn, "SELECT wl_market.record_fx_v1(NULL,NULL,NULL)")
        self.assertEqual(error.exception.orig.sqlstate, '42501')
        with self.owner.engine.begin() as conn:
            rls = execute(conn, """SELECT relname, relrowsecurity, relforcerowsecurity
                FROM pg_catalog.pg_class WHERE relnamespace='wl_market'::regnamespace
                  AND relname IN ('fx_rates','fx_checks') ORDER BY relname""").all()
            self.assertEqual(rls, [('fx_checks', True, True), ('fx_rates', True, True)])
            policies = execute(conn, """SELECT tablename, policyname FROM pg_catalog.pg_policies
                WHERE schemaname='wl_market' AND tablename IN ('fx_rates','fx_checks')
                ORDER BY tablename, policyname""").all()
        self.assertEqual(policies, [('fx_checks', 'market_read'), ('fx_checks', 'operator_scope'),
                                    ('fx_rates', 'market_read'), ('fx_rates', 'operator_scope')])

    def test_ac_mkt_009c_04_record_fx_locks_runner_against_takeover(self):
        """AC-MKT-009C-04: an uncommitted record_fx_v1 holds the runner row lock."""
        import time
        import psycopg
        from kurafolio.persistence.context import execute
        store, holder, token = self.acquire_fx_lease()
        with self.owner.engine.begin() as conn:
            execute(conn, "UPDATE wl_market.runner SET lease_expires_at = "
                          "pg_catalog.clock_timestamp() + interval '1 second' WHERE id=1")
        connection = psycopg.connect(self.market_config.conninfo, autocommit=False)
        self.addCleanup(connection.close)
        value = connection.execute(
            "SELECT wl_market.record_fx_v1(CAST(%s AS uuid), %s, CAST(%s AS jsonb))",
            (str(holder), int(token), json.dumps([self.fx_item(rate='1.41')])),
        ).fetchone()[0]
        self.assertEqual(value, {'ok': True, 'rates': 1, 'checks': 1})
        time.sleep(1.2)
        second_holder = identity()
        second_store = self.new_store()
        acquired = {}
        finished = threading.Event()
        def takeover():
            acquired.update(second_store.acquire(
                second_holder, {'manual_min_seconds': 60, 'btc_interval_seconds': 300}))
            finished.set()
        thread = threading.Thread(target=takeover)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.assertFalse(finished.wait(0.25),
                         'takeover finished while record_fx_v1 was uncommitted')
        connection.commit()
        self.assertTrue(finished.wait(5))
        thread.join(timeout=5)
        self.assertTrue(acquired.get('leader'))
        self.assertEqual(acquired['token'], token + 1)
        with self.owner.engine.begin() as conn:
            self.assertEqual(execute(conn,
                "SELECT count(*) FROM wl_market.fx_rates WHERE source='boc'").scalar_one(), 1)

    def test_ac_mkt_009c_04_inventory_detects_changed_wl_market_function_body(self):
        """AC-MKT-009C-04: inventory compares full bodies for record_fx_v1 and siblings."""
        from kurafolio.persistence import fx_migration
        from kurafolio.persistence.errors import PersistenceError
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        with self.owner.engine.begin() as conn:
            self.assertEqual(fx_migration.verify_inventory(conn, **roles),
                             {'schema_revision': '0012_market_fx', 'functions': 71})
        statements = {
            'record_fx_v1': """
                CREATE OR REPLACE FUNCTION wl_market.record_fx_v1(
                    p_holder pg_catalog.uuid, p_token pg_catalog.int8,
                    p_results pg_catalog.jsonb) RETURNS pg_catalog.jsonb
                LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $x$
                BEGIN RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results'); END
                $x$
            """,
            'release_lease_v1': """
                CREATE OR REPLACE FUNCTION wl_market.release_lease_v1(
                    p_holder pg_catalog.uuid, p_token pg_catalog.int8) RETURNS pg_catalog.jsonb
                LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $x$
                BEGIN RETURN pg_catalog.jsonb_build_object('released',false); END
                $x$
            """,
        }
        for name, statement in statements.items():
            with self.subTest(function=name):
                with self.owner.engine.connect() as conn:
                    transaction = conn.begin()
                    try:
                        conn.exec_driver_sql(statement)
                        with self.assertRaises(PersistenceError) as caught:
                            fx_migration.verify_inventory(conn, **roles)
                        self.assertEqual(caught.exception.code, 'migration_target_invalid')
                    finally:
                        transaction.rollback()
        with self.owner.engine.begin() as conn:
            self.assertEqual(fx_migration.verify_inventory(conn, **roles),
                             {'schema_revision': '0012_market_fx', 'functions': 71})

    def test_ac_mkt_009c_04_fx_reader_window_saturday_and_newest(self):
        """AC-MKT-009C-04: stored reader returns newest usable rate <= day, 10-day window only."""
        from kurafolio.market.store import MarketReader
        self.insert_fx_rate('boc', 'USD', 'CAD', date(2026, 1, 8), '1.30')
        self.insert_fx_rate('boc', 'USD', 'CAD', date(2026, 1, 9), '1.40')
        self.insert_fx_rate('boc', 'USD', 'CAD', date(2026, 1, 12), '1.50')
        self.insert_fx_rate('cbc', 'USD', 'TWD', date(2026, 1, 9), '32')
        self.insert_fx_rate('ecb', 'EUR', 'USD', date(2026, 1, 10), '1.08')
        self.insert_fx_rate('boc', 'AUD', 'CAD', date(2026, 1, 9), '0.90')
        self.insert_fx_check('cbc', 'failed', 'provider_error',
                             datetime(2026, 1, 10, 10, 30, tzinfo=timezone.utc))
        reader = MarketReader()
        with self.runtime.engine.begin() as conn:
            fx = reader.fx(conn, date(2026, 1, 10))
        self.assertEqual({(r.source, r.base, r.quote): (r.rate, r.effective_date, format(r.rate, 'f'))
                          for r in fx.rates},
                         {('boc', 'USD', 'CAD'): (Decimal('1.40'), date(2026, 1, 9), '1.40'),
                          ('boc', 'AUD', 'CAD'): (Decimal('0.90'), date(2026, 1, 9), '0.90'),
                          ('cbc', 'USD', 'TWD'): (Decimal('32'), date(2026, 1, 9), '32'),
                          ('ecb', 'EUR', 'USD'): (Decimal('1.08'), date(2026, 1, 10), '1.08')})
        self.assertEqual(fx.checks['cbc']['reason'], 'provider_error')
        with self.runtime.engine.begin() as conn:
            ten = reader.fx(conn, date(2026, 1, 19))
        # 2026-01-09 is exactly 10 days before 2026-01-19 and is usable; 01-08 is 11 days old.
        self.assertIn(('boc', 'AUD', 'CAD', date(2026, 1, 9)),
                      {(r.source, r.base, r.quote, r.effective_date) for r in ten.rates})
        self.assertIn(('boc', 'USD', 'CAD', date(2026, 1, 12)),
                      {(r.source, r.base, r.quote, r.effective_date) for r in ten.rates})
        with self.runtime.engine.begin() as conn:
            old = reader.fx(conn, date(2026, 1, 20))
        self.assertNotIn(('boc', 'AUD', 'CAD', date(2026, 1, 9)),
                         {(r.source, r.base, r.quote, r.effective_date) for r in old.rates})
        self.assertIn(('boc', 'USD', 'CAD', date(2026, 1, 12)),
                      {(r.source, r.base, r.quote, r.effective_date) for r in old.rates})
        self.assertNotIn('cbc', {r.source for r in old.rates})

    def test_ac_mkt_009c_04_migration_0011_to_0012_faults_and_restore(self):
        """AC-MKT-009C-04/07: transactional 0011->0012 migration, faults, inventory and backup."""
        from psycopg import connect, sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.persistence import fx_migration, fx_schema, ingestion_restore, streams_migration
        from kurafolio.persistence.context import execute
        data = self.provision_database(fx=False)
        owner = data['owner']
        self.addCleanup(owner.close)
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        with owner.engine.begin() as conn:
            execute(conn, "INSERT INTO wl_ingestion.instance_state VALUES"
                          "(1,convert_to('[]','UTF8'),encode(sha256(convert_to('[]','UTF8')),'hex'),"
                          "repeat('a',64),false)")
            execute(conn, "UPDATE wl_ingestion.instance_state SET ready=true WHERE id=1")
        arguments = (owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                     roles['market_role'], data['key_digest'], data['catalog'])
        points = [name for name, _ in fx_schema.phases(
            roles['runtime_role'], roles['market_role'], self.fixture['migration_role'])]
        points += ['after_grants', 'before_commit']
        for point in points:
            with self.subTest(fault=point):
                def fault(name, expected=point):
                    if name == expected:
                        raise RuntimeError('synthetic fx fault')
                with self.assertRaisesRegex(RuntimeError, 'synthetic fx fault'):
                    fx_migration.migrate_market_fx(*arguments, fault=fault)
                with owner.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                                     '0011_competing_streams')
                    self.assertEqual(execute(conn, """
                        SELECT pg_catalog.to_regclass('wl_market.fx_rates') IS NULL,
                               pg_catalog.to_regclass('wl_market.fx_checks') IS NULL,
                               pg_catalog.to_regprocedure('wl_market.record_fx_v1(uuid,bigint,jsonb)') IS NULL
                    """).one(), (True, True, True))
                    self.assertEqual(streams_migration.verify_inventory(conn, **roles),
                                     {'schema_revision': '0011_competing_streams', 'functions': 71})
        # A 0011 predecessor backup still restores under the new code.
        target = 'wl_fx_restore_' + identity().replace('-', '')[:10]
        with connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(target), sql.Identifier(self.fixture['migration_role'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(sql.Identifier(target)))
        options = conninfo_to_dict(self.configs['migration'].conninfo)
        target_config = PostgresConfig(make_conninfo(**dict(options, dbname=target)), pool_size=1)
        backup = self.path / ('fx-backup-0011-' + identity().replace('-', '')[:8])
        backup.mkdir(mode=0o700)
        with patch.dict(os.environ, {'PATH': str(self.pg_tools()) + os.pathsep + os.environ['PATH']}):
            receipt = ingestion_restore.backup_ingestion(
                data['configs']['migration'], backup.resolve(), roles)['manifest_sha256']
            manifest = json.loads((backup / 'manifest.json').read_text())
            self.assertEqual({key: manifest[key] for key in ingestion_restore.PROFILE_0011},
                             ingestion_restore.PROFILE_0011)
            restored_before = ingestion_restore.restore_ingestion(
                target_config, backup.resolve(), receipt, roles)
        self.assertEqual(restored_before, {'schema_revision': '0011_competing_streams',
                                           'ready': False, 'quarantined': True})
        # Install 0012.
        result = fx_migration.migrate_market_fx(*arguments)
        self.assertEqual(result, {
            'schema_revision': '0012_market_fx', 'functions': 71,
            'refused_stages': 0, 'refused_accepted_inputs': 0, 'stale_plans': 0,
            'expired_plans': 0, 'validated_plans': 0, 'ready': True,
        })
        from kurafolio.persistence.context import Database
        runtime = Database(data['configs']['runtime'], schema_mode='ingestion')
        self.addCleanup(runtime.close)
        with owner.engine.begin() as conn:
            self.assertEqual(fx_migration.verify_inventory(conn, **roles),
                             {'schema_revision': '0012_market_fx', 'functions': 71})
        with runtime.engine.begin() as conn:
            self.assertEqual(fx_migration.verify_runtime_inventory(conn, **roles),
                             {'schema_revision': '0012_market_fx', 'functions': 71})
        second = fx_migration.migrate_market_fx(*arguments)
        self.assertEqual(second['schema_revision'], '0012_market_fx')
        self.assertEqual((second['refused_stages'], second['refused_accepted_inputs'],
                          second['stale_plans'], second['expired_plans'], second['validated_plans']),
                         (0, 0, 0, 0, 0))
        # Store rows in the new tables, then back up and restore 0012 keeping both tables.
        self.insert_fx_rate('boc', 'USD', 'CAD', date(2026, 1, 9), '1.40', database=owner)
        self.insert_fx_rate('cbc', 'USD', 'TWD', date(2026, 1, 9), '32', database=owner,
                            url='https://www.cbc.gov.tw/tw/mp-1.html')
        self.insert_fx_check('cbc', 'failed', 'provider_error',
                             datetime(2026, 1, 10, tzinfo=timezone.utc),
                             datetime(2026, 1, 9, 10, tzinfo=timezone.utc), database=owner)
        target12 = 'wl_fx_restore12_' + identity().replace('-', '')[:10]
        with connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(target12), sql.Identifier(self.fixture['migration_role'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC')
                         .format(sql.Identifier(target12)))
        target12_config = PostgresConfig(make_conninfo(**dict(options, dbname=target12)), pool_size=1)
        backup12 = self.path / ('fx-backup-0012-' + identity().replace('-', '')[:8])
        backup12.mkdir(mode=0o700)
        with patch.dict(os.environ, {'PATH': str(self.pg_tools()) + os.pathsep + os.environ['PATH']}):
            receipt12 = ingestion_restore.backup_ingestion(
                data['configs']['migration'], backup12.resolve(), roles)['manifest_sha256']
            manifest12 = json.loads((backup12 / 'manifest.json').read_text())
            self.assertEqual({key: manifest12[key] for key in ingestion_restore.PROFILE_0012},
                             ingestion_restore.PROFILE_0012)
            self.assertEqual(manifest12['relations']['wl_market.fx_rates']['rows'], '2')
            self.assertEqual(manifest12['relations']['wl_market.fx_checks']['rows'], '1')
            restored12 = ingestion_restore.restore_ingestion(
                target12_config, backup12.resolve(), receipt12, roles)
        self.assertEqual(restored12, {'schema_revision': '0012_market_fx',
                                      'ready': False, 'quarantined': True})
        from kurafolio.persistence.context import Database
        target12_db = Database(target12_config)
        self.addCleanup(target12_db.close)
        with target12_db.engine.begin() as conn:
            self.assertEqual(fx_migration.verify_inventory(conn, **roles, quarantined=True),
                             {'schema_revision': '0012_market_fx', 'functions': 71})
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_rates').scalar_one(), 2)
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_market.fx_checks').scalar_one(), 1)
    def test_ac_mkt_009b_migration_0008_to_0009_and_faults(self):
        """AC-MKT-009B-01/07/08: transactional 0008→0009 migration, inventory and fault rollback."""
        from kurafolio.persistence import ingestion_migration, market_migration, validator_migration
        data = self.provision_database(with_market=False)
        owner = data['owner']
        self.addCleanup(owner.close)
        fixture = self.fixture
        roles = dict(runtime_role=fixture['runtime_role'], gateway_role=fixture['identity_role'],
                     worker_role=self.worker_role)
        arguments = (fixture['runtime_role'], fixture['identity_role'], self.worker_role,
                     self.market_role, data['key_digest'], data['catalog'])
        points = ('after_schema', 'after_tables', 'after_guards', 'after_functions',
                  'after_policies', 'after_grants', 'before_commit')
        for point in points:
            with self.subTest(point=point):
                def fault(name, expected=point):
                    if name == expected:
                        raise RuntimeError('synthetic fault')
                with self.assertRaisesRegex(RuntimeError, 'synthetic fault'):
                    market_migration.migrate_market(owner, *arguments, fault=fault)
                with owner.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version')
                                     .scalars().all(), ['0008_bounded_validators'])
                    validator_migration.verify_inventory(conn, **roles)
        result = market_migration.migrate_market(owner, *arguments)
        self.assertEqual((result['schema_revision'], result['functions']),
                         ('0009_market_prices', 71))
        self.assertIs(result['ready'], True)
        self.assertEqual(market_migration.migrate_market(owner, *arguments), result)
        with owner.engine.begin() as conn:
            self.assertEqual(market_migration.verify_inventory(
                conn, **roles, market_role=self.market_role),
                {'schema_revision': '0009_market_prices', 'functions': 71})
        runtime_engine = self.role_engine('runtime', data['configs'])
        with runtime_engine.begin() as conn:
            checked = market_migration.verify_runtime_inventory(
                conn, runtime_role=fixture['runtime_role'], gateway_role=fixture['identity_role'],
                worker_role=self.worker_role, market_role=self.market_role)
        self.assertEqual(checked, {'schema_revision': '0009_market_prices', 'functions': 71})
        for grant, revoke in (
            (f'GRANT INSERT ON wl_market.quotes TO "{fixture["runtime_role"]}"',
             f'REVOKE INSERT ON wl_market.quotes FROM "{fixture["runtime_role"]}"'),
            (f'GRANT SELECT ON wl_market.quotes TO "{self.worker_role}"',
             f'REVOKE SELECT ON wl_market.quotes FROM "{self.worker_role}"'),
            (f'GRANT USAGE ON SCHEMA wl_ingestion TO "{self.market_role}"',
             f'REVOKE USAGE ON SCHEMA wl_ingestion FROM "{self.market_role}"'),
        ):
            with self.subTest(grant=grant):
                with owner.engine.begin() as conn:
                    execute(conn, grant)
                try:
                    with owner.engine.begin() as conn, self.assertRaises(PersistenceError) as caught:
                        market_migration.verify_inventory(conn, **roles, market_role=self.market_role)
                    self.assertEqual(caught.exception.code, 'migration_target_invalid')
                    with runtime_engine.begin() as conn, self.assertRaises(PersistenceError) as caught:
                        market_migration.verify_runtime_inventory(
                            conn, runtime_role=fixture['runtime_role'],
                            gateway_role=fixture['identity_role'], worker_role=self.worker_role,
                            market_role=self.market_role)
                    self.assertEqual(caught.exception.code, 'migration_target_invalid')
                finally:
                    with owner.engine.begin() as conn:
                        execute(conn, revoke)

    def test_ac_mkt_009b_07_rls_and_privileges(self):
        """AC-MKT-009B-07: public reads, function-only writes and no cross-schema access."""
        self.insert_quote('XTSE:VEQT', 'security', 'XTSE', 'VEQT', Decimal('41.27'), 'CAD',
                          ORACLE_AS_OF, ORACLE_FETCHED_AT)
        runtime = self.role_engine('runtime')
        market = self.role_engine('market')
        gateway = self.role_engine('gateway')
        worker = self.role_engine('worker')
        with runtime.begin() as conn:
            self.assertEqual(conn.execute(text('SELECT count(*) FROM wl_market.quotes')).scalar_one(), 1)
        with market.begin() as conn:
            self.assertEqual(conn.execute(text('SELECT count(*) FROM wl_market.quotes')).scalar_one(), 1)
        for statement in (
            "INSERT INTO wl_market.quotes VALUES('XTSE:X','security','XTSE','X',1,'1','CAD',now(),now(),"
            "'synthetic','delayed',NULL,1,now())",
            "UPDATE wl_market.quotes SET price=price",
            "DELETE FROM wl_market.quotes",
        ):
            with self.subTest(statement=statement), self.assertRaises(DBAPIError) as error, \
                    runtime.begin() as conn:
                conn.execute(text(statement))
            self.assertEqual(error.exception.orig.sqlstate, '42501')
        with self.assertRaises(DBAPIError) as error, runtime.begin() as conn:
            conn.execute(text('SELECT wl_market.acquire_lease_v1(NULL, 60, CAST(:settings AS jsonb))'),
                         {'settings': '{"manual_min_seconds":60,"btc_interval_seconds":300}'})
        self.assertEqual(error.exception.orig.sqlstate, '42501')
        for table in ('wl_ingestion.roots', 'wl_identity.users', 'wl_pg.accounts'):
            with self.subTest(table=table), self.assertRaises(DBAPIError) as error, market.begin() as conn:
                conn.execute(text('SELECT * FROM ' + table))
            self.assertEqual(error.exception.orig.sqlstate, '42501')
        for engine in (gateway, worker):
            with self.assertRaises(DBAPIError) as error, engine.begin() as conn:
                conn.execute(text('SELECT * FROM wl_market.quotes'))
            self.assertEqual(error.exception.orig.sqlstate, '42501')

    def test_ac_mkt_009b_01_02_needed_listings_parity(self):
        """AC-MKT-009B-01/02: the SQL holdings walk matches held_listings across three portfolios."""
        veqt, vti = self.instruments()
        funding = replace(pure.BROKER, id='funding', role='funding')
        broker2 = replace(pure.BROKER, id='broker2')
        bad = replace(pure.A, id='bad', ticker='BAD TICKER', mic='XTSE', currency='CAD')
        tab = replace(pure.A, id='tab', ticker='\tTABB', mic='XTSE', currency='CAD')
        groups = {
            'U': (pure.head((self.position('funding-veqt', veqt, '100', '4100', '3000',
                                           account=funding),), funding, 'complete'),),
            'V': (pure.head((self.position('v-eqt', veqt, '100', '4100', '3000'),),
                            pure.BROKER, 'complete'),
                  pure.head((replace(self.position('v-vti', vti, '10', '2800', '2000'), account=broker2),),
                            broker2, 'complete')),
            'W': (pure.head((self.position('bad', bad, '1', '10', '10'),
                             self.position('tab', tab, '1', '10', '10')), pure.BROKER, 'complete'),),
        }
        scopes = {
            'V': [{'tag': 'all', 'category': None, 'instrument_ids': []},
                  {'tag': 'category', 'category': 'CASH', 'instrument_ids': []}],
            'W': [{'tag': 'all', 'category': None, 'instrument_ids': []}],
            'U': [{'tag': 'all', 'category': None, 'instrument_ids': []}],
        }
        for name, holdings in groups.items():
            with self.subTest(portfolio=name):
                with self.owner.engine.begin() as conn:
                    self.entities[name] = self._seed_scoped(
                        conn, self.contexts[name], holdings, scopes[name],
                        pure.purchases() if name == 'W' else ())
        with self.owner.engine.begin() as conn:
            member = self._first_plan_member(conn, self.contexts['V'])
            self._seed_superseding_plan(conn, self.contexts['V'], self.entities['V'],
                                        'broker2', 'vti', member_id=member)
            self._insert_malformed_plan(conn)
        expected = set()
        btc = False
        for name, context in self.contexts.items():
            with self.runtime.transaction(context, readonly=True) as unit:
                state = read_accepted_state(unit.connection, context)
                held = held_listings(state)
            expected.update((listing.mic, listing.symbol) for listing in held.securities)
            btc = btc or held.btc
        needed = self.new_store().needed()
        securities = {(item['mic'], item['symbol']) for item in needed if item['kind'] == 'security'}
        self.assertEqual(securities, expected)
        self.assertTrue(btc)
        self.assertIn({'kind': 'crypto', 'mic': None, 'symbol': 'BTC'}, needed)
        # U's funding account contributed nothing; V's category CASH head skipped VTI.
        self.assertIn(('XTSE', 'VEQT'), securities)
        self.assertIn(('XTSE', 'TABB'), securities)
        self.assertNotIn(('ARCX', 'VTI'), securities)
        self.assertNotIn(('XTSE', 'BAD TICKER'), securities)
        with self.owner.engine.begin() as conn:
            self.assertEqual(execute(conn, "SELECT count(*) FROM wl_ingestion.accepted_plans"
                                     " WHERE tenant_id=:t AND portfolio_id=:p",
                                     **{'t': self.contexts['V'].tenant_id,
                                        'p': self.contexts['V'].portfolio_id}).scalar_one(), 2)

    def _seed_scoped(self, conn, context, holdings, scopes, activities=()):
        return self._seed_copy(conn, context, holdings, activities, scopes)

    def _seed_copy(self, conn, context, holdings, activities, scopes):
        from copy import deepcopy
        from kurafolio.ingestion.codec import digest, encode
        from tests import test_projection_accepted_postgres as accepted_fixture
        ORACLE = accepted_fixture.ORACLE
        identity = accepted_fixture.identity
        pure = accepted_fixture.pure
        scope = {'tenant_id': context.tenant_id, 'portfolio_id': context.portfolio_id}
        def insert(table, values):
            parameters = {**scope, **values}
            execute(conn, 'INSERT INTO ' + table + '(' + ','.join(parameters) + ') VALUES(' +
                    ','.join(':' + name for name in parameters) + ')', **parameters)
        insert('wl_ingestion.roots', {'accepted_generation': 0, 'mapping_generation': 0, 'control_generation': 0})
        accounts, instruments = {}, {}
        all_heads = tuple(holdings)
        for head in all_heads:
            accounts[head.account.id] = head.account
            for position in head.positions:
                accounts[position.account.id] = position.account
                instruments[position.instrument.id] = position.instrument
        for activity in activities:
            accounts[activity.source_account.id] = activity.source_account
            for leg in activity.legs:
                accounts[leg.account.id] = leg.account
                instruments[leg.instrument.id] = leg.instrument
        entity_ids = {('account', name): identity() for name in accounts}
        entity_ids.update({('instrument', name): identity() for name in instruments})
        versions = {}
        for name, account in accounts.items():
            body = {'role': account.role, 'category': account.category, 'label': account.label}
            version = versions[('account', name)] = digest(body)
            insert('wl_pg.accounts', {'id': entity_ids[('account', name)], 'version': version,
                'body': encode(body).decode(), **body})
        for name, instrument in instruments.items():
            body = {field: getattr(instrument, field) for field in
                    ('kind', 'currency', 'ticker', 'mic', 'symbol', 'network', 'settlement_identity')}
            version = versions[('instrument', name)] = digest(body)
            insert('wl_pg.instruments', {'id': entity_ids[('instrument', name)], 'version': version,
                'body': encode(body).decode(), **body, 'identifiers': '[]'})
        locals_ = {key: str(index) for index, key in enumerate(entity_ids)}
        member, input_id, plan_id, receipt_id, preview_id = (identity() for _ in range(5))
        plan = deepcopy(ORACLE['plan-first-use.json'])
        plan.update(tenant_id=context.tenant_id, portfolio_id=context.portfolio_id,
                    mappings=[{'member_id': member, 'entity_kind': kind, 'local_id': locals_[(kind, name)],
                        'target': {'mode': 'existing', 'id': entity_ids[(kind, name)], 'version': versions[(kind, name)]}}
                        for kind, name in entity_ids], facts=[])
        documents = []
        def add(collection, typed, *, parent=None):
            revision = identity()
            typed = deepcopy(typed)
            typed['local_id'] = str(sum(item[0] == collection for item in documents))
            plan['facts'].append({'member_id': member, 'accepted_revision_id': revision, 'action': 'append',
                'collection': collection, 'local_id': typed['local_id'], 'economic_group_id': None,
                'financial_digest': digest(typed), 'parent_revision_id': parent})
            documents.append((collection, typed, revision, parent))
            return typed['local_id'], revision
        snapshot_heads = []
        position_template = ORACLE['snapshot-t1-minimal.json']['records'][0]
        coverage_template = ORACLE['snapshot-t1-minimal.json']['coverage'][0]
        snapshot_template = ORACLE['snapshot-t1-minimal.json']['snapshots'][0]
        for index, head in enumerate(all_heads):
            local_positions, coverage_locals = [], []
            for item in head.positions:
                typed = deepcopy(position_template)
                typed.update(source_account_local_id=locals_[('account', item.account.id)],
                    asset_local_id=locals_[('instrument', item.instrument.id)], quantity=str(item.quantity),
                    market_value=accepted_fixture.money_doc(item.market_value),
                    cost_native=accepted_fixture.money_doc(item.cost_native),
                    cost_cad=accepted_fixture.money_doc(item.cost_cad), as_of=item.observed_at,
                    support={'classification': 'supported_shape', 'reasons': []})
                local, _ = add('records', typed)
                local_positions.append(local)
            coverage = deepcopy(coverage_template)
            coverage.update(account_local_id=locals_[('account', head.account.id)], kind='holdings',
                            status=head.coverage_status)
            coverage_local, _ = add('coverage', coverage)
            coverage_locals.append(coverage_local)
            snapshot = deepcopy(snapshot_template)
            snapshot.update(account_local_ids=[locals_[('account', head.account.id)]],
                            as_of=head.observed_at, position_local_ids=local_positions,
                            coverage_local_ids=coverage_locals)
            _, revision = add('snapshots', snapshot)
            snapshot_heads.append((head, revision, scopes[index]))
        activity_revisions = []
        for activity in activities:
            typed = deepcopy(ORACLE['minimal-native.json']['records'][0])
            typed.update(source_account_local_id=locals_[('account', activity.source_account.id)],
                kind=activity.kind, status=activity.status, event_time=activity.occurred_at,
                legs=[{'account_local_id': locals_[('account', leg.account.id)],
                       'asset_local_id': locals_[('instrument', leg.instrument.id)],
                       'quantity': str(leg.quantity), 'role': leg.role} for leg in activity.legs],
                acquisition_cost=accepted_fixture.money_doc(activity.acquisition_cost), fees=None,
                support={'classification': 'supported_shape', 'reasons': []})
            _, revision = add('records', typed)
            group = identity()
            plan['facts'][-1]['economic_group_id'] = group
            activity_revisions.append((activity, group, revision))
        evidence = deepcopy(ORACLE['minimal-native.json'])
        evidence.update(records=[typed for collection, typed, _, _ in documents if collection == 'records'],
                        coverage=[typed for collection, typed, _, _ in documents if collection == 'coverage'],
                        snapshots=[typed for collection, typed, _, _ in documents if collection == 'snapshots'])
        insert('wl_ingestion.accepted_inputs', {'id': input_id, 'codec': 'minimal-evidence-v1',
            'canonical_bytes': encode(evidence), 'digest': digest(evidence), 'raw_digest': '1' * 64,
            'discovery_digest': '2' * 64, 'installation_id': self.installation, 'created_at': pure.NOW})
        insert('wl_ingestion.accepted_plans', {'id': plan_id, 'preview_id': preview_id,
            'codec': 'acceptance-plan-v1', 'canonical_bytes': encode(plan), 'digest': digest(plan),
            'receipt_id': receipt_id, 'created_at': pure.NOW})
        realm = execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state WHERE id=1').mappings().one()
        insert('wl_ingestion.receipts', {'id': receipt_id, **realm, 'operation_id': identity(),
            'operation_kind': 'ACCEPT', 'request_digest': '3' * 64, 'preview_id': preview_id,
            'accepted_plan_id': plan_id, 'plan_digest': digest(plan), 'result_bytes': encode({}), 'created_at': pure.NOW})
        for (kind, name), value in entity_ids.items():
            insert('wl_ingestion.mappings', {'id': identity(), 'revision': 1,
                'connection_id': identity(), 'source_key': digest({'key': name, 'kind': kind}),
                'entity_kind': kind, 'evidence_digest': '5' * 64, 'plan_id': plan_id,
                kind + '_id': value, kind + '_version': versions[(kind, name)]})
        for collection, typed, revision, parent in documents:
            insert('wl_ingestion.source_revisions', {'id': revision, 'source_key': digest({'revision': revision}),
                'source_revision': 'r1', 'financial_digest': digest(typed), 'source_change': 'original',
                'accepted_change': 'original', 'parent_id': parent, 'input_id': input_id, 'collection': collection,
                'local_id': typed['local_id'], 'typed_bytes': encode(typed), 'typed_digest': digest(typed),
                'created_at': pure.NOW})
            insert('wl_ingestion.lineage', {'source_revision_id': revision, 'raw_digest': '1' * 64,
                'installation_id': self.installation, 'evidence_digest': digest(typed), 'input_id': input_id,
                'collection': collection, 'local_id': typed['local_id'], 'source_claim_bytes': encode({})})
        for head, revision, canonical_scope in snapshot_heads:
            head_key = digest({'version': 1, **scope, 'account_id': entity_ids[('account', head.account.id)],
                               'record_kind': 'holdings', 'instrument_scope': canonical_scope})
            insert('wl_ingestion.snapshot_heads', {'key_digest': head_key,
                'account_id': entity_ids[('account', head.account.id)],
                'account_version': versions[('account', head.account.id)],
                'fact_kind': 'holdings', 'scope_bytes': encode(canonical_scope),
                'latest_revision_id': revision, 'complete_base_revision_id': revision})
        for activity, group, revision in activity_revisions:
            insert('wl_ingestion.activity_heads', {'economic_group_id': group, 'revision_id': revision,
                                                   'active': activity.active})
        execute(conn, 'UPDATE wl_ingestion.roots SET accepted_generation=accepted_generation+1,'
                'mapping_generation=mapping_generation+1 '
                'WHERE tenant_id=:tenant_id AND portfolio_id=:portfolio_id', **scope)
        execute(conn, 'UPDATE wl_ingestion.roots SET accepted_generation=2 '
                'WHERE tenant_id=:tenant_id AND portfolio_id=:portfolio_id', **scope)
        return entity_ids

    def test_o1_acquire_settings_requires_both_bounded_keys(self):
        """O1: acquire_lease_v1 accepts only the manual and Bitcoin interval keys."""
        market = self.role_engine('market')
        holder = identity()
        bad = (
            '{"manual_min_seconds":60}',
            '{"manual_min_seconds":60,"btc_interval_seconds":300,"extra":1}',
            '{"manual_min_seconds":29,"btc_interval_seconds":300}',
            '{"manual_min_seconds":60,"btc_interval_seconds":59}',
            '{"manual_min_seconds":60,"btc_interval_seconds":300.5}',
        )
        for settings in bad:
            with self.subTest(settings=settings), market.begin() as conn:
                value = conn.execute(text(
                    "SELECT wl_market.acquire_lease_v1(CAST(:holder AS uuid), 60,"
                    " CAST(:settings AS jsonb))"),
                    {'holder': holder, 'settings': settings}).scalar_one()
            self.assertEqual(value, {'ok': False, 'code': 'invalid_config'})
        with market.begin() as conn:
            value = conn.execute(text(
                "SELECT wl_market.acquire_lease_v1(CAST(:holder AS uuid), 60,"
                " CAST(:settings AS jsonb))"),
                {'holder': holder,
                 'settings': '{"manual_min_seconds":60,"btc_interval_seconds":300}'}).scalar_one()
        self.assertEqual((value['leader'], value['token']), (True, 1))
        self.assertTrue(value['now'].endswith('Z'))

    def test_f2_needed_listings_scale_five_imports_of_200_positions(self):
        """F2: needed() handles five accepted imports of 200 positions within 5 s."""
        from time import monotonic
        with self.owner.engine.begin() as conn:
            self._seed_scale_imports(conn, self.contexts['U'])
        store = self.new_store()
        started = monotonic()
        needed = store.needed()
        elapsed = monotonic() - started
        self.assertLess(elapsed, 5.0)
        securities = {(item['mic'], item['symbol']) for item in needed
                      if item['kind'] == 'security'}
        self.assertEqual(securities, {('XTSE', f'S{index:03d}') for index in range(200)})

    def test_f1_failed_scheduled_round_is_abandoned_and_not_reused(self):
        """F1: a failed scheduled round is cleared and its number is not reused."""
        _, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('vti', vti, '10', '2800', '2000'),),),))

        class FailingStore:
            def __init__(self, inner):
                self.inner = inner
                self.fail_recent = False
                self.failed = False

            def __getattr__(self, name):
                return getattr(self.inner, name)

            def begin(self, holder, token):
                result = self.inner.begin(holder, token)
                if not self.failed:
                    self.fail_recent = True
                return result

            def recent_quotes(self, keys):
                if self.fail_recent:
                    self.fail_recent = False
                    self.failed = True
                    raise MarketError("schema_unsupported")
                return self.inner.recent_quotes(keys)

        inner = self.new_store()
        store = FailingStore(inner)
        provider = FakeQuoteProvider()
        runner, _ = self.runner(provider=provider, store=store)
        with self.assertLogs('kurafolio.market', level='WARNING') as captured:
            with self.assertRaises(MarketError) as raised:
                runner.tick()
        self.assertEqual(raised.exception.code, 'schema_unsupported')
        self.assertTrue(any('market refresh abandoned round=1 code=schema_unsupported' in line
                            for line in captured.output))
        with self.owner.engine.begin() as conn:
            row = execute(conn, "SELECT running_round,next_round,completed_round"
                           " FROM wl_market.runner WHERE id=1").mappings().one()
            self.assertEqual(execute(conn, "SELECT count(*) FROM wl_market.checks").scalar_one(), 0)
        self.assertEqual((row['running_round'], row['next_round'], row['completed_round']), (1, 2, 0))
        result = runner.tick()
        self.assertEqual((result['round'], result['kind']), (2, 'scheduled'))
        with self.owner.engine.begin() as conn:
            row = execute(conn, "SELECT running_round,manual_round,completed_round"
                           " FROM wl_market.runner WHERE id=1").mappings().one()
        self.assertEqual((row['running_round'], row['manual_round'], row['completed_round']),
                         (None, None, 2))

    def test_f1_failed_round_keeps_pending_manual_and_completes_same_round(self):
        """F1: a failed manual round completes under its original number; status stops running."""
        veqt, _ = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),),),))
        self.queue_manual()

        class FailingStore:
            def __init__(self, inner):
                self.inner = inner
                self.fail_needed = False
                self.failed = False

            def __getattr__(self, name):
                return getattr(self.inner, name)

            def begin(self, holder, token):
                result = self.inner.begin(holder, token)
                if not self.failed:
                    self.fail_needed = True
                return result

            def needed(self):
                if self.fail_needed:
                    self.fail_needed = False
                    self.failed = True
                    raise MarketError("schema_unsupported")
                return self.inner.needed()

        store = FailingStore(self.new_store())
        provider = FakeQuoteProvider()
        runner, _ = self.runner(provider=provider, store=store)
        with self.assertLogs('kurafolio.market', level='WARNING') as captured:
            with self.assertRaises(MarketError):
                runner.tick()
        self.assertTrue(any('market refresh abandoned round=1 code=schema_unsupported' in line
                            for line in captured.output))
        with self.owner.engine.begin() as conn:
            row = execute(conn, "SELECT running_round,running_kind,manual_round,next_round"
                           " FROM wl_market.runner WHERE id=1").mappings().one()
        self.assertEqual((row['running_round'], row['running_kind'], row['manual_round'],
                          row['next_round']), (1, 'manual', 1, 2))
        result = runner.tick()
        self.assertEqual((result['round'], result['kind']), (1, 'manual'))
        status = self.client('U').get('/api/v2/market/status').json()
        self.assertFalse(status['running'])
        self.assertEqual(status['completed_round'], '1')
        with self.owner.engine.begin() as conn:
            row = execute(conn, "SELECT running_round,manual_round,last_manual_round"
                           " FROM wl_market.runner WHERE id=1").mappings().one()
        self.assertEqual((row['running_round'], row['manual_round'], row['last_manual_round']),
                         (None, None, 1))

    def test_m3_bad_quote_source_is_unexpected_shape_for_one_listing(self):
        """m3: one invalid provider quote records unavailable/unexpected_shape only."""
        veqt, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),
                                        self.position('vti', vti, '10', '2800', '2000')),),))

        class BadSourceProvider(FakeQuoteProvider):
            def fetch_latest(self, listings):
                answer = super().fetch_latest(listings)
                bad = answer.get(NEW_YORK)
                if bad is not None:
                    object.__setattr__(bad, 'source', 'bad/source')
                return answer

        provider = BadSourceProvider()
        runner, _ = self.runner(provider=provider)
        with self.assertLogs('kurafolio.market', level='WARNING'):
            result = runner.tick()
        self.assertEqual(result['quotes'], 1)
        self.assertEqual(result['checks'], 2)
        with self.owner.engine.begin() as conn:
            quotes = execute(conn, "SELECT listing_key FROM wl_market.quotes"
                             " ORDER BY listing_key").scalars().all()
            checks = execute(conn, "SELECT listing_key,status,reason FROM wl_market.checks"
                             " ORDER BY listing_key").mappings().all()
        self.assertEqual(quotes, ['XTSE:VEQT'])
        self.assertEqual([(row['listing_key'], row['status'], row['reason']) for row in checks],
                         [('ARCX:VTI', 'unavailable', 'unexpected_shape'),
                          ('XTSE:VEQT', 'fresh', None)])

    def test_m2_verify_market_runtime_refuses_operator_and_bypassrls(self):
        """m2: refresh-market refuses the operator and a BYPASSRLS role."""
        from psycopg import connect, sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.persistence.fx_migration import verify_market_runtime
        with self.assertRaises(PersistenceError) as caught, self.owner.engine.begin() as conn:
            verify_market_runtime(conn)
        self.assertEqual(caught.exception.code, 'migration_role_required')
        role = 'synthetic_bypass_' + identity().replace('-', '')[:8]
        with connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL("CREATE ROLE {} LOGIN BYPASSRLS PASSWORD 'example-bypass-only'")
                         .format(sql.Identifier(role)))
        def drop_role():
            with connect(**self.admin, autocommit=True) as conn:
                conn.execute(sql.SQL('DROP ROLE IF EXISTS {}').format(sql.Identifier(role)))
        self.addCleanup(drop_role)
        options = dict(conninfo_to_dict(self.configs['runtime'].conninfo),
                       user=role, password='example-bypass-only')
        engine = _create_engine(options)
        self.addCleanup(engine.dispose)
        with self.assertRaises(PersistenceError) as caught, engine.begin() as conn:
            verify_market_runtime(conn)
        self.assertEqual(caught.exception.code, 'migration_role_required')

    def test_ac_mkt_009b_checks_shape_constraints(self):
        """Nits: checks kind and listing-key shape constraints reject mismatches."""
        with self.assertRaises(DBAPIError) as error, self.owner.engine.begin() as conn:
            execute(conn, "INSERT INTO wl_market.checks(listing_key,kind,mic,symbol,status,"
                    "reason,last_checked_at,stale_since,round) VALUES('XTSE:VEQT','other',"
                    "'XTSE','VEQT','unavailable','no_data',clock_timestamp(),NULL,1)")
        self.assertEqual(error.exception.orig.sqlstate, '23514')
        with self.assertRaises(DBAPIError) as error, self.owner.engine.begin() as conn:
            execute(conn, "INSERT INTO wl_market.checks(listing_key,kind,mic,symbol,status,"
                    "reason,last_checked_at,stale_since,round) VALUES('XTSE:OTHER','security',"
                    "'XTSE','VEQT','unavailable','no_data',clock_timestamp(),NULL,1)")
        self.assertEqual(error.exception.orig.sqlstate, '23514')
        with self.assertRaises(DBAPIError) as error, self.owner.engine.begin() as conn:
            execute(conn, "INSERT INTO wl_market.checks(listing_key,kind,mic,symbol,status,"
                    "reason,last_checked_at,stale_since,round) VALUES('CRYPTO:BTC-EUR','crypto',"
                    "NULL,'BTC','unavailable','no_data',clock_timestamp(),NULL,1)")
        self.assertEqual(error.exception.orig.sqlstate, '23514')

    def test_r1_needed_listings_without_database_temp_privilege(self):
        """R1: needed() works when a different admin owns the database and TEMP is gone."""
        from psycopg import connect, sql
        veqt, _ = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),),),))
        with connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('ALTER DATABASE {} OWNER TO postgres').format(
                sql.Identifier(self.dbname)))
            conn.execute(sql.SQL('REVOKE TEMPORARY ON DATABASE {} FROM PUBLIC, {}').format(
                sql.Identifier(self.dbname), sql.Identifier(self.fixture['migration_role'])))
        self.assertEqual(self.new_store().needed(),
                         [{'kind': 'security', 'mic': 'XTSE', 'symbol': 'VEQT'}])

    def test_r2_verify_market_runtime_raises_statement_timeout(self):
        """R2: verify_market_runtime sets a 30s local timeout for needed_listings_v1."""
        from kurafolio.persistence.fx_migration import verify_market_runtime
        with self.owner.engine.begin() as conn:
            execute(conn, """
                CREATE OR REPLACE FUNCTION wl_market.needed_listings_v1()
                RETURNS pg_catalog.jsonb LANGUAGE plpgsql SECURITY DEFINER
                SET search_path=pg_catalog,pg_temp AS $r2$
                BEGIN
                 PERFORM pg_catalog.pg_sleep(0.2);
                 RETURN '[]'::pg_catalog.jsonb;
                END
                $r2$;
            """)
            execute(conn, 'GRANT EXECUTE ON FUNCTION wl_market.needed_listings_v1() TO "'
                    + self.market_role + '"')
        market = self.role_engine('market')
        with market.begin() as conn:
            conn.execute(text("SET statement_timeout = '100ms'"))
            self.assertEqual(verify_market_runtime(conn),
                             {'schema_revision': '0012_market_fx', 'ready': True})

    def test_r3_abandoned_round_closed_when_nothing_is_due(self):
        """R3: a follower tick closes an abandoned round even when no listing is due."""
        _, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('vti', vti, '10', '2800', '2000'),),),))

        class FailingThenEmpty:
            def __init__(self, inner):
                self.inner = inner
                self.failed = False
                self.fail_recent = False
                self.empty = False

            def __getattr__(self, name):
                return getattr(self.inner, name)

            def needed(self):
                return [] if self.empty else self.inner.needed()

            def begin(self, holder, token):
                result = self.inner.begin(holder, token)
                if not self.failed:
                    self.fail_recent = True
                return result

            def recent_quotes(self, keys):
                if self.fail_recent:
                    self.fail_recent = False
                    self.failed = True
                    self.empty = True
                    raise MarketError("schema_unsupported")
                return self.inner.recent_quotes(keys)

        store = FailingThenEmpty(self.new_store())
        provider = FakeQuoteProvider()
        runner, _ = self.runner(provider=provider, store=store,
                                settings=RefreshSettings(poll_seconds=1))

        class StopAfterTwoWaits:
            def __init__(self):
                self.waits = 0
                self.stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                self.waits += 1
                if self.waits >= 2:
                    self.stopped = True
                return self.stopped

        with self.assertLogs('kurafolio.market', level='WARNING'):
            runner.run(StopAfterTwoWaits())
        with self.owner.engine.begin() as conn:
            row = execute(conn, "SELECT running_round,manual_round,completed_round"
                           " FROM wl_market.runner WHERE id=1").mappings().one()
            quotes = execute(conn, "SELECT count(*) FROM wl_market.quotes").scalar_one()
        self.assertEqual((row['running_round'], row['manual_round'],
                          row['completed_round'], quotes), (None, None, 2, 0))
        self.assertFalse(self.client('U').get('/api/v2/market/status').json()['running'])

    def test_n1_n2_decode_helper_contract_roles_and_tamper_rejection(self):
        """N1/N2: helper volatility matches convert_from; values, roles and inventory guard."""
        from kurafolio.persistence import fx_migration as scale_migration
        from kurafolio.persistence.errors import PersistenceError
        with self.owner.engine.begin() as conn:
            convert = execute(conn,
                "SELECT provolatile FROM pg_catalog.pg_proc WHERE proname='convert_from'"
            ).scalar_one()
            helper = execute(conn,
                "SELECT provolatile FROM pg_catalog.pg_proc WHERE proname='_decode_json_v1'"
            ).scalar_one()
            self.assertEqual((convert, helper), ('s', 's'))
            for value, expected in (
                (None, None),
                (b'\xff\xfe', None),
                (b'{not-json', None),
                (b'\x00', None),
                (b'{"a":1}', {'a': 1}),
            ):
                with self.subTest(value=value):
                    result = execute(conn,
                        "SELECT wl_market._decode_json_v1(CAST(:value AS pg_catalog.bytea))",
                        value=value).scalar_one()
                    self.assertEqual(result, expected)
        for role in ('runtime', 'market', 'gateway', 'worker'):
            with self.subTest(role=role):
                engine = self.role_engine(role)
                with self.assertRaises(DBAPIError) as error, engine.begin() as conn:
                    conn.execute(text(
                        "SELECT wl_market._decode_json_v1(CAST(:value AS pg_catalog.bytea))"),
                        {'value': b'{}'})
                self.assertEqual(error.exception.orig.sqlstate, '42501')
        roles = dict(runtime_role=self.fixture['runtime_role'],
                     gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        tampers = (
            'GRANT EXECUTE ON FUNCTION wl_market._decode_json_v1(pg_catalog.bytea) TO "'
            + self.market_role + '"',
            'GRANT EXECUTE ON FUNCTION wl_market._decode_json_v1(pg_catalog.bytea) TO PUBLIC',
            'ALTER FUNCTION wl_market._decode_json_v1(pg_catalog.bytea) SECURITY DEFINER',
            'ALTER FUNCTION wl_market._decode_json_v1(pg_catalog.bytea) IMMUTABLE',
            'ALTER FUNCTION wl_market._decode_json_v1(pg_catalog.bytea) RESET search_path',
            "CREATE FUNCTION wl_market._extra_v1() RETURNS integer LANGUAGE sql AS 'SELECT 1'",
        )
        for statement in tampers:
            with self.subTest(tamper=statement):
                with self.owner.engine.connect() as conn:
                    transaction = conn.begin()
                    try:
                        execute(conn, statement)
                        with self.assertRaises(PersistenceError) as caught:
                            scale_migration.verify_inventory(conn, **roles)
                        self.assertEqual(caught.exception.code, 'migration_target_invalid')
                    finally:
                        transaction.rollback()

    def _first_plan_member(self, conn, context):
        import json
        raw = execute(conn,
            'SELECT canonical_bytes FROM wl_ingestion.accepted_plans'
            ' WHERE tenant_id=:tenant_id AND portfolio_id=:portfolio_id'
            ' ORDER BY created_at,id LIMIT 1',
            tenant_id=context.tenant_id, portfolio_id=context.portfolio_id).scalar_one()
        plan = json.loads(bytes(raw))
        return next(fact['member_id'] for fact in plan['facts']
                    if fact.get('action') != 'duplicate')

    def _seed_superseding_plan(self, conn, context, entity_ids, account_key, instrument_key,
                               *, member_id=None):
        from copy import deepcopy
        from kurafolio.ingestion.codec import digest, encode
        from tests import test_projection_accepted_postgres as accepted_fixture
        ORACLE = accepted_fixture.ORACLE
        identity = accepted_fixture.identity
        scope = {'tenant_id': context.tenant_id, 'portfolio_id': context.portfolio_id}
        def insert(table, values):
            parameters = {**scope, **values}
            execute(conn, 'INSERT INTO ' + table + '(' + ','.join(parameters) + ') VALUES(' +
                    ','.join(':' + name for name in parameters) + ')', **parameters)
        account_id = entity_ids[('account', account_key)]
        instrument_id = entity_ids[('instrument', instrument_key)]
        account_version = execute(conn,
            'SELECT version FROM wl_pg.accounts WHERE tenant_id=:tenant_id'
            ' AND portfolio_id=:portfolio_id AND id=:id', id=account_id, **scope).scalar_one()
        instrument_version = execute(conn,
            'SELECT version FROM wl_pg.instruments WHERE tenant_id=:tenant_id'
            ' AND portfolio_id=:portfolio_id AND id=:id', id=instrument_id, **scope).scalar_one()
        later = pure.NOW + timedelta(minutes=1)
        member = identity() if member_id is None else member_id
        input_id, plan_id, receipt_id, preview_id = (identity() for _ in range(4))
        templates = ORACLE['snapshot-t1-minimal.json']
        position_typed = deepcopy(templates['records'][0])
        position_typed.update(local_id='0', source_account_local_id='0', asset_local_id='0',
                              quantity='50', as_of=pure.TIME,
                              market_value={'amount': '500', 'currency': 'CAD'},
                              cost_native={'amount': '400', 'currency': 'CAD'},
                              cost_cad={'amount': '400', 'currency': 'CAD'},
                              support={'classification': 'supported_shape', 'reasons': []})
        coverage_typed = deepcopy(templates['coverage'][0])
        coverage_typed.update(local_id='0', account_local_id='0', kind='holdings',
                              status='complete')
        snapshot_typed = deepcopy(templates['snapshots'][0])
        snapshot_typed.update(local_id='0', account_local_ids=['0'], as_of=pure.TIME,
                              position_local_ids=['0'], coverage_local_ids=['0'])
        position_revision, coverage_revision, snapshot_revision = (identity() for _ in range(3))
        documents = (('records', position_revision, position_typed),
                     ('coverage', coverage_revision, coverage_typed),
                     ('snapshots', snapshot_revision, snapshot_typed))
        plan = deepcopy(ORACLE['plan-first-use.json'])
        plan.update(tenant_id=context.tenant_id, portfolio_id=context.portfolio_id,
                    mappings=[
                        {'member_id': member, 'entity_kind': 'account', 'local_id': '0',
                         'target': {'mode': 'existing', 'id': account_id,
                                    'version': account_version}},
                        {'member_id': member, 'entity_kind': 'instrument', 'local_id': '0',
                         'target': {'mode': 'existing', 'id': instrument_id,
                                    'version': instrument_version}},
                    ], facts=[
                        {'member_id': member, 'accepted_revision_id': revision,
                         'action': 'append', 'collection': collection, 'local_id': '0',
                         'economic_group_id': None, 'financial_digest': digest(typed),
                         'parent_revision_id': None}
                        for collection, revision, typed in documents])
        evidence = deepcopy(ORACLE['minimal-native.json'])
        evidence.update(records=[position_typed], coverage=[coverage_typed],
                        snapshots=[snapshot_typed])
        insert('wl_ingestion.accepted_inputs', {
            'id': input_id, 'codec': 'minimal-evidence-v1',
            'canonical_bytes': encode(evidence), 'digest': digest(evidence),
            'raw_digest': '6' * 64, 'discovery_digest': '7' * 64,
            'installation_id': self.installation, 'created_at': later})
        insert('wl_ingestion.accepted_plans', {
            'id': plan_id, 'preview_id': preview_id, 'codec': 'acceptance-plan-v1',
            'canonical_bytes': encode(plan), 'digest': digest(plan),
            'receipt_id': receipt_id, 'created_at': later})
        realm = execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state'
                              ' WHERE id=1').mappings().one()
        insert('wl_ingestion.receipts', {
            'id': receipt_id, **realm, 'operation_id': identity(), 'operation_kind': 'ACCEPT',
            'request_digest': '8' * 64, 'preview_id': preview_id,
            'accepted_plan_id': plan_id, 'plan_digest': digest(plan),
            'result_bytes': encode({}), 'created_at': later})
        for collection, revision, typed in documents:
            insert('wl_ingestion.source_revisions', {
                'id': revision, 'source_key': digest({'revision': revision}),
                'source_revision': 'r2', 'financial_digest': digest(typed),
                'source_change': 'original', 'accepted_change': 'original',
                'parent_id': None, 'input_id': input_id, 'collection': collection,
                'local_id': '0', 'typed_bytes': encode(typed),
                'typed_digest': digest(typed), 'created_at': later})
            insert('wl_ingestion.lineage', {
                'source_revision_id': revision, 'raw_digest': '6' * 64,
                'installation_id': self.installation, 'evidence_digest': digest(typed),
                'input_id': input_id, 'collection': collection, 'local_id': '0',
                'source_claim_bytes': encode({})})
        execute(conn, 'UPDATE wl_ingestion.snapshot_heads SET latest_revision_id=:revision,'
                ' complete_base_revision_id=:revision WHERE tenant_id=:tenant_id'
                ' AND portfolio_id=:portfolio_id AND account_id=:account_id',
                revision=snapshot_revision, account_id=account_id, **scope)
        execute(conn, 'UPDATE wl_ingestion.roots SET accepted_generation=accepted_generation+1,'
                ' mapping_generation=mapping_generation+1 WHERE tenant_id=:tenant_id'
                ' AND portfolio_id=:portfolio_id', **scope)

    def _insert_malformed_plan(self, conn):
        from kurafolio.ingestion.codec import encode
        scope = {'tenant_id': identity(), 'portfolio_id': identity()}
        execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:tenant_id,:portfolio_id)', **scope)
        execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id)'
                ' VALUES(:tenant_id,:portfolio_id)', **scope)
        plan_id, receipt_id, preview_id = (identity() for _ in range(3))
        raw = encode({'facts': [{'member_id': 'malformed',
                                 'accepted_revision_id': 'not-a-uuid',
                                 'action': 'append', 'collection': 'records',
                                 'local_id': '0'}],
                      'mappings': [{'member_id': 'malformed',
                                    'entity_kind': 'instrument', 'local_id': '0',
                                    'target': {'id': 'not-a-uuid', 'version': 'v'}}]})
        digest_value = hashlib.sha256(raw).hexdigest()
        parameters = {**scope, 'id': plan_id, 'preview_id': preview_id,
                      'canonical_bytes': raw, 'digest': digest_value,
                      'receipt_id': receipt_id, 'created_at': pure.NOW}
        execute(conn, "INSERT INTO wl_ingestion.accepted_plans(tenant_id,portfolio_id,id,"
                "preview_id,codec,canonical_bytes,digest,receipt_id,created_at) "
                "VALUES(:tenant_id,:portfolio_id,:id,:preview_id,'acceptance-plan-v1',"
                ":canonical_bytes,:digest,:receipt_id,:created_at)", **parameters)
        realm = execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state'
                              ' WHERE id=1').mappings().one()
        receipt = {**scope, **realm, 'id': receipt_id, 'operation_id': identity(),
                   'operation_kind': 'ACCEPT', 'request_digest': '9' * 64,
                   'preview_id': preview_id, 'accepted_plan_id': plan_id,
                   'plan_digest': digest_value, 'result_bytes': encode({}),
                   'created_at': pure.NOW}
        execute(conn, 'INSERT INTO wl_ingestion.receipts(tenant_id,portfolio_id,id,incarnation,'
                'restore_epoch,operation_id,operation_kind,request_digest,preview_id,'
                'accepted_plan_id,plan_digest,result_bytes,created_at) VALUES(:tenant_id,'
                ':portfolio_id,:id,:incarnation,:restore_epoch,:operation_id,:operation_kind,'
                ':request_digest,:preview_id,:accepted_plan_id,:plan_digest,:result_bytes,'
                ':created_at)', **receipt)

    def _seed_scale_imports(self, conn, context, *, imports=5, positions=200):
        from copy import deepcopy
        from kurafolio.ingestion.codec import digest, encode
        from tests import test_projection_accepted_postgres as accepted_fixture
        ORACLE = accepted_fixture.ORACLE
        identity = accepted_fixture.identity
        scope = {'tenant_id': context.tenant_id, 'portfolio_id': context.portfolio_id}
        def insert(table, values):
            parameters = {**scope, **values}
            execute(conn, 'INSERT INTO ' + table + '(' + ','.join(parameters) + ') VALUES(' +
                    ','.join(':' + name for name in parameters) + ')', **parameters)
        insert('wl_ingestion.roots', {'accepted_generation': 0, 'mapping_generation': 0,
                                      'control_generation': 0})
        account_id = identity()
        account_body = {'role': 'investment', 'category': 'brokerage',
                        'label': 'Synthetic scale'}
        account_version = digest(account_body)
        insert('wl_pg.accounts', {'id': account_id, 'version': account_version,
                'body': encode(account_body).decode(), **account_body})
        instrument_ids, instrument_versions = [], []
        for index in range(positions):
            instrument_id = identity()
            body = {'kind': 'SECURITY', 'currency': 'CAD', 'ticker': f'S{index:03d}',
                    'mic': 'XTSE', 'symbol': None, 'network': None,
                    'settlement_identity': None}
            version = digest(body)
            instrument_ids.append(instrument_id)
            instrument_versions.append(version)
            insert('wl_pg.instruments', {'id': instrument_id, 'version': version,
                    'body': encode(body).decode(), **body, 'identifiers': '[]'})
        account_scope = {'tag': 'all', 'category': None, 'instrument_ids': []}
        head_key = digest({'version': 1, **scope, 'account_id': account_id,
                           'record_kind': 'holdings', 'instrument_scope': account_scope})
        position_template = deepcopy(ORACLE['snapshot-t1-minimal.json']['records'][0])
        snapshot_template = deepcopy(ORACLE['snapshot-t1-minimal.json']['snapshots'][0])
        last_snapshot = None
        for import_index in range(imports):
            member = identity()
            input_id, plan_id, receipt_id, preview_id = (identity() for _ in range(4))
            created_at = pure.NOW + timedelta(minutes=import_index)
            raw_evidence = b'{"synthetic_scale":' + str(import_index).encode() + b'}'
            insert('wl_ingestion.accepted_inputs', {
                'id': input_id, 'codec': 'minimal-evidence-v1',
                'canonical_bytes': raw_evidence,
                'digest': hashlib.sha256(raw_evidence).hexdigest(),
                'raw_digest': '6' * 64, 'discovery_digest': '7' * 64,
                'installation_id': self.installation, 'created_at': created_at})
            position_revisions, position_typed = [], []
            for pos_index in range(positions):
                revision = identity()
                typed = deepcopy(position_template)
                typed.update(local_id=str(pos_index), as_of=pure.TIME,
                             source_account_local_id='0', asset_local_id=str(pos_index),
                             quantity='1', market_value={'amount': '10', 'currency': 'CAD'},
                             cost_native={'amount': '8', 'currency': 'CAD'},
                             cost_cad={'amount': '8', 'currency': 'CAD'},
                             support={'classification': 'supported_shape', 'reasons': []})
                position_revisions.append(revision)
                position_typed.append(typed)
                insert('wl_ingestion.source_revisions', {
                    'id': revision, 'source_key': digest({'revision': revision}),
                    'source_revision': f'r{import_index}', 'financial_digest': digest(typed),
                    'source_change': 'original', 'accepted_change': 'original',
                    'parent_id': None, 'input_id': input_id, 'collection': 'records',
                    'local_id': str(pos_index), 'typed_bytes': encode(typed),
                    'typed_digest': digest(typed), 'created_at': created_at})
                insert('wl_ingestion.lineage', {
                    'source_revision_id': revision, 'raw_digest': '6' * 64,
                    'installation_id': self.installation, 'evidence_digest': digest(typed),
                    'input_id': input_id, 'collection': 'records',
                    'local_id': str(pos_index), 'source_claim_bytes': encode({})})
            snapshot_revision = identity()
            snapshot_typed = deepcopy(snapshot_template)
            snapshot_typed.update(local_id='0', source_id=f's{import_index}',
                                  revision=f'r{import_index}', as_of=pure.TIME,
                                  account_local_ids=['0'], coverage_local_ids=[],
                                  position_local_ids=[str(i) for i in range(positions)])
            insert('wl_ingestion.source_revisions', {
                'id': snapshot_revision, 'source_key': digest({'revision': snapshot_revision}),
                'source_revision': f'r{import_index}', 'financial_digest': digest(snapshot_typed),
                'source_change': 'original', 'accepted_change': 'original',
                'parent_id': None, 'input_id': input_id, 'collection': 'snapshots',
                'local_id': '0', 'typed_bytes': encode(snapshot_typed),
                'typed_digest': digest(snapshot_typed), 'created_at': created_at})
            plan = deepcopy(ORACLE['plan-first-use.json'])
            mappings = [{'member_id': member, 'entity_kind': 'account', 'local_id': '0',
                         'target': {'mode': 'existing', 'id': account_id,
                                    'version': account_version}}]
            mappings.extend(
                {'member_id': member, 'entity_kind': 'instrument',
                 'local_id': str(index),
                 'target': {'mode': 'existing', 'id': instrument_ids[index],
                            'version': instrument_versions[index]}}
                for index in range(positions))
            facts = [{'member_id': member, 'accepted_revision_id': revision,
                      'action': 'append', 'collection': 'records',
                      'local_id': str(index), 'economic_group_id': None,
                      'financial_digest': digest(position_typed[index]),
                      'parent_revision_id': None}
                     for index, revision in enumerate(position_revisions)]
            facts.append({'member_id': member, 'accepted_revision_id': snapshot_revision,
                          'action': 'append', 'collection': 'snapshots', 'local_id': '0',
                          'economic_group_id': None,
                          'financial_digest': digest(snapshot_typed),
                          'parent_revision_id': None})
            plan.update(tenant_id=context.tenant_id, portfolio_id=context.portfolio_id,
                        mappings=mappings, facts=facts)
            insert('wl_ingestion.accepted_plans', {
                'id': plan_id, 'preview_id': preview_id, 'codec': 'acceptance-plan-v1',
                'canonical_bytes': encode(plan), 'digest': digest(plan),
                'receipt_id': receipt_id, 'created_at': created_at})
            realm = execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state'
                                  ' WHERE id=1').mappings().one()
            insert('wl_ingestion.receipts', {
                'id': receipt_id, **realm, 'operation_id': identity(),
                'operation_kind': 'ACCEPT', 'request_digest': '8' * 64,
                'preview_id': preview_id, 'accepted_plan_id': plan_id,
                'plan_digest': digest(plan), 'result_bytes': encode({}),
                'created_at': created_at})
            last_snapshot = snapshot_revision
            snapshot_head = {
                'key_digest': head_key, 'account_id': account_id,
                'account_version': account_version, 'fact_kind': 'holdings',
                'scope_bytes': encode(account_scope),
                'latest_revision_id': snapshot_revision,
                'complete_base_revision_id': snapshot_revision}
            if import_index == 0:
                insert('wl_ingestion.snapshot_heads', snapshot_head)
            else:
                execute(conn, 'UPDATE wl_ingestion.snapshot_heads SET latest_revision_id=:rev,'
                        ' complete_base_revision_id=:rev WHERE tenant_id=:tenant_id'
                        ' AND portfolio_id=:portfolio_id AND key_digest=:key',
                        rev=snapshot_revision, key=head_key, **scope)
            execute(conn, 'UPDATE wl_ingestion.roots SET accepted_generation=accepted_generation+1,'
                    ' mapping_generation=mapping_generation+1 WHERE tenant_id=:tenant_id'
                    ' AND portfolio_id=:portfolio_id', **scope)
        return last_snapshot

    def test_ac_mkt_009b_08_last_activity_ignores_anonymous_and_revoked(self):
        """AC-MKT-009B-08: idle detection reads the newest authenticated live session only."""
        store = self.new_store()
        self.assertIsNotNone(store.last_activity())
        for client in self.clients.values():
            csrf = client.get('/api/v2/auth/csrf').json()['csrf_token']
            response = client.post('/api/v2/auth/logout', json={},
                                   headers={'Origin': self.settings.origin, 'X-CSRF-Token': csrf})
            self.assertEqual(response.status_code, 204)
        self.assertIsNone(store.last_activity())
        from fastapi.testclient import TestClient
        with TestClient(self.app, base_url=self.settings.origin, client=('127.0.0.9', 1234)) as anonymous:
            self.assertEqual(anonymous.get('/api/v2/auth/csrf').status_code, 200)
            self.assertIsNone(store.last_activity())
        with TestClient(self.app, base_url=self.settings.origin, client=('127.0.0.10', 1234)) as fresh:
            token = fresh.get('/api/v2/auth/csrf').json()['csrf_token']
            response = fresh.post('/api/v2/auth/login',
                json={'username': 'SyntheticAlpha', 'password': self.password},
                headers={'Origin': self.settings.origin, 'X-CSRF-Token': token})
            self.assertEqual(response.status_code, 200)
            self.assertIsNotNone(store.last_activity())

    def test_ac_mkt_009b_01_backup_and_restore_0009_keeps_market_rows(self):
        """AC-MKT-009B-01: an 0009 backup records wl_market evidence and restores quarantined."""
        from psycopg import connect, sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.persistence import ingestion_restore, market_migration
        data = self.provision_database(scale=False)
        owner = data['owner']
        self.addCleanup(owner.close)
        self.insert_quote('XTSE:VEQT', 'security', 'XTSE', 'VEQT', Decimal('41.27'), 'CAD',
                          ORACLE_AS_OF, ORACLE_FETCHED_AT, database=owner)
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        target = 'wl_market_restore_' + identity().replace('-', '')[:12]
        with connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(target), sql.Identifier(self.fixture['migration_role'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(sql.Identifier(target)))
        options = conninfo_to_dict(data['configs']['migration'].conninfo)
        target_config = PostgresConfig(make_conninfo(**dict(options, dbname=target)), pool_size=1)
        backup = self.path / ('market-backup-' + identity().replace('-', '')[:8])
        backup.mkdir(mode=0o700)
        with patch.dict(os.environ, {'PATH': str(self.pg_tools()) + os.pathsep + os.environ['PATH']}):
            receipt = ingestion_restore.backup_ingestion(data['configs']['migration'], backup.resolve(), roles)['manifest_sha256']
            manifest = json.loads((backup / 'manifest.json').read_text())
            self.assertEqual({key: manifest[key] for key in ingestion_restore.PROFILE_0009},
                             ingestion_restore.PROFILE_0009)
            for table in ('quotes', 'checks', 'split_flags', 'runner'):
                self.assertIn('wl_market.' + table, manifest['relations'])
            self.assertEqual(manifest['relations']['wl_market.quotes']['rows'], '1')
            result = ingestion_restore.restore_ingestion(target_config, backup.resolve(), receipt, roles)
        self.assertEqual(result, {'schema_revision': '0009_market_prices', 'ready': False,
                                  'quarantined': True})
        target_db = Database(target_config)
        self.addCleanup(target_db.close)
        with target_db.engine.begin() as conn:
            self.assertEqual(market_migration.verify_inventory(
                conn, runtime_role=roles['runtime_role'], gateway_role=roles['gateway_role'],
                worker_role=roles['worker_role'], market_role=roles['market_role'], quarantined=True),
                {'schema_revision': '0009_market_prices', 'functions': 71})
        # T2: a pre-migrate_market 0008 manifest still validates and restores under 0009 code.
        from kurafolio.persistence import validator_migration
        old_data = self.provision_database(with_market=False)
        old_owner = old_data['owner']
        self.addCleanup(old_owner.close)
        old_roles = dict(runtime_role=self.fixture['runtime_role'],
                         gateway_role=self.fixture['identity_role'],
                         worker_role=self.worker_role)
        old_backup = self.path / ('market-backup-0008-' + identity().replace('-', '')[:8])
        old_backup.mkdir(mode=0o700)
        target8 = 'wl_market_restore8_' + identity().replace('-', '')[:12]
        with connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(target8), sql.Identifier(self.fixture['migration_role'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC')
                         .format(sql.Identifier(target8)))
        target8_config = PostgresConfig(make_conninfo(**dict(options, dbname=target8)), pool_size=1)
        with patch.dict(os.environ, {'PATH': str(self.pg_tools()) + os.pathsep + os.environ['PATH']}):
            receipt8 = ingestion_restore.backup_ingestion(
                old_data['configs']['migration'], old_backup.resolve(), old_roles)['manifest_sha256']
            manifest8 = json.loads((old_backup / 'manifest.json').read_text())
            self.assertEqual({key: manifest8[key] for key in ingestion_restore.PROFILE_0008},
                             ingestion_restore.PROFILE_0008)
            result8 = ingestion_restore.restore_ingestion(
                target8_config, old_backup.resolve(), receipt8, old_roles)
        self.assertEqual(result8, {'schema_revision': '0008_bounded_validators',
                                   'ready': False, 'quarantined': True})
        target8_db = Database(target8_config)
        self.addCleanup(target8_db.close)
        with target8_db.engine.begin() as conn:
            self.assertEqual(validator_migration.verify_inventory(
                conn, **old_roles, quarantined=True),
                {'schema_revision': '0008_bounded_validators', 'functions': 71})
        self.assertEqual(ingestion_restore.PROFILE_0007['revision'], '0007_account_closures')
        self.assertEqual(ingestion_restore.PROFILE_0008['revision'], '0008_bounded_validators')

    def test_ac_imp_117_08_migration_0009_to_0010_and_faults(self):
        """AC-IMP-117-08: transactional 0009->0010 migration, inventory, grants and fault rollback."""
        from kurafolio.persistence import market_migration, scale_migration
        data = self.provision_database(scale=False)
        owner = data['owner']
        self.addCleanup(owner.close)
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        arguments = (owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
                     roles['market_role'], data['key_digest'], data['catalog'])
        points = ('after_tables', 'after_replacement_guards', 'after_functions', 'after_policies',
                  'after_triggers', 'after_backfill', 'after_validation', 'after_stale',
                  'after_grants', 'before_commit')
        for point in points:
            with self.subTest(point=point):
                def fault(name, expected=point):
                    if name == expected:
                        raise RuntimeError('synthetic fault')
                with self.assertRaisesRegex(RuntimeError, 'synthetic fault'):
                    scale_migration.migrate_import_scale(*arguments, fault=fault)
                with owner.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version')
                                     .scalars().all(), ['0009_market_prices'])
                    self.assertEqual(execute(conn,
                        "SELECT pg_catalog.to_regclass('wl_ingestion.revision_bookings') IS NULL,"
                        " pg_catalog.to_regclass('wl_ingestion.head_effects') IS NULL").one(),
                        (True, True))
                    market_migration.verify_inventory(conn, **roles)
        result = scale_migration.migrate_import_scale(*arguments)
        self.assertEqual((result['schema_revision'], result['functions']),
                         ('0010_import_scale', 71))
        self.assertEqual((result['refused_stages'], result['refused_accepted_inputs']), (0, 0))
        self.assertEqual(scale_migration.migrate_import_scale(*arguments), result)
        with owner.engine.begin() as conn:
            self.assertEqual(scale_migration.verify_inventory(conn, **roles),
                             {'schema_revision': '0010_import_scale', 'functions': 71})
            execute(conn, 'GRANT SELECT ON wl_ingestion.revision_bookings TO "'
                    + roles['runtime_role'] + '"')
        try:
            with owner.engine.begin() as conn:
                with self.assertRaises(PersistenceError) as caught:
                    scale_migration.verify_inventory(conn, **roles)
                self.assertEqual(caught.exception.code, 'migration_target_invalid')
        finally:
            with owner.engine.begin() as conn:
                execute(conn, 'REVOKE SELECT ON wl_ingestion.revision_bookings FROM "'
                        + roles['runtime_role'] + '"')
        runtime_engine = self.role_engine('runtime', data['configs'])
        with runtime_engine.begin() as conn:
            checked = scale_migration.verify_runtime_inventory(
                conn, runtime_role=roles['runtime_role'], gateway_role=roles['gateway_role'],
                worker_role=roles['worker_role'], market_role=roles['market_role'])
        self.assertEqual(checked, {'schema_revision': '0010_import_scale', 'functions': 71})

    def test_ac_imp_117_06_jit_inventory_in_0010(self):
        """AC-IMP-117-06: 0010 inventory refuses any jit setting on project functions."""
        from kurafolio.persistence import scale_migration
        data = self.provision_database(scale=False)
        owner = data['owner']
        self.addCleanup(owner.close)
        roles = dict(runtime_role=self.fixture['runtime_role'],
                     gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        scale_migration.migrate_import_scale(
            owner, roles['runtime_role'], roles['gateway_role'], roles['worker_role'],
            roles['market_role'], data['key_digest'], data['catalog'])
        with owner.engine.begin() as conn:
            self.assertEqual(execute(conn,
                "SELECT proname,proconfig FROM pg_catalog.pg_proc p"
                " JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace"
                " WHERE n.nspname='wl_ingestion' AND proname IN ('_validate_plan_v1',"
                " 'prepare_preview_v1','accept_preview_v1') ORDER BY proname").all(),
                [('_validate_plan_v1', ['search_path=pg_catalog, pg_temp']),
                 ('accept_preview_v1', ['search_path=pg_catalog, pg_temp']),
                 ('prepare_preview_v1', ['search_path=pg_catalog, pg_temp'])])
            self.assertEqual(execute(conn,
                "SELECT n.nspname,proname,proconfig FROM pg_catalog.pg_proc p"
                " JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace"
                " WHERE n.nspname IN ('wl_pg','wl_identity','wl_sources','wl_ingestion','wl_market')"
                " AND EXISTS (SELECT 1 FROM pg_catalog.unnest(p.proconfig) c"
                " WHERE c LIKE 'jit=%')").all(), [])
        tamper = (
            'ALTER FUNCTION wl_ingestion._validate_plan_v1(uuid,uuid,uuid,bytea) SET jit=off',
            'ALTER FUNCTION wl_ingestion.prepare_preview_v1(uuid,text,jsonb,bytea) SET jit=off',
            'ALTER FUNCTION wl_ingestion.accept_preview_v1(text,uuid,bigint,jsonb,text,jsonb) SET jit=off',
        )
        for statement in tamper:
            with self.subTest(tamper=statement):
                with owner.engine.connect() as conn:
                    transaction = conn.begin()
                    try:
                        execute(conn, statement)
                        with self.assertRaises(PersistenceError) as caught:
                            scale_migration.verify_inventory(conn, **roles)
                        self.assertEqual(caught.exception.code, 'migration_target_invalid')
                    finally:
                        transaction.rollback()

    def test_ac_imp_117_06_jit_inventory_in_0012(self):
        """AC-IMP-117-06: 0012 inventory refuses any jit setting on project functions."""
        from kurafolio.persistence import fx_migration as scale_migration
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        with self.owner.engine.begin() as conn:
            self.assertEqual(execute(conn,
                "SELECT proname,proconfig FROM pg_catalog.pg_proc p"
                " JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace"
                " WHERE n.nspname='wl_ingestion' AND proname IN ('_validate_plan_v1',"
                " 'prepare_preview_v1','accept_preview_v1') ORDER BY proname").all(),
                [('_validate_plan_v1', ['search_path=pg_catalog, pg_temp']),
                 ('accept_preview_v1', ['search_path=pg_catalog, pg_temp']),
                 ('prepare_preview_v1', ['search_path=pg_catalog, pg_temp'])])
            self.assertEqual(execute(conn,
                "SELECT n.nspname,proname,proconfig FROM pg_catalog.pg_proc p"
                " JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace"
                " WHERE n.nspname IN ('wl_pg','wl_identity','wl_sources','wl_ingestion','wl_market')"
                " AND EXISTS (SELECT 1 FROM pg_catalog.unnest(p.proconfig) c"
                " WHERE c LIKE 'jit=%')").all(), [])
        tamper = (
            'ALTER FUNCTION wl_ingestion._validate_plan_v1(uuid,uuid,uuid,bytea) SET jit=off',
            'ALTER FUNCTION wl_ingestion.prepare_preview_v1(uuid,text,jsonb,bytea) SET jit=off',
            'ALTER FUNCTION wl_ingestion.accept_preview_v1(text,uuid,bigint,jsonb,text,jsonb) SET jit=off',
        )
        for statement in tamper:
            with self.subTest(tamper=statement):
                with self.owner.engine.connect() as conn:
                    transaction = conn.begin()
                    try:
                        execute(conn, statement)
                        with self.assertRaises(PersistenceError) as caught:
                            scale_migration.verify_inventory(conn, **roles)
                        self.assertEqual(caught.exception.code, 'migration_target_invalid')
                    finally:
                        transaction.rollback()

    def test_ac_imp_117_08_price_refresh_and_status_read_after_0011_upgrade(self):
        """AC-IMP-117-08: a price refresh and a status read work on the upgraded 0011 database."""
        from kurafolio.persistence import scale_migration, streams_migration
        data = self.provision_database(scale=False)
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        scale_migration.migrate_import_scale(data['owner'], roles['runtime_role'], roles['gateway_role'],
                                             roles['worker_role'], roles['market_role'],
                                             data['key_digest'], data['catalog'])
        streams_migration.migrate_competing_streams(
            data['owner'], roles['runtime_role'], roles['gateway_role'],
            roles['worker_role'], roles['market_role'], data['key_digest'], data['catalog'])
        from kurafolio.persistence.fx_migration import migrate_market_fx
        migrate_market_fx(
            data['owner'], roles['runtime_role'], roles['gateway_role'],
            roles['worker_role'], roles['market_role'], data['key_digest'], data['catalog'])
        self.bind_fixture(data)
        veqt, vti = self.instruments()
        self.seed_user('U', (pure.head((self.position('veqt', veqt, '100', '4100', '3000'),
                                        self.position('vti', vti, '10', '2800', '2000')),),))
        runner, _ = self.runner(provider=FakeQuoteProvider())
        result = runner.tick()
        self.assertEqual((result['round'], result['quotes']), (1, 2))
        status = self.client('U').get('/api/v2/market/status')
        self.assertEqual(status.status_code, 200, status.text)
        listings = {row['key']: row for row in status.json()['listings']}
        self.assertEqual((listings['XTSE:VEQT']['status'], listings['XTSE:VEQT']['price']),
                         ('fresh', {'amount': '41.27', 'currency': 'CAD'}))

    def test_ac_imp_117_08_backup_and_restore_0010_keeps_lookup_relations(self):
        """AC-IMP-117-08: an 0010 backup records both lookup tables and market rows and restores quarantined."""
        from psycopg import connect, sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.persistence import ingestion_restore, fx_migration as scale_migration
        self.insert_quote('XTSE:VEQT', 'security', 'XTSE', 'VEQT', Decimal('41.27'), 'CAD',
                          ORACLE_AS_OF, ORACLE_FETCHED_AT)
        roles = dict(runtime_role=self.fixture['runtime_role'], gateway_role=self.fixture['identity_role'],
                     worker_role=self.worker_role, market_role=self.market_role)
        target = 'wl_scale_restore_' + identity().replace('-', '')[:12]
        with connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(target), sql.Identifier(self.fixture['migration_role'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(sql.Identifier(target)))
        options = conninfo_to_dict(self.configs['migration'].conninfo)
        target_config = PostgresConfig(make_conninfo(**dict(options, dbname=target)), pool_size=1)
        backup = self.path / ('scale-backup-' + identity().replace('-', '')[:8])
        backup.mkdir(mode=0o700)
        with patch.dict(os.environ, {'PATH': str(self.pg_tools()) + os.pathsep + os.environ['PATH']}):
            receipt = ingestion_restore.backup_ingestion(self.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            manifest = json.loads((backup / 'manifest.json').read_text())
            self.assertEqual({key: manifest[key] for key in ingestion_restore.PROFILE_0012},
                             ingestion_restore.PROFILE_0012)
            for relation in ('wl_ingestion.account_closures', 'wl_ingestion.revision_bookings',
                             'wl_ingestion.head_effects', 'wl_market.quotes', 'wl_market.checks',
                             'wl_market.split_flags', 'wl_market.runner', 'wl_market.fx_rates',
                             'wl_market.fx_checks'):
                self.assertIn(relation, manifest['relations'])
            self.assertEqual(manifest['relations']['wl_market.quotes']['rows'], '1')
            result = ingestion_restore.restore_ingestion(target_config, backup.resolve(), receipt, roles)
        self.assertEqual(result, {'schema_revision': '0012_market_fx', 'ready': False,
                                  'quarantined': True})
        target_db = Database(target_config)
        self.addCleanup(target_db.close)
        with target_db.engine.begin() as conn:
            self.assertEqual(scale_migration.verify_inventory(
                conn, runtime_role=roles['runtime_role'], gateway_role=roles['gateway_role'],
                worker_role=roles['worker_role'], market_role=roles['market_role'], quarantined=True),
                {'schema_revision': '0012_market_fx', 'functions': 71})


import test_competing_streams_postgres as _streams_fixture  # noqa: E402


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL acceptance')
class FxStoredDocumentsPostgresTests(_streams_fixture.CompetingStreamsPostgresTests):
    """AC-MKT-009C-04/07: 0011->0012 checks stored documents once and rolls back faults."""
    isolation = os.environ.get('KURAFOLIO_TEST_ISOLATION') or 'wl-mkt-009c-fx'
    port_base = int(os.environ.get('KURAFOLIO_TEST_PORT')
                    or os.environ.get('KURAFOLIO_PORT_BASE') or 54329)

    def test_ac_mkt_009c_04_stored_documents_upgrade_and_refusals(self):
        import psycopg
        from kurafolio.ingestion.codec import encode
        from kurafolio.persistence import fx_migration, fx_schema
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.errors import PersistenceError

        self.provision('parser2')
        window = _streams_fixture.window
        row = self.trade_row('trade-a1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window(), [row['completed_at']])
        set_result, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual('READY', review['state'], review)
        existing = self.existing_targets(decisions)

        def pending_set(source_id, event):
            record = self.trade_row(source_id, event)
            minimal, raw, discovery = self._trade_fixture([record])
            minimal = self.minimal_window(minimal, window(), [event])
            set_data = self.create_set(members=self.new_set_body(self.connection['id']))
            self.stage_member(set_data, set_data['members'][0], minimal, raw, discovery)
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review_data, _ = self.preview(set_data['id'])
            self.assertEqual('NEEDS_MAPPING', review_data['state'], review_data)
            self.decide_modes(set_data['id'], review_data, existing=existing)
            self.hide_pending(set_data['id'])
            return set_data

        def prepare_ready(set_data):
            self.unhide_pending(set_data['id'])
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review_data, plan_data = self.preview(set_data['id'])
            self.assertEqual('READY', review_data['state'], review_data)
            self.assertIsNotNone(plan_data)
            return review_data, plan_data

        expired_set = pending_set('expired-ready', '2026-01-23T12:00:00+00:00')
        stale_set = pending_set('stale-ready', '2026-01-24T12:00:00+00:00')
        open_set = pending_set('open-ready', '2026-01-22T12:00:00+00:00')
        prepare_ready(expired_set)
        prepare_ready(stale_set)
        open_review, open_plan = prepare_ready(open_set)
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute("""UPDATE wl_ingestion.previews
                SET expires_at=pg_catalog.clock_timestamp()-interval '1 day'
                WHERE set_id=%s""", (expired_set['id'],))
            plan_id, stale_bytes, stale_digest = conn.execute("""
                SELECT id, plan_bytes, plan_digest FROM wl_ingestion.previews
                WHERE set_id=%s AND plan_bytes IS NOT NULL ORDER BY created_at DESC LIMIT 1
            """, (stale_set['id'],)).fetchone()
            stale_bytes = bytes(stale_bytes)
            altered_stale = json.loads(stale_bytes)
            altered_stale['expected_set_revision'] = str(
                max(0, int(altered_stale['expected_set_revision']) - 1))
            altered_stale_bytes = encode(altered_stale)
            import hashlib
            conn.execute("""UPDATE wl_ingestion.previews SET plan_bytes=%s, plan_digest=%s
                WHERE id=%s""", (altered_stale_bytes,
                                    hashlib.sha256(altered_stale_bytes).hexdigest(), plan_id))
            conn.execute('COMMIT')

        # One open stage that is not in a final state, created after the ready sets so
        # the worker does not claim it during their prepares.
        open_stage = self.create_set(members=self.new_set_body(self.connection['id']))
        stage_row = self.trade_row('stage-open', '2026-01-21T12:00:00+00:00')
        stage_minimal, stage_raw, stage_discovery = self._trade_fixture([stage_row])
        stage_minimal = self.minimal_window(stage_minimal, window(), [stage_row['completed_at']])
        self.stage_member(open_stage, open_stage['members'][0], stage_minimal, stage_raw,
                          stage_discovery)

        # Convert the served 0012 catalog back to its exact 0011 predecessor.
        self.convert_catalog_to_0011()
        with self.owner_db.engine.begin() as conn:
            preview_id, plan_bytes, plan_digest = execute(conn, """
                SELECT id, plan_bytes, plan_digest FROM wl_ingestion.previews
                WHERE set_id=:s AND plan_bytes IS NOT NULL
                ORDER BY created_at DESC LIMIT 1
            """, s=open_set['id']).one()
            plan_bytes = bytes(plan_bytes)
            input_id, input_bytes, input_digest = execute(conn, """
                SELECT id, canonical_bytes, digest FROM wl_ingestion.accepted_inputs
                ORDER BY id LIMIT 1
            """).one()
            input_bytes = bytes(input_bytes)
            stage_bytes, stage_digest = execute(conn, """
                SELECT minimal_bytes, digest FROM wl_ingestion.stages
                WHERE set_id=:s LIMIT 1
            """, s=open_stage['id']).one()
            stage_bytes = bytes(stage_bytes)

        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        arguments = (self.owner_db, roles['runtime_role'], roles['gateway_role'],
                     roles['worker_role'], roles['market_role'], self.key_digest, self.catalog)
        before = self.snapshot_ingestion()
        # Faults at every phase, after validation and before commit, leave 0011 intact.
        points = [name for name, _ in fx_schema.phases(
            roles['runtime_role'], roles['market_role'], self.roles['migration'])]
        points += ['after_grants', 'before_commit']
        for point in points:
            with self.subTest(fault=point):
                def fault(name, expected=point):
                    if name == expected:
                        raise RuntimeError('synthetic fx upgrade fault')
                with self.assertRaisesRegex(RuntimeError, 'synthetic fx upgrade fault'):
                    fx_migration.migrate_market_fx(*arguments, fault=fault)
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version')
                                     .scalar_one(), '0011_competing_streams')
                    self.assertEqual(execute(conn, """
                        SELECT pg_catalog.to_regclass('wl_market.fx_rates') IS NULL,
                               pg_catalog.to_regclass('wl_market.fx_checks') IS NULL,
                               pg_catalog.to_regprocedure(
                                 'wl_market.record_fx_v1(uuid,bigint,jsonb)') IS NULL
                    """).one(), (True, True, True))
                self.assertEqual(self.snapshot_ingestion(), before)

        def alter(sql, params, restore):
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                conn.execute('BEGIN')
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute(sql, params)
                conn.execute('COMMIT')
            try:
                with self.assertRaises(PersistenceError) as caught:
                    fx_migration.migrate_market_fx(*arguments)
                self.assertEqual(caught.exception.code, 'migration_target_invalid')
                self.assertEqual(str(caught.exception), 'migration_target_invalid')
                self.assertNotIn('SYNTHETIC_MARKER_MKT009C', repr(caught.exception.args))
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version')
                                     .scalar_one(), '0011_competing_streams')
                    self.assertEqual(execute(conn, """
                        SELECT pg_catalog.to_regclass('wl_market.fx_rates') IS NULL,
                               pg_catalog.to_regclass('wl_market.fx_checks') IS NULL,
                               pg_catalog.to_regprocedure(
                                 'wl_market.record_fx_v1(uuid,bigint,jsonb)') IS NULL
                    """).one(), (True, True, True))
                return caught.exception
            finally:
                restore()

        import hashlib
        marker_bytes = encode({'marker': 'SYNTHETIC_MARKER_MKT009C'})
        marker_digest = hashlib.sha256(marker_bytes).hexdigest()

        def restore_input():
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                conn.execute('BEGIN')
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute('UPDATE wl_ingestion.accepted_inputs SET canonical_bytes=%s, digest=%s'
                             ' WHERE id=%s', (input_bytes, input_digest, input_id))
                conn.execute('COMMIT')
        with self.subTest(altered='accepted-input'):
            error = alter('UPDATE wl_ingestion.accepted_inputs SET canonical_bytes=%s, digest=%s'
                          ' WHERE id=%s', (marker_bytes, marker_digest, input_id), restore_input)
            self.assertEqual(getattr(error, 'refused_accepted_inputs', None), 1)
            self.assertEqual(getattr(error, 'refused_stages', None), 0)
        self.assertEqual(self.snapshot_ingestion(), before)

        with self.subTest(altered='stage'):
            with self.owner_db.engine.begin() as conn:
                stage_member = execute(conn, """
                    SELECT member_id FROM wl_ingestion.stages WHERE set_id=:s LIMIT 1
                """, s=open_stage['id']).scalar_one()
            def restore_stage_by_member():
                with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                    conn.execute('BEGIN')
                    conn.execute('SET LOCAL session_replication_role=replica')
                    conn.execute('UPDATE wl_ingestion.stages SET minimal_bytes=%s, digest=%s'
                                 ' WHERE set_id=%s AND member_id=%s',
                                 (stage_bytes, stage_digest, open_stage['id'], stage_member))
                    conn.execute('COMMIT')
            error = alter('UPDATE wl_ingestion.stages SET minimal_bytes=%s, digest=%s'
                          ' WHERE set_id=%s AND member_id=%s',
                          (marker_bytes, marker_digest, open_stage['id'], stage_member),
                          restore_stage_by_member)
            self.assertEqual(getattr(error, 'refused_stages', None), 1)
            self.assertEqual(getattr(error, 'refused_accepted_inputs', None), 0)
        self.assertEqual(self.snapshot_ingestion(), before)

        altered_plan = json.loads(plan_bytes)
        altered_plan['facts'][0]['financial_digest'] = '0' * 64
        altered_bytes = encode(altered_plan)
        altered_digest = hashlib.sha256(altered_bytes).hexdigest()
        def restore_plan():
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                conn.execute('BEGIN')
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute('UPDATE wl_ingestion.previews SET plan_bytes=%s, plan_digest=%s'
                             ' WHERE id=%s', (plan_bytes, plan_digest, preview_id))
                conn.execute('COMMIT')
        with self.subTest(altered='confirmable-plan'):
            error = alter('UPDATE wl_ingestion.previews SET plan_bytes=%s, plan_digest=%s WHERE id=%s',
                          (altered_bytes, altered_digest, preview_id), restore_plan)
            self.assertEqual(getattr(error, 'refused_stages', None), 0)
            self.assertEqual(getattr(error, 'refused_accepted_inputs', None), 0)
        self.assertEqual(self.snapshot_ingestion(), before)
        # A predecessor 0011 backup restores unchanged under the new code.
        self.backup_restore(self.configs['migration'], '0011_competing_streams',
                            expected_rows={'accepted_inputs': 1})
        # Successful upgrade keeps every ingestion row and counts expired/stale/validated plans.
        result = fx_migration.migrate_market_fx(*arguments)
        self.assertEqual(result, {
            'schema_revision': '0012_market_fx', 'functions': 71,
            'refused_stages': 0, 'refused_accepted_inputs': 0, 'stale_plans': 1,
            'expired_plans': 1, 'validated_plans': 1, 'ready': True,
        })
        self.assertEqual(self.snapshot_ingestion(), before)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(fx_migration.verify_inventory(conn, **roles),
                             {'schema_revision': '0012_market_fx', 'functions': 71})
            execute(conn, """
                INSERT INTO wl_market.fx_rates(source,base,quote,effective_date,rate,rate_token,
                    source_url,fetched_at,evidence_sha256,recorded_at)
                VALUES('boc','USD','CAD','2026-01-09',1.40,'1.40','https://x',now(),:e,now()),
                      ('cbc','USD','TWD','2026-01-09',32,'32','https://y',now(),:e,now())
            """, e='a' * 64)
            execute(conn, """INSERT INTO wl_market.fx_checks(source,status,reason,
                last_checked_at,last_success_at)
                VALUES('cbc','failed','provider_error',now(),NULL)""")
        # A second run only verifies inventory and changes nothing.
        second = fx_migration.migrate_market_fx(*arguments)
        self.assertEqual(second['schema_revision'], '0012_market_fx')
        self.assertEqual((second['refused_stages'], second['refused_accepted_inputs'],
                          second['stale_plans'], second['expired_plans'], second['validated_plans']),
                         (0, 0, 0, 0, 0))
        self.assertEqual(self.snapshot_ingestion(), before)
        # Backup and restore keep both new tables.
        self.backup_restore(self.configs['migration'], '0012_market_fx',
                            expected_rows={'accepted_inputs': 1, 'wl_market.fx_rates': 2,
                                           'wl_market.fx_checks': 1})
        # The confirmed open READY preview still confirms through the product path.
        response = self.accept(open_review, open_plan)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                     id=open_set['id']).scalar_one(), 'COMMITTED')


for _name in dir(_streams_fixture.CompetingStreamsPostgresTests):
    if _name.startswith('test_'):
        setattr(FxStoredDocumentsPostgresTests, _name, None)

if __name__ == '__main__':
    unittest.main()
