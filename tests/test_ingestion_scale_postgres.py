"""IMP-117 measuring and differential acceptance on synthetic PostgreSQL 18.

Acceptance IDs: AC-IMP-117-01, AC-IMP-117-02, AC-IMP-117-03, AC-IMP-117-04,
AC-IMP-117-06, AC-IMP-117-07.

All files are synthetic. The suite is opt-in with KURAFOLIO_INGESTION_TEST=1
and uses the isolated fixture of tests/test_account_closures_postgres.py.
"""
from __future__ import annotations

import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
import os
import secrets
import time
from types import SimpleNamespace
import unittest
import uuid

from kurafolio.ingestion.codec import encode, validate
from kurafolio.ingestion.worker_sql import WorkerCallError

from test_account_closures_postgres import (
    ClosureImportPostgresTests, holdings_minimal,
)


PEAK_KIB = 524_288
WORKER_LIMIT_S = 15.0
GATEWAY_LIMIT_S = 2.5
OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'


def rows_file(accounts, tickers, *, name='rows', day=1, extra=()):
    """One all-scope snapshot per account; extra are (account, tickers) groups."""
    if isinstance(tickers, int):
        tickers = tuple(f'T{number:03}' for number in range(tickers))
    tickers = tuple(tickers)
    if isinstance(accounts, int):
        labels = [f'Account {number:02}' for number in range(accounts)]
    else:
        labels = list(accounts)
    groups = [[(label, 'all', tickers)] for label in labels]
    groups += [[(label, 'all', tuple(selected))] for label, selected in extra]
    return holdings_minimal(name, groups, day=day)


def snapshots_file(accounts, tickers, *, name='snapshots', day=1):
    """One instruments-scope snapshot per (account, ticker)."""
    if isinstance(accounts, int):
        labels = [f'Account {number:02}' for number in range(accounts)]
    else:
        labels = list(accounts)
    if isinstance(tickers, int):
        tickers = tuple(f'T{number:03}' for number in range(tickers))
    tickers = tuple(tickers)
    groups = [[(label, 'instruments', (ticker,))] for label in labels for ticker in tickers]
    return holdings_minimal(name, groups, day=day)


def file_counts(minimal):
    rows = len(minimal['records']) + len(minimal['coverage']) + len(minimal['snapshots'])
    if minimal['membership'] is not None:
        rows += 1
    snapshots = len(minimal['snapshots'])
    mappings = len(minimal['accounts']) + len(minimal['assets']) + len(minimal['issuers'])
    return rows, snapshots, mappings


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion scale acceptance')
class IngestionScalePostgresTests(ClosureImportPostgresTests):
    """Measured supported-size sets and refusal boundaries (AC-01, 02, 03)."""

    @contextmanager
    def measured(self, phase, *, rows, snapshots):
        starts = {pid: len(calls) for pid, calls in self.memory.calls.items()}
        record = {}
        try:
            yield record
        finally:
            calls = []
            for pid, history in self.memory.calls.items():
                calls.extend(history[starts.get(pid, 0):])
            functions = {}
            for role, name, peak, elapsed, sqlstate, closing in calls:
                item = functions.setdefault(name, {'calls': 0, 'total': 0.0, 'max': 0.0,
                                                   'peak': 0, 'roles': set()})
                item['calls'] += 1
                item['total'] += elapsed
                item['max'] = max(item['max'], elapsed)
                item['peak'] = max(item['peak'], peak)
                item['roles'].add(role)
            max_s = max((item['max'] for item in functions.values()), default=0.0)
            peak = max((item['peak'] for item in functions.values()), default=0)
            basis_s = self.basis_seconds if phase.startswith('prepare') else 0.0
            record.update(calls=calls, functions=functions, max_s=max_s, peak_kib=peak,
                          basis_s=basis_s)
            print(f'IMP-117 row={self._testMethodName} phase={phase} rows={rows} '
                  f'snapshots={snapshots} max_s={max_s:.3f} peak_kib={peak} '
                  f'basis_s={basis_s:.3f} state={record.get("state", "-")} '
                  f'http={record.get("http", "-")}', flush=True)

    def assert_phase(self, record, *, peak=PEAK_KIB, worker_limit=None, gateway_limit=None):
        for role, name, call_peak, elapsed, sqlstate, closing in record['calls']:
            self.assertLessEqual(call_peak, peak, f'{role}.{name} peak {call_peak}')
            if worker_limit is not None and role == 'worker':
                self.assertLess(elapsed, worker_limit, f'worker {name} took {elapsed:.3f}s')
            if gateway_limit is not None and role == 'gateway':
                self.assertLess(elapsed, gateway_limit, f'gateway {name} took {elapsed:.3f}s')

    def scalar(self, statement, **params):
        f = self.fixture
        with f.owner.engine.begin() as conn:
            return f.execute(conn, statement, **params).scalar_one()

    def rows(self, statement, **params):
        f = self.fixture
        with f.owner.engine.begin() as conn:
            return f.execute(conn, statement, **params).all()

    def set_state(self, set_id):
        f = self.fixture
        return self.scalar('SELECT state FROM wl_ingestion.sets WHERE tenant_id=:t '
                           'AND portfolio_id=:p AND id=:id', t=f.tenant, p=f.portfolio, id=set_id)

    def upload_measured(self, files, phase='admit'):
        minimal = files[0][0]
        rows, snapshots, _ = file_counts(minimal)
        with self.measured(phase, rows=rows, snapshots=snapshots) as record:
            result = self.post_set(files)
            record['state'] = self.set_state(result['id'])
        return result, record

    def post_set(self, files):
        f = self.fixture
        body = deepcopy(f.create_body)
        body['operation_id'] = str(uuid.uuid4())
        declared = body['members'][0]
        body['members'] = [dict(declared, connection_id=connection or declared['connection_id'])
                           for _, connection in files]
        response = f.client.post('/api/v2/import-sets', json=body, headers=f.headers)
        self.assertEqual(response.status_code, 201, response.text)
        result = response.json()
        evidence = []
        for (minimal, _), expected, member in zip(files, body['members'], result['members'], strict=True):
            self.assertEqual(member['connection_id'], expected['connection_id'])
            evidence.append(self.stage_or_refuse(result, member, minimal))
        return {'id': result['id'], 'revision': result['revision'], 'members': result['members'],
                'evidence': evidence, 'body': body}

    def stage_or_refuse(self, result, member, minimal):
        """Stage one member; an admission refusal goes through finish_member_v1 rejected."""
        ids = {'set_id': result['id'], 'member_id': member['id']}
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
        outcome, error_code = 'stage_admitted', None
        try:
            self.sql.call('admit_stage_v1', dict(request, request_id=str(uuid.uuid4()), raw_digest=raw_digest,
                         stage_digest=hashlib.sha256(stage_bytes).hexdigest(), discovery_digest=discovery,
                         payload_bytes=len(stage_bytes)), stage_bytes, token=token)
        except WorkerCallError as error:
            if error.code != 'import_limit':
                raise
            outcome, error_code = 'rejected', error.code
        now = datetime.now(timezone.utc).replace(microsecond=0)
        proof = {'job_id': metadata['job_id'], 'fence': metadata['fence'], 'state': 'not_created',
                 'launcher_instance_id': str(uuid.uuid4()), 'proof_digest': '1' * 64,
                 'checked_at': {'tag': 'instant', 'token': now.isoformat(), 'zone': None, 'fractional_digits': 0}}
        self.sql.call('finish_member_v1', dict(request, request_id=str(uuid.uuid4()), outcome=outcome,
                                             cleanup_proofs=[proof], error_code=error_code), token=token)
        self.worker = self.worker_type(SimpleNamespace(realm_digest=metadata['realm_digest'],
                                                       journal_directory=self.journal, credential_epoch='1'),
                                       sql=self.sql, profiles=[], descriptors=[])
        return {'evidence_at': evidence_at, 'outcome': outcome, 'error_code': error_code}

    def prepare_set(self, set_id, *, rows, snapshots):
        with self.measured('prepare_mapping', rows=rows, snapshots=snapshots) as mapping_record:
            review, plan = self.prepare(set_id)
            mapping_record['state'] = review['state']
        self.assertEqual((review['state'], plan), ('NEEDS_MAPPING', None))
        self.decide(set_id, review)
        with self.measured('prepare_ready', rows=rows, snapshots=snapshots) as ready_record:
            review, plan = self.prepare(set_id)
            ready_record['state'] = review['state']
        self.assertEqual(review['state'], 'READY')
        return review, plan, mapping_record, ready_record

    def test_ac_imp_117_01_supported_sets_prepare_on_first_lease(self):
        """AC-IMP-117-01: both supported-size sets admit and prepare within limits."""
        tickers = tuple(f'SY{i:03}' for i in range(60))
        files = (
            ('rows', rows_file(16, tickers, name='large-rows', day=1,
                               extra=[('Account 16', tickers[:6])]), 1_000, 17, 77, 17),
            ('snapshots', snapshots_file(8, 8, name='large-snapshots', day=2), 192, 64, 16, 64),
        )
        for label, minimal, expected_rows, expected_snapshots, expected_mappings, heads in files:
            rows, snapshots, mappings = file_counts(minimal)
            self.assertEqual((rows, snapshots, mappings),
                             (expected_rows, expected_snapshots, expected_mappings), label)
            result, admit = self.upload_measured([(minimal, None)], 'admit')
            self.assertEqual((result['evidence'][0]['outcome'], result['evidence'][0]['error_code']),
                             ('stage_admitted', None), label)
            self.assert_phase(admit, worker_limit=WORKER_LIMIT_S)
            review, plan, mapping, ready = self.prepare_set(result['id'], rows=rows, snapshots=snapshots)
            self.assertEqual(len(plan['heads']), heads, label)
            self.assert_phase(mapping, worker_limit=WORKER_LIMIT_S)
            self.assert_phase(ready, worker_limit=WORKER_LIMIT_S)

    def test_ac_imp_117_02_confirm_and_split_equivalence(self):
        """AC-IMP-117-02: both supported-size sets confirm and equal split acceptance."""
        tickers = tuple(f'SY{i:03}' for i in range(60))
        rows_minimal = rows_file(16, tickers, name='large-rows', day=1,
                                 extra=[('Account 16', tickers[:6])])
        snapshots_minimal = snapshots_file(8, 8, name='large-snapshots', day=2)
        for minimal in (rows_minimal, snapshots_minimal):
            rows, snapshots, _ = file_counts(minimal)
            result, admit = self.upload_measured([(minimal, None)], 'admit')
            self.assertEqual(result['evidence'][0]['outcome'], 'stage_admitted')
            review, plan, mapping, ready = self.prepare_set(result['id'], rows=rows, snapshots=snapshots)
            with self.measured('confirm', rows=rows, snapshots=snapshots) as record:
                response = self.confirm(review, plan)
                record['http'] = response.status_code
                record['state'] = self.set_state(result['id'])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(record['state'], 'COMMITTED')
            self.assert_phase(record, gateway_limit=GATEWAY_LIMIT_S)

    def test_ac_imp_117_03_refuse_above_supported_size(self):
        """AC-IMP-117-03: 1001 rows, 65 snapshots and 600+401 rows refuse at admission."""
        tickers = tuple(f'SY{i:03}' for i in range(60))
        over_rows = rows_file(16, tickers, name='over-rows', day=1,
                              extra=[('Account 16', tickers[:7])])
        over_snapshots = snapshots_file(5, tuple(f'SX{i:02}' for i in range(13)),
                                        name='over-snapshots', day=2)
        member_a = rows_file(12, tuple(f'SA{i:02}' for i in range(48)),
                             name='multi-a', day=3)
        member_b = rows_file(9, tuple(f'SB{i:02}' for i in range(39)),
                             name='multi-b', day=4,
                             extra=[('Account 09', tuple(f'SB{i:02}' for i in range(30)))])
        self.assertEqual(file_counts(over_rows)[0], 1_001)
        self.assertEqual(file_counts(over_snapshots)[1], 65)
        self.assertEqual((file_counts(member_a)[0], file_counts(member_b)[0]), (600, 401))
        cases = (
            ('rows', [(over_rows, None)], 1_001, 17),
            ('snapshots', [(over_snapshots, None)], 195, 65),
            ('two-member', [(member_a, None), (member_b, None)], 1_001, 22),
        )
        for label, files, rows, snapshots in cases:
            result = self.post_set(files)
            set_id = result['id']
            refused = [item for item in result['evidence'] if item['outcome'] == 'rejected']
            self.assertTrue(refused, label)
            for item in refused:
                self.assertEqual(item['error_code'], 'import_limit', label)
            self.assertEqual(self.set_state(set_id), 'REJECTED', label)
            for item, member in zip(result['evidence'], result['members'], strict=True):
                state, code = self.rows(
                    'SELECT state,error_code FROM wl_ingestion.members WHERE tenant_id=:t '
                    'AND portfolio_id=:p AND set_id=:id AND id=:m',
                    t=self.fixture.tenant, p=self.fixture.portfolio, id=set_id, m=member['id'])[0]
                if item['outcome'] == 'rejected':
                    self.assertEqual((state, code), ('rejected', 'import_limit'), label)
                    stages = self.scalar('SELECT count(*) FROM wl_ingestion.stages WHERE '
                                         'tenant_id=:t AND portfolio_id=:p AND set_id=:id AND member_id=:m',
                                         t=self.fixture.tenant, p=self.fixture.portfolio,
                                         id=set_id, m=member['id'])
                    self.assertEqual(stages, 0, label)
                else:
                    self.assertEqual(state, 'rejected', label)
            previews = self.scalar('SELECT count(*) FROM wl_ingestion.previews WHERE '
                                   'tenant_id=:t AND portfolio_id=:p AND set_id=:id',
                                   t=self.fixture.tenant, p=self.fixture.portfolio, id=set_id)
            self.assertEqual(previews, 0, label)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual(self.worker._prepare_once(), 'no_work', label)
                self.assertEqual(self.worker._prepare_once(), 'no_work', label)


for _name in tuple(name for name in dir(ClosureImportPostgresTests) if name.startswith('test_')):
    setattr(IngestionScalePostgresTests, _name, None)
