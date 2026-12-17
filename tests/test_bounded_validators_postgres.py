"""Gated PostgreSQL coverage of the bounded validator revision (AC-IMP-115-07)."""
from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest.mock import patch
import uuid

import test_postgres_import_routes as routes
import test_preferences_postgres as preferences


ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR_COMMIT = "d0b1366d455d6fd8356200d2299737c2b60131bd"
OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
PREDECESSOR = '0007_account_closures'
EXPECTED = {'schema_revision': '0008_bounded_validators', 'functions': 71}
HISTORY_TABLES = tuple('wl_ingestion.' + name for name in (
    'accepted_plans', 'accepted_inputs', 'snapshot_heads', 'source_revisions',
    'receipts', 'outbox', 'account_closures',
)) + ('wl_pg.accounts',)

PREDECESSOR_DRIVER = """
import json
from pathlib import Path
import sys

args = json.loads(Path(sys.argv[1]).read_text())
root = Path(args['frozen_root']).resolve()
sys.path[:0] = [str(root / 'src'), str(root / 'tests'), str(root)]
import kurafolio

kurafolio_file = Path(kurafolio.__file__).resolve()
if not kurafolio_file.is_relative_to(root / 'src'):
    raise RuntimeError('predecessor import outside frozen tree')

from psycopg.conninfo import conninfo_to_dict
from kurafolio.persistence.config import PostgresConfig
from test_account_closures_postgres import ClosureImportPostgresTests
from test_postgres_import_routes import ImportRoutesPostgresTests as Routes

Routes.root = root
Routes.path = Path(args['fixture_path'])
Routes.fixture = json.loads((Routes.path / 'test-config.json').read_text())
options = conninfo_to_dict(PostgresConfig.from_secret_file(Routes.path / 'migration.conninfo').conninfo)
Routes.admin = dict(options, user='postgres', password=(Routes.path / 'bootstrap.secret').read_text())
Routes.worker_role = args['worker_role']
Routes.key = (Routes.path / 'identity.key').read_bytes()
Routes.oracle = json.loads((root / 'tests/fixtures/ingestion/oracle.json').read_text())

ClosureImportPostgresTests.fixture_type = Routes
case = ClosureImportPostgresTests('test_ac_imp_007t_01_03_05_close_and_replay')
try:
    case.new_portfolio()
    _, p, q, _, _ = case.fixture_s()
    account = q['account', '0']
    _, _, review, plan = case.prepare_holdings(case.p_file(), p, closures=[
        {'account_id': account, 'choice': 'close'},
    ])
    response = case.confirm(review, plan)
    if response.status_code != 200:
        raise AssertionError(f'predecessor confirmation status {response.status_code}')
    fixture = case.fixture
    result = dict(
        dbname=fixture.dbname, tenant=fixture.tenant, portfolio=fixture.portfolio,
        revision=fixture.scalar('SELECT version_num FROM wl_pg.alembic_version'),
        kurafolio_file=str(kurafolio_file),
    )
finally:
    case.doCleanups()
Path(args['result_path']).write_text(json.dumps(result))
"""


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion PostgreSQL acceptance')
class BoundedValidatorsPostgresTests(unittest.TestCase):
    """AC-IMP-115-07: transactional install and exact validator inventory."""

    @classmethod
    def setUpClass(cls):
        cls.fixture_type = preferences.PreferencesPostgresTests
        cls.fixture_type.setUpClass()
        cls.addClassCleanup(cls.fixture_type.doClassCleanups)

    def setUp(self):
        self.fixture = self.fixture_type()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        self.roles = dict(runtime_role=f.runtime, gateway_role=f.gateway, worker_role=f.worker)

    def predecessor(self):
        from kurafolio.persistence.closure_migration import migrate_account_closures

        f = self.fixture
        name, owner, catalog = f.target()
        arguments = (owner, *f.roles, f.key, catalog)
        migrate_account_closures(*arguments)
        return name, owner, arguments

    def runtime_database(self, name):
        from kurafolio.persistence.context import Database

        f = self.fixture
        runtime = Database(f.config(name, f.runtime_options), schema_mode='ingestion')
        self.addCleanup(runtime.close)
        return runtime

    def test_ac_imp_115_07_transactional_install_and_inventory(self):
        from kurafolio.persistence import closure_migration, ingestion_migration, invite_status_migration
        from kurafolio.persistence import preferences_migration, validator_migration as migration
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.errors import PersistenceError

        class Rollback(Exception):
            pass

        name, owner, arguments = self.predecessor()
        for point in ('after_replacement_guards', 'after_functions', 'after_grants', 'before_commit'):
            def fault(reached):
                if reached == point:
                    raise Rollback

            with self.subTest(point=point):
                with self.assertRaises(Rollback):
                    migration.migrate_bounded_validators(*arguments, fault=fault)
                with owner.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                                     PREDECESSOR)
        for _ in range(2):
            self.assertEqual(migration.migrate_bounded_validators(*arguments), dict(EXPECTED, ready=False))
        runtime = self.runtime_database(name)
        f = self.fixture
        with owner.engine.begin() as conn, runtime.engine.begin() as read:
            self.assertEqual(migration.verify_inventory(conn, **self.roles), EXPECTED)
            self.assertEqual(migration.verify_runtime_inventory(read, **self.roles), EXPECTED)
        for earlier in (ingestion_migration.migrate_ingestion, invite_status_migration.migrate_invite_status,
                        preferences_migration.migrate_preferences, closure_migration.migrate_account_closures):
            with self.subTest(migration=earlier.__name__), self.assertRaises(PersistenceError) as raised:
                earlier(*arguments)
            self.assertEqual(raised.exception.code, 'schema_unsupported')
        _, older, catalog = f.target()
        with self.assertRaises(PersistenceError) as raised:
            migration.migrate_bounded_validators(older, *f.roles, f.key, catalog)
        self.assertEqual(raised.exception.code, 'schema_unsupported')

    def test_ac_imp_115_07_drift_refused(self):
        from kurafolio.persistence import validator_migration as migration, validator_schema
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.errors import PersistenceError

        name, owner, arguments = self.predecessor()
        migration.migrate_bounded_validators(*arguments)
        runtime = self.runtime_database(name)
        roles = self.roles
        for validator in validator_schema.REPLACED:
            with self.subTest(validator=validator):
                with owner.engine.begin() as conn:
                    original = execute(conn, """
                        SELECT pg_catalog.pg_get_functiondef(p.oid) FROM pg_catalog.pg_proc p
                        JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                        WHERE n.nspname='wl_ingestion' AND p.proname=:name
                    """, name=validator).scalar_one()
                    drifted, count = re.subn(r'(\$function\$\s*)\Z', r'-- Synthetic inventory drift\n\1', original)
                    self.assertEqual(count, 1)
                    conn.exec_driver_sql(drifted, execution_options={'no_parameters': True})
                checks = ((owner, migration.verify_inventory), (runtime, migration.verify_runtime_inventory))
                try:
                    for database, verify in checks:
                        with self.assertRaises(PersistenceError) as raised, database.engine.begin() as conn:
                            verify(conn, **roles)
                        self.assertEqual(raised.exception.code, 'migration_target_invalid')
                finally:
                    with owner.engine.begin() as conn:
                        conn.exec_driver_sql(original, execution_options={'no_parameters': True})
                for database, verify in checks:
                    with database.engine.begin() as conn:
                        self.assertEqual(verify(conn, **roles), EXPECTED)


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion PostgreSQL acceptance')
class BoundedValidatorsUpgradePostgresTests(unittest.TestCase):
    """AC-IMP-115-07: upgrade accepted history booked by the frozen predecessor."""

    @classmethod
    def setUpClass(cls):
        cls.fixture_type = routes.ImportRoutesPostgresTests
        cls.fixture_type.setUpClass()
        cls.addClassCleanup(cls.fixture_type.doClassCleanups)

    def frozen_booking(self):
        for check in (
            ('cat-file', '-e', f'{PREDECESSOR_COMMIT}^{{commit}}'),
            ('merge-base', '--is-ancestor', PREDECESSOR_COMMIT, 'HEAD'),
        ):
            result = subprocess.run(['git', '-C', str(ROOT), *check], capture_output=True)
            self.assertEqual(result.returncode, 0, 'predecessor commit unavailable')
        with tempfile.TemporaryDirectory(dir=self.fixture_type.path) as directory:
            temp = Path(directory).resolve()
            frozen = temp / 'frozen'
            with subprocess.Popen(
                ['git', '-C', str(ROOT), 'archive', '--format=tar', PREDECESSOR_COMMIT, 'src', 'tests'],
                stdout=subprocess.PIPE,
            ) as archive:
                with tarfile.open(fileobj=archive.stdout, mode='r|') as stream:
                    stream.extractall(frozen, filter='data')
                self.assertEqual(archive.wait(), 0, 'predecessor archive failed')
            persistence = frozen / 'src/kurafolio/persistence'
            self.assertTrue(
                '"ingestion": "0007_account_closures"' in (persistence / 'context.py').read_text()
                and not list((persistence / 'migrations/versions').glob('0008_*')),
                'predecessor is not 0007',
            )
            args, result_path = temp / 'args.json', temp / 'result.json'
            args.write_text(json.dumps(dict(
                frozen_root=str(frozen), fixture_path=str(self.fixture_type.path),
                worker_role=self.fixture_type.worker_role, result_path=str(result_path),
            )))
            try:
                child = subprocess.run(
                    [sys.executable, '-I', '-c', PREDECESSOR_DRIVER, str(args)],
                    capture_output=True, timeout=300,
                )
            except subprocess.TimeoutExpired as error:
                self.fail(f'predecessor booking timed out: {(error.stderr or b"").decode(errors="replace")[-4000:]}')
            self.assertEqual(child.returncode, 0, child.stderr.decode(errors='replace')[-4000:])
            result = json.loads(result_path.read_text())
            self.assertEqual(result['revision'], PREDECESSOR)
            self.assertTrue(Path(result['kurafolio_file']).resolve().is_relative_to(frozen / 'src'),
                            'predecessor import outside frozen tree')
            return result

    def config(self, kind, dbname):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.persistence.config import PostgresConfig

        secret = self.fixture_type.path / (kind + '.conninfo')
        options = conninfo_to_dict(PostgresConfig.from_secret_file(secret).conninfo)
        return PostgresConfig(make_conninfo(**dict(options, dbname=dbname)), pool_size=1)

    @staticmethod
    def history(owner):
        from kurafolio.persistence.context import execute

        with owner.engine.begin() as conn:
            return {name: tuple(execute(conn, f"""
                SELECT count(*), pg_catalog.md5(pg_catalog.string_agg(t::text, ',' ORDER BY t::text))
                FROM {name} t
            """).one()) for name in HISTORY_TABLES}

    def restore_predecessor(self, owner, config, roles):
        import psycopg
        from psycopg import sql
        from kurafolio.persistence.closure_migration import verify_inventory
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.ingestion_restore import PROFILE_0007, backup_ingestion, restore_ingestion
        from test_invite_status_postgres import InviteStatusPostgresTests

        fixture = self.fixture_type
        query = 'SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c'
        with owner.engine.begin() as conn:
            before = execute(conn, query).scalar_one()
        target = 'wl_validator_restore_' + uuid.uuid4().hex[:12]
        with psycopg.connect(**fixture.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(target), sql.Identifier(fixture.fixture['migration_role'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(sql.Identifier(target)))
        target_config = self.config('migration', target)
        backup = fixture.path / ('validators-backup-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        tools = InviteStatusPostgresTests.pg_tools(fixture)
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(config, backup.resolve(), roles)['manifest_sha256']
            manifest = json.loads((backup / 'manifest.json').read_text())
            self.assertEqual({key: manifest[key] for key in PROFILE_0007}, PROFILE_0007)
            self.assertEqual(manifest['relations']['wl_ingestion.account_closures']['rows'], '1')
            result = restore_ingestion(target_config, backup.resolve(), receipt, roles)
        self.assertEqual(result, {'schema_revision': PREDECESSOR, 'ready': False, 'quarantined': True})
        restored = Database(target_config)
        self.addCleanup(restored.close)
        with restored.engine.begin() as conn:
            self.assertEqual(verify_inventory(conn, **roles, quarantined=True),
                             {'schema_revision': PREDECESSOR, 'functions': 71})
            self.assertEqual(execute(conn, query).scalar_one(), before)

    def test_ac_imp_115_07_upgrade_keeps_accepted_history(self):
        from kurafolio.data_sources.catalog_v1 import catalog_digest
        from kurafolio.data_sources.compatibility_v1 import builtin_descriptors
        from kurafolio.data_sources.contract_v1 import Availability, CatalogSnapshot, Definition, installation_id
        from kurafolio.persistence import validator_migration as migration
        from kurafolio.persistence.context import Database, execute

        fixture = self.fixture_type
        booked = self.frozen_booking()
        config = self.config('migration', booked['dbname'])
        owner = Database(config, schema_mode='sources')
        self.addCleanup(owner.close)
        before = self.history(owner)
        for name in ('accepted_plans', 'snapshot_heads', 'source_revisions', 'receipts'):
            self.assertGreater(before['wl_ingestion.' + name][0], 0)
        self.assertEqual(before['wl_ingestion.account_closures'][0], 1)
        print('AC-IMP-115-07 upgrade: ' + ' '.join(f'{table}={count}:{md5}' for table, (count, md5) in before.items()))
        roles = dict(runtime_role=fixture.fixture['runtime_role'], gateway_role=fixture.fixture['identity_role'],
                     worker_role=fixture.worker_role)
        self.restore_predecessor(owner, config, roles)

        descriptor = replace(builtin_descriptors(
            package_distribution='synthetic-import-tests', package_version='1',
            artifact_sha256='a' * 64, execution_image_digest='b' * 64,
            entry_point_target='kurafolio.source_builtin:registrations',
        )[0], plugin_id='synthetic.qa', provider_id='synthetic.qa', adapter_id='synthetic.qa.csv',
            format_versions=('synthetic-csv-v1',))
        catalog = CatalogSnapshot(1, '1', (Definition('synthetic.qa', 'synthetic.qa', 'Synthetic',
                                  'Synthetic test', None),), (descriptor,),
                                  (Availability(installation_id(descriptor), 'ACTIVE', '1'),))
        with owner.engine.begin() as conn:
            self.assertEqual(catalog_digest(catalog),
                             execute(conn, 'SELECT digest FROM wl_sources.catalog_state WHERE id=1').scalar_one())
            self.assertIs(execute(conn, 'SELECT ready FROM wl_ingestion.instance_state WHERE id=1').scalar_one(),
                          True)
        result = migration.migrate_bounded_validators(
            owner, *roles.values(), hashlib.sha256(fixture.key).hexdigest(), catalog)
        self.assertEqual(result, dict(EXPECTED, ready=True))
        with owner.engine.begin() as conn:
            self.assertIs(execute(conn, 'SELECT ready FROM wl_ingestion.instance_state WHERE id=1').scalar_one(),
                          True)
        after = self.history(owner)
        print('AC-IMP-115-07 upgrade: ' + ' '.join(f'{table}={count}:{md5}' for table, (count, md5) in after.items()))
        self.assertEqual(after, before)
        runtime = Database(self.config('runtime', booked['dbname']), schema_mode='ingestion')
        self.addCleanup(runtime.close)
        with owner.engine.begin() as conn, runtime.engine.begin() as read:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                             EXPECTED['schema_revision'])
            self.assertEqual(migration.verify_inventory(conn, **roles), EXPECTED)
            self.assertEqual(migration.verify_runtime_inventory(read, **roles), EXPECTED)
