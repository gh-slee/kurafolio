"""Opt-in APP-011I acceptance on disposable synthetic PostgreSQL (KURAFOLIO_INGESTION_TEST=1).

Two classes: the 0005 revision itself (SQL, inventory, migration, backup and restore) and the
HTTP route on the ingestion runtime profile. A skipped test is not acceptance.
"""
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import tempfile
import unittest
import uuid
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
HASH = '$argon2id$v=19$m=65536,t=3,p=4$' + 'A' * 22 + '$' + 'B' * 43
T = '2099-01-01T00:00:00+00'


def digest(token):
    return hashlib.sha256(token.encode('ascii')).hexdigest()


def new_token():
    return secrets.token_urlsafe(32)


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion PostgreSQL acceptance')
class InviteStatusPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict
        from kurafolio.persistence.config import PostgresConfig
        cls.directory = tempfile.TemporaryDirectory(prefix=os.environ.get('KURAFOLIO_TEST_ISOLATION', 'wl-app-011i-') + '-')
        cls.path = Path(cls.directory.name) / 'fixture'
        cls.addClassCleanup(cls.directory.cleanup)
        script = ROOT / 'scripts/postgres.py'
        subprocess.run([sys.executable, str(script), 'test-identity-environment', '--output', str(cls.path)],
                       check=True, capture_output=True, timeout=180)
        cls.addClassCleanup(subprocess.run, [sys.executable, str(script), 'cleanup-test-environment',
                                             '--config', str(cls.path / 'test-config.json')],
                            check=True, capture_output=True, timeout=60)
        cls.fixture = json.loads((cls.path / 'test-config.json').read_text())
        cls.operator = conninfo_to_dict(PostgresConfig.from_secret_file(cls.path / 'migration.conninfo').conninfo)
        cls.gateway_options = conninfo_to_dict(PostgresConfig.from_secret_file(cls.path / 'identity.conninfo').conninfo)
        cls.runtime_options = conninfo_to_dict(PostgresConfig.from_secret_file(cls.path / 'runtime.conninfo').conninfo)
        cls.admin = dict(cls.operator, user='postgres', password=(cls.path / 'bootstrap.secret').read_text())
        cls.runtime, cls.gateway = cls.fixture['runtime_role'], cls.fixture['identity_role']
        cls.worker = 'synthetic_invite_worker'
        cls.roles = (cls.runtime, cls.gateway, cls.worker)
        cls.key = hashlib.sha256((cls.path / 'identity.key').read_bytes()).hexdigest()
        with psycopg.connect(**cls.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE ROLE {} LOGIN').format(sql.Identifier(cls.worker)))
        cls.databases = []

    def database(self, *, restore=False):
        import psycopg
        from psycopg import sql
        name = 'wl_invite_' + uuid.uuid4().hex[:12]
        with psycopg.connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(name), sql.Identifier(self.fixture['migration_role'])))
            if restore:
                conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(sql.Identifier(name)))
        return name

    def config(self, name, options=None):
        from psycopg.conninfo import make_conninfo
        from kurafolio.persistence.config import PostgresConfig
        return PostgresConfig(make_conninfo(**dict(options or self.operator, dbname=name)), pool_size=1)

    def owner(self, name):
        from kurafolio.persistence.context import Database
        database = Database(self.config(name), schema_mode='sources')
        self.addCleanup(database.close)
        return database

    def target(self, *, upto='0005', seed=True):
        """A new database migrated to 0003, 0004 or 0005 with an administrator."""
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.source_migration import migrate_sources
        name = self.database()
        database = self.owner(name)
        catalog = CatalogSnapshot(1, '0', (), (), ())
        migrate_sources(database, self.runtime, self.gateway, self.key, catalog)
        if seed:
            with database.engine.begin() as conn:
                owner, portfolio = uuid.uuid4(), uuid.uuid4()
                execute(conn, 'INSERT INTO wl_pg.tenant_roots(tenant_id,portfolio_id) VALUES(:t,:p)', t=owner, p=portfolio)
                execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)', t=owner, p=portfolio)
                execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                    credential_incarnation,credential_epoch,created_at)
                    SELECT :t,:p,'SyntheticOperator','syntheticoperator','synthetic-unused',
                    incarnation,restore_epoch,clock_timestamp() FROM wl_pg.instance_state WHERE id=1""", t=owner, p=portfolio)
                execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,admin_user_id=:t WHERE id=1', t=owner)
        if upto in ('0004', '0005'):
            migrate_ingestion(database, *self.roles, self.key, catalog)
        if upto == '0005':
            migrate_invite_status(database, *self.roles, self.key, catalog)
        return name, database, catalog

    def store(self, name, options):
        from kurafolio.persistence.identity import IdentityStore
        store = IdentityStore(self.config(name, options), schema_mode='ingestion')
        self.addCleanup(store.close)
        return store

    def pin(self, database, instant):
        from kurafolio.persistence.context import execute
        with database.engine.begin() as conn:
            execute(conn, "CREATE OR REPLACE FUNCTION wl_identity._clock_timestamp_v1() RETURNS timestamptz LANGUAGE sql "
                          "VOLATILE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS 'SELECT ''" + instant + "''::pg_catalog.timestamptz'")

    def unpin(self, database):
        from kurafolio.persistence.context import execute
        with database.engine.begin() as conn:
            execute(conn, "CREATE OR REPLACE FUNCTION wl_identity._clock_timestamp_v1() RETURNS timestamptz LANGUAGE sql "
                          "VOLATILE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS 'SELECT pg_catalog.clock_timestamp()'")

    def status(self, gateway, token):
        return gateway.call('invite_status_v1', digest(token))

    def code(self, gateway, token):
        from kurafolio.persistence.identity import IdentityError
        with self.assertRaises(IdentityError) as caught:
            gateway.call('invite_status_v1', token if len(token) == 64 else digest(token))
        return caught.exception.code

    def register(self, gateway, token, username):
        nonce = new_token()
        gateway.call('issue_anonymous_v1', digest(nonce))
        return gateway.call('register_commit_v1', digest(token), username, HASH, digest(nonce))

    def test_ac_01_every_state_at_its_boundary(self):
        """AC-APP-011I-01: usable until exactly 86,400 s, then expired; revoked and consumed stay."""
        from kurafolio.persistence.context import execute
        name, database, _ = self.target()
        operator, gateway = self.store(name, self.operator), self.store(name, self.gateway_options)
        self.addCleanup(self.unpin, database)

        self.pin(database, T)
        waiting = new_token()
        operator.call('issue_invite_v1', digest(waiting))
        self.pin(database, '2099-01-01T23:59:59.999999+00')
        self.assertEqual(self.status(gateway, waiting), {'status': 'usable'})
        self.pin(database, '2099-01-02T00:00:00+00')
        self.assertEqual(self.status(gateway, waiting), {'status': 'expired'})

        revoked, invite = new_token(), None
        self.pin(database, '2099-01-03T00:00:00+00')
        invite = operator.call('issue_invite_v1', digest(revoked))['invite_id']
        self.pin(database, '2099-01-03T00:00:01+00')
        operator.call('revoke_invite_v1', invite)
        self.pin(database, '2099-01-04T00:00:01+00')
        self.assertEqual(self.status(gateway, revoked), {'status': 'revoked'})

        consumed = new_token()
        self.pin(database, '2099-01-05T00:00:00+00')
        operator.call('issue_invite_v1', digest(consumed))
        self.pin(database, '2099-01-05T00:00:01+00')
        self.assertEqual(self.register(gateway, consumed, 'Registered.One'), {'registered': True})
        self.pin(database, '2099-01-06T01:00:00+00')
        self.assertEqual(self.status(gateway, consumed), {'status': 'consumed'})
        with database.engine.begin() as conn:
            execute(conn, "UPDATE wl_identity.invites SET incarnation=pg_catalog.gen_random_uuid() WHERE status='consumed'")
        self.assertEqual(self.status(gateway, consumed), {'status': 'consumed'})

    def test_ac_03_a_taken_username_leaves_the_invitation_usable(self):
        """AC-APP-011I-03: registration_rejected for the username; the status stays usable."""
        from kurafolio.persistence.identity import IdentityError
        name, _, _ = self.target()
        operator, gateway = self.store(name, self.operator), self.store(name, self.gateway_options)
        token = new_token()
        operator.call('issue_invite_v1', digest(token))
        with self.assertRaises(IdentityError) as caught:
            self.register(gateway, token, 'syntheticoperator')
        self.assertEqual(caught.exception.code, 'registration_rejected')
        self.assertEqual(self.status(gateway, token), {'status': 'usable'})

    def test_ac_04_nothing_leaks_and_malformed_or_inconsistent_state_fails_closed(self):
        """AC-APP-011I-04: unknown tokens look alike; bad digests, stale incarnations and open setup are refused."""
        from kurafolio.persistence.context import execute
        name, database, _ = self.target()
        operator, gateway = self.store(name, self.operator), self.store(name, self.gateway_options)
        self.assertEqual(self.code(gateway, new_token()), 'registration_rejected')
        self.assertEqual(self.code(gateway, new_token()), 'registration_rejected')
        from kurafolio.persistence.identity import IdentityError
        for malformed in ('x', 'a' * 63, 'A' * 64, '', 'g' * 64):
            with self.assertRaises(IdentityError) as caught:
                gateway.call('invite_status_v1', malformed)
            self.assertEqual(caught.exception.code, 'instance_not_ready')
        token = new_token()
        operator.call('issue_invite_v1', digest(token))
        with database.engine.begin() as conn:
            execute(conn, "UPDATE wl_identity.invites SET incarnation=pg_catalog.gen_random_uuid() WHERE status='issued'")
        self.assertEqual(self.code(gateway, token), 'instance_not_ready')
        with database.engine.begin() as conn:
            execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=false,admin_user_id=NULL WHERE id=1')
        self.assertEqual(self.code(gateway, token), 'setup_required')

    def test_ac_04_a_database_at_the_old_revision_answers_instance_not_ready_everywhere(self):
        """AC-APP-011I-04: every re-guarded function checks 0005, not 0004."""
        from kurafolio.persistence.context import execute
        name, database, _ = self.target()
        queries = [
            ("SELECT wl_identity.invite_status_v1(:d)", {}),
            ("SELECT wl_identity.register_commit_v1(:d,'Someone',:h,:d)", {'h': HASH}),
            ("SELECT wl_sources.sources_catalog_v1(:d,:u,1,'{}'::jsonb,:d,'{}'::jsonb)", {'u': uuid.uuid4()}),
            ("SELECT wl_ingestion._guard_user_v1(:d,:u,1,'{}'::jsonb,:d)", {'u': uuid.uuid4()}),
        ]
        with database.engine.connect() as conn:
            outer = conn.begin()
            nested = conn.begin_nested()
            execute(conn, "UPDATE wl_pg.alembic_version SET version_num='0004_ingestion'")
            for statement, extra in queries:
                value = execute(conn, statement, d=digest('x'), **extra).scalar_one()
                self.assertEqual(value, {'ok': False, 'code': 'instance_not_ready'}, statement)
            nested.rollback()
            outer.rollback()

    def test_ac_04_only_the_gateway_may_execute_the_function(self):
        """AC-APP-011I-04: runtime, worker and PUBLIC have no EXECUTE; the gateway has it."""
        from kurafolio.persistence.context import execute
        name, database, _ = self.target()
        with database.engine.begin() as conn:
            rights = {role: execute(conn, "SELECT has_function_privilege(:r,'wl_identity.invite_status_v1(text)','EXECUTE')",
                                    r=role).scalar_one() for role in (*self.roles, 'public')}
        self.assertEqual(rights, {self.runtime: False, self.gateway: True, self.worker: False, 'public': False})

    def test_ac_04_inventory_is_exact_and_rejects_drift(self):
        """AC-APP-011I-04: 69 functions, the 0004 structure digest, and refusal of three kinds of drift."""
        from kurafolio.persistence import ingestion_migration, invite_status_migration as migration
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.errors import PersistenceError
        name, database, _ = self.target()
        arguments = dict(runtime_role=self.runtime, gateway_role=self.gateway, worker_role=self.worker)
        with database.engine.begin() as conn:
            self.assertEqual(migration.verify_inventory(conn, **arguments),
                             {'schema_revision': '0005_invite_status', 'functions': 69})
            self.assertEqual(ingestion_migration._structure_digest(conn, self.runtime),
                             ingestion_migration.EXPECTED_STRUCTURE_SHA256)
            for change in (
                'GRANT EXECUTE ON FUNCTION wl_identity.invite_status_v1(text) TO PUBLIC',
                'ALTER FUNCTION wl_identity.invite_status_v1(text) RESET search_path',
                "CREATE OR REPLACE FUNCTION wl_identity.invite_status_v1(p_digest pg_catalog.text) RETURNS pg_catalog.jsonb "
                "LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $x$ BEGIN RETURN '{}'::jsonb; END $x$",
            ):
                nested = conn.begin_nested()
                execute(conn, change)
                with self.assertRaisesRegex(PersistenceError, 'migration_target_invalid'):
                    migration.verify_inventory(conn, **arguments)
                nested.rollback()
            self.assertEqual(migration.verify_inventory(conn, **arguments)['functions'], 69)

    def test_ac_04_the_runtime_login_verifies_without_operator_rights(self):
        """AC-APP-011I-04: verify_runtime_inventory equals the operator result; PUBLIC EXECUTE is refused."""
        from kurafolio.persistence import invite_status_migration as migration
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError
        name, owner, _ = self.target()
        arguments = dict(runtime_role=self.runtime, gateway_role=self.gateway, worker_role=self.worker)
        runtime = Database(self.config(name, self.runtime_options))
        self.addCleanup(runtime.close)
        with owner.engine.begin() as conn:
            expected = migration.verify_inventory(conn, **arguments)
        with runtime.engine.begin() as conn:
            self.assertEqual(migration.verify_runtime_inventory(conn, **arguments), expected)
        with runtime.engine.begin() as conn:
            with self.assertRaisesRegex(PersistenceError, 'migration_role_required'):
                migration.verify_inventory(conn, **arguments)
        grant = 'GRANT EXECUTE ON FUNCTION wl_identity.invite_status_v1(text) TO PUBLIC'
        with owner.engine.begin() as conn:
            execute(conn, grant)
        try:
            with runtime.engine.begin() as conn:
                with self.assertRaisesRegex(PersistenceError, 'migration_target_invalid'):
                    migration.verify_runtime_inventory(conn, **arguments)
        finally:
            with owner.engine.begin() as conn:
                execute(conn, grant.replace('GRANT', 'REVOKE').replace(' TO ', ' FROM '))
        with runtime.engine.begin() as conn:
            self.assertEqual(migration.verify_runtime_inventory(conn, **arguments), expected)

    def test_ac_02_only_a_verified_0004_database_upgrades(self):
        """AC-APP-011I-02: 0002 and 0003 are refused untouched; 0005 is idempotent and 0004's command stops."""
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        catalog = CatalogSnapshot(1, '0', (), (), ())
        legacy = Database(self.config(self.fixture['database']), schema_mode='identity')
        self.addCleanup(legacy.close)
        _, old, _ = self.target(upto='0003')
        for database, revision in ((legacy, '0002_identity'), (old, '0003_source_lifecycle')):
            with self.assertRaisesRegex(PersistenceError, 'schema_unsupported'):
                migrate_invite_status(database, *self.roles, self.key, catalog)
            with database.engine.begin() as conn:
                self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalars().all(), [revision])
        _, fresh, _ = self.target(upto='0004')
        expected = {'schema_revision': '0005_invite_status', 'functions': 69, 'ready': False}
        self.assertEqual(migrate_invite_status(fresh, *self.roles, self.key, catalog), expected)
        self.assertEqual(migrate_invite_status(fresh, *self.roles, self.key, catalog), expected)
        with self.assertRaisesRegex(PersistenceError, 'schema_unsupported'):
            migrate_ingestion(fresh, *self.roles, self.key, catalog)

    def test_ac_02_a_failure_after_the_grants_leaves_0004_intact(self):
        """AC-APP-011I-02: one transaction; the 0004 inventory still verifies and the function is absent."""
        from kurafolio.persistence import ingestion_migration
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        _, database, catalog = self.target(upto='0004')
        def fault(phase):
            if phase == 'after_grants': raise RuntimeError('synthetic rollback')
        with self.assertRaisesRegex(RuntimeError, 'synthetic rollback'):
            migrate_invite_status(database, *self.roles, self.key, catalog, fault=fault)
        with database.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalars().all(), ['0004_ingestion'])
            self.assertIsNone(execute(conn, "SELECT to_regprocedure('wl_identity.invite_status_v1(text)')").scalar_one())
            ingestion_migration.verify_inventory(conn, runtime_role=self.runtime, gateway_role=self.gateway,
                                                 worker_role=self.worker)

    def test_ac_02_the_operator_command_prints_the_result(self):
        """AC-APP-011I-02: python -m kurafolio.web_v2 operator migrate-invite-status."""
        from kurafolio.data_sources.contract_v1 import canonical, primitive
        name, _, catalog = self.target(upto='0004')
        files = self.path / ('cli-' + name)
        files.mkdir(mode=0o700)
        secret = files / 'operator.conninfo'
        secret.write_text(self.config(name).conninfo)
        secret.chmod(0o600)
        catalog_file = files / 'catalog.json'
        catalog_file.write_bytes(canonical(primitive(catalog)))
        catalog_file.chmod(0o600)
        result = subprocess.run(
            [sys.executable, '-m', 'kurafolio.web_v2', 'operator', 'migrate-invite-status', '--secret-file', str(secret),
             '--key-file', str(self.path / 'identity.key'), '--source-catalog-file', str(catalog_file),
             '--runtime-role', self.runtime, '--identity-role', self.gateway, '--worker-role', self.worker],
            cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')}, check=True, capture_output=True, timeout=60)
        self.assertEqual(json.loads(result.stdout), {'schema_revision': '0005_invite_status', 'functions': 69, 'ready': False})

    def seed_for_backup(self, database):
        from kurafolio.persistence.context import execute
        import test_postgres_migration as provider
        with database.engine.begin() as conn:
            execute(conn, "INSERT INTO wl_ingestion.instance_state VALUES"
                          "(1,convert_to('[]','UTF8'),encode(sha256(convert_to('[]','UTF8')),'hex'),repeat('a',64),false)")
            execute(conn, 'INSERT INTO wl_ingestion.workers VALUES(:id,:role,:peer,true,1)',
                    id=uuid.uuid4(), role=self.worker, peer='synthetic-peer')
            execute(conn, 'INSERT INTO wl_ingestion.roots(tenant_id,portfolio_id,accepted_generation,mapping_generation,control_generation) '
                          'SELECT id,portfolio_id,0,0,0 FROM wl_identity.users')
            execute(conn, "UPDATE wl_ingestion.instance_state SET ready=true")
            execute(conn, "INSERT INTO wl_identity.invites SELECT :id,repeat('2',64),NULL,now(),now()+interval '86400 seconds',"
                          "incarnation,restore_epoch,'issued',NULL,NULL FROM wl_pg.instance_state", id=uuid.uuid4())
            provider.IngestionProviderPostgresTests._seed_restore_history(None, conn)

    def pg_tools(self):
        tools = self.path / ('tools-' + uuid.uuid4().hex[:8])
        tools.mkdir()
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\nexec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                               '-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING ' + self.fixture['container'] + ' ' + name + ' "$@"\n')
            wrapper.chmod(0o700)
        return tools

    def round_trip(self, upto, revision, functions):
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        name, source, _ = self.target(upto=upto)
        self.seed_for_backup(source)
        backup = self.path / ('backup-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        backup = backup.resolve()
        roles = dict(runtime_role=self.runtime, gateway_role=self.gateway, worker_role=self.worker)
        with patch.dict(os.environ, {'PATH': str(self.pg_tools()) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.config(name), backup, roles)['manifest_sha256']
            manifest = json.loads((backup / 'manifest.json').read_text())
            self.assertEqual((manifest['revision'], manifest['functions']), (revision, str(functions)))
            target = self.database(restore=True)
            result = restore_ingestion(self.config(target), backup, receipt, roles)
        self.assertEqual(result, {'schema_revision': revision, 'ready': False, 'quarantined': True})
        restored = self.owner(target)
        with restored.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalars().all(), [revision])
            self.assertEqual(execute(conn, "SELECT count(*) FROM wl_identity.invites WHERE status='issued'").scalar_one(), 0)
            self.assertEqual(execute(conn, "SELECT count(*) FROM wl_identity.invites WHERE revocation_reason='restore'").scalar_one(), 1)

    def test_ac_04_a_0005_backup_restores_quarantined(self):
        """AC-APP-011I-04: manifest revision 0005 with 69 functions; issued invitations are revoked as restore."""
        self.round_trip('0005', '0005_invite_status', 69)

    def test_ac_04_a_0004_backup_still_restores(self):
        """AC-APP-011I-04: existing backups keep their 0004 profile and result."""
        self.round_trip('0004', '0004_ingestion', 68)


@unittest.skipUnless(OPT_IN and importlib.util.find_spec('fastapi'), 'Opt-in isolated ingestion PostgreSQL HTTP acceptance')
class InviteStatusHttpTests(unittest.TestCase):
    """Serve create_app on the ingestion profile; the fixture comes from the import-route tests."""
    @classmethod
    def setUpClass(cls):
        import test_postgres_import_routes as routes
        cls.routes = routes.ImportRoutesPostgresTests
        cls.routes.setUpClass.__func__(cls)
        cls.login_client = cls.routes.login_client
        cls.scalar = cls.routes.scalar

    def setUp(self):
        self.routes.setUp(self)

    def anonymous(self, peer='127.0.0.1'):
        from fastapi.testclient import TestClient
        client = TestClient(self.app, base_url='http://localhost', client=(peer, 1234))
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        token = client.get('/api/v2/auth/csrf').json()['csrf_token']
        client.headers_for = {'Origin': self.settings.origin, 'X-CSRF-Token': token}
        return client

    def check(self, client, token, **kwargs):
        return client.post('/api/v2/auth/invitation-status', json={'invite_token': token},
                           headers=client.headers_for, **kwargs)

    def register_body(self, token, username):
        return {'invite_token': token, 'username': username, 'password': self.password}

    def issue(self):
        response = self.client.post('/api/v2/admin/invitations', json={'issue_request_id': str(uuid.uuid4())}, headers=self.headers)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['invite_token'], response.json()['id']

    def test_ac_01_each_state_is_a_closed_status_body(self):
        """AC-APP-011I-01: usable, revoked, consumed and expired answer exactly {status}."""
        usable, _ = self.issue()
        revoked, revoked_id = self.issue()
        consumed, _ = self.issue()
        expiring, _ = self.issue()
        self.assertEqual(self.client.post('/api/v2/admin/invitations/' + revoked_id + '/revoke', json={}, headers=self.headers).status_code, 204)
        registrar = self.anonymous('127.0.0.9')
        response = registrar.post('/api/v2/auth/register', json=self.register_body(consumed, 'registered.two'), headers=registrar.headers_for)
        self.assertEqual(response.status_code, 201, response.text)
        for peer, token, state in (('127.0.0.2', usable, 'usable'), ('127.0.0.3', revoked, 'revoked'),
                                   ('127.0.0.4', consumed, 'consumed')):
            response = self.check(self.anonymous(peer), token)
            self.assertEqual((response.status_code, response.json()), (200, {'status': state}), state)
        with self.owner.engine.begin() as conn:
            self.execute(conn, "CREATE OR REPLACE FUNCTION wl_identity._clock_timestamp_v1() RETURNS timestamptz LANGUAGE sql "
                               "VOLATILE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS "
                               "'SELECT pg_catalog.clock_timestamp()+interval ''90000 seconds'''")
        response = self.check(self.anonymous('127.0.0.5'), expiring)
        self.assertEqual((response.status_code, response.json()), (200, {'status': 'expired'}))

    def test_ac_01_a_database_left_at_0004_is_refused_until_it_is_upgraded(self):
        """AC-APP-011I-01: the ingestion profile refuses 0004 and 0005 until upgraded."""
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from dataclasses import replace
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database
        from kurafolio.persistence.identity import IdentityError
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.source_migration import migrate_sources
        from kurafolio.web_v2.api import create_app
        from fastapi.testclient import TestClient
        name = 'wl_test_app011i_' + uuid.uuid4().hex[:12]
        with psycopg.connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(sql.Identifier(name), sql.Identifier(self.fixture['migration_role'])))
        from psycopg.conninfo import conninfo_to_dict
        configs = {kind: PostgresConfig(make_conninfo(**dict(conninfo_to_dict(PostgresConfig.from_secret_file(
            self.path / (kind + '.conninfo')).conninfo), dbname=name)), pool_size=1) for kind in ('migration', 'runtime', 'identity')}
        database = Database(configs['migration'], schema_mode='sources')
        self.addCleanup(database.close)
        key, empty = hashlib.sha256(self.key).hexdigest(), CatalogSnapshot(1, '0', (), (), ())
        migrate_sources(database, self.fixture['runtime_role'], self.fixture['identity_role'], key, empty)
        with database.engine.begin() as conn:
            owner, portfolio = uuid.uuid4(), uuid.uuid4()
            self.execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=owner, p=portfolio)
            self.execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)', t=owner, p=portfolio)
            self.execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                credential_incarnation,credential_epoch,created_at) SELECT :t,:p,'SyntheticAdmin','syntheticadmin',:h,
                incarnation,restore_epoch,clock_timestamp() FROM wl_pg.instance_state WHERE id=1""", t=owner, p=portfolio, h=self.encoded)
            self.execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,admin_user_id=:t WHERE id=1', t=owner)
        roles = (self.fixture['runtime_role'], self.fixture['identity_role'], self.worker_role)
        migrate_ingestion(database, *roles, key, empty)
        settings = replace(self.settings, identity=configs['identity'], financial=configs['runtime'], source_catalog=empty)
        with self.assertRaises(IdentityError):
            create_app(settings)
        migrate_invite_status(database, *roles, key, empty)
        # The profile now serves 0011, so a 0005 database is still refused.
        with self.assertRaises(IdentityError):
            create_app(settings)
        from kurafolio.persistence.preferences_migration import migrate_preferences
        migrate_preferences(database, *roles, key, empty)
        from kurafolio.persistence.closure_migration import migrate_account_closures
        migrate_account_closures(database, *roles, key, empty)
        from kurafolio.persistence.validator_migration import migrate_bounded_validators
        migrate_bounded_validators(database, *roles, key, empty)
        from kurafolio.persistence.market_migration import migrate_market
        migrate_market(database, *roles, self.market_role, key, empty)
        from kurafolio.persistence.scale_migration import migrate_import_scale
        migrate_import_scale(database, *roles, self.market_role, key, empty)
        from kurafolio.persistence.streams_migration import migrate_competing_streams
        migrate_competing_streams(database, *roles, self.market_role, key, empty)
        from kurafolio.persistence.fx_migration import migrate_market_fx
        migrate_market_fx(database, *roles, self.market_role, key, empty)
        client = TestClient(create_app(settings), base_url='http://localhost')
        client.__enter__()
        self.addCleanup(client.__exit__, None, None, None)
        self.assertEqual(client.get('/readyz').status_code, 200)

    def test_ac_03_a_taken_username_is_rejected_and_the_status_stays_usable(self):
        """AC-APP-011I-03: 400 registration_rejected on register; the same token is still usable."""
        token, _ = self.issue()
        client = self.anonymous()
        response = client.post('/api/v2/auth/register', json=self.register_body(token, 'SyntheticAdmin'), headers=client.headers_for)
        self.assertEqual((response.status_code, response.json()['error']['code']), (400, 'registration_rejected'))
        response = self.check(client, token)
        self.assertEqual((response.status_code, response.json()), (200, {'status': 'usable'}))

    def test_ac_04_an_unknown_token_is_the_registration_rejection(self):
        """AC-APP-011I-04: two unknown tokens give the same body apart from request_id."""
        client = self.anonymous()
        bodies = []
        for _ in range(2):
            response = self.check(client, new_token())
            self.assertEqual(response.status_code, 400)
            body = response.json()
            body['error'].pop('request_id')
            bodies.append(body)
        self.assertEqual(bodies[0], bodies[1])
        self.assertEqual(bodies[0]['error']['code'], 'registration_rejected')

    def test_ac_04_only_anonymous_same_origin_callers_with_a_closed_body(self):
        """AC-APP-011I-04: signed-in 403, missing CSRF 403, wrong Origin 403, extra field and query 422."""
        token, _ = self.issue()
        path = '/api/v2/auth/invitation-status'
        response = self.client.post(path, json={'invite_token': token}, headers=self.headers)
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'anonymous_session_required'))
        client = self.anonymous()
        response = client.post(path, json={'invite_token': token}, headers={'Origin': self.settings.origin})
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'csrf_rejected'))
        response = client.post(path, json={'invite_token': token}, headers={**client.headers_for, 'Origin': 'http://wrong'})
        self.assertEqual((response.status_code, response.json()['error']['code']), (403, 'origin_rejected'))
        self.assertEqual(client.post(path, json={'invite_token': token, 'username': 'x'}, headers=client.headers_for).status_code, 422)
        self.assertEqual(client.post(path + '?x=1', json={'invite_token': token}, headers=client.headers_for).status_code, 422)

    def test_ac_04_checks_share_the_registration_budget(self):
        """AC-APP-011I-04: five attempts per peer in 15 minutes, shared with register; other peers are unaffected."""
        token, _ = self.issue()
        client = self.anonymous('127.0.0.20')
        codes = [self.check(client, token).status_code for _ in range(5)]
        self.assertEqual(codes, [200] * 5)
        response = self.check(client, token)
        self.assertEqual((response.status_code, response.json()['error']['code']), (429, 'rate_limited'))
        response = client.post('/api/v2/auth/register', json=self.register_body(token, 'budget.user'), headers=client.headers_for)
        self.assertEqual((response.status_code, response.json()['error']['code']), (429, 'rate_limited'))
        self.assertEqual(self.check(self.anonymous('127.0.0.21'), token).status_code, 200)
        mixed = self.anonymous('127.0.0.22')
        self.assertEqual([self.check(mixed, token).status_code for _ in range(4)], [200] * 4)
        response = mixed.post('/api/v2/auth/register', json=self.register_body(token, 'SyntheticAdmin'), headers=mixed.headers_for)
        self.assertEqual(response.status_code, 400)
        self.assertEqual(self.check(mixed, token).status_code, 429)


if __name__ == '__main__':
    unittest.main()
