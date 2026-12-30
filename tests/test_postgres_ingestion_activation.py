"""Opt-in AC-IMP-007S activation on disposable PostgreSQL 18."""
import base64
from contextlib import redirect_stderr, redirect_stdout
from dataclasses import replace
from datetime import datetime, timedelta, timezone
import hashlib
import importlib.util
import io
import json
import logging
import os
from pathlib import Path
import secrets
import socket
import tempfile
import unittest
import uuid
from unittest.mock import patch

from kurafolio.ingestion import codec
from kurafolio.persistence.streams_migration import EXPECTED_STRUCTURE_SHA256_0011
from tests.test_ingestion_activation import (CATALOG_DIGEST, FLAGS, INSTALLATION, INSTANCE, NIL,
                                             PEER, RUNTIME_DIGEST, WORKER, private_file, profile, receipt)

ROOT = Path(__file__).resolve().parents[1]
REVISIONS = (None, '0001_foundation', '0002_identity', '0003_source_lifecycle',
             '0004_ingestion', '0005_invite_status', '0006_user_preferences', '0007_account_closures',
             '0008_bounded_validators', '0009_market_prices', '0010_import_scale', '0011_competing_streams',
             '0012_market_fx')
STRUCTURE = EXPECTED_STRUCTURE_SHA256_0011
TABLES = ('instance_state', 'instance_budgets', 'workers')
EMPTY = ([], [], [])


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion activation acceptance')
class ActivationPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict
        from kurafolio.persistence.config import PostgresConfig

        if importlib.util.find_spec('alembic') is None:
            raise RuntimeError('Install the locked PostgreSQL test dependencies before provisioning')
        isolation = os.environ.get('KURAFOLIO_TEST_ISOLATION', 'wl-imp-007s')
        (ROOT/'work').mkdir(exist_ok=True)
        directory = tempfile.TemporaryDirectory(prefix=isolation+'-', dir=ROOT/'work')
        cls.addClassCleanup(directory.cleanup)
        cls.directory = Path(directory.name)
        cls.fixture_dir = cls.directory / 'fixture'
        spec = importlib.util.spec_from_file_location('imp_007s_provisioner', ROOT/'scripts/postgres.py')
        provisioner = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(provisioner)
        port = os.environ.get('KURAFOLIO_TEST_PORT')
        original = socket.socket

        class ReservedSocket(original):
            def bind(self, address):
                return super().bind(('127.0.0.1', int(port)) if port and address == ('127.0.0.1', 0) else address)

        with patch.object(socket, 'socket', ReservedSocket):
            provisioner.test_environment(cls.fixture_dir, identity=True)
        fixture_path = cls.fixture_dir / 'test-config.json'
        cls.addClassCleanup(provisioner.cleanup_environment, fixture_path)
        cls.fixture = json.loads(fixture_path.read_text())
        options = conninfo_to_dict(PostgresConfig.from_secret_file(cls.fixture_dir/'migration.conninfo').conninfo)
        cls.admin = dict(options, user='postgres', password=(cls.fixture_dir/'bootstrap.secret').read_text())
        cls.roles = dict(runtime_role=cls.fixture['runtime_role'], gateway_role=cls.fixture['identity_role'],
                         worker_role='synthetic_ingestion_worker', market_role='synthetic_ingestion_market')
        with psycopg.connect(**cls.admin, autocommit=True) as conn:
            for role in (cls.roles['worker_role'], cls.roles['market_role']):
                conn.execute(sql.SQL('CREATE ROLE {} LOGIN').format(sql.Identifier(role)))
        cls.key_path = cls.fixture_dir / 'identity.key'
        cls.key = cls.key_path.read_bytes()
        cls.key_digest = hashlib.sha256(cls.key).hexdigest()

    def provision(self, level=12):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.migration import migrate, migrate_identity
        from kurafolio.persistence.preferences_migration import migrate_preferences
        from kurafolio.persistence.closure_migration import migrate_account_closures
        from kurafolio.persistence.source_migration import migrate_sources
        from kurafolio.persistence.validator_migration import migrate_bounded_validators
        from kurafolio.persistence.market_migration import migrate_market
        from kurafolio.persistence.scale_migration import migrate_import_scale
        from kurafolio.persistence.streams_migration import migrate_competing_streams
        from kurafolio.persistence.fx_migration import migrate_market_fx

        dbname = 'wl_test_imp007s_' + uuid.uuid4().hex[:12]
        self.paths = self.directory / dbname
        self.paths.mkdir(mode=0o700)
        with psycopg.connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(dbname), sql.Identifier(self.fixture['migration_role'])))
        self.configs = {}
        for kind in ('migration', 'runtime', 'identity'):
            path = self.fixture_dir / (kind+'.conninfo')
            options = conninfo_to_dict(PostgresConfig.from_secret_file(path).conninfo)
            self.configs[kind] = PostgresConfig(make_conninfo(**dict(options, dbname=dbname)), pool_size=1)
        self.secret_path = private_file(self.paths/'migration.conninfo', self.configs['migration'].conninfo.encode())
        self.owner = Database(self.configs['migration'], schema_mode='ingestion')
        self.addCleanup(self.owner.close)

        runtime, gateway, worker, market = (self.roles[k] for k in ('runtime_role', 'gateway_role', 'worker_role', 'market_role'))
        empty = CatalogSnapshot(1, '0', (), (), ())
        if level in (1, 2):
            foundation = Database(self.configs['migration'])
            self.addCleanup(foundation.close)
            migrate(foundation, runtime)
        if level == 2:
            identity = Database(self.configs['migration'], schema_mode='identity')
            self.addCleanup(identity.close)
            migrate_identity(identity, runtime, gateway, self.key_digest)
        if level >= 3:
            sources = Database(self.configs['migration'], schema_mode='sources')
            self.addCleanup(sources.close)
            migrate_sources(sources, runtime, gateway, self.key_digest, empty)
            if level >= 4:
                self.initialize_identity()
                chain = (migrate_ingestion, migrate_invite_status, migrate_preferences, migrate_account_closures,
                         migrate_bounded_validators, migrate_market, migrate_import_scale, migrate_competing_streams,
                         migrate_market_fx)
                for command in chain[:level-3]:
                    if command in (migrate_market, migrate_import_scale, migrate_competing_streams, migrate_market_fx):
                        command(self.owner, runtime, gateway, worker, market, self.key_digest, empty)
                    else:
                        command(self.owner, runtime, gateway, worker, self.key_digest, empty)
        if level >= 8:
            self.apply_source_catalog()

    def initialize_identity(self):
        from pwdlib import PasswordHash
        from kurafolio.persistence.context import execute

        plan = json.loads((ROOT/'tests/fixtures/ingestion/oracle.json').read_text())['plan-first-use.json']
        params = dict(t=plan['tenant_id'], p=plan['portfolio_id'],
                      h=PasswordHash.recommended().hash('Synthetic import password 123'))
        with self.owner.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=params['t'], p=params['p'])
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)', t=params['t'], p=params['p'])
            execute(conn, """
                INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                    credential_incarnation,credential_epoch,created_at)
                SELECT :t,:p,'SyntheticAdmin','syntheticadmin',:h,incarnation,restore_epoch,clock_timestamp()
                FROM wl_pg.instance_state WHERE id=1
            """, **params)
            execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,admin_user_id=:t WHERE id=1',
                    t=params['t'])

    def apply_source_catalog(self):
        from kurafolio.data_sources.catalog_v1 import catalog_digest
        from kurafolio.data_sources.compatibility_v1 import builtin_descriptors
        from kurafolio.data_sources.contract_v1 import (Availability, CatalogSnapshot, Definition,
                                                        canonical, installation_id, primitive)
        from kurafolio.persistence.context import execute

        descriptor = replace(builtin_descriptors(package_distribution='synthetic-import-tests', package_version='1',
            artifact_sha256='a'*64, execution_image_digest='b'*64,
            entry_point_target='kurafolio.source_builtin:registrations')[0], plugin_id='synthetic.qa',
            provider_id='synthetic.qa', adapter_id='synthetic.qa.csv', format_versions=('synthetic-csv-v1',))
        self.assertEqual(installation_id(descriptor), INSTALLATION)
        self.catalog = CatalogSnapshot(1, '1', (Definition('synthetic.qa', 'synthetic.qa', 'Synthetic',
            'Synthetic test', None),), (descriptor,), (Availability(INSTALLATION, 'ACTIVE', '1'),))
        with self.owner.engine.begin() as conn:
            execute(conn, """
                INSERT INTO wl_sources.installations
                VALUES(:id,'synthetic.qa','synthetic.qa','synthetic.qa.csv',:body,clock_timestamp())
            """, id=INSTALLATION, body=canonical(primitive(descriptor)))
            execute(conn, """
                UPDATE wl_sources.catalog_state SET revision=1,digest=:d,bundle_bytes=:b,updated_at=clock_timestamp()
                WHERE id=1
            """, d=catalog_digest(self.catalog), b=canonical(primitive(self.catalog)))

    def verb(self, sql, **params):
        from kurafolio.persistence.context import execute
        with self.owner.engine.begin() as conn:
            result = execute(conn, sql, **params)
            return result.scalars().all() if result.returns_rows else None

    def snapshot(self, conn=None):
        from kurafolio.persistence.context import execute
        if conn is None:
            with self.owner.engine.begin() as owned:
                return self.snapshot(owned)
        return tuple([dict(row) for row in execute(conn, f'SELECT * FROM wl_ingestion.{table} ORDER BY 1').mappings()]
                     for table in TABLES)

    def run_cli(self, *, profiles=None, evidence=None, age=0, epoch='1', worker=WORKER, error=None, migrated=True):
        from psycopg.conninfo import conninfo_to_dict
        from kurafolio.web_v2.__main__ import main

        profiles = profiles if profiles is not None else [profile()]
        now = (self.verb('SELECT wl_identity._clock_timestamp_v1()')[0] if migrated
               else self.verb('SELECT pg_catalog.clock_timestamp()')[0])
        raw = codec.encode(profiles)
        config = receipt(now - timedelta(seconds=age), credential_epoch=epoch,
                         image_digests=sorted({p['image_digest'] for p in profiles})) | (evidence or {})
        profiles_file = private_file(self.paths/'profiles.json', raw)
        readiness_file = private_file(self.paths/'readiness.json', codec.encode(config))
        values = (self.secret_path, self.roles['runtime_role'], self.roles['gateway_role'], self.roles['worker_role'],
                  self.roles['market_role'], self.key_path, profiles_file, INSTANCE, worker, epoch, readiness_file)
        argv = ['operator', 'activate-ingestion',
                *(part for flag, value in zip(FLAGS, values, strict=True) for part in ('--'+flag, str(value)))]
        output, err = io.StringIO(), io.StringIO()
        root = logging.getLogger()
        records = []
        handler = logging.Handler(level=logging.DEBUG)
        handler.emit = records.append
        level = root.level
        root.addHandler(handler)
        root.setLevel(logging.DEBUG)
        try:
            with redirect_stdout(output), redirect_stderr(err):
                code = main(argv)
        finally:
            root.removeHandler(handler)
            root.setLevel(level)
        conninfo = self.configs['migration'].conninfo
        synthetic_secret = conninfo_to_dict(conninfo)['password']
        banned = (raw.decode(), raw.hex(), base64.b64encode(raw).decode(), repr(self.key), self.key.hex(),
                  synthetic_secret, conninfo, worker, *self.roles.values(),
                  *(str(path) for path in (self.secret_path, self.key_path, profiles_file, readiness_file)))
        observed = (output.getvalue(), err.getvalue(), *(r.getMessage() for r in records))
        self.assertFalse(any(token in text for token in banned for text in observed), 'AC-IMP-007S-05: input leaked')
        if error is not None:
            self.assertEqual((code, output.getvalue(), err.getvalue()), (2, '', json.dumps({'error': error})+'\n'))
            return None
        self.assertEqual((code, err.getvalue()), (0, ''), err.getvalue())
        self.assertEqual(len(output.getvalue().splitlines()), 1)
        return json.loads(output.getvalue())

    def open_client(self):
        from fastapi.testclient import TestClient
        from kurafolio.web_v2.api import create_app
        from kurafolio.web_v2.auth import digest
        from kurafolio.web_v2.config import Settings

        settings = Settings(self.configs['identity'], self.configs['runtime'], self.key, 'http://localhost',
                            schema_profile='ingestion', source_catalog=self.catalog, worker_role=self.roles['worker_role'],
                            market_role=self.roles['market_role'])
        app = create_app(settings)
        client = self.enterContext(TestClient(app, base_url='http://localhost'))
        auth = app.state.auth
        anonymous, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        auth.store.call('issue_anonymous_v1', digest(anonymous))
        target = auth.store.call('login_target_v1', 'syntheticadmin')
        auth.store.call('login_commit_v1', target['user_id'], target['credential_version'], digest(anonymous), digest(token))
        client.cookies.set(settings.cookie_name, token)
        headers = {'Origin': settings.origin, 'X-CSRF-Token': auth.csrf(token)}
        realm = client.get('/api/v2/sources').json()['realm']
        common = dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm)
        response = client.put('/api/v2/sources/synthetic.qa/capabilities/FILE_IMPORT', headers=headers,
                              json=common | dict(enabled=True, installation_id=INSTALLATION))
        self.assertEqual(response.status_code, 200, response.text)
        response = client.post('/api/v2/source-connections', headers=headers, json=common | dict(
            operation_id=str(uuid.uuid4()), plugin_id='synthetic.qa', capability='FILE_IMPORT',
            installation_id=INSTALLATION, display_label='Synthetic', parser_source_alias=None))
        self.assertEqual(response.status_code, 201, response.text)
        body = dict(operation_id=str(uuid.uuid4()), members=[dict(connection_id=response.json()['resource']['id'],
            installation_id=INSTALLATION, format_version='synthetic-csv-v1', declared_bytes=None)])
        return lambda: client.post('/api/v2/import-sets', headers=headers, json=body)

    def test_ac_imp_007s_01_04_05_06_activate_live_import_route(self):
        """AC-IMP-007S-01, AC-IMP-007S-04, AC-IMP-007S-05, AC-IMP-007S-06."""
        from kurafolio.persistence.ingestion_migration import _structure_digest
        from kurafolio.persistence.fx_migration import verify_inventory

        self.provision()
        post = self.open_client()
        response = post()
        self.assertEqual(response.status_code, 503, response.text)
        self.assertEqual(response.json()['error']['code'], 'instance_not_ready')
        self.assertEqual(self.verb('SELECT version_num FROM wl_pg.alembic_version'), [REVISIONS[-1]])
        expected = dict(ready=True, schema_revision=REVISIONS[-1], wrapper_catalog_digest=CATALOG_DIGEST,
                        runtime_profile_digest=RUNTIME_DIGEST, profiles=1, budget_buckets=4,
                        worker_enabled=True, changed=True)
        self.assertEqual(self.run_cli(), expected)
        state, budgets, workers = self.snapshot()
        self.assertEqual(state, [dict(id=1, ready=True, wrapper_catalog_bytes=codec.encode([profile()]),
                                    wrapper_catalog_digest=CATALOG_DIGEST, runtime_profile_digest=RUNTIME_DIGEST)])
        self.assertEqual(len(state[0]['wrapper_catalog_bytes']), 556)
        self.assertEqual([row['bucket'] for row in budgets], ['control', 'raw', 'read', 'storage'])
        for row in budgets:
            self.assertEqual([row[k] for k in ('used_count', 'reserved_bytes', 'lease_count', 'outstanding_sets')], [0]*4)
        self.assertEqual(workers, [dict(id=uuid.UUID(WORKER), login_role=self.roles['worker_role'],
                                       peer_identity=PEER, enabled=True, credential_epoch=1)])
        response = post()
        self.assertEqual(response.status_code, 201, response.text)
        before = self.snapshot()  # The live route can increment accounting counters.
        self.assertEqual(self.run_cli(), expected | {'changed': False})
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(self.verb('SELECT version_num FROM wl_pg.alembic_version'), [REVISIONS[-1]])
        with self.owner.engine.begin() as conn:
            verify_inventory(conn, **self.roles)
            self.assertEqual(_structure_digest(conn, self.roles['runtime_role']), STRUCTURE)
        guard = self.verb("""SELECT pg_catalog.pg_get_functiondef(p.oid)
            FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
            WHERE n.nspname='wl_ingestion' AND p.proname='_guard_worker_v1'""")
        self.assertEqual(len(guard), 1)
        self.assertIn("'0012_market_fx'", guard[0])

    def test_ac_imp_007s_02_06_ready_last_and_fault_rollback(self):
        """AC-IMP-007S-02, AC-IMP-007S-06: observe the last write before rollback."""
        from sqlalchemy import event
        from kurafolio.persistence.ingestion_activation import activate_ingestion

        self.provision()
        checked_at = self.verb('SELECT wl_identity._clock_timestamp_v1()')[0]
        catalog = codec.encode([profile()])
        points = ('after_inventory', 'after_catalog', 'after_budgets', 'after_worker', 'before_ready', 'before_commit')

        class Fault(RuntimeError):
            pass

        active = []
        remember_connection = active.append
        for point in points:
            with self.subTest(point=point):
                def fault(name):
                    if name != point:
                        return
                    if name in ('before_ready', 'before_commit'):
                        self.assertEqual(len(active), 1)
                        state, budgets, workers = self.snapshot(active[0])
                        self.assertEqual(len(state), 1)
                        self.assertEqual(state[0]['wrapper_catalog_bytes'], catalog)
                        self.assertIs(state[0]['ready'], name == 'before_commit')
                        self.assertEqual(len(budgets), 4)
                        self.assertEqual(len(workers), 1)
                        self.assertIs(workers[0]['enabled'], True)
                    raise Fault(name)

                event.listen(self.owner.engine, 'begin', remember_connection)
                try:
                    with self.assertRaisesRegex(Fault, '^'+point+'$'):
                        activate_ingestion(self.owner, **self.roles, key_digest=self.key_digest,
                            catalog_bytes=catalog, catalog_digest=CATALOG_DIGEST, runtime_digest=RUNTIME_DIGEST,
                            installation_ids={INSTALLATION}, worker_id=WORKER, peer_identity=PEER,
                            credential_epoch=1, readiness=receipt(checked_at), fault=fault)
                finally:
                    event.remove(self.owner.engine, 'begin', remember_connection)
                    active.clear()
                self.assertEqual(self.snapshot(), EMPTY)

    def test_ac_imp_007s_02_05_06_fresh_instance_refusals(self):
        """AC-IMP-007S-02, AC-IMP-007S-05, AC-IMP-007S-06: fresh instance stays inactive."""
        self.provision()
        controls = receipt(datetime.now(timezone.utc))['controls'] | {'network': 'failed'}
        for config in (dict(instance_id=WORKER), dict(credential_epoch='2'), dict(runtime_profile_digest='0'*64),
                       dict(image_digests=['a'*64]), dict(controls=controls, ok=False), dict(ok=False), dict(extra=True)):
            with self.subTest(config=next(iter(config))):
                self.run_cli(evidence=config, error='native_readiness_failed')
                self.assertEqual(self.snapshot(), EMPTY)
        for params, error in (
            (dict(age=3601), 'native_readiness_failed'), (dict(age=-65), 'native_readiness_failed'),
            (dict(profiles=[profile(installation_id='a'*64)]), 'invalid_config'),
            (dict(profiles=[profile(), profile(image_digest='a'*64)]), 'invalid_config'),
            (dict(epoch='0'), 'invalid_input'), (dict(worker=NIL), 'invalid_input'),
        ):
            with self.subTest(case=next(iter(params))):
                self.run_cli(**params, error=error)
                self.assertEqual(self.snapshot(), EMPTY)
        self.verb('INSERT INTO wl_ingestion.workers VALUES(:id,:role,:peer,true,1)',
                  id=INSTANCE, role=self.roles['worker_role'], peer=PEER)
        before = self.snapshot()
        self.run_cli(error='invalid_config')
        self.assertEqual(self.snapshot(), before)

    def test_ac_imp_007s_02_05_ready_instance_refusals_and_worker_reenable(self):
        """AC-IMP-007S-02, AC-IMP-007S-05: refusal preserves an already active instance."""
        self.provision()
        self.run_cli()
        before = self.snapshot()
        self.run_cli(profiles=[profile(format_versions=['synthetic-csv-v2'], image_digest='a'*64)],
                     error='invalid_config')
        self.run_cli(epoch='2', error='invalid_config')
        self.assertEqual(self.snapshot(), before)
        self.verb('UPDATE wl_ingestion.workers SET enabled=false')
        disabled = self.snapshot()
        self.run_cli(worker=INSTANCE, error='invalid_config')
        self.assertEqual(self.snapshot(), disabled)
        self.assertIs(self.run_cli()['changed'], True)
        self.assertEqual(self.snapshot(), before)

    def test_ac_imp_007s_03_06_unserved_revisions_and_unknown(self):
        """AC-IMP-007S-03, AC-IMP-007S-06: reject unserved revisions before row locks."""
        for level in range(13):
            with self.subTest(level=level):
                self.provision(level)
                recorded = REVISIONS[level]
                if level == 12:
                    recorded = '0013_unknown'
                    self.verb('UPDATE wl_pg.alembic_version SET version_num=:revision', revision=recorded)
                self.run_cli(error='schema_unsupported', migrated=level >= 2)
                if level == 0:
                    self.assertEqual(self.verb("SELECT pg_catalog.to_regclass('wl_pg.alembic_version') IS NULL"), [True])
                else:
                    self.assertEqual(self.verb('SELECT version_num FROM wl_pg.alembic_version'), [recorded])
                if level <= 1:
                    self.assertEqual(self.verb("SELECT pg_catalog.to_regnamespace('wl_identity') IS NULL"), [True])
                if level < 4:
                    self.assertEqual(self.verb("SELECT pg_catalog.to_regnamespace('wl_ingestion') IS NULL"), [True])
                else:
                    self.assertEqual(self.snapshot(), EMPTY)

    def test_ac_imp_007s_03_06_mislabeled_and_inventory_mismatch(self):
        """AC-IMP-007S-03, AC-IMP-007S-06: reject corrupt schema and grant inventory."""
        from psycopg import sql

        for level in (1, 4):
            with self.subTest(level=level):
                self.provision(level)
                self.verb('UPDATE wl_pg.alembic_version SET version_num=:revision', revision=REVISIONS[-1])
                self.run_cli(error='migration_target_invalid', migrated=level >= 2)
                self.assertEqual(self.verb('SELECT version_num FROM wl_pg.alembic_version'), [REVISIONS[-1]])
                if level == 1:
                    for schema in ('wl_identity', 'wl_ingestion'):
                        self.assertEqual(self.verb('SELECT pg_catalog.to_regnamespace(:schema) IS NULL', schema=schema), [True])
                else:
                    self.assertEqual(self.snapshot(), EMPTY)

        self.provision()
        # Deliberately damage only the disposable fixture's expected grant matrix.
        self.verb(sql.SQL('GRANT SELECT ON wl_ingestion.workers TO {}').format(
            sql.Identifier(self.roles['runtime_role'])).as_string())
        self.run_cli(error='migration_target_invalid')
        self.assertEqual(self.snapshot(), EMPTY)
        self.provision()
        self.verb(sql.SQL('REVOKE EXECUTE ON FUNCTION wl_ingestion.claim_plan_v1(uuid,text,jsonb,bytea) FROM {}')
                  .format(sql.Identifier(self.roles['worker_role'])).as_string())
        self.run_cli(error='migration_target_invalid')
        self.assertEqual(self.snapshot(), EMPTY)

    def test_ac_imp_007s_03_06_foundation_not_ready(self):
        """AC-IMP-007S-03, AC-IMP-007S-06: refuse an unready foundation."""
        self.provision()
        self.verb('UPDATE wl_pg.instance_state SET ready=false WHERE id=1')
        self.run_cli(error='restore_required')
        self.assertEqual(self.snapshot(), EMPTY)
