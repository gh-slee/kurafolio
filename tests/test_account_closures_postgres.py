"""Synthetic holdings fixtures for the account closure acceptance cases."""
import base64
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import secrets
import subprocess
import sys
import time
from types import SimpleNamespace
import unittest
import uuid

from kurafolio.ingestion.codec import digest, encode, validate
from kurafolio.ingestion.review_bundle import build_review_bundle

from tests.test_ingestion_review_bundle import (
    ORACLE, oracle_basis, proposed_ready, replace_minimal, sequential_allocator,
)


def holdings_minimal(name, snapshots, *, day=1):
    """Build synthetic Minimal evidence from (account, scope, tickers) groups."""
    minimal = deepcopy(ORACLE['snapshot-t1-minimal.json'])
    account_template, asset_template, position_template, coverage_template, snapshot_template = (
        minimal[key][0] for key in ('accounts', 'assets', 'records', 'coverage', 'snapshots')
    )
    for key in ('accounts', 'assets', 'records', 'coverage', 'snapshots'):
        minimal[key] = []
    as_of = {**snapshot_template['as_of'], 'token': f'2026-01-{day:02}T12:00:00+00:00'}
    minimal['provenance']['source_effective_at'] = as_of
    accounts, assets = {}, {}
    for number, groups in enumerate(snapshots):
        source_id = f'{name}-{number}'
        snapshot = {**snapshot_template, 'local_id': str(number), 'source_id': source_id,
                    'revision': source_id, 'as_of': as_of, 'account_local_ids': [],
                    'coverage_local_ids': [], 'position_local_ids': []}
        for account, tag, tickers in groups:
            if account not in accounts:
                accounts[account] = str(len(accounts))
                minimal['accounts'].append({**account_template, 'local_id': accounts[account],
                                            'label': f'Synthetic {account}', 'source_account_key': account})
            account_id = accounts[account]
            snapshot['account_local_ids'].append(account_id)
            asset_ids = []
            for ticker in tickers:
                if ticker not in assets:
                    assets[ticker] = str(len(assets))
                    asset = {**asset_template, 'local_id': assets[ticker], 'ticker': ticker,
                             'source_descriptor': f'Synthetic {ticker}'}
                    if ticker == 'CAD':
                        asset.update(kind='CASH', ticker=None, mic=None, symbol='CAD')
                    minimal['assets'].append(asset)
                asset_ids.append(assets[ticker])
                position_id = str(len(minimal['records']))
                snapshot['position_local_ids'].append(position_id)
                minimal['records'].append({
                    **position_template, 'local_id': position_id, 'as_of': as_of,
                    'source_account_local_id': account_id, 'asset_local_id': assets[ticker],
                    'identity': {**position_template['identity'], 'source_id': f'{account}-{ticker}',
                                 'observation_id': source_id, 'revision': source_id},
                })
            coverage_id = str(len(minimal['coverage']))
            snapshot['coverage_local_ids'].append(coverage_id)
            category = ('CASH' if tickers == ('CAD',) else 'SECURITY') if tag == 'category' else None
            minimal['coverage'].append({
                **coverage_template, 'local_id': coverage_id, 'account_local_id': account_id,
                'observation_id': source_id, 'revision': source_id, 'time': {'tag': 'point', 'at': as_of},
                'instrument_scope': {'tag': tag, 'category': category,
                                     'asset_local_ids': asset_ids if tag == 'instruments' else []},
            })
        minimal['snapshots'].append(snapshot)
    validate(minimal, 'Minimal')
    return minimal


class ClosureFixtureAdmissionTests(unittest.TestCase):
    def test_proposed_target_declarations(self):
        """AC-IMP-007T-01, AC-IMP-007T-03, AC-IMP-007T-06: first files fit decisions."""
        tickers = tuple(f'Z{i:02}' for i in range(1, 66))
        fixtures = (
            ('F1', [[('P', 'all', ('PA', 'PB')), ('Q', 'category', ('QA', 'QB'))]], 6, 2),
            ('Q2', [[('Q2', 'category', ('QA',))], [('Q2', 'category', ('CAD',))]], 3, 2),
            ('ZF1', [[(f'Z{n}', 'instruments', (ticker,))]
                     for n in (60, 61, 64) for ticker in tickers[:n]], 67, 185),
            ('Z65', [[('Z65', 'instruments', (ticker,))] for ticker in tickers], 66, 65),
        )
        for name, groups, count, heads in fixtures:
            with self.subTest(fixture=name):
                minimal = holdings_minimal(name, groups)
                pages, review, _, _ = oracle_basis('snapshot-seed-t2')
                pages = proposed_ready(replace_minimal(pages, minimal))
                built = build_review_bundle(pages, preview_id=review['id'], allocate_id=sequential_allocator())
                self.assertEqual(built['review']['state'], 'READY')
                plan = built['plan']
                self.assertEqual(len(plan['mappings']), count)
                declarations = {(x['kind'], x['id'], x['version']) for x in plan['new_entities']}
                self.assertEqual(len(plan['new_entities']), count)
                self.assertEqual(declarations, {
                    (x['entity_kind'], x['target']['id'], x['target']['version'])
                    for x in plan['mappings'] if x['target']['mode'] == 'proposed'
                })
                self.assertEqual(len(plan['heads']), heads)


OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
ROOT = Path(__file__).resolve().parents[1]


@unittest.skipUnless(OPT_IN, 'Opt-in isolated account closures migration acceptance')
class ClosureMigrationPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_preferences_postgres import PreferencesPostgresTests
        cls.fixture_type = PreferencesPostgresTests
        cls.fixture_type.setUpClass()
        cls.addClassCleanup(cls.fixture_type.doClassCleanups)

    def setUp(self):
        self.fixture = self.fixture_type()
        self.addCleanup(self.fixture.doCleanups)
        f = self.fixture
        self.roles = dict(runtime_role=f.runtime, gateway_role=f.gateway, worker_role=f.worker)

    def test_ac_imp_007t_09_transactional_install_and_inventory(self):
        from kurafolio.persistence import closure_migration as m, ingestion_migration
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.preferences_migration import migrate_preferences

        class Rollback(Exception):
            pass

        f = self.fixture
        name, owner, catalog = f.target()
        arguments = (owner, *f.roles, f.key, catalog)
        for point in ('after_table', 'after_replacement_guards', 'after_functions', 'after_policies',
                      'after_triggers', 'after_grants', 'before_commit'):
            def fault(reached):
                if reached == point:
                    raise Rollback
            with self.subTest(point=point), self.assertRaises(Rollback):
                m.migrate_account_closures(*arguments, fault=fault)
            with owner.engine.begin() as conn:
                self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                                 '0006_user_preferences')
                self.assertIsNone(execute(conn, "SELECT to_regclass('wl_ingestion.account_closures')").scalar_one())
        expected = {'schema_revision': '0007_account_closures', 'functions': 71}
        for _ in range(2):
            self.assertEqual(m.migrate_account_closures(*arguments), dict(expected, ready=False))
        runtime = Database(f.config(name, f.runtime_options), schema_mode='ingestion')
        self.addCleanup(runtime.close)
        with owner.engine.begin() as conn, runtime.engine.begin() as read:
            self.assertEqual(m.verify_inventory(conn, **self.roles), expected)
            self.assertEqual(m.verify_runtime_inventory(read, **self.roles), expected)
            self.assertEqual(execute(conn, """
                SELECT policyname,roles::text[] FROM pg_catalog.pg_policies
                WHERE schemaname='wl_ingestion' AND tablename='account_closures'
                ORDER BY policyname
            """).all(), [('operator_scope', [f.fixture['migration_role']]), ('runtime_scope', [f.runtime])])
        for migration in (ingestion_migration.migrate_ingestion, migrate_invite_status, migrate_preferences):
            with self.assertRaises(PersistenceError) as error:
                migration(*arguments)
            self.assertEqual(error.exception.code, 'schema_unsupported')
        _, older, catalog = f.target(upto='0005')
        with self.assertRaises(PersistenceError) as error:
            m.migrate_account_closures(older, *f.roles, f.key, catalog)
        self.assertEqual(error.exception.code, 'schema_unsupported')

    def test_ac_imp_007t_09_operator_command(self):
        from kurafolio.data_sources.contract_v1 import canonical, primitive

        f = self.fixture
        name, _, catalog = f.target()
        files = f.path / ('closure-cli-' + name)
        files.mkdir(mode=0o700)
        secret, catalog_file = files / 'operator.conninfo', files / 'catalog.json'
        secret.write_text(f.config(name).conninfo)
        catalog_file.write_bytes(canonical(primitive(catalog)))
        for path in (secret, catalog_file):
            path.chmod(0o600)
        result = subprocess.run([
            sys.executable, '-m', 'kurafolio.web_v2', 'operator', 'migrate-account-closures',
            '--secret-file', str(secret), '--key-file', str(f.path / 'identity.key'),
            '--source-catalog-file', str(catalog_file), '--runtime-role', f.runtime,
            '--identity-role', f.gateway, '--worker-role', f.worker,
        ], cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')},
            check=True, capture_output=True, timeout=60)
        self.assertEqual(json.loads(result.stdout),
                         {'schema_revision': '0007_account_closures', 'functions': 71, 'ready': False})


@unittest.skipUnless(OPT_IN, 'Opt-in isolated account closures import acceptance')
class ClosureImportPostgresTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from test_postgres_import_routes import ImportRoutesPostgresTests
        cls.fixture_type = ImportRoutesPostgresTests
        cls.fixture_type.setUpClass()
        cls.addClassCleanup(cls.fixture_type.doClassCleanups)

    def setUp(self):
        from psycopg.conninfo import make_conninfo
        from kurafolio.ingestion.worker import ImportWorker
        from kurafolio.ingestion.worker_sql import WorkerSQL
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database

        f = self.fixture = self.fixture_type()
        self.addCleanup(f.doCleanups)
        f.setUp()
        auth = f.app.state.auth
        self.principal = auth.resolve(f.client.cookies.get(f.settings.cookie_name))
        self.gateway = auth.imports
        worker = Database(PostgresConfig(make_conninfo(**(f.admin_target | {
            'user': f.worker_role, 'password': 'example-worker-only'})), pool_size=1), schema_mode='ingestion')
        self.addCleanup(worker.close)
        self.sql = WorkerSQL(worker, f.worker_id)
        journal = f.path / f'closure-journal-{uuid.uuid4().hex}'
        journal.mkdir(mode=0o700)
        self.journal = journal
        self.worker_type = ImportWorker

    def upload(self, minimal, *, connection=None):
        """From the real gateway's reserve/bind through admitted synthetic Minimal bytes."""
        f = self.fixture
        body = deepcopy(f.create_body)
        body['operation_id'] = str(uuid.uuid4())
        if connection:
            body['members'][0]['connection_id'] = connection
        response = f.client.post('/api/v2/import-sets', json=body, headers=f.headers)
        self.assertEqual(response.status_code, 201, response.text)
        result = response.json()
        ids = {'set_id': result['id'], 'member_id': result['members'][0]['id']}
        def gate(body):
            return self.gateway.call('reserve_member_v1', self.principal, ids | body,
                                     deadline=time.monotonic() + 30)
        current = gate({'action': 'reserve', 'expected_set_revision': result['revision']})
        token = secrets.token_hex(32)
        raw = b'synthetic-holdings-' + uuid.uuid4().bytes
        raw_digest = hashlib.sha256(raw).hexdigest()
        metadata = gate({'action': 'bind', 'fence': current['fence'], 'raw_sha256': raw_digest,
                         'raw_bytes': len(raw), 'handoff_token_digest': hashlib.sha256(bytes.fromhex(token)).hexdigest()})
        context = base64.b64decode(metadata['context_unpadded_base64'] + '===')
        child = json.loads(context)
        pins = child['parser_context']
        stage = deepcopy(minimal)
        evidence_at = {'tag': 'instant', 'token': pins['evidence_at'], 'zone': None, 'fractional_digits': 0}
        discovery = 'd' * 64
        stage['provenance'].update(parser_api=2, evidence_reference=pins['source_reference'],
                                   evidence_at=evidence_at, installation_id=child['installation_id'],
                                   image_digest=child['image_digest'], raw_sha256=raw_digest,
                                   discovery_sha256=discovery, wrapper_profile_digest=child['wrapper_profile_digest'],
                                   format_selection=child['format_version'])
        stage_bytes = encode(validate(stage, 'Minimal'))
        request = {**ids, 'version': 1, 'realm_digest': metadata['realm_digest'], 'credential_epoch': '1',
                   'job_id': metadata['job_id'], 'fence': metadata['fence'], 'work_kind': 'normalize'}
        self.sql.call('claim_member_v1', dict(request, request_id=str(uuid.uuid4()), raw_digest=raw_digest,
                                             context_digest=hashlib.sha256(context).hexdigest()), token=token)
        self.sql.call('admit_stage_v1', dict(request, request_id=str(uuid.uuid4()), raw_digest=raw_digest,
                     stage_digest=hashlib.sha256(stage_bytes).hexdigest(), discovery_digest=discovery,
                     payload_bytes=len(stage_bytes)), stage_bytes, token=token)
        now = datetime.now(timezone.utc).replace(microsecond=0)
        proof = {'job_id': metadata['job_id'], 'fence': metadata['fence'], 'state': 'not_created',
                 'launcher_instance_id': str(uuid.uuid4()), 'proof_digest': '1' * 64,
                 'checked_at': {'tag': 'instant', 'token': now.isoformat(), 'zone': None, 'fractional_digits': 0}}
        self.sql.call('finish_member_v1', dict(request, request_id=str(uuid.uuid4()), outcome='stage_admitted',
                                             cleanup_proofs=[proof], error_code=None), token=token)
        self.worker = self.worker_type(SimpleNamespace(realm_digest=metadata['realm_digest'],
                                                       journal_directory=self.journal, credential_epoch='1'),
                                       sql=self.sql, profiles=[], descriptors=[])
        return ids['set_id'], evidence_at

    def prepare(self, set_id):
        f = self.fixture
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as captured:
            outcome = self.worker._prepare_once()
        self.assertEqual(outcome, 'prepared', captured.output)
        with f.owner.engine.begin() as conn:
            row = f.execute(conn, """
                SELECT v.review_bytes,v.plan_bytes FROM wl_ingestion.previews v
                JOIN wl_ingestion.sets s ON s.id=v.set_id AND s.revision=v.set_revision
                WHERE s.id=:id ORDER BY v.created_at DESC LIMIT 1
            """, id=set_id).one()
        return json.loads(bytes(row[0])), json.loads(bytes(row[1])) if row[1] is not None else None

    def decide(self, set_id, review, *, existing=None, closures=None):
        f = self.fixture
        chosen = {}
        existing = existing or {}
        for row in review['content']['rows']:
            if row['type'] != 'target_candidate':
                continue
            c = row['candidate']
            key = (c['entity_kind'], c['local_id'])
            target_id = existing.get(key)
            if ((target_id is None and c['target']['mode'] == 'proposed')
                    or (target_id == c['target']['id'] and c['target']['mode'] == 'existing')):
                chosen[key] = c
        sources = {(r['entity_kind'], r['local_id']) for r in review['content']['rows']
                   if r['type'] == 'source_entity'}
        self.assertEqual(set(chosen), sources)
        candidates = list(chosen.values())
        decisions = {'version': 1, 'expected_set_revision': review['set_revision'],
                     'operation_id': str(uuid.uuid4()), 'authorities': [], 'parents': [],
                     'mappings': [{k: c[k] for k in ('member_id', 'entity_kind', 'local_id', 'target')} for c in candidates],
                     'new_entities': [{'member_id': c['member_id'], 'kind': c['entity_kind'], 'local_id': c['local_id'],
                                       'id': c['target']['id'], 'version': c['target']['version']}
                                      for c in candidates if c['target']['mode'] == 'proposed']}
        if closures is not None:
            decisions.update(version=2, closures=closures)
        response = f.client.put(f'/api/v2/import-sets/{set_id}/decisions',
                                json={'set_id': set_id, 'decisions': decisions}, headers=f.headers)
        self.assertEqual(response.status_code, 202, response.text)
        return {key: c['target']['id'] for key, c in chosen.items()}

    def confirm(self, review, plan, operation=None):
        f = self.fixture
        return f.client.post(f"/api/v2/import-previews/{review['id']}/confirm",
                             json={'operation_id': operation or str(uuid.uuid4()), 'preview_digest': digest(plan)},
                             headers=f.headers)

    def test_ac_imp_007t_01_03_05_close_and_replay(self):
        f = self.fixture
        seed, _ = self.upload(holdings_minimal('F1', [[('P', 'all', ('PA', 'PB')),
                                                       ('Q', 'category', ('QA', 'QB'))]]))
        initial, _ = self.prepare(seed)
        mapped = self.decide(seed, initial)
        review, plan = self.prepare(seed)
        self.assertEqual(self.confirm(review, plan).status_code, 200)
        account = mapped['account', '1']
        with f.owner.engine.begin() as conn:
            head = f.execute(conn, """SELECT key_digest,latest_revision_id::text FROM wl_ingestion.snapshot_heads
                                      WHERE account_id=:id""", id=account).one()
        target, closing = self.upload(holdings_minimal('F2', [[('P', 'all', ('PA', 'PB'))]], day=2))
        initial, _ = self.prepare(target)
        self.decide(target, initial, existing={key: mapped[key] for key in (
            ('account', '0'), ('instrument', '0'), ('instrument', '1'))},
            closures=[{'account_id': account, 'choice': 'close'}])
        review, plan = self.prepare(target)
        absent, = [row for row in review['content']['rows'] if row['type'] == 'absent_account']
        self.assertEqual((absent['label'], absent['position_count'], absent['head_count'], absent['choice']),
                         ('Synthetic Q', 2, 1, 'close'))
        self.assertEqual(absent['heads'], [{'key_digest': head[0], 'revision_id': head[1]}])
        self.assertEqual(plan['version'], 2)
        operation = str(uuid.uuid4())
        accepted = self.confirm(review, plan, operation)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        replay = self.confirm(review, plan, operation)
        self.assertEqual(replay.content, accepted.content)
        with f.owner.engine.begin() as conn:
            fact = f.execute(conn, "SELECT account_id::text,heads_bytes,closing_time_bytes FROM wl_ingestion.account_closures").one()
            self.assertEqual((fact[0], json.loads(bytes(fact[1])), json.loads(bytes(fact[2]))),
                             (account, absent['heads'], closing))
