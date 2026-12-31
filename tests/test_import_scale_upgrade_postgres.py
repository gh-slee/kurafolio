"""AC-IMP-117-08: upgrade an accepted-history 0009 database to 0010_import_scale."""
from __future__ import annotations

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tarfile
import tempfile
import time
import unittest
from types import SimpleNamespace
from unittest.mock import patch
import uuid

import test_postgres_import_routes as routes


ROOT = Path(__file__).resolve().parents[1]
PREDECESSOR_COMMIT = "81022585097b40a879b4e69d08bfd924ae619cba"
OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
PREDECESSOR = '0009_market_prices'
REVISION = '0010_import_scale'
HISTORY_TABLES = tuple('wl_ingestion.' + name for name in (
    'accepted_plans', 'accepted_inputs', 'source_revisions', 'snapshot_heads',
    'activity_heads', 'lineage', 'account_closures',
))

DRIVER = '''
import json
from copy import deepcopy
from pathlib import Path
import sys
from unittest.mock import patch

args = json.loads(Path(sys.argv[1]).read_text())
root = Path(args['frozen_root']).resolve()
sys.path[:0] = [str(root / 'src'), str(root / 'tests'), str(root)]
import kurafolio

kurafolio_file = Path(kurafolio.__file__).resolve()
if not kurafolio_file.is_relative_to(root / 'src'):
    raise RuntimeError('predecessor import outside frozen tree')

from psycopg.conninfo import conninfo_to_dict
from kurafolio.persistence.config import PostgresConfig
from kurafolio.ingestion.codec import digest
from kurafolio.ingestion.review_bundle import build_review_bundle
from test_account_closures_postgres import ClosureImportPostgresTests, ORACLE, holdings_minimal
from test_ingestion_review_bundle import sequential_allocator
from test_postgres_import_routes import ImportRoutesPostgresTests as Routes

Routes.root = root
Routes.path = Path(args['fixture_path'])
Routes.fixture = json.loads((Routes.path / 'test-config.json').read_text())
options = conninfo_to_dict(PostgresConfig.from_secret_file(Routes.path / 'migration.conninfo').conninfo)
Routes.admin = dict(options, user='postgres', password=(Routes.path / 'bootstrap.secret').read_text())
Routes.worker_role = args['worker_role']
Routes.market_role = args['market_role']
Routes.key = (Routes.path / 'identity.key').read_bytes()
Routes.oracle = json.loads((root / 'tests/fixtures/ingestion/oracle.json').read_text())

ClosureImportPostgresTests.fixture_type = Routes
case = ClosureImportPostgresTests('test_ac_imp_007t_01_03_05_close_and_replay')
try:
    case.new_portfolio()
    f = case.fixture
    result = dict(dbname=f.dbname, tenant=f.tenant, portfolio=f.portfolio,
                  worker_id=case.sql.worker_id)
    if args['scenario'] == 'overlimit':
        tickers = tuple(f'OV{i:02}' for i in range(61))
        minimal = holdings_minimal('OVER', [
            [(f'Account {i:02}', 'all', tickers if i < 9 else tickers[:60])]
            for i in range(16)
        ], day=1)
        rows = len(minimal['records']) + len(minimal['coverage']) + len(minimal['snapshots'])
        assert rows == 1001, rows
        case.wait_for_raw_window()
        set_id, _ = case.upload(minimal)
        result['set_id'] = set_id
    elif args['scenario'] == 'history':
        def merge(existing, mapped, keys=('account', 'instrument')):
            for (kind, local), value in mapped.items():
                if kind in keys:
                    existing[(kind, local)] = value

        def paid(*args, **kwargs):
            case.wait_for_raw_window()
            result = case.paid(*args, **kwargs)
            case.worker._cleanup_once()
            return result

        first = holdings_minimal('F1', [[('P', 'all', ('PA', 'PB')),
                                          ('Q', 'category', ('QA', 'QB'))]], day=1)
        mapped, evidence_at, _, _ = paid(first)
        existing = dict(mapped)
        # 2: re-import the exact accepted file.
        reimported, _, _, _ = paid(deepcopy(first), existing=dict(existing))
        merge(existing, reimported)
        # 3: an activity set using the same account and instrument mappings.
        activity = deepcopy(ORACLE['minimal-parser2.json'])
        activity['accounts'] = deepcopy(first['accounts'])
        activity['assets'] = deepcopy(first['assets'][:1])
        activity['coverage'][0].update(kind='activity', scope_id='F3-activity')
        activity['records'][0].update(
            kind='TRANSFER', source_type='transfer', source_kind='activity', lifecycle=None,
            acquisition_cost=None, acquisition_cost_cad=None,
            legs=[dict(account_local_id='0', asset_local_id='0', quantity='-1', role='TRANSFER'),
                  dict(account_local_id='1', asset_local_id='0', quantity='1', role='TRANSFER')],
        )
        activity_existing = {
            ('account', '0'): existing[('account', '0')],
            ('account', '1'): existing[('account', '1')],
            ('instrument', '0'): existing[('instrument', '0')],
        }
        mapped_activity, _, _, _ = paid(activity, existing=activity_existing)
        merge(existing, mapped_activity)
        base_existing = {
            ('account', '0'): existing[('account', '0')],
            ('instrument', '0'): existing[('instrument', '0')],
        }
        # 4-10: seven more holdings sets touching the same account.
        for number in range(4, 11):
            minimal = holdings_minimal(f'H{number}', [[
                ('P', 'all', ('PA', f'U{number}')),
            ]], day=number)
            mapped, _, _, _ = paid(minimal, existing=dict(base_existing))
            merge(existing, mapped, keys=('account',))
            base_existing[('account', '0')] = existing[('account', '0')]
        # 11: close Q from a file that does not cover Q.
        closing = holdings_minimal('CLOSE', [[('P', 'all', ('PA',))]], day=12)
        mapped_close, _, review_close, plan_close = paid(
            closing, existing=dict(base_existing),
            closures=[{'account_id': existing[('account', '1')], 'choice': 'close'}])
        assert plan_close['version'] == 2
        # 12: one more ordinary accepted holdings set.
        last = holdings_minimal('HLAST', [[('P', 'all', ('PA', f'ULAST'))]], day=13)
        paid(last, existing=dict(base_existing))

        # Leave one new set open and READY.
        target = holdings_minimal('OPEN', [[('P', 'all', ('PA',))]], day=14)
        case.wait_for_raw_window()
        set_id, _ = case.upload(target)
        initial, initial_plan = case.prepare(set_id)
        assert initial['state'] == 'NEEDS_MAPPING' and initial_plan is None
        case.decide(set_id, initial, existing={
            ('account', '0'): existing[('account', '0')],
            ('instrument', '0'): existing[('instrument', '0')],
        })
        captured = []
        original = case.sql.call

        def capture(name, request, *args, **kwargs):
            value = original(name, request, *args, **kwargs)
            if name == 'read_plan_basis_v1':
                captured.append(value)
            return value

        with patch.object(case.sql, 'call', capture):
            review, plan = case.prepare(set_id)
        assert review['state'] == 'READY' and plan is not None
        bundle = build_review_bundle(captured, preview_id=review['id'],
                                     allocate_id=sequential_allocator())
        result.update(set_id=set_id, preview_id=review['id'],
                      content_digest=digest(bundle['review']['content']))
    else:
        raise ValueError(args['scenario'])
    result['realm_digest'] = case.worker.config.realm_digest
finally:
    case.doCleanups()
Path(args['result_path']).write_text(json.dumps(result, sort_keys=True))
'''


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion PostgreSQL acceptance')
class ImportScaleUpgradePostgresTests(unittest.TestCase):
    """AC-IMP-117-08: transactional 0009 -> 0010 upgrade over frozen accepted history."""

    @classmethod
    def setUpClass(cls):
        cls.fixture_type = routes.ImportRoutesPostgresTests
        cls.fixture_type.setUpClass()
        cls.addClassCleanup(cls.fixture_type.doClassCleanups)
        for check in (('cat-file', '-e', f'{PREDECESSOR_COMMIT}^{{commit}}'),
                      ('merge-base', '--is-ancestor', PREDECESSOR_COMMIT, 'HEAD')):
            result = subprocess.run(['git', '-C', str(ROOT), *check], capture_output=True)
            if result.returncode != 0:
                raise RuntimeError('predecessor commit unavailable')
        cls.frozen_dir = tempfile.TemporaryDirectory(prefix='imp-117-frozen-')
        cls.addClassCleanup(cls.frozen_dir.cleanup)
        frozen = Path(cls.frozen_dir.name) / 'tree'
        with subprocess.Popen(
                ['git', '-C', str(ROOT), 'archive', '--format=tar', PREDECESSOR_COMMIT,
                 'src', 'tests'], stdout=subprocess.PIPE) as archive:
            with tarfile.open(fileobj=archive.stdout, mode='r|') as stream:
                stream.extractall(frozen, filter='data')
            if archive.wait() != 0:
                raise RuntimeError('predecessor archive failed')
        cls.frozen = frozen
        persistence = frozen / 'src/kurafolio/persistence'
        if ('"ingestion": "0009_market_prices"' not in (persistence / 'context.py').read_text()
                or list((persistence / 'migrations/versions').glob('0010_*'))):
            raise RuntimeError('predecessor is not 0009')

    def run_predecessor(self, scenario):
        with tempfile.TemporaryDirectory(dir=self.fixture_type.path) as directory:
            args = Path(directory) / 'args.json'
            result = Path(directory) / 'result.json'
            args.write_text(json.dumps(dict(
                scenario=scenario, frozen_root=str(self.frozen),
                fixture_path=str(self.fixture_type.path),
                worker_role=self.fixture_type.worker_role,
                market_role=self.fixture_type.market_role,
                result_path=str(result))))
            child = subprocess.run(
                [sys.executable, '-I', '-c', DRIVER, str(args)],
                capture_output=True, timeout=600,
            )
            self.assertEqual(child.returncode, 0,
                             child.stderr.decode(errors='replace')[-6000:])
            return json.loads(result.read_text())

    def config(self, kind, dbname):
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.persistence.config import PostgresConfig

        if kind == 'worker':
            base = self.config('runtime', dbname)
            options = conninfo_to_dict(base.conninfo)
            options.update(user=self.fixture_type.worker_role, password='example-worker-only')
            return PostgresConfig(make_conninfo(**options), pool_size=1)
        secret = self.fixture_type.path / (kind + '.conninfo')
        options = conninfo_to_dict(PostgresConfig.from_secret_file(secret).conninfo)
        return PostgresConfig(make_conninfo(**dict(options, dbname=dbname)), pool_size=1)

    def owner_database(self, dbname):
        from kurafolio.persistence.context import Database

        owner = Database(self.config('migration', dbname), schema_mode='sources')
        self.addCleanup(owner.close)
        return owner

    def catalog(self):
        from kurafolio.data_sources.compatibility_v1 import builtin_descriptors
        from kurafolio.data_sources.contract_v1 import (
            Availability, CatalogSnapshot, Definition, installation_id,
        )

        descriptor = replace(builtin_descriptors(
            package_distribution='synthetic-import-tests', package_version='1',
            artifact_sha256='a' * 64, execution_image_digest='b' * 64,
            entry_point_target='kurafolio.source_builtin:registrations',
        )[0], plugin_id='synthetic.qa', provider_id='synthetic.qa',
            adapter_id='synthetic.qa.csv', format_versions=('synthetic-csv-v1',))
        installation = installation_id(descriptor)
        return CatalogSnapshot(
            1, '1', (Definition('synthetic.qa', 'synthetic.qa', 'Synthetic',
                                'Synthetic test', None),),
            (descriptor,), (Availability(installation, 'ACTIVE', '1'),),
        )

    def attach(self, dbname, realm_digest):
        from fastapi.testclient import TestClient
        from kurafolio.ingestion.worker import ImportWorker
        from kurafolio.ingestion.worker_sql import WorkerSQL
        from kurafolio.persistence.context import Database, execute
        from kurafolio.web_v2.api import create_app
        from kurafolio.web_v2.auth import digest
        from kurafolio.web_v2.config import Settings

        configs = {kind: self.config(kind, dbname)
                   for kind in ('migration', 'runtime', 'identity', 'worker')}
        catalog = self.catalog()
        settings = Settings(
            configs['identity'], configs['runtime'], self.fixture_type.key, 'http://localhost',
            schema_profile='ingestion', source_catalog=catalog,
            worker_role=self.fixture_type.worker_role, market_role=self.fixture_type.market_role,
        )
        app = create_app(settings)
        client = self.enterContext(TestClient(app, base_url='http://localhost'))
        auth = app.state.auth
        anonymous, token = __import__('secrets').token_urlsafe(32), __import__('secrets').token_urlsafe(32)
        auth.store.call('issue_anonymous_v1', digest(anonymous))
        target = auth.store.call('login_target_v1', 'syntheticadmin')
        auth.store.call('login_commit_v1', target['user_id'], target['credential_version'],
                        digest(anonymous), digest(token))
        client.cookies.set(settings.cookie_name, token)
        headers = {'Origin': settings.origin, 'X-CSRF-Token': auth.csrf(token)}
        principal = auth.resolve(token)
        owner = self.owner_database(dbname)
        with owner.engine.begin() as conn:
            worker_id = execute(conn, 'SELECT id::text FROM wl_ingestion.workers').scalar_one()
        worker_db = Database(configs['worker'], schema_mode='ingestion')
        self.addCleanup(worker_db.close)
        journal = self.fixture_type.path / ('upgrade-journal-' + uuid.uuid4().hex)
        journal.mkdir(mode=0o700)
        sql = WorkerSQL(worker_db, worker_id)
        worker = ImportWorker(
            SimpleNamespace(realm_digest=realm_digest, journal_directory=journal,
                            credential_epoch='1'),
            sql=sql, profiles=[], descriptors=[],
        )
        return SimpleNamespace(
            app=app, client=client, headers=headers, auth=auth, principal=principal,
            owner=owner, worker=worker, sql=sql, catalog=catalog, configs=configs,
        )

    @staticmethod
    def history(owner):
        from kurafolio.persistence.context import execute

        with owner.engine.begin() as conn:
            return {name: tuple(execute(conn, f"""
                SELECT count(*), pg_catalog.md5(pg_catalog.string_agg(t::text, ',' ORDER BY t::text))
                FROM {name} t
            """).one()) for name in HISTORY_TABLES}

    @staticmethod
    def table_set(owner):
        from kurafolio.persistence.context import execute

        with owner.engine.begin() as conn:
            return {name: tuple(execute(conn, f"""
                SELECT count(*), pg_catalog.md5(pg_catalog.string_agg(t::text, ',' ORDER BY t::text))
                FROM {name} t
            """).one()) for name in HISTORY_TABLES + (
                'wl_ingestion.sets', 'wl_ingestion.members', 'wl_ingestion.stages',
                'wl_ingestion.roots',
            )}

    def migration_arguments(self, env, dbname, catalog):
        return (env.owner, self.fixture_type.fixture['runtime_role'],
                self.fixture_type.fixture['identity_role'],
                self.fixture_type.worker_role, self.fixture_type.market_role,
                hashlib.sha256(self.fixture_type.key).hexdigest(), catalog)

    def test_ac_imp_117_08_upgrade_keeps_history_backfills_and_reprepares(self):
        import importlib.util
        from kurafolio.persistence import ingestion_schema, market_migration, scale_migration, streams_migration
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError

        migration_path = (ROOT / 'src/kurafolio/persistence/migrations/versions/'
                          '0010_import_scale.py')
        spec = importlib.util.spec_from_file_location('scale_migration_module', migration_path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual((module.revision, module.down_revision),
                         ('0010_import_scale', '0009_market_prices'))
        booked = self.run_predecessor('history')
        dbname = booked['dbname']
        owner = self.owner_database(dbname)
        catalog = self.catalog()
        roles = dict(runtime_role=self.fixture_type.fixture['runtime_role'],
                     gateway_role=self.fixture_type.fixture['identity_role'],
                     worker_role=self.fixture_type.worker_role,
                     market_role=self.fixture_type.market_role)
        before = self.history(owner)
        for name in ('wl_ingestion.activity_heads', 'wl_ingestion.account_closures',
                     'wl_ingestion.snapshot_heads', 'wl_ingestion.accepted_plans'):
            self.assertGreater(before[name][0], 0)
        self.assertGreaterEqual(before['wl_ingestion.accepted_plans'][0], 12)
        print('AC-IMP-117-08 history: ' + ' '.join(
            f'{table.rsplit(".", 1)[-1]}={count}:{md5}'
            for table, (count, md5) in before.items()), flush=True)
        with owner.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                             PREDECESSOR)
            market_migration.verify_inventory(conn, **roles)

        points = ('after_tables', 'after_replacement_guards', 'after_functions',
                  'after_policies', 'after_triggers', 'after_backfill', 'after_validation',
                  'after_stale', 'after_grants', 'before_commit')
        for point in points:
            with self.subTest(fault=point):
                def fault(name, expected=point):
                    if name == expected:
                        raise RuntimeError('synthetic upgrade fault')
                with self.assertRaisesRegex(RuntimeError, 'synthetic upgrade fault'):
                    scale_migration.migrate_import_scale(
                        *self.migration_arguments(SimpleNamespace(owner=owner), dbname, catalog),
                        fault=fault)
                with owner.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version')
                                     .scalar_one(), PREDECESSOR)
                    self.assertEqual(execute(conn, """
                        SELECT pg_catalog.to_regclass('wl_ingestion.revision_bookings') IS NULL,
                               pg_catalog.to_regclass('wl_ingestion.head_effects') IS NULL
                    """).one(), (True, True))
                self.assertEqual(self.history(owner), before)

        result = scale_migration.migrate_import_scale(
            *self.migration_arguments(SimpleNamespace(owner=owner), dbname, catalog))
        self.assertEqual(result, {
            'schema_revision': REVISION, 'functions': 71,
            'refused_stages': 0, 'refused_accepted_inputs': 0, 'ready': True,
        })
        after = self.history(owner)
        self.assertEqual(after, before)
        runtime = Database(self.config('runtime', dbname), schema_mode='ingestion')
        self.addCleanup(runtime.close)
        with owner.engine.begin() as conn, runtime.engine.begin() as read:
            self.assertEqual(scale_migration.verify_inventory(conn, **roles),
                             {'schema_revision': REVISION, 'functions': 71})
            self.assertEqual(scale_migration.verify_runtime_inventory(read, **roles),
                             {'schema_revision': REVISION, 'functions': 71})

        with owner.engine.begin() as conn:
            revisions, bookings = execute(conn, """
                SELECT (SELECT count(*) FROM wl_ingestion.source_revisions),
                       (SELECT count(*) FROM wl_ingestion.revision_bookings)
            """).one()
            self.assertEqual(bookings, revisions)
            bad_targets = execute(conn, """
                SELECT count(*) FROM wl_ingestion.revision_bookings rb
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=
                     (rb.tenant_id,rb.portfolio_id,rb.revision_id)
                JOIN wl_ingestion.accepted_plans ap
                  ON (ap.tenant_id,ap.portfolio_id,ap.id)=
                     (rb.tenant_id,rb.portfolio_id,rb.plan_id)
                WHERE (sr.collection='records' AND (
                    rb.account_target_bytes IS NULL OR
                    rb.account_target_bytes IS DISTINCT FROM wl_ingestion._canonical_v1((
                      SELECT m.value->'target'
                      FROM pg_catalog.jsonb_array_elements(
                        pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb->'mappings') m(value)
                      WHERE m.value->>'member_id'=rb.member_id::text
                        AND m.value->>'entity_kind'='account'
                        AND m.value->>'local_id'=pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'source_account_local_id'
                      LIMIT 1)))
                OR (sr.collection<>'records'
                    AND (rb.account_target_bytes IS NOT NULL OR rb.instrument_target_bytes IS NOT NULL))
                OR (sr.collection='records' AND pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'record_type'
                    NOT IN ('position','activity'))
                OR (sr.collection='records' AND pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'record_type'='activity'
                    AND rb.instrument_target_bytes IS NOT NULL))
            """).scalar_one()
            self.assertEqual(bad_targets, 0)
            self.assertGreater(execute(conn, """
                SELECT count(*) FROM wl_ingestion.revision_bookings rb
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=
                     (rb.tenant_id,rb.portfolio_id,rb.revision_id)
                WHERE sr.collection='records'
                  AND pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'record_type'='activity'
            """).scalar_one(), 0)
            plan_heads, effect_rows = execute(conn, """
                SELECT (SELECT COALESCE(sum(pg_catalog.jsonb_array_length(
                          pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb->'heads')),0)
                        FROM wl_ingestion.accepted_plans ap),
                       (SELECT count(*) FROM wl_ingestion.head_effects)
            """).one()
            self.assertEqual(effect_rows, plan_heads)
            bad_heads = execute(conn, """
                SELECT count(*) FROM wl_ingestion.accepted_plans ap
                CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
                    pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb->'heads') h(value)
                LEFT JOIN wl_ingestion.head_effects e
                  ON (e.tenant_id,e.portfolio_id)=(ap.tenant_id,ap.portfolio_id)
                 AND e.plan_id=ap.id AND e.kind=h.value->>'kind'
                 AND e.key_digest=h.value->>'key_digest'
                 AND e.next_revision_id=(h.value->>'next_revision_id')::uuid
                WHERE e.effect_bytes IS DISTINCT FROM wl_ingestion._canonical_v1(h.value)
            """).scalar_one()
            self.assertEqual(bad_heads, 0)
            legacy = ingestion_schema._current_holdings_sql(
                f"'{booked['tenant']}'::uuid", f"'{booked['portfolio']}'::uuid")
            legacy_rows = {row[0]: (row[1], row[2]) for row in execute(conn, f"""
                SELECT h.key_digest,h.connection_id::text,h.position_count::bigint
                FROM ({legacy}) h
            """).all()}
            stored = {row[0]: (row[1], row[2]) for row in execute(conn, """
                SELECT sh.key_digest,e.connection_id::text,e.position_count::bigint
                FROM wl_ingestion.snapshot_heads sh
                JOIN wl_ingestion.head_effects e
                  ON (e.tenant_id,e.portfolio_id,e.kind,e.key_digest,e.next_revision_id)=
                     (sh.tenant_id,sh.portfolio_id,'snapshot',sh.key_digest,sh.latest_revision_id)
                WHERE sh.tenant_id=CAST(:t AS uuid) AND sh.portfolio_id=CAST(:p AS uuid)
                  AND sh.fact_kind='holdings'
            """, t=booked['tenant'], p=booked['portfolio']).all()}
            self.assertEqual(stored, legacy_rows)
            self.assertGreater(len(stored), 0)

        # The 0009 preview is already stale after the 0010 upgrade because 0010's
        # stale_ddl advanced control_generation. The current image serves 0011;
        # 0011 moves no generation counter and keeps preview bytes and history.
        with owner.engine.begin() as conn:
            before_0011 = execute(conn, """
                SELECT r.accepted_generation, r.mapping_generation, r.control_generation,
                       p.expected_control_generation
                FROM wl_ingestion.roots r
                CROSS JOIN wl_ingestion.previews p
                WHERE p.id=CAST(:preview AS uuid)
            """, preview=booked['preview_id']).one()
        self.assertNotEqual(before_0011[2], before_0011[3])
        streams_result = streams_migration.migrate_competing_streams(
            *self.migration_arguments(SimpleNamespace(owner=owner), dbname, catalog))
        self.assertEqual(streams_result['schema_revision'], '0011_competing_streams')
        with owner.engine.begin() as conn:
            after_0011 = execute(conn, """
                SELECT r.accepted_generation, r.mapping_generation, r.control_generation
                FROM wl_ingestion.roots r
            """).one()
        self.assertEqual(tuple(after_0011), tuple(before_0011[:3]))
        from kurafolio.persistence import fx_migration
        fx_result = fx_migration.migrate_market_fx(
            *self.migration_arguments(SimpleNamespace(owner=owner), dbname, catalog))
        self.assertEqual(fx_result['schema_revision'], '0012_market_fx')
        with owner.engine.begin() as conn:
            after_0012 = execute(conn, """
                SELECT r.accepted_generation, r.mapping_generation, r.control_generation
                FROM wl_ingestion.roots r
            """).one()
        self.assertEqual(tuple(after_0012), tuple(before_0011[:3]))
        env = self.attach(dbname, booked['realm_digest'])
        set_id = booked['set_id']
        with env.owner.engine.begin() as conn:
            old = execute(conn, """
                SELECT id::text,plan_digest FROM wl_ingestion.previews WHERE id=CAST(:id AS uuid)
            """, id=booked['preview_id']).one()
        old_response = env.client.post(
            f'/api/v2/import-previews/{old[0]}/confirm',
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': old[1]},
            headers=env.headers)
        self.assertEqual((old_response.status_code, old_response.json()['error']['code']),
                         (409, 'import_stale'), old_response.text)
        self.assertEqual(env.worker._prepare_once(), 'no_work')

        with env.owner.engine.begin() as conn:
            raw = execute(conn, """
                SELECT canonical_bytes FROM wl_ingestion.decisions
                WHERE set_id=CAST(:id AS uuid) ORDER BY revision DESC LIMIT 1
            """, id=set_id).scalar_one()
            revision = execute(conn, 'SELECT revision::text FROM wl_ingestion.sets WHERE id=CAST(:id AS uuid)',
                               id=set_id).scalar_one()
        decisions = json.loads(bytes(raw))
        decisions['operation_id'] = str(uuid.uuid4())
        decisions['expected_set_revision'] = revision
        env.auth.imports.call(
            'decide_set_v1', env.principal,
            {'set_id': set_id, 'decisions': decisions},
            deadline=time.monotonic() + 30)

        captured = []
        original = env.sql.call

        def capture(name, request, *args, **kwargs):
            value = original(name, request, *args, **kwargs)
            if name == 'read_plan_basis_v1':
                captured.append(value)
            return value

        with patch.object(env.sql, 'call', capture):
            self.assertEqual(env.worker._prepare_once(), 'prepared')
        from kurafolio.ingestion.review_bundle import build_review_bundle
        from test_ingestion_review_bundle import sequential_allocator
        from kurafolio.ingestion.codec import digest

        rebuilt = build_review_bundle(captured, preview_id=booked['preview_id'],
                                      allocate_id=sequential_allocator())
        self.assertEqual(digest(rebuilt['review']['content']), booked['content_digest'])
        with env.owner.engine.begin() as conn:
            fresh = execute(conn, """
                SELECT id::text,plan_digest FROM wl_ingestion.previews
                WHERE set_id=CAST(:id AS uuid) ORDER BY created_at DESC, id DESC LIMIT 1
            """, id=set_id).one()
            self.assertNotEqual(fresh[0], old[0])
        response = env.client.post(
            f'/api/v2/import-previews/{fresh[0]}/confirm',
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': fresh[1]},
            headers=env.headers)
        self.assertEqual(response.status_code, 200, response.text)
        with env.owner.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=CAST(:id AS uuid)',
                                     id=set_id).scalar_one(), 'COMMITTED')

    def test_ac_imp_117_08_open_overlimit_set_blocks_then_cancelled_upgrade_succeeds(self):
        from kurafolio.persistence import scale_migration
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.errors import PersistenceError

        booked = self.run_predecessor('overlimit')
        dbname = booked['dbname']
        owner = self.owner_database(dbname)
        catalog = self.catalog()
        before = self.table_set(owner)
        self.assertEqual(before['wl_ingestion.stages'][0], 1)
        self.assertEqual(execute_state(owner, booked['set_id']), 'NORMALIZING')

        arguments = self.migration_arguments(SimpleNamespace(owner=owner), dbname, catalog)
        with self.assertRaises(PersistenceError) as caught:
            scale_migration.migrate_import_scale(*arguments)
        self.assertEqual(caught.exception.code, 'migration_target_invalid')
        self.assertEqual(getattr(caught.exception, 'refused_stages', None), 1)
        self.assertEqual(self.table_set(owner), before)
        with owner.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                             PREDECESSOR)
            self.assertEqual(execute(conn, """
                SELECT pg_catalog.to_regclass('wl_ingestion.revision_bookings') IS NULL,
                       pg_catalog.to_regclass('wl_ingestion.head_effects') IS NULL
            """).one(), (True, True))
            revision = execute(conn, 'SELECT revision::text FROM wl_ingestion.sets WHERE id=CAST(:id AS uuid)',
                               id=booked['set_id']).scalar_one()

        from kurafolio.persistence.identity import IdentityStore
        from kurafolio.persistence.ingestion_store import IngestionStore
        from kurafolio.web_v2.auth import digest

        identity = IdentityStore(self.config('identity', dbname), schema_mode='ingestion')
        self.addCleanup(identity.close)
        anonymous, token = __import__('secrets').token_urlsafe(32), __import__('secrets').token_urlsafe(32)
        identity.call('issue_anonymous_v1', digest(anonymous))
        target = identity.call('login_target_v1', 'syntheticadmin')
        identity.call('login_commit_v1', target['user_id'], target['credential_version'],
                      digest(anonymous), digest(token))
        principal = identity.session(digest(token))
        gateway = IngestionStore(self.config('identity', dbname), catalog)
        self.addCleanup(gateway.close)
        gateway.call('cancel_set_v1', principal, {
            'operation_id': str(uuid.uuid4()), 'expected_set_revision': revision,
            'set_id': booked['set_id'],
        }, deadline=time.monotonic() + 30)
        self.assertEqual(execute_state(owner, booked['set_id']), 'CANCELLED')
        result = scale_migration.migrate_import_scale(*arguments)
        self.assertEqual(result['schema_revision'], REVISION)
        self.assertEqual((result['refused_stages'], result['refused_accepted_inputs']), (0, 0))
        with owner.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                             REVISION)
            self.assertEqual(execute(conn, """
                SELECT pg_catalog.to_regclass('wl_ingestion.revision_bookings') IS NOT NULL,
                       pg_catalog.to_regclass('wl_ingestion.head_effects') IS NOT NULL
            """).one(), (True, True))


def execute_state(owner, set_id):
    from kurafolio.persistence.context import execute

    with owner.engine.begin() as conn:
        return execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=CAST(:id AS uuid)',
                       id=set_id).scalar_one()


if __name__ == '__main__':
    unittest.main()
