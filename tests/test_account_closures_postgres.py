"""Synthetic holdings fixtures for the account closure acceptance cases."""
import base64
from collections import Counter, defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import select
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch
import uuid

from kurafolio.ingestion.codec import digest, encode, validate
from kurafolio.ingestion.review_bundle import build_review_bundle

from tests.test_ingestion_review_bundle import (
    ORACLE, oracle_basis, proposed_ready, replace_minimal, sequential_allocator,
)

PLAN_BINDINGS = frozenset({
    'preview_id', 'expected_set_revision', 'expected_control_generation',
    'decision_digest', 'review_content_digest',
})
PLAN_FIELDS = PLAN_BINDINGS | frozenset({
    'version', 'authorities', 'parents', 'closures', 'tenant_id', 'realm_digest',
    'incarnation', 'restore_epoch', 'portfolio_id', 'set_id', 'expected_accepted_generation',
    'expected_mapping_generation', 'expires_at', 'inputs', 'pinned_sources', 'mappings',
    'new_entities', 'facts', 'heads',
})


def runaway_growth(retained, peaks):
    """Return True only for repeated-batch runaway in retained memory and true peak."""
    if len(retained) < 5 or len(peaks) < 5:
        return False
    retained_baseline, retained_last = retained[-3], max(retained[-2:])
    peak_baseline, peak_last = peaks[-3], max(peaks[-2:])
    return (retained_last * 100 > retained_baseline * 102
            and peak_last * 100 > peak_baseline * 102
            and retained_last - retained_baseline > 2048)


class BackendMemory:
    """Bracket each ingestion call and sample its PostgreSQL backend in flight."""

    FUNCTION = re.compile(r'^\s*SELECT\s+wl_ingestion\.([a-z_0-9]+)\(', re.IGNORECASE)
    CEILING_KIB = 1_048_576

    def __init__(self, container, row):
        self.row = row
        self.calls = defaultdict(list)
        self.batches = defaultdict(list)
        self.retained_batches = defaultdict(list)
        self.peak_batches = defaultdict(list)
        self.active = {}
        self.lock = threading.Lock()
        self.pipe_lock = threading.Lock()
        self.stop = threading.Event()
        self.error = None
        self.hooks = []
        self.closing_confirmation = False
        cpus_text, page_text = subprocess.check_output(
            ['docker', 'exec', container, 'sh', '-c', 'nproc; getconf PAGESIZE'],
            text=True, timeout=15).split()
        self.cpus = int(cpus_text)
        self.page_bytes = int(page_text)
        if self.cpus < 1 or self.page_bytes < 1024 or self.page_bytes % 1024:
            raise RuntimeError(f'Unsupported container CPU/page reading {self.cpus}/{self.page_bytes}')
        self.page_kib = self.page_bytes // 1024
        # Kernel high-water mark bound: VmHWM counts resident pages per CPU and
        # each of anon, file and shared can lag by max(32, 2 * CPUs) pages.
        self.e_kib = 3 * max(32, 2 * self.cpus) * self.cpus * self.page_kib
        # Keep a single reader in the disposable container. A new docker exec
        # per read can take longer than a short statement or a worker lease.
        self.reader = subprocess.Popen(
            ['docker', 'exec', '-i', container, 'sh', '-c', r'''
                while IFS= read -r line; do
                    case "$line" in
                        reset:*)
                            pid="${line#reset:}"
                            if printf 5 > "/proc/$pid/clear_refs" 2>/dev/null; then
                                printf 'ok\n'
                            else
                                printf 'reset-error\n'
                            fi
                            ;;
                        status:*)
                            pid="${line#status:}"
                            if [ -r "/proc/$pid/status" ]; then
                                vals=$(awk '/^(VmHWM|RssAnon|RssFile|RssShmem):/ {
                                    gsub(":", "", $1); printf "%s=%s ", $1, $2
                                }' "/proc/$pid/status")
                                steal=$(awk '/^pgsteal / {print $2; found=1; exit}
                                     END {if (!found) print "missing"}' /sys/fs/cgroup/memory.stat)
                                printf '%s pgsteal=%s\n' "$vals" "$steal"
                            else
                                printf 'missing\n'
                            fi
                            ;;
                        *)
                            pid="$line"
                            awk '/^RssAnon:/ {print $2; found=1; exit}
                                 END {if (!found) print "missing"}' "/proc/$pid/status"
                            ;;
                    esac
                done
            '''],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )
        self.sampler = threading.Thread(target=self.sample_active, daemon=True)
        self.sampler.start()

    def _request(self, command, pid):
        with self.pipe_lock:
            self.reader.stdin.write(f'{command}{pid}\n'.encode('ascii'))
            self.reader.stdin.flush()
            if not select.select([self.reader.stdout], [], [], 5)[0]:
                raise RuntimeError(f'No {command or "RssAnon"} response for backend {pid}')
            return self.reader.stdout.readline().decode('ascii').strip()

    def read(self, pid):
        value = self._request('', pid)
        if not value.isdigit():
            raise RuntimeError(f'No RssAnon reading for backend {pid}: {value!r}')
        return int(value)

    def reset_peak(self, pid):
        reply = self._request('reset:', pid)
        if reply != 'ok':
            raise RuntimeError(f'Cannot reset VmHWM for backend {pid}: {reply!r}')

    def status(self, pid):
        reply = self._request('status:', pid)
        if not reply or reply == 'missing':
            raise RuntimeError(f'No status reading for backend {pid}: {reply!r}')
        fields = {}
        for item in reply.split():
            key, sep, value = item.partition('=')
            if not sep:
                raise RuntimeError(f'Bad status field for backend {pid}: {item!r}')
            fields[key] = value
        values = {}
        for key in ('VmHWM', 'RssAnon', 'RssFile', 'RssShmem', 'pgsteal'):
            raw = fields.get(key)
            if raw is None or not raw.isdigit():
                raise RuntimeError(f'Missing {key} reading for backend {pid}: {reply!r}')
            values[key] = int(raw)
        return values

    def sample_active(self):
        try:
            while not self.stop.wait(.02):
                with self.lock:
                    active = tuple(self.active.items())
                for pid, call in active:
                    peak = self.read(pid)
                    with self.lock:
                        if self.active.get(pid) is call:
                            call.samples.append(peak)
        except Exception as error:
            self.error = error

    def begin_call(self, role, name, pid):
        self.reset_peak(pid)
        pre_status = self.status(pid)
        call = SimpleNamespace(name=name, role=role, pid=pid, pre=pre_status['RssAnon'],
                               pre_status=pre_status,
                               closing=name == 'accept_preview_v1' and self.closing_confirmation,
                               started=time.monotonic(), samples=[])
        with self.lock:
            self.active[pid] = call
        return call

    def end_call(self, call, sqlstate=None):
        elapsed = time.monotonic() - call.started
        with self.lock:
            self.active.pop(call.pid, None)
            samples = list(call.samples)
        post_status = self.status(call.pid)
        peak = max(call.pre, post_status['RssAnon'], *samples)
        samples_max = max(samples, default=0)
        pre, post = call.pre_status, post_status
        e_kib = self.e_kib
        b_kib = post['VmHWM'] + e_kib
        before_shared = pre['RssFile'] + pre['RssShmem']
        after_shared = post['RssFile'] + post['RssShmem']
        bp_kib = post['VmHWM'] - min(before_shared, after_shared) + (5 * e_kib) // 3
        bp_used = after_shared >= before_shared and post['pgsteal'] == pre['pgsteal']
        bound_kib = bp_kib if bp_used else b_kib
        reading = {
            'pre': pre, 'post': post, 'samples_max': samples_max,
            'b_kib': b_kib, 'bp_kib': bp_kib, 'bp_used': bp_used,
            'bound_kib': bound_kib, 'cpus': self.cpus,
            'page_kib': self.page_kib, 'e_kib': e_kib,
            'pgsteal_pre': pre['pgsteal'], 'pgsteal_post': post['pgsteal'],
        }
        call.reading = reading
        self.calls[call.pid].append(
            (call.role, call.name, peak, elapsed, sqlstate, call.closing, reading))
        print(f'RSS row={self.row} role={call.role} call={call.name} pid={call.pid} '
              f'pre_KiB={call.pre} post_KiB={post["RssAnon"]} samples={len(samples)} '
              f'peak_KiB={peak} elapsed={elapsed:.3f}s sqlstate={sqlstate} closing={call.closing}',
              flush=True)
        print(f'HIGHWATER row={self.row} role={call.role} call={call.name} pid={call.pid} '
              f'B_KiB={b_kib} BP_KiB={bp_kib} BP_used={str(bp_used).lower()} '
              f'bound_KiB={bound_kib} samples_max={samples_max} '
              f'post=(VmHWM={post["VmHWM"]} RssAnon={post["RssAnon"]} '
              f'RssFile={post["RssFile"]} RssShmem={post["RssShmem"]}) '
              f'pre=(VmHWM={pre["VmHWM"]} RssAnon={pre["RssAnon"]} '
              f'RssFile={pre["RssFile"]} RssShmem={pre["RssShmem"]}) '
              f'pgsteal={pre["pgsteal"]}->{post["pgsteal"]} '
              f'cpus={self.cpus} page_KiB={self.page_kib} E_KiB={e_kib}', flush=True)
        if peak >= self.CEILING_KIB:
            raise AssertionError(f'Item 29: backend {call.pid} reached {peak} KiB')
        return peak, elapsed

    def attach(self, engine, role):
        from sqlalchemy import event

        def checkout(dbapi, record, proxy):
            with dbapi.cursor() as cursor:
                cursor.execute('SELECT pg_catalog.pg_backend_pid()')
                record.info['closure_sample_pid'] = cursor.fetchone()[0]
            if not dbapi.autocommit:
                dbapi.rollback()

        def before(conn, cursor, statement, parameters, context, executemany):
            match = self.FUNCTION.match(statement)
            if match is None:
                return
            context.closure_memory_call = self.begin_call(role, match[1], conn.info['closure_sample_pid'])

        def finish(context, sqlstate=None):
            call = getattr(context, 'closure_memory_call', None)
            if call is None:
                return
            context.closure_memory_call = None
            self.end_call(call, sqlstate)

        def after(conn, cursor, statement, parameters, context, executemany):
            finish(context)

        def error(context):
            finish(context.execution_context, getattr(context.original_exception, 'sqlstate', None))

        for name, listener in (('checkout', checkout), ('before_cursor_execute', before),
                               ('after_cursor_execute', after), ('handle_error', error)):
            event.listen(engine, name, listener)
            self.hooks.append((engine, name, listener))

    def assert_limits(self):
        if self.error is not None:
            raise AssertionError('Backend RSS sampling did not complete') from self.error
        for pid, calls in self.calls.items():
            maximum = max(call[2] for call in calls)
            print(f'RSS summary row={self.row} role={calls[0][0]} pid={pid} calls={len(calls)} '
                  f'peak_KiB={maximum}', flush=True)
            if maximum >= self.CEILING_KIB:
                raise AssertionError(f'Item 29: backend {pid} exceeded the memory ceiling')
        for pid, peaks in self.batches.items():
            if len(peaks) < 5:
                continue
            baseline, last = peaks[-3], max(peaks[-2:])
            print(f'RSS batches row={self.row} pid={pid} peaks_KiB={peaks} '
                  f'baseline_KiB={baseline} final_two_KiB={last}', flush=True)
            retained = self.retained_batches[pid]
            peak_series = self.peak_batches[pid]
            retained_baseline, retained_last = ((retained[-3], max(retained[-2:]))
                                                if len(retained) >= 5 else (0, 0))
            peak_baseline, peak_last = ((peak_series[-3], max(peak_series[-2:]))
                                        if len(peak_series) >= 5 else (0, 0))
            retained_ratio = retained_last / retained_baseline if retained_baseline else 0
            peak_ratio = peak_last / peak_baseline if peak_baseline else 0
            print(f'RSS growth row={self.row} pid={pid} retained_KiB={retained} '
                  f'peak_KiB={peak_series} retained_ratio={retained_ratio:.6f} '
                  f'peak_ratio={peak_ratio:.6f}', flush=True)
            if runaway_growth(retained, peak_series):
                raise AssertionError(
                    f'Item 42: backend {pid} runaway growth: retained_KiB={retained} '
                    f'peak_KiB={peak_series} retained_ratio={retained_ratio:.6f} '
                    f'peak_ratio={peak_ratio:.6f}')

    @contextmanager
    def repeated_batch(self):
        previous = {pid: len(calls) for pid, calls in self.calls.items()}
        yield
        for pid, calls in self.calls.items():
            batch = calls[previous.get(pid, 0):]
            if batch:
                self.batches[pid].append(max(call[2] for call in batch))
                self.retained_batches[pid].append(max(
                    call[6]['post']['RssAnon'] for call in batch))
                self.peak_batches[pid].append(max(
                    call[6]['post']['VmHWM'] - min(
                        call[6]['pre']['RssFile'] + call[6]['pre']['RssShmem'],
                        call[6]['post']['RssFile'] + call[6]['post']['RssShmem'])
                    for call in batch))

    def close(self):
        from sqlalchemy import event

        for engine, name, listener in self.hooks:
            event.remove(engine, name, listener)
        self.stop.set()
        self.sampler.join(6)
        self.reader.stdin.close()
        try:
            self.reader.wait(timeout=5)
        except subprocess.TimeoutExpired:
            self.reader.kill()
            self.reader.wait()
        finally:
            self.reader.stdout.close()


@contextmanager
def direct_operator(conninfo):
    """Run diagnostic SQL on the disposable database, outside product pools."""
    import psycopg

    with psycopg.connect(conninfo) as conn:
        conn.execute("SET LOCAL statement_timeout = '30s'")
        yield conn


REFERENCE_CURRENT_HOLDINGS_SQL = r"""
 SELECT h.key_digest,h.account_id,h.account_version,a.label,r.id AS revision_id,
  snap.data->'as_of' AS as_of,r.created_at AS accepted_at,
  CASE WHEN origin.connections=1 AND origin.all_pinned THEN origin.connection_id END AS connection_id,
  positions.position_count,active.id AS closure_id,active.closed_at,active.closing_time
 FROM wl_ingestion.snapshot_heads h
 JOIN wl_ingestion.source_revisions r ON (r.tenant_id,r.portfolio_id,r.id)=
   (h.tenant_id,h.portfolio_id,h.latest_revision_id)
 JOIN wl_pg.accounts a ON (a.tenant_id,a.portfolio_id,a.id,a.version)=
   (h.tenant_id,h.portfolio_id,h.account_id,h.account_version)
 CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(r.typed_bytes,'UTF8')::jsonb AS data,
   pg_catalog.convert_from(h.scope_bytes,'UTF8')::jsonb AS scope) snap
 CROSS JOIN LATERAL (
  SELECT count(DISTINCT c.connection_id) AS connections,min(c.connection_id)::uuid AS connection_id,
   bool_and(c.connection_id IS NOT NULL) AS all_pinned
  FROM wl_ingestion.lineage l
  CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb
     #>>'{source,connection_id}' AS connection_id) c
  WHERE (l.tenant_id,l.portfolio_id,l.source_revision_id)=(h.tenant_id,h.portfolio_id,r.id)
 ) origin
 CROSS JOIN LATERAL (
  SELECT count(*) FILTER (WHERE (mapped.account->>'id')::uuid=h.account_id AND (
   snap.scope->>'tag'='all' OR (snap.scope->>'tag'='category' AND snap.scope->>'category'=i.kind)
   OR (snap.scope->>'tag'='instruments' AND snap.scope->'instrument_ids' ? i.id::text))) AS position_count
  FROM pg_catalog.jsonb_array_elements_text(snap.data->'position_local_ids') p(local_id)
  JOIN wl_ingestion.lineage l ON (l.tenant_id,l.portfolio_id,l.input_id,l.collection,l.local_id)=
    (h.tenant_id,h.portfolio_id,r.input_id,'records',p.local_id)
  JOIN wl_ingestion.source_revisions pr ON (pr.tenant_id,pr.portfolio_id,pr.id)=
    (l.tenant_id,l.portfolio_id,l.source_revision_id)
  CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(pr.typed_bytes,'UTF8')::jsonb AS typed) pos
  JOIN LATERAL (
   SELECT d.data->'mappings' AS mappings,f.value->'member_id' AS member
   FROM wl_ingestion.accepted_plans ap
   CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb AS data) d
   CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(d.data->'facts') f(value)
   WHERE (ap.tenant_id,ap.portfolio_id)=(h.tenant_id,h.portfolio_id)
    AND f.value->>'accepted_revision_id'=pr.id::text AND f.value->>'action'<>'duplicate'
   ORDER BY ap.created_at,ap.id LIMIT 1
  ) booked ON true
  CROSS JOIN LATERAL (
   SELECT pg_catalog.jsonb_object_agg(m.value->>'entity_kind',m.value->'target')->'account' AS account,
          pg_catalog.jsonb_object_agg(m.value->>'entity_kind',m.value->'target')->'instrument' AS instrument
   FROM pg_catalog.jsonb_array_elements(booked.mappings) m(value)
   WHERE m.value->'member_id'=booked.member AND (
    (m.value->>'entity_kind'='account' AND m.value->'local_id'=pos.typed->'source_account_local_id')
    OR (m.value->>'entity_kind'='instrument' AND m.value->'local_id'=pos.typed->'asset_local_id'))
  ) mapped
  JOIN wl_pg.instruments i ON (i.tenant_id,i.portfolio_id,i.id,i.version)=
    (h.tenant_id,h.portfolio_id,(mapped.instrument->>'id')::uuid,mapped.instrument->>'version')
  WHERE pr.collection='records' AND pos.typed->>'record_type'='position'
 ) positions
 LEFT JOIN LATERAL (
  SELECT c.id,c.closed_at,pg_catalog.convert_from(c.closing_time_bytes,'UTF8')::jsonb AS closing_time
  FROM wl_ingestion.account_closures c
  WHERE (c.tenant_id,c.portfolio_id,c.account_id)=(h.tenant_id,h.portfolio_id,h.account_id)
   AND pg_catalog.convert_from(c.heads_bytes,'UTF8')::jsonb @>
    pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('key_digest',h.key_digest,'revision_id',r.id::text))
  ORDER BY c.created_at DESC,c.id DESC LIMIT 1
 ) active ON true
 WHERE h.tenant_id=HOLDINGS_TENANT AND h.portfolio_id=HOLDINGS_PORTFOLIO AND h.fact_kind='holdings'
"""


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


class BackendMemoryRuleTests(unittest.TestCase):
    def test_runaway_growth_cases(self):
        cases = (
            ('both flat five', [240000] * 5, [240000] * 5, False),
            ('retained flat peaks rise', [240448] * 5,
             [286000, 286000, 286600, 294100, 294100], False),
            ('peaks flat retained rises', [230000, 230000, 230000, 240000, 240000],
             [286000] * 5, False),
            ('gateway small peak step', [33668, 33668, 33668, 34576, 34576],
             [33668, 33668, 33668, 34576, 34576], False),
            ('four batches', [230000, 240000, 250000, 260000],
             [230000, 240000, 250000, 260000], False),
            ('both grow 1.5 percent', [230000, 233450, 236900, 240350, 243800],
             [230000, 233450, 236900, 240350, 243800], True),
            ('both grow 4.5 percent', [34000, 35536, 37072, 38608, 40144],
             [34000, 35536, 37072, 38608, 40144], True),
        )
        for label, retained, peaks, expected in cases:
            with self.subTest(case=label):
                self.assertIs(runaway_growth(retained, peaks), expected)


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
Z_BATCH_SIZE = 16
ZF2_BATCH_SIZE = 8


class TwinCalibrationMiss(AssertionError):
    """A ZF2 calibration candidate exceeded the item 27 timing targets."""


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

    def test_ac_imp_007t_03_rule_13_limit_precedes_shape(self):
        """AC-IMP-007T-03: shared event budget and malformed Plan precedence.

        PG18.6 full run (seconds / peak KiB): (i) 3.533/243,416;
        (ii) 3.113/243,416; (iii) 0.038/59,968; (iv) 0.032/50,684
        (predecessor 0.038/33,792).
        """
        import psycopg

        from kurafolio.persistence.closure_migration import migrate_account_closures

        f = self.fixture
        name, owner, catalog = f.target()
        monitor = BackendMemory(f.fixture['container'], self._testMethodName)
        self.addCleanup(monitor.close)
        self.addCleanup(monitor.assert_limits)
        seed = deepcopy(ORACLE['snapshot-seed-t2-plan.json'])
        head = seed['heads'][0]
        closure = {
            'account_id': 'c0000000-0000-4000-8000-000000000001', 'account_version': 'a' * 64,
            'closing_member_id': seed['inputs'][0]['member_id'],
            'connection_id': seed['pinned_sources'][0]['connection_id'],
            'closing_time': {'tag': 'instant', 'token': '2026-02-02T13:00:00+00:00',
                             'zone': None, 'fractional_digits': 0},
            'heads': [{'key_digest': f'{i:064x}', 'revision_id': head['next_revision_id']}
                      for i in (39_999, 40_000)],
        }

        def probe(label, plan, code, *, peak_limit=BackendMemory.CEILING_KIB):
            raw = encode(plan)
            self.assertLess(len(raw), 16_777_216)
            db_error = None
            with direct_operator(f.config(name).conninfo) as conn:
                pid = conn.execute('SELECT pg_catalog.pg_backend_pid()').fetchone()[0]
                call = monitor.begin_call('operator', label, pid)
                try:
                    conn.execute("SELECT wl_ingestion._validate_plan_v1(%s::uuid,%s::uuid,%s::uuid,%s::bytea)",
                                 (seed['tenant_id'], seed['portfolio_id'], seed['set_id'], raw)).fetchone()
                except psycopg.Error as error:
                    db_error = error
                peak, seconds = monitor.end_call(call, None if db_error is None else db_error.sqlstate)
            self.assertIsNotNone(db_error, label)
            self.assertEqual((db_error.sqlstate, db_error.diag.message_primary), ('22023', code), label)
            self.assertLess(seconds, 30, label)
            self.assertLess(peak, peak_limit, label)

        def heads(n):
            return [dict(head, key_digest=f'{i:064x}') for i in range(n)]

        v1 = dict(seed, set_id='invalid', heads=heads(3))
        probe('iv-predecessor', v1, 'import_invalid')
        migrate_account_closures(owner, *f.roles, f.key, catalog)
        v2 = dict(seed, version=2, mappings=[], new_entities=[], heads=heads(39_999), closures=[closure])
        self.assertEqual(v2, validate(v2, 'Plan'))
        for label, data in (('i', v2), ('ii', dict(v2, set_id='invalid'))):
            probe(label, data, 'import_limit', peak_limit=524_288)
        probe('iii', dict(v2, set_id='invalid', heads=heads(3)), 'import_invalid')
        probe('iv', v1, 'import_invalid')

    def test_ac_imp_007t_09_transactional_install_and_inventory(self):
        """AC-IMP-007T-09, AC-ANL-112-07: transactional install and empty reads at 0006 and 0007."""
        from kurafolio.persistence import closure_migration as m, ingestion_migration
        from kurafolio.persistence.context import Database, TenantContext, execute
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.preferences_migration import migrate_preferences
        from kurafolio.projection.accepted import read_accepted_state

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

        def read_empty_at(revision):
            tenant, portfolio = str(uuid.uuid4()), str(uuid.uuid4())
            with owner.engine.connect().execution_options(
                    isolation_level='REPEATABLE READ') as conn:
                transaction = conn.begin()
                try:
                    execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                        set_config('ledger.portfolio_id',:p,true)""", t=tenant, p=portfolio)
                    execute(conn, 'UPDATE wl_pg.instance_state SET ready=true WHERE id=1')
                    execute(conn, 'INSERT INTO wl_pg.tenant_roots(tenant_id,portfolio_id) VALUES(:t,:p)',
                            t=tenant, p=portfolio)
                    execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                            t=tenant, p=portfolio)
                    execute(conn, """INSERT INTO wl_ingestion.roots(tenant_id,portfolio_id,
                        accepted_generation,mapping_generation,control_generation)
                        VALUES(:t,:p,0,0,0)""", t=tenant, p=portfolio)
                    execute(conn, 'SET TRANSACTION READ ONLY')
                    self.assertEqual(execute(conn,
                        'SELECT version_num FROM wl_pg.alembic_version').scalar_one(), revision)
                    state = read_accepted_state(conn, TenantContext(tenant, portfolio))
                    self.assertEqual((state.holdings, state.closed_accounts), ((), ()))
                finally:
                    transaction.rollback()

        read_empty_at('0006_user_preferences')
        expected = {'schema_revision': '0007_account_closures', 'functions': 71}
        for _ in range(2):
            self.assertEqual(m.migrate_account_closures(*arguments), dict(expected, ready=False))
        read_empty_at('0007_account_closures')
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

    def test_ac_imp_007t_09_drift_and_missing_operator_roles(self):
        from alembic import command
        from alembic.config import Config
        from kurafolio.persistence import closure_migration as m, ingestion_schema
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError

        f = self.fixture
        name, owner, catalog = f.target()
        with self.assertRaisesRegex(RuntimeError, 'Explicit account closures operator transaction required'):
            with owner.engine.begin() as conn:
                config = Config()
                config.set_main_option('script_location', str(ROOT / 'src/kurafolio/persistence/migrations'))
                config.attributes['connection'] = conn
                command.upgrade(config, '0007_account_closures')
        with owner.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                             '0006_user_preferences')
        m.migrate_account_closures(owner, *f.roles, f.key, catalog)
        runtime = Database(f.config(name, f.runtime_options), schema_mode='ingestion')
        self.addCleanup(runtime.close)
        for change, repair in (
            (f'GRANT INSERT ON wl_ingestion.account_closures TO "{f.runtime}"',
             f'REVOKE INSERT ON wl_ingestion.account_closures FROM "{f.runtime}"'),
            (f'GRANT SELECT ON wl_ingestion.account_closures TO "{f.gateway}"',
             f'REVOKE SELECT ON wl_ingestion.account_closures FROM "{f.gateway}"'),
            (ingestion_schema.effects_ddl().replace('CREATE FUNCTION ', 'CREATE OR REPLACE FUNCTION ', 1),
             ingestion_schema.effects_ddl(closures=True).replace('CREATE FUNCTION ',
                                                                  'CREATE OR REPLACE FUNCTION ', 1)),
        ):
            with owner.engine.begin() as conn:
                conn.exec_driver_sql(change, execution_options={'no_parameters': True})
            try:
                for db, verify in ((owner, m.verify_inventory), (runtime, m.verify_runtime_inventory)):
                    with self.assertRaises(PersistenceError) as error, db.engine.begin() as conn:
                        verify(conn, **self.roles)
                    self.assertEqual(error.exception.code, 'migration_target_invalid')
            finally:
                with owner.engine.begin() as conn:
                    conn.exec_driver_sql(repair, execution_options={'no_parameters': True})


@unittest.skipUnless(OPT_IN, 'Opt-in isolated account closures import acceptance')
class ClosureImportPostgresTests(unittest.TestCase):
    twin_batch_size = ZF2_BATCH_SIZE
    calibrate_twin = False
    @classmethod
    def setUpClass(cls):
        from test_postgres_import_routes import ImportRoutesPostgresTests
        cls.fixture_type = ImportRoutesPostgresTests
        cls.fixture_type.setUpClass()
        cls.addClassCleanup(cls.fixture_type.doClassCleanups)

    def setUp(self):
        self.new_portfolio()

    def new_portfolio(self):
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
        self.memory = BackendMemory(f.fixture['container'], self._testMethodName)
        self.addCleanup(self.memory.close)
        self.addCleanup(self.memory.assert_limits)
        self.memory.attach(self.gateway.database.engine, 'gateway')
        self.memory.attach(worker.engine, 'worker')
        self.basis_seconds = 0.0
        call = self.sql.call

        def measured_call(name, request, *args, **kwargs):
            if name != 'read_plan_basis_v1':
                return call(name, request, *args, **kwargs)
            started = time.monotonic()
            try:
                return call(name, request, *args, **kwargs)
            finally:
                self.basis_seconds += time.monotonic() - started
                if self.basis_seconds > 30:
                    raise AssertionError(f'Item 31: basis pages took {self.basis_seconds:.3f}s')

        self.sql.call = measured_call
        journal = f.path / f'closure-journal-{uuid.uuid4().hex}'
        journal.mkdir(mode=0o700)
        self.journal = journal
        self.worker_type = ImportWorker

    def upload(self, minimal, *, connection=None):
        """From the real gateway's reserve/bind through admitted synthetic Minimal bytes."""
        result, (at,) = self.upload_files([(minimal, connection)])
        return result['id'], at

    def upload_files(self, files):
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
            evidence.append(self.stage_member(result, member, minimal))
        return result, evidence

    def stage_member(self, result, member, minimal):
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
        return evidence_at

    def prepare(self, set_id):
        f = self.fixture
        self.basis_seconds = 0.0
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as captured:
            outcome = self.worker._prepare_once()
        print(f'Basis row={self._testMethodName} seconds={self.basis_seconds:.3f}', flush=True)
        self.assertEqual(outcome, 'prepared', captured.output)
        with f.owner.engine.begin() as conn:
            row = f.execute(conn, """
                SELECT v.review_bytes,v.plan_bytes FROM wl_ingestion.previews v
                JOIN wl_ingestion.sets s ON s.id=v.set_id AND s.revision=v.set_revision
                WHERE s.id=:id ORDER BY v.created_at DESC LIMIT 1
            """, id=set_id).one()
        return json.loads(bytes(row[0])), json.loads(bytes(row[1])) if row[1] is not None else None

    def reject_hand_built(self, set_id, variants, *, allow_original=True, python=False, build=None):
        """Send each variant on the live prepare lease without replacing a product validator."""
        from kurafolio.ingestion import review_bundle
        from kurafolio.ingestion.approval import validate_review_bundle
        from kurafolio.ingestion.contracts import IngestionError
        from kurafolio.ingestion.worker_sql import WorkerCallError

        f = self.fixture
        call = self.sql.call
        observed = []
        with f.owner.engine.begin() as conn:
            stages = {member: bytes(raw) for member, raw in f.execute(conn, """
                SELECT member_id::text,minimal_bytes FROM wl_ingestion.stages WHERE set_id=:id
            """, id=set_id)}

        def previews():
            with f.owner.engine.begin() as conn:
                return f.execute(conn, 'SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id',
                                 id=set_id).scalar_one()

        before = previews()

        def intercept(name, request, raw=None, **kwargs):
            if name != 'prepare_preview_v1':
                return call(name, request, raw, **kwargs)
            baseline = json.loads(raw)
            for label, mutate in variants:
                bundle = deepcopy(baseline)
                mutate(bundle)
                review, plan = bundle['review'], bundle['plan']
                for i, row in enumerate(review['content']['rows']):
                    row['ordinal'] = str(i)
                review['content_digest'] = digest(review['content'])
                if plan is not None:
                    plan['review_content_digest'] = review['content_digest']
                review['plan_digest'] = None if plan is None else digest(plan)
                forged = encode(bundle)
                local_code = None
                if python:
                    try:
                        validate_review_bundle(forged, stages=stages)
                    except IngestionError as error:
                        local_code = error.code
                try:
                    call(name, dict(request, request_id=str(uuid.uuid4()), payload_bytes=len(forged),
                                    bundle_digest=hashlib.sha256(forged).hexdigest()), forged, **kwargs)
                except WorkerCallError as error:
                    observed.append((label, error.code, local_code, previews()))
                else:
                    observed.append((label, 'accepted', local_code, previews()))
                    raise WorkerCallError('import_invalid')
            if not allow_original:
                raise WorkerCallError('import_invalid')
            return call(name, request, raw, **kwargs)

        with patch.object(self.sql, 'call', intercept), patch.object(
                review_bundle, 'build_review_bundle', build or review_bundle.build_review_bundle):
            if allow_original:
                result = self.prepare(set_id)
            else:
                self.basis_seconds = 0.0
                with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                    self.assertEqual(self.worker._prepare_once(), 'refused')
                result = None
        self.assertEqual(observed, [(label, 'import_invalid', 'import_invalid' if python else None, before)
                                    for label, _ in variants])
        return result

    @staticmethod
    def bundle_row(bundle, kind):
        row, = [row for row in bundle['review']['content']['rows'] if row['type'] == kind]
        return row

    def decide(self, set_id, review, *, existing=None, closures=None, proposed=None, omit=()):
        chosen = {}
        existing = existing or {}
        rows = review['content']['rows']
        multi = len({row['member_id'] for row in rows if row['type'] == 'source_entity'}) > 1

        def entity_key(row):
            local = (row['entity_kind'], row['local_id'])
            return (row['member_id'], *local) if multi else local

        for row in rows:
            if row['type'] != 'target_candidate':
                continue
            c = row['candidate']
            key = entity_key(c)
            target_id = existing.get(key)
            if ((target_id is None and c['target']['mode'] == 'proposed')
                    or (target_id == c['target']['id'] and c['target']['mode'] == 'existing')):
                chosen[key] = c
        sources = {entity_key(row) for row in rows if row['type'] == 'source_entity'}
        self.assertEqual(set(chosen), sources)
        for key in omit:
            del chosen[key]
        if proposed:
            self.assertLessEqual(set(proposed), sources)
            for key, target in proposed.items():
                self.assertEqual(target['mode'], 'proposed')
                chosen[key] = dict(chosen[key], target=target)
        candidates = list(chosen.values())
        decisions = {'version': 1, 'expected_set_revision': review['set_revision'],
                     'operation_id': str(uuid.uuid4()), 'authorities': [], 'parents': [],
                     'mappings': [{k: c[k] for k in ('member_id', 'entity_kind', 'local_id', 'target')} for c in candidates],
                     'new_entities': [{'member_id': c['member_id'], 'kind': c['entity_kind'], 'local_id': c['local_id'],
                                       'id': c['target']['id'], 'version': c['target']['version']}
                                      for c in candidates if c['target']['mode'] == 'proposed']}
        if closures is not None:
            decisions.update(version=2, closures=closures)
        self.gateway.call('decide_set_v1', self.principal, {'set_id': set_id, 'decisions': decisions},
                          deadline=time.monotonic() + 30)
        return {key: c['target']['id'] for key, c in chosen.items()}

    def confirm(self, review, plan, operation=None):
        f = self.fixture
        self.memory.closing_confirmation = plan is not None and plan['version'] == 2
        try:
            return f.client.post(f"/api/v2/import-previews/{review['id']}/confirm",
                                 json={'operation_id': operation or str(uuid.uuid4()), 'preview_digest': digest(plan)},
                                 headers=f.headers)
        finally:
            self.memory.closing_confirmation = False

    def confirm_on_fresh_backend(self, review, plan):
        previous = set(self.memory.calls)
        self.gateway.database.engine.dispose()
        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        (pid, peak), = [(pid, call[2]) for pid, calls in self.memory.calls.items() if pid not in previous
                       for call in calls if call[0:2] == ('gateway', 'accept_preview_v1')]
        return pid, peak

    def assert_closing_differential(self, keep, close):
        keep_pid, keep_peak = keep
        close_pid, close_peak = close
        self.assertNotEqual(keep_pid, close_pid)
        print(f'RSS differential row={self._testMethodName} keep_pid={keep_pid} keep_KiB={keep_peak} '
              f'close_pid={close_pid} close_KiB={close_peak} delta_KiB={close_peak - keep_peak}', flush=True)
        self.assertLess(max(keep_peak, close_peak), BackendMemory.CEILING_KIB)
        self.assertLessEqual(close_peak - keep_peak, 65_536, 'Item 41: closure confirmation differential')

    def set_pins(self, set_id):
        f = self.fixture
        with f.owner.engine.begin() as conn:
            return tuple(f.execute(conn, """
                SELECT s.revision,r.control_generation,r.accepted_generation,r.mapping_generation
                FROM wl_ingestion.sets s JOIN wl_ingestion.roots r USING (tenant_id,portfolio_id)
                WHERE s.id=:id
            """, id=set_id).one())

    def assert_plan_bindings(self, set_id, review, plan, pins):
        f = self.fixture
        revision, control, accepted, mapping = map(str, pins)
        self.assertEqual(set(plan) - PLAN_FIELDS, set(), 'Item 38: unlisted Plan fields')
        self.assertEqual((review['set_revision'], review['control_generation'], review['accepted_generation'],
                          review['mapping_generation']), (revision, control, accepted, mapping))
        with f.owner.engine.begin() as conn:
            raw, stored = f.execute(conn, """
                SELECT canonical_bytes,digest FROM wl_ingestion.decisions
                WHERE set_id=:id ORDER BY revision DESC LIMIT 1
            """, id=set_id).one()
        self.assertEqual(plan['set_id'], set_id)
        self.assertEqual(plan['preview_id'], review['id'])
        self.assertEqual(plan['expected_set_revision'], revision)
        self.assertEqual(plan['expected_control_generation'], control)
        self.assertEqual(plan['decision_digest'], stored)
        self.assertEqual(stored, digest(json.loads(bytes(raw))))
        self.assertEqual(plan['review_content_digest'], review['content_digest'])
        self.assertEqual(review['content_digest'], digest(review['content']))
        self.assertEqual(review['plan_digest'], digest(plan))
        self.assertEqual((plan['expected_accepted_generation'], plan['expected_mapping_generation']),
                         (accepted, mapping))

    def normalized_holdings_plan(self, plan, booked_revisions):
        """Identify this holdings fixture's new revision IDs, preserving all other IDs."""
        allocated = {fact['accepted_revision_id'] for fact in plan['facts'] if fact['action'] != 'duplicate'}
        self.assertTrue(allocated.isdisjoint(booked_revisions))
        self.assertTrue(all(fact['economic_group_id'] is None for fact in plan['facts']))
        for head in plan['heads']:
            for key in ('prior_revision_id', 'next_revision_id', 'complete_base_id'):
                self.assertIn(head[key], allocated | booked_revisions | {None})
        ordinals = {}

        def normalize(value):
            if isinstance(value, dict):
                return {key: normalize(value[key]) for key in sorted(value)}
            if isinstance(value, list):
                return [normalize(item) for item in value]
            if isinstance(value, str) and value in allocated:
                return ordinals.setdefault(value, len(ordinals) + 1)
            return value

        return encode(normalize({key: value for key, value in plan.items() if key not in PLAN_BINDINGS}))

    def paid(self, minimal, *, existing=None, closures=None, connection=None, timing=None):
        set_id, evidence = self.upload(minimal, connection=connection)
        review, _ = self.prepare(set_id)
        self.assertEqual(review['state'], 'NEEDS_MAPPING')
        mapped = self.decide(set_id, review, existing=existing, closures=closures)
        started = time.monotonic()
        review, plan = self.prepare(set_id)
        prepared = time.monotonic() - started
        self.assertEqual(review['state'], 'READY')
        started = time.monotonic()
        response = self.confirm(review, plan)
        if timing is not None:
            timing(prepared, time.monotonic() - started, response.status_code)
        self.assertEqual(response.status_code, 200, response.text)
        return mapped, evidence, review, plan

    def reader_state(self):
        from kurafolio.persistence.context import Database, execute
        from kurafolio.projection.accepted import read_accepted_state
        f = self.fixture
        runtime = Database(f.configs['runtime'], schema_mode='ingestion')
        try:
            with runtime.engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, conn.begin():
                execute(conn, 'SET TRANSACTION READ ONLY')
                execute(conn, "SELECT set_config('ledger.tenant_id',:t,true),set_config('ledger.portfolio_id',:p,true)",
                        t=f.tenant, p=f.portfolio)
                return read_accepted_state(conn, self.principal.context)
        finally:
            runtime.close()

    def reader_positions(self):
        return {head.key_digest: len(head.positions) for head in self.reader_state().holdings}

    def calculate_state(self, state):
        from kurafolio.projection.model import ValuationInputs
        from kurafolio.projection.positions import calculate
        return calculate(state, ValuationInputs(
            datetime(2026, 1, 15, 12, tzinfo=timezone.utc), ('CAD',), None, {}, {}))

    def reader_calculation(self):
        return self.calculate_state(self.reader_state())

    def assert_holdings_equivalent(self, state, *, expected_count):
        """AC-IMP-007T-01: compare all twelve holdings columns canonically.

        PG18.6 reference/rewrite: F2 0.003/0.001 s; item 31's 108 heads
        8.786/0.009 s, measured after rebuilding and migrating the same fixture.
        Item 31 basis pages, 0006/0007 seconds respectively:
        inputs 0.009/0.081, entities 0.013/0.016, mappings 0.007/0.007,
        authorities 0.003/0.006, decisions 0.003/0.004, context 0.010/0.009.
        Revisions 0006: 0.313, 0.290, 0.284, 0.289, 0.305, 0.305, 0.155;
                  0007: 0.341, 0.301, 0.306, 0.298, 0.300, 0.292, 0.166.
        Heads 0006: 0.219, 0.222, 0.041; 0007: 0.248, 0.257, 0.251, 0.242, 0.091.
        0007 total 3.216 s; additional heads time 0.607 s (allowed 0.617 s).
        Separate bracketed 0006 booking run, seven batches: gateway peak
        428,816 KiB (+0.021% warmed growth), worker 549,804 KiB (flat).
        """
        from kurafolio.persistence.ingestion_schema import _current_holdings_sql

        f = self.fixture
        tenant, portfolio = '%(tenant)s::uuid', '%(portfolio)s::uuid'
        scope = {'tenant': f.tenant, 'portfolio': f.portfolio}
        reference = REFERENCE_CURRENT_HOLDINGS_SQL.replace('HOLDINGS_TENANT', tenant).replace(
            'HOLDINGS_PORTFOLIO', portfolio)
        measured = []
        with direct_operator(f.configs['migration'].conninfo) as conn:
            self.assertIsNone(conn.execute("""
                SELECT ap.id
                FROM wl_ingestion.accepted_plans ap
                CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
                    pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb->'facts') f(value)
                WHERE ap.tenant_id=%(tenant)s AND ap.portfolio_id=%(portfolio)s AND f.value->>'action'<>'duplicate'
                GROUP BY ap.id,f.value->>'accepted_revision_id' HAVING count(*)>1
                LIMIT 1
            """, scope).fetchone(), 'Item 34: ambiguous booking in a single plan')
            for fragment in (reference, _current_holdings_sql(tenant, portfolio)):
                started = time.monotonic()
                rows = conn.execute(f"""
                    SELECT to_jsonb(h)::text FROM ({fragment}) h
                    ORDER BY h.key_digest COLLATE "C"
                """, scope).fetchall()
                measured.append((time.monotonic() - started, encode([json.loads(row) for row, in rows])))
                self.assertEqual(len(rows), expected_count, f'Unexpected holdings count after {state}')
        print(f'Item 34 {state}: reference={measured[0][0]:.3f}s rewritten={measured[1][0]:.3f}s',
              flush=True)
        self.assertEqual(measured[0][1], measured[1][1], f'Item 34: holdings differ after {state}')

    def dump_account(self, account):
        f = self.fixture
        with f.owner.engine.begin() as conn:
            return [tuple(row) for row in f.execute(conn, """
                SELECT to_jsonb(h)::text,to_jsonb(r)::text,to_jsonb(l)::text,to_jsonb(i)::text
                FROM wl_ingestion.snapshot_heads h
                JOIN wl_ingestion.source_revisions r ON (r.tenant_id,r.portfolio_id,r.id)=
                 (h.tenant_id,h.portfolio_id,h.latest_revision_id)
                JOIN wl_ingestion.accepted_inputs i ON (i.tenant_id,i.portfolio_id,i.id)=
                 (r.tenant_id,r.portfolio_id,r.input_id)
                JOIN wl_ingestion.lineage l ON (l.tenant_id,l.portfolio_id,l.input_id)=
                 (r.tenant_id,r.portfolio_id,r.input_id)
                WHERE h.account_id=:id ORDER BY h.key_digest,l.source_revision_id,l.collection,l.local_id
            """, id=account).all()]

    def assert_scoped_reader_and_immutable(self):
        """AC-IMP-007T-07: scoped SELECT and no application DML."""
        from sqlalchemy.exc import DBAPIError
        from kurafolio.persistence.context import Database, execute

        f = self.fixture
        runtime = Database(f.configs['runtime'], schema_mode='ingestion')
        gateway = Database(f.configs['identity'], schema_mode='ingestion')
        self.addCleanup(runtime.close)
        self.addCleanup(gateway.close)
        other_tenant, other_portfolio = str(uuid.uuid4()), str(uuid.uuid4())
        with f.owner.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=other_tenant, p=other_portfolio)
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                    t=other_tenant, p=other_portfolio)
        query = 'SELECT count(*) FROM wl_ingestion.account_closures'
        for tenant, portfolio, count in ((f.tenant, f.portfolio, 1), (other_tenant, other_portfolio, 0),
                                         ('', '', 0)):
            with runtime.engine.begin() as conn:
                if tenant:
                    execute(conn, "SELECT set_config('ledger.tenant_id',:t,true),set_config('ledger.portfolio_id',:p,true)",
                            t=tenant, p=portfolio)
                self.assertEqual(execute(conn, query).scalar_one(), count)
        for query in ('INSERT INTO wl_ingestion.account_closures DEFAULT VALUES',
                      'UPDATE wl_ingestion.account_closures SET closed_at=closed_at',
                      'DELETE FROM wl_ingestion.account_closures'):
            with self.assertRaises(DBAPIError) as error, runtime.engine.begin() as conn:
                execute(conn, query)
            self.assertEqual(error.exception.orig.sqlstate, '42501')
        for database in (gateway, self.sql._database):
            with self.assertRaises(DBAPIError) as error, database.engine.begin() as conn:
                execute(conn, 'SELECT * FROM wl_ingestion.account_closures')
            self.assertEqual(error.exception.orig.sqlstate, '42501')
        for query in ('UPDATE wl_ingestion.account_closures SET closed_at=closed_at',
                      'DELETE FROM wl_ingestion.account_closures'):
            with self.assertRaises(DBAPIError) as error, f.owner.engine.begin() as conn:
                execute(conn, query)
            self.assertEqual(error.exception.orig.diag.message_primary, 'import_invalid')

    def assert_restore_keeps_closure(self):
        """AC-IMP-007T-09: actual pg_dump/pg_restore keeps the closure bytes."""
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import conninfo_to_dict, make_conninfo
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.fx_migration import verify_inventory
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.ingestion_restore import PROFILE_0012, backup_ingestion, restore_ingestion
        from test_invite_status_postgres import InviteStatusPostgresTests

        f = self.fixture
        before = f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c')
        roles = dict(runtime_role=f.fixture['runtime_role'], gateway_role=f.fixture['identity_role'],
                     worker_role=f.worker_role, market_role=f.market_role)
        target = 'wl_closure_restore_' + uuid.uuid4().hex[:12]
        with psycopg.connect(**f.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(target), sql.Identifier(f.fixture['migration_role'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(sql.Identifier(target)))
        options = conninfo_to_dict(f.configs['migration'].conninfo)
        target_config = PostgresConfig(make_conninfo(**dict(options, dbname=target)), pool_size=1)
        backup = f.path / ('closures-backup-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        tools = InviteStatusPostgresTests.pg_tools(f)
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(f.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            manifest = json.loads((backup / 'manifest.json').read_text())
            self.assertEqual({key: manifest[key] for key in PROFILE_0012}, PROFILE_0012)
            self.assertEqual(manifest['relations']['wl_ingestion.account_closures']['rows'], '1')
            result = restore_ingestion(target_config, backup.resolve(), receipt, roles)
        self.assertEqual(result, {'schema_revision': '0012_market_fx', 'ready': False, 'quarantined': True})
        target_db = Database(target_config)
        self.addCleanup(target_db.close)
        with target_db.engine.begin() as conn:
            self.assertEqual(verify_inventory(conn, **roles, quarantined=True),
                             {'schema_revision': '0012_market_fx', 'functions': 71})
            self.assertEqual(execute(conn, 'SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c').scalar_one(),
                             before)

    def new_connection(self, label):
        f = self.fixture
        realm = f.client.get('/api/v2/sources').json()['realm']
        response = f.client.post('/api/v2/source-connections', json={
            'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
            'plugin_id': 'synthetic.qa', 'capability': 'FILE_IMPORT', 'installation_id': f.installation,
            'display_label': label, 'parser_source_alias': None,
        }, headers=f.headers)
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['resource']['id']

    @staticmethod
    def after_evidence(at):
        seconds = datetime.fromisoformat(at['token']).timestamp() + 1 - time.time()
        if seconds > 0:
            time.sleep(seconds)

    def fixture_s(self):
        first = holdings_minimal('F1', [[('P', 'all', ('PA', 'PB')), ('Q', 'category', ('QA', 'QB'))]])
        mapped, evidence_at, _, _ = self.paid(first)
        other = self.new_connection('Synthetic C2')
        r_map, _, _, _ = self.paid(holdings_minimal('G1', [[('R', 'all', ('RA',))]]), connection=other)
        self.after_evidence(evidence_at)
        p = {key: mapped[key] for key in (('account', '0'), ('instrument', '0'), ('instrument', '1'))}
        q = {('account', '0'): mapped['account', '1'],
             ('instrument', '0'): mapped['instrument', '2'], ('instrument', '1'): mapped['instrument', '3']}
        return first, p, q, other, r_map

    def prepare_holdings(self, minimal, existing, *, closures=None, connection=None):
        set_id, at = self.upload(minimal, connection=connection)
        initial, initial_plan = self.prepare(set_id)
        self.assertEqual((initial['state'], initial_plan), ('NEEDS_MAPPING', None))
        self.decide(set_id, initial, existing=existing, closures=closures)
        review, plan = self.prepare(set_id)
        return set_id, at, review, plan

    @staticmethod
    def p_file(name='F2', *, day=2):
        return holdings_minimal(name, [[('P', 'all', ('PA', 'PB'))]], day=day)

    def test_ac_imp_007t_01_03_05_close_and_replay(self):
        """AC-IMP-007T-01, AC-IMP-007T-03, AC-IMP-007T-05, AC-ANL-112-01, AC-ANL-112-05, AC-ANL-112-06: closure and receipt replay.

        PG18.6 peak gateway/worker RSS: 432,080/561,036 KiB.
        """
        from kurafolio.market.contract import Listing
        from kurafolio.projection.accepted import ProjectionUnavailable, read_accepted_state
        from kurafolio.projection.held import held_listings
        f = self.fixture
        f1, p, q, _, r_map = self.fixture_s()
        account = q['account', '0']
        r_account = r_map[('account', '0')]
        with f.owner.engine.begin() as conn:
            q_head = f.execute(conn, """SELECT account_id,account_version,key_digest,latest_revision_id::text
                FROM wl_ingestion.snapshot_heads
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio
                  AND fact_kind='holdings' AND account_id=:account""",
                tenant=f.tenant, portfolio=f.portfolio, account=account).mappings().one()
            p_head = f.execute(conn, """SELECT key_digest,latest_revision_id::text
                FROM wl_ingestion.snapshot_heads
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio
                  AND fact_kind='holdings' AND account_id=:account""",
                tenant=f.tenant, portfolio=f.portfolio, account=p['account', '0']).mappings().one()
            r_head = f.execute(conn, """SELECT account_version,key_digest,latest_revision_id::text
                FROM wl_ingestion.snapshot_heads
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio
                  AND fact_kind='holdings' AND account_id=:account""",
                tenant=f.tenant, portfolio=f.portfolio, account=r_account).mappings().one()
            r_input_id = f.execute(conn, """SELECT input_id FROM wl_ingestion.source_revisions
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio AND id=:revision""",
                tenant=f.tenant, portfolio=f.portfolio,
                revision=r_head['latest_revision_id']).scalar_one()
            plan_id = f.execute(conn, """SELECT id FROM wl_ingestion.accepted_plans
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio
                ORDER BY created_at,id LIMIT 1""",
                tenant=f.tenant, portfolio=f.portfolio).scalar_one()
            connection_id = f.execute(conn, """SELECT connection_id FROM wl_ingestion.mappings
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio LIMIT 1""",
                tenant=f.tenant, portfolio=f.portfolio).scalar_one()
            record_revision = f.execute(conn, """SELECT id::text FROM wl_ingestion.source_revisions
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio AND collection='records'
                LIMIT 1""", tenant=f.tenant, portfolio=f.portfolio).scalar_one()
        self.assertNotEqual(r_head['latest_revision_id'], q_head['latest_revision_id'])
        closing = {'tag': 'instant', 'token': '2026-01-16T12:00:00+00:00', 'zone': None}
        cases = (
            ('control', q_head['key_digest'], q_head['latest_revision_id'], None, Decimal('30')),
            ('unknown key', 'f' * 64, q_head['latest_revision_id'],
             'projection_head_inconsistent', None),
            ('other account key and snapshot', p_head['key_digest'], p_head['latest_revision_id'],
             'projection_head_inconsistent', None),
            ('unknown revision', q_head['key_digest'], str(uuid.uuid4()),
             'projection_reference_missing', None),
            ('other account snapshot', q_head['key_digest'], r_head['latest_revision_id'],
             'projection_head_inconsistent', None),
            ('record revision', q_head['key_digest'], record_revision,
             'projection_head_inconsistent', None),
        )
        for label, key_digest, revision_id, code, total in cases:
            with self.subTest(case=label):
                heads_bytes = encode([{'key_digest': key_digest, 'revision_id': revision_id}])
                with f.owner.engine.connect().execution_options(
                        isolation_level='REPEATABLE READ') as conn:
                    transaction = conn.begin()
                    try:
                        f.execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                            set_config('ledger.portfolio_id',:p,true)""",
                            t=f.tenant, p=f.portfolio)
                        f.execute(conn, """INSERT INTO wl_ingestion.account_closures(
                            tenant_id,portfolio_id,id,plan_id,connection_id,account_id,account_version,
                            heads_bytes,heads_digest,closing_time_bytes,closed_at,created_at)
                            VALUES(:tenant,:portfolio,pg_catalog.gen_random_uuid(),:plan_id,:connection_id,
                             :account_id,:account_version,:heads_bytes,:heads_digest,:closing_bytes,
                             :closed_at,:closed_at)""",
                            tenant=f.tenant, portfolio=f.portfolio, plan_id=plan_id,
                            connection_id=connection_id, account_id=account,
                            account_version=q_head['account_version'], heads_bytes=heads_bytes,
                            heads_digest=hashlib.sha256(heads_bytes).hexdigest(),
                            closing_bytes=encode(closing),
                            closed_at=datetime.fromisoformat(closing['token']))
                        f.execute(conn, 'SET TRANSACTION READ ONLY')
                        if code is None:
                            state = read_accepted_state(conn, self.principal.context)
                            self.assertEqual(
                                self.calculate_state(state).total.complete_total['CAD'], total)
                        else:
                            with self.assertRaises(ProjectionUnavailable) as caught:
                                read_accepted_state(conn, self.principal.context)
                            self.assertEqual(caught.exception.code, code)
                    finally:
                        transaction.rollback()
        r_heads_bytes = encode([{'key_digest': r_head['key_digest'],
                                 'revision_id': r_head['latest_revision_id']}])
        with f.owner.engine.connect().execution_options(
                isolation_level='REPEATABLE READ') as conn:
            transaction = conn.begin()
            try:
                f.execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                    set_config('ledger.portfolio_id',:p,true)""",
                    t=f.tenant, p=f.portfolio)
                f.execute(conn, """INSERT INTO wl_ingestion.account_closures(
                    tenant_id,portfolio_id,id,plan_id,connection_id,account_id,account_version,
                    heads_bytes,heads_digest,closing_time_bytes,closed_at,created_at)
                    VALUES(:tenant,:portfolio,pg_catalog.gen_random_uuid(),:plan_id,:connection_id,
                     :account_id,:account_version,:heads_bytes,:heads_digest,:closing_bytes,
                     :closed_at,:closed_at)""",
                    tenant=f.tenant, portfolio=f.portfolio, plan_id=plan_id,
                    connection_id=connection_id, account_id=r_account,
                    account_version=r_head['account_version'], heads_bytes=r_heads_bytes,
                    heads_digest=hashlib.sha256(r_heads_bytes).hexdigest(),
                    closing_bytes=encode(closing),
                    closed_at=datetime.fromisoformat(closing['token']))
                f.execute(conn, 'SET TRANSACTION READ ONLY')
                state = read_accepted_state(conn, self.principal.context)
                self.assertEqual(self.calculate_state(state).total.complete_total['CAD'],
                                 Decimal('40'))
            finally:
                transaction.rollback()
        with f.owner.engine.connect().execution_options(
                isolation_level='REPEATABLE READ') as conn:
            transaction = conn.begin()
            try:
                f.execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                    set_config('ledger.portfolio_id',:p,true)""",
                    t=f.tenant, p=f.portfolio)
                f.execute(conn, 'ALTER TABLE wl_ingestion.lineage DISABLE TRIGGER USER')
                deleted = f.execute(conn, """DELETE FROM wl_ingestion.lineage
                    WHERE tenant_id=:tenant AND portfolio_id=:portfolio
                      AND input_id=:input_id AND collection='records'""",
                    tenant=f.tenant, portfolio=f.portfolio, input_id=r_input_id).rowcount
                self.assertEqual(deleted, 1)
                f.execute(conn, """INSERT INTO wl_ingestion.account_closures(
                    tenant_id,portfolio_id,id,plan_id,connection_id,account_id,account_version,
                    heads_bytes,heads_digest,closing_time_bytes,closed_at,created_at)
                    VALUES(:tenant,:portfolio,pg_catalog.gen_random_uuid(),:plan_id,:connection_id,
                     :account_id,:account_version,:heads_bytes,:heads_digest,:closing_bytes,
                     :closed_at,:closed_at)""",
                    tenant=f.tenant, portfolio=f.portfolio, plan_id=plan_id,
                    connection_id=connection_id, account_id=r_account,
                    account_version=r_head['account_version'], heads_bytes=r_heads_bytes,
                    heads_digest=hashlib.sha256(r_heads_bytes).hexdigest(),
                    closing_bytes=encode(closing),
                    closed_at=datetime.fromisoformat(closing['token']))
                f.execute(conn, 'SET TRANSACTION READ ONLY')
                with self.assertRaises(ProjectionUnavailable) as caught:
                    read_accepted_state(conn, self.principal.context)
                self.assertEqual(caught.exception.code, 'projection_reference_missing')
            finally:
                transaction.rollback()
        with f.owner.engine.begin() as conn:
            self.assertEqual(f.execute(conn, """SELECT count(*) FROM pg_trigger
                WHERE tgrelid='wl_ingestion.lineage'::regclass
                  AND NOT tgisinternal AND tgenabled='D'""").scalar_one(), 0)
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)
        self.assertEqual(self.reader_calculation().total.complete_total['CAD'], Decimal('50'))
        before = self.dump_account(account)
        self.assertTrue(before)
        reader = self.reader_positions()
        self.assertEqual(sorted(reader.values()), [1, 2, 2])
        held_before = held_listings(self.reader_state())
        self.assertIn(Listing.of('XTSE', 'QA'), held_before.securities)
        self.assertIn(Listing.of('XTSE', 'QB'), held_before.securities)
        generation = f.scalar('SELECT accepted_generation FROM wl_ingestion.roots')
        with f.owner.engine.begin() as conn:
            head = f.execute(conn, """SELECT key_digest,latest_revision_id::text FROM wl_ingestion.snapshot_heads
                                      WHERE account_id=:id""", id=account).one()
        _, closing, review, plan = self.prepare_holdings(
            self.p_file(), p, closures=[{'account_id': account, 'choice': 'close'}])
        absent, = [row for row in review['content']['rows'] if row['type'] == 'absent_account']
        self.assertEqual((absent['label'], absent['position_count'], absent['head_count'], absent['choice']),
                         ('Synthetic Q', 2, 1, 'close'))
        self.assertEqual((absent['last_snapshot_at'], absent['connection_id']),
                         (f1['snapshots'][0]['as_of'], f.connection['id']))
        self.assertEqual(reader[head[0]], absent['position_count'])
        self.assertEqual(absent['heads'], [{'key_digest': head[0], 'revision_id': head[1]}])
        self.assertEqual(plan['version'], 2)
        operation = str(uuid.uuid4())
        accepted = self.confirm(review, plan, operation)
        self.assertEqual(accepted.status_code, 200, accepted.text)
        self.assertEqual(f.scalar('SELECT accepted_generation FROM wl_ingestion.roots'), generation + 1)
        self.assertEqual(self.dump_account(account), before)
        after = (f.state(), f.scalar('SELECT count(*) FROM wl_ingestion.outbox'))
        replay = self.confirm(review, plan, operation)
        self.assertEqual(replay.content, accepted.content)
        self.assertEqual((f.state(), f.scalar('SELECT count(*) FROM wl_ingestion.outbox')), after)
        with f.owner.engine.begin() as conn:
            fact = f.execute(conn, """
                SELECT c.account_id::text,c.heads_bytes,c.closing_time_bytes,c.closed_at,p.canonical_bytes,
                       pg_catalog.convert_from(o.payload_bytes,'UTF8')::jsonb
                FROM wl_ingestion.account_closures c JOIN wl_ingestion.accepted_plans p ON p.id=c.plan_id
                JOIN wl_ingestion.outbox o ON o.receipt_id=p.receipt_id
            """).one()
        self.assertEqual((fact[0], bytes(fact[1]), bytes(fact[2])), (account, encode(absent['heads']), encode(closing)))
        self.assertEqual(fact[3], datetime.fromisoformat(closing['token']))
        self.assertEqual(json.loads(bytes(fact[4])), plan)
        self.assertEqual(set(fact[5]['changed_head_keys']), {head[0], plan['heads'][0]['key_digest']})
        self.assert_holdings_equivalent('F2', expected_count=3)
        state = self.reader_state()
        self.assertNotIn(account, {head_item.account.id for head_item in state.holdings})
        self.assertEqual([(item.account.id, item.account.label, item.closing_time['token'], item.key_digests)
                          for item in state.closed_accounts],
                         [(account, 'Synthetic Q', closing['token'], (head[0],))])
        calculation = self.reader_calculation()
        self.assertEqual(calculation.total.complete_total['CAD'], Decimal('30'))
        self.assertEqual([(item.account_id, item.label, item.closed_at, item.key_digests)
                          for item in calculation.closed_accounts],
                         [(account, 'Synthetic Q', closing['token'], (head[0],))])
        from kurafolio.projection.references import FixedReferences
        from kurafolio.web_v2.analysis import AnalysisService
        from tests.test_web_v2_analysis import snapshot as analysis_snapshot
        service = AnalysisService(lambda: f.app.state.auth.financial,
                                  FixedReferences(analysis_snapshot()))
        total = service.read(self.principal, 'total', 'CAD')
        securities = service.read(self.principal, 'securities', 'CAD')
        self.assertEqual(Decimal(total['value']['complete_total']), Decimal('30'))
        self.assertEqual(Decimal(securities['value']['complete_total']), Decimal('30'))
        pin = service.pin(self.principal, total['calculation_id'])
        self.assertIsNotNone(pin)
        documents = service.pinned_documents(self.principal, pin)
        self.assertEqual(Decimal(documents['total']['value']['complete_total']), Decimal('30'))
        self.assertEqual(Decimal(documents['securities']['value']['complete_total']), Decimal('30'))
        held = held_listings(state)
        self.assertNotIn(Listing.of('XTSE', 'QA'), held.securities)
        self.assertNotIn(Listing.of('XTSE', 'QB'), held.securities)
        self.assert_restore_keeps_closure()
        self.assert_scoped_reader_and_immutable()

    def test_ac_imp_007t_06_new_scope_reopening(self):
        """AC-IMP-007T-06, AC-ANL-112-03: old existing/new-scope files cannot reopen; F7 can.

        PG18.6 peak gateway/worker RSS: 430,616/548,672 KiB.
        """
        f = self.fixture
        _, p, q, _, _ = self.fixture_s()
        account = q['account', '0']
        old = []
        for label, scope in (('B', 'category'), ('B2', 'all')):
            set_id, at = self.upload(holdings_minimal(label, [[('Q', scope, ('QA', 'QB'))]], day=2))
            review, _ = self.prepare(set_id)
            self.assertEqual(review['state'], 'NEEDS_MAPPING')
            old.append((set_id, at, review))
        self.after_evidence(old[-1][1])
        _, closing, review, plan = self.prepare_holdings(
            self.p_file(day=3), p, closures=[{'account_id': account, 'choice': 'close'}])
        self.assertEqual((review['state'], plan['version']), ('READY', 2))
        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        closure = f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c')
        before = self.dump_account(account)
        for set_id, at, initial in old:
            self.assertLess(at['token'], closing['token'])
            self.decide(set_id, initial, existing=q)
            forged = {}

            def build_with_counterexample(pages, **kwargs):
                baseline = build_review_bundle(pages, **kwargs)
                open_pages = deepcopy(pages)
                for page in open_pages:
                    for row in page['rows']:
                        if row.get('account_id') != account:
                            continue
                        if row.get('kind') == 'holdings_head':
                            row['closure'] = None
                        elif row.get('kind') == 'holdings_account':
                            row['closed'] = False
                            row['closing_time'] = None
                forged.update(build_review_bundle(open_pages, **kwargs))
                self.assertEqual(forged['review']['state'], 'READY')
                return baseline

            review, plan = self.reject_hand_built(
                set_id, [('older holdings READY', lambda bundle: bundle.update(forged))],
                build=build_with_counterexample)
            self.assertEqual((review['state'], plan), ('CONFLICT', None))
            rows = review['content']['rows']
            fact, = [row for row in rows if row['type'] == 'fact' and row['collection'] == 'snapshots']
            self.assertEqual(fact['required_decision'], 'unsupported')
            self.assertFalse(any(row['type'] == 'head' for row in rows))
            self.assertEqual(self.confirm(review, None).json()['error']['code'], 'import_conflict')
            self.assertEqual(self.dump_account(account), before)
            self.assertEqual(f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c'), closure)

        self.after_evidence(closing)
        _, at, review, plan = self.prepare_holdings(
            holdings_minimal('F7', [[('Q', 'all', ('QA', 'QB'))]], day=4), q)
        self.assertLess(closing['token'], at['token'])
        self.assertEqual(review['state'], 'READY')
        head, = plan['heads']
        self.assertIsNone(head['prior_revision_id'])
        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_holdings_equivalent('F7', expected_count=4)
        _, _, review, plan = self.prepare_holdings(self.p_file('F7-lack', day=5), p)
        self.assertEqual((review['state'], plan['version']), ('READY', 1))
        absent, = [row for row in review['content']['rows'] if row['type'] == 'absent_account']
        self.assertEqual((absent['account_id'], absent['head_count'], absent['position_count']), (account, 2, 4))
        positions = self.reader_positions()
        self.assertEqual(positions.get(head['key_digest']), 2)
        old_pin, = [pin for pin in absent['heads'] if pin['key_digest'] != head['key_digest']]
        self.assertNotIn(old_pin['key_digest'], positions)
        calculation = self.reader_calculation()
        self.assertEqual(calculation.total.complete_total['CAD'], Decimal('50'))
        self.assertEqual([(item.account_id, item.key_digests) for item in calculation.closed_accounts],
                         [(account, (old_pin['key_digest'],))])
        self.assertEqual(f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c'), closure)

    def test_ac_imp_007t_06_existing_head_reopens(self):
        """AC-IMP-007T-06, AC-ANL-112-02: F4 reopens Q's existing scope and F5 asks again.

        PG18.6 peak gateway/worker RSS: 430,700/561,252 KiB.
        """
        f = self.fixture
        _, p, q, _, _ = self.fixture_s()
        account = q['account', '0']
        _, closing, review, plan = self.prepare_holdings(
            self.p_file(), p, closures=[{'account_id': account, 'choice': 'close'}])
        head, = plan['closures'][0]['heads']
        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        closure = f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c')
        self.after_evidence(closing)
        _, at, _, reopen = self.paid(
            holdings_minimal('F4', [[('Q', 'category', ('QA',))]], day=3),
            existing={('account', '0'): account, ('instrument', '0'): q['instrument', '0']})
        self.assertLess(closing['token'], at['token'])
        advanced, = reopen['heads']
        self.assertEqual((advanced['key_digest'], advanced['prior_revision_id']),
                         (head['key_digest'], head['revision_id']))
        self.assertEqual(self.reader_positions().get(head['key_digest']), 1)
        calculation = self.reader_calculation()
        self.assertEqual(calculation.total.complete_total['CAD'], Decimal('40'))
        self.assertEqual(calculation.closed_accounts, ())
        _, _, review, plan = self.prepare_holdings(self.p_file('F5', day=4), p)
        self.assertEqual((review['state'], plan['version']), ('READY', 1))
        row, = [r for r in review['content']['rows'] if r['type'] == 'absent_account']
        self.assertEqual((row['account_id'], row['head_count'], row['position_count']),
                         (account, 1, 1))
        self.assertEqual(row['heads'], [dict(key_digest=head['key_digest'],
                                             revision_id=advanced['next_revision_id'])])
        self.assertEqual(f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c'), closure)

    def test_ac_imp_007t_05_redecision_fences_closing_preview(self):
        """AC-IMP-007T-05: a keep decision makes the preceding close preview stale.

        PG18.6 peak gateway/worker RSS: 413,824/559,580 KiB.
        """
        _, p, q, _, _ = self.fixture_s()
        account = q['account', '0']
        close = {'account_id': account, 'choice': 'close'}
        set_id, _, old, old_plan = self.prepare_holdings(self.p_file(), p, closures=[close])
        self.assertEqual((old['state'], old_plan['version']), ('READY', 2))
        self.decide(set_id, old, existing=p, closures=[dict(close, choice='keep')])
        current, plan = self.prepare(set_id)
        self.assertEqual((current['state'], plan['version']), ('READY', 1))
        absent, = [row for row in current['content']['rows'] if row['type'] == 'absent_account']
        self.assertEqual((absent['account_id'], absent['choice']), (account, 'keep'))
        response = self.confirm(old, old_plan)
        self.assertEqual(response.json()['error']['code'], 'import_stale')
        self.assertEqual(self.fixture.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)

    def test_ac_imp_007t_04_keep_decisions_have_equal_booking_effects(self):
        """AC-IMP-007T-04: compare v1, empty v2, and explicit keep in fresh tenants.

        PG18.6 peak gateway/worker RSS across the three runs: 431,792/559,336 KiB.
        """
        baseline = self.book_f2_without_closure('v1')
        for mode in ('empty', 'keep'):
            with self.subTest(decisions=mode):
                self.new_portfolio()
                self.assertEqual(self.book_f2_without_closure(mode), baseline)

    def book_f2_without_closure(self, mode):
        f = self.fixture
        _, p, q, _, _ = self.fixture_s()
        account = q['account', '0']
        closures = {'v1': None, 'empty': [], 'keep': [{'account_id': account, 'choice': 'keep'}]}[mode]
        set_id, _, review, plan = self.prepare_holdings(self.p_file(), p, closures=closures)
        self.assertEqual((review['state'], plan['version']), ('READY', 1))
        self.assertNotIn('closures', plan)
        row = self.bundle_row({'review': review}, 'absent_account')
        self.assertEqual((row['account_id'], row['choice']), (account, 'keep'))
        pins = self.set_pins(set_id)
        self.assert_plan_bindings(set_id, review, plan, pins)
        self.assert_f2_fixture_bindings(set_id, plan, closures)

        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        _, _, accepted, mapped = self.set_pins(set_id)
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)
        with f.owner.engine.begin() as conn:
            digest_, canonical, payload = f.execute(conn, """
                SELECT p.digest,p.canonical_bytes,convert_from(o.payload_bytes,'UTF8')::jsonb
                FROM wl_ingestion.accepted_plans p JOIN wl_ingestion.outbox o USING (receipt_id)
                WHERE p.preview_id=:preview
            """, preview=review['id']).one()
            self.assertEqual((digest_, bytes(canonical)), (digest(plan), encode(plan)))
            for fact in plan['facts']:
                stored = f.execute(conn, """
                    SELECT collection,local_id,financial_digest,parent_id::text
                    FROM wl_ingestion.source_revisions WHERE id=:id
                """, id=fact['accepted_revision_id']).one()
                self.assertEqual(tuple(stored), tuple(fact[k] for k in (
                    'collection', 'local_id', 'financial_digest', 'parent_revision_id')))
            for head in plan['heads']:
                stored = f.execute(conn, """
                    SELECT latest_revision_id::text,complete_base_revision_id::text
                    FROM wl_ingestion.snapshot_heads WHERE key_digest=:key
                """, key=head['key_digest']).one()
                self.assertEqual(tuple(stored), (head['next_revision_id'], head['complete_base_id']))
        keys = payload['changed_head_keys']
        self.assertEqual(sorted(keys), sorted({head['key_digest'] for head in plan['heads']}))
        self.assertEqual((plan['authorities'], plan['parents']), ([], []))
        return (
            Counter((x['collection'], x['local_id'], x['action'], x['parent_revision_id'] is not None)
                    for x in plan['facts']),
            Counter((x['kind'], x['active'], x['prior_revision_id'] is not None) for x in plan['heads']),
            Counter((x['entity_kind'], x['local_id'], x['target']['mode']) for x in plan['mappings']),
            len(plan['new_entities']), accepted - pins[2], mapped - pins[3], len(keys),
        )

    def assert_f2_fixture_bindings(self, set_id, plan, closures):
        from kurafolio.persistence.identity_schema import realm

        f = self.fixture
        with f.owner.engine.begin() as conn:
            instance = f.execute(conn, f"""
                SELECT st.incarnation::text,st.restore_epoch::text,{realm()} AS realm
                FROM wl_pg.instance_state st WHERE id=1
            """).one()
            set_row = f.execute(conn, """
                SELECT realm_digest,expires_at FROM wl_ingestion.sets WHERE id=:id
            """, id=set_id).one()
            self.assertEqual(plan['tenant_id'], f.tenant)
            self.assertEqual(plan['portfolio_id'], f.portfolio)
            self.assertEqual(plan['incarnation'], instance[0])
            self.assertEqual(plan['restore_epoch'], instance[1])
            self.assertEqual(plan['realm_digest'], digest(instance.realm))
            self.assertEqual(plan['realm_digest'], set_row.realm_digest)
            self.assertEqual(datetime.fromisoformat(plan['expires_at']['token']), set_row.expires_at)
            member = f.execute(conn, """
                SELECT m.id::text AS member_id,m.connection_id::text,m.connection_version,
                       m.connection_generation::text,m.enablement_generation::text,m.availability_generation::text,
                       m.installation_id,m.wrapper_profile_digest,m.format_version,m.context_digest,
                       m.stage_digest,m.raw_digest,s.minimal_bytes
                FROM wl_ingestion.members m JOIN wl_ingestion.stages s
                  ON (s.set_id,s.member_id,s.digest)=(m.set_id,m.id,m.stage_digest)
                WHERE m.set_id=:id
            """, id=set_id).mappings().one()
            decision = json.loads(bytes(f.execute(conn, """
                SELECT canonical_bytes FROM wl_ingestion.decisions WHERE set_id=:id
                ORDER BY revision DESC LIMIT 1
            """, id=set_id).scalar_one()))
        provenance = json.loads(bytes(member['minimal_bytes']))['provenance']
        self.assertEqual(plan['inputs'], [{
            'member_id': member['member_id'], 'stage_digest': member['stage_digest'],
            'raw_digest': member['raw_digest'], 'discovery_digest': provenance['discovery_sha256'],
        }])
        self.assertEqual(plan['pinned_sources'], [{
            key: value for key, value in member.items() if key not in ('stage_digest', 'raw_digest', 'minimal_bytes')
        }])
        self.assertTrue(all(fact['member_id'] == member['member_id'] for fact in plan['facts']))
        self.assertEqual(decision['version'], 1 if closures is None else 2)
        self.assertEqual(decision.get('closures'), closures)
        for key in ('mappings', 'new_entities', 'authorities', 'parents'):
            self.assertEqual(plan[key], decision[key])

    def seed_scope_exclusion(self, f1_account):
        """Seed the otherwise inadmissible head scope, with all storage guards active."""
        from kurafolio.ingestion.mapping import MappingIndex, proposed_body
        from kurafolio.ingestion.reconciliation import financial_projection, source_revision_key

        f = self.fixture
        scope = {'tenant_id': f.tenant, 'portfolio_id': f.portfolio}
        recorded_scope = {'tag': 'category', 'category': 'SECURITY', 'instrument_ids': []}
        minimal = holdings_minimal('Q9', [[('Q9', 'all', ('Q9A', 'Q9B', 'CAD'))]])
        account, member, input_id, plan_id, receipt_id, preview_id = (str(uuid.uuid4()) for _ in range(6))
        now = datetime.now(timezone.utc).replace(microsecond=0)
        with f.owner.engine.begin() as conn:
            def insert(table, document):
                values = scope | document
                columns = ','.join(values)
                binds = ','.join(':' + key for key in values)
                f.execute(conn, f'INSERT INTO {table}({columns}) VALUES({binds})', **values)

            prior = f.execute(conn, """
                SELECT l.source_claim_bytes,p.canonical_bytes
                FROM wl_ingestion.snapshot_heads h
                JOIN wl_ingestion.lineage l ON l.source_revision_id=h.latest_revision_id
                JOIN wl_ingestion.accepted_plans p ON EXISTS (
                    SELECT 1 FROM jsonb_array_elements(convert_from(p.canonical_bytes,'UTF8')::jsonb->'facts') x
                    WHERE x->>'accepted_revision_id'=h.latest_revision_id::text)
                WHERE h.account_id=:account AND l.collection='snapshots'
            """, account=f1_account).one()
            claim = json.loads(bytes(prior[0]))
            connection = claim['source']['connection_id']
            self.assertEqual(connection, f.connection['id'])
            source_scope = scope | {'connection_id': connection}
            plan = json.loads(bytes(prior[1]))
            pin = dict(plan['pinned_sources'][0], member_id=member)
            mappings = []
            for kind, local, entity_id in [
                ('account', '0', account),
                *(('instrument', asset['local_id'], str(uuid.uuid4())) for asset in minimal['assets']),
            ]:
                body = proposed_body(minimal, kind, local, entity_id, f.tenant, f.portfolio,
                                     MappingIndex(mappings, member))
                version = digest(body)
                mappings.append(dict(member_id=member, entity_kind=kind, local_id=local,
                                     target=dict(mode='existing', id=entity_id, version=version)))
                values = dict(id=entity_id, version=version, body=encode(body).decode())
                if kind == 'account':
                    insert('wl_pg.accounts', values | {key: body[key] for key in ('category', 'role', 'label')})
                else:
                    insert('wl_pg.instruments', values | {key: body[key] for key in (
                        'kind', 'currency', 'ticker', 'mic', 'symbol', 'network', 'settlement_identity'
                    )} | {'identifiers': encode(body['identifiers']).decode()})
            input_row = dict(id=input_id, codec='minimal-evidence-v1', canonical_bytes=encode(minimal),
                             digest=digest(minimal), raw_digest='1' * 64, discovery_digest='2' * 64,
                             installation_id=pin['installation_id'], created_at=now)
            insert('wl_ingestion.accepted_inputs', input_row)
            effects = []
            index = MappingIndex(mappings, member)
            for collection in ('records', 'coverage', 'snapshots'):
                for typed in minimal[collection]:
                    local = typed['local_id']
                    revision = str(uuid.uuid4())
                    key = source_revision_key(minimal, collection, local, **source_scope)
                    key['source']['connection_id'] = claim['source']['connection_id']
                    material = digest(financial_projection(minimal, collection, local, index, scope=source_scope))
                    effects.append(dict(member_id=member, accepted_revision_id=revision, action='append',
                                        collection=collection, local_id=local, economic_group_id=None,
                                        financial_digest=material, parent_revision_id=None))
                    insert('wl_ingestion.source_revisions', dict(
                        id=revision, source_key=digest(key['source']), source_revision=key['revision'],
                        financial_digest=material, source_change='original', accepted_change='original',
                        parent_id=None, input_id=input_id, collection=collection, local_id=local,
                        typed_bytes=encode(typed), typed_digest=digest(typed), created_at=now))
                    insert('wl_ingestion.lineage', dict(
                        source_revision_id=revision, raw_digest=input_row['raw_digest'], installation_id=pin['installation_id'],
                        evidence_digest=digest(typed), input_id=input_id, collection=collection, local_id=local,
                        source_claim_bytes=encode(key)))
            [snapshot] = [fact['accepted_revision_id'] for fact in effects if fact['collection'] == 'snapshots']
            head = digest(dict(version=1, **scope, account_id=account, record_kind='holdings',
                               instrument_scope=recorded_scope))
            plan.update(set_id=str(uuid.uuid4()), preview_id=preview_id, pinned_sources=[pin], mappings=mappings,
                        new_entities=[], authorities=[], parents=[], facts=effects, heads=[
                            dict(kind='snapshot', key_digest=head, prior_revision_id=None, next_revision_id=snapshot,
                                 complete_base_id=snapshot, active=True)],
                        inputs=[dict(member_id=member, stage_digest=input_row['digest'],
                                     raw_digest=input_row['raw_digest'], discovery_digest=input_row['discovery_digest'])])
            insert('wl_ingestion.accepted_plans', dict(
                id=plan_id, preview_id=preview_id, codec='acceptance-plan-v1', canonical_bytes=encode(plan),
                digest=digest(plan), receipt_id=receipt_id, created_at=now))
            realm = f.execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state WHERE id=1').mappings().one()
            insert('wl_ingestion.receipts', dict(
                id=receipt_id, **realm, operation_id=str(uuid.uuid4()), operation_kind='ACCEPT',
                request_digest='3' * 64, preview_id=preview_id, accepted_plan_id=plan_id,
                plan_digest=digest(plan), result_bytes=encode({}), created_at=now))
            insert('wl_ingestion.snapshot_heads', dict(
                key_digest=head, account_id=account, account_version=mappings[0]['target']['version'],
                fact_kind='holdings', scope_bytes=encode(recorded_scope), latest_revision_id=snapshot,
                complete_base_revision_id=snapshot))
            # The 0010 lookup rows an accepted history carries, filled as the upgrade backfill does.
            mapping_targets = {(m['entity_kind'], m['local_id']): m['target'] for m in mappings}
            records_by_local = {row['local_id']: row for row in minimal['records']}
            asset_kind = {row['local_id']: row.get('kind') for row in minimal['assets']}
            for effect, rev in zip(effects, [fact['accepted_revision_id'] for fact in effects]):
                collection = effect['collection']
                local = effect['local_id']
                account_target = instrument_target = None
                if collection == 'records':
                    record = records_by_local[local]
                    account_target = mapping_targets[('account', record['source_account_local_id'])]
                    if record.get('record_type') == 'position':
                        instrument_target = mapping_targets[('instrument', record['asset_local_id'])]
                insert('wl_ingestion.revision_bookings', dict(
                    revision_id=rev, plan_id=plan_id, plan_created_at=now, member_id=member,
                    fact_bytes=encode(effect), fact_digest=digest(effect),
                    account_target_bytes=None if account_target is None else encode(account_target),
                    instrument_target_bytes=None if instrument_target is None else encode(instrument_target),
                    created_at=now))
            head_document = plan['heads'][0]
            positions = [row for row in minimal['records']
                         if row.get('record_type') == 'position']
            if recorded_scope['tag'] == 'all':
                position_count = len(positions)
            elif recorded_scope['tag'] == 'category':
                position_count = sum(1 for row in positions
                                     if asset_kind[row['asset_local_id']] == recorded_scope['category'])
            else:
                position_count = sum(1 for row in positions
                                     if row['asset_local_id'] in recorded_scope['instrument_ids'])
            insert('wl_ingestion.head_effects', dict(
                kind='snapshot', key_digest=head, plan_id=plan_id, plan_created_at=now,
                next_revision_id=snapshot, complete_base_id=snapshot, active=True,
                connection_id=connection, position_count=position_count,
                effect_bytes=encode(head_document), effect_digest=digest(head_document),
                created_at=now))
        return account, head

    def test_ac_imp_007t_01_scope_filter_on_seeded_head(self):
        """AC-IMP-007T-01: a stored SECURITY scope excludes a CASH position.

        PG18.6 peak gateway/worker RSS: 415,100/562,004 KiB.
        """
        _, p, q, _, _ = self.fixture_s()
        account, head = self.seed_scope_exclusion(q['account', '0'])
        self.assertEqual(self.reader_positions()[head], 2)
        self.assert_holdings_equivalent('Q9 scope-filter seed', expected_count=4)
        _, _, review, plan = self.prepare_holdings(self.p_file(), p)
        self.assertEqual((review['state'], plan['version']), ('READY', 1))
        absent = [row for row in review['content']['rows'] if row['type'] == 'absent_account']
        self.assertEqual([row['account_id'] for row in absent], sorted((account, q['account', '0'])))
        self.assertTrue(all((row['head_count'], row['position_count'], row['choice']) == (1, 2, 'keep')
                            for row in absent))
        seeded = next(row for row in absent if row['account_id'] == account)
        self.assertEqual(seeded['label'], 'Synthetic Q9')
        self.assertEqual(seeded['heads'][0]['key_digest'], head)

    def test_ac_imp_007t_01_default_keep_on_fixture_s(self):
        """AC-IMP-007T-01: F2 asks only about Q and defaults to keep.

        PG18.6 peak gateway/worker RSS: 415,100/561,012 KiB.
        """
        f = self.fixture
        first, p, q, _, _ = self.fixture_s()
        _, _, review, plan = self.prepare_holdings(self.p_file(), p)
        self.assertEqual((review['state'], plan['version']), ('READY', 1))
        [row] = [r for r in review['content']['rows'] if r['type'] == 'absent_account']
        with f.owner.engine.begin() as conn:
            key, revision, version = f.execute(conn, """
                SELECT key_digest,latest_revision_id::text,account_version
                FROM wl_ingestion.snapshot_heads WHERE account_id=:id
            """, id=q['account', '0']).one()
        self.assertEqual(row, {
            'type': 'absent_account', 'ordinal': row['ordinal'], 'choice': 'keep',
            'account_id': q['account', '0'], 'account_version': version, 'label': 'Synthetic Q',
            'connection_id': f.connection['id'], 'last_snapshot_at': first['snapshots'][0]['as_of'],
            'head_count': 1, 'position_count': 2, 'heads': [{'key_digest': key, 'revision_id': revision}],
        })
        self.assertEqual(self.reader_positions()[key], 2)

    def test_ac_imp_007t_02_connection_activity_and_set_scope(self):
        """AC-IMP-007T-02: C2-only, activity-only, and cross-member coverage suppress Q.

        PG18.6 peak gateway/worker RSS: 415,100/562,532 KiB.
        """
        first, p, q, c2, r = self.fixture_s()

        def no_questions(review, plan):
            self.assertEqual((review['state'], plan['version']), ('READY', 1))
            self.assertFalse(any(row['type'] == 'absent_account' for row in review['content']['rows']))

        _, _, review, plan = self.prepare_holdings(
            holdings_minimal('G2', [[('R', 'all', ('RA',))]], day=2), r, connection=c2)
        no_questions(review, plan)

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
        _, _, review, plan = self.prepare_holdings(activity, {
            ('account', '0'): p['account', '0'], ('account', '1'): q['account', '0'],
            ('instrument', '0'): p['instrument', '0'],
        })
        no_questions(review, plan)

        c3 = self.new_connection('Synthetic C3')
        mixed, _ = self.upload_files([
            (self.p_file(), None),
            (holdings_minimal('H', [[('Q', 'category', ('QA', 'QB'))]], day=2), c3),
        ])
        initial, _ = self.prepare(mixed['id'])
        self.assertEqual(initial['state'], 'NEEDS_MAPPING')
        existing = {}
        for member, mapped in zip(mixed['members'], (p, q), strict=True):
            existing.update({(member['id'], *key): value for key, value in mapped.items()})
        self.decide(mixed['id'], initial, existing=existing)
        review, plan = self.prepare(mixed['id'])
        no_questions(review, plan)

    def assert_closure_refused(self, review, plan, account):
        self.assertEqual((review['state'], plan), ('CONFLICT', None))
        rows = review['content']['rows']
        [refused] = [row['closure'] for row in rows if row['type'] == 'closure_refused']
        self.assertEqual(refused, {'account_id': account, 'choice': 'close'})
        self.assertFalse(any(row['type'] == 'absent_account' and row['account_id'] == account for row in rows))
        self.assertEqual(self.confirm(review, None).json()['error']['code'], 'import_conflict')

    def test_ac_imp_007t_06_closure_refusals_and_mapping_gate(self):
        """AC-IMP-007T-06: invalid closure choices wait until mapping is complete.

        PG18.6 peak gateway/worker RSS: 433,276/563,368 KiB.
        """
        f = self.fixture
        _, p, q, _, r = self.fixture_s()
        account = q['account', '0']
        unknown = str(uuid.uuid4())
        set_id, _ = self.upload(self.p_file())
        review, _ = self.prepare(set_id)
        self.assertEqual(review['state'], 'NEEDS_MAPPING')

        def review_keys(preview, plan):
            self.assertEqual((preview['state'], plan), ('NEEDS_MAPPING', None))
            rows = preview['content']['rows']
            self.assertLessEqual({row['type'] for row in rows}, {'source_entity', 'target_candidate', 'diagnostic'})
            return [(row['type'], *(item.get(key) for key in ('member_id', 'entity_kind', 'local_id')))
                    for row in rows for item in [row.get('candidate', row)]]

        self.decide(set_id, review, existing=p, omit=[('account', '0')])
        review, plan = self.prepare(set_id)
        v1 = review_keys(review, plan)
        for target in (account, unknown):
            self.decide(set_id, review, existing=p, closures=[{'account_id': target, 'choice': 'close'}],
                        omit=[('account', '0')])
            review, plan = self.prepare(set_id)
            self.assertEqual(review_keys(review, plan), v1)
        for target in (unknown, p['account', '0'], r['account', '0']):
            self.decide(set_id, review, existing=p, closures=[{'account_id': target, 'choice': 'close'}])
            review, plan = self.prepare(set_id)
            self.assert_closure_refused(review, plan, target)
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)
        self.decide(set_id, review, existing=p, closures=[{'account_id': account, 'choice': 'close'}])
        review, plan = self.prepare(set_id)
        self.assertEqual((review['state'], plan['version']), ('READY', 2))
        [row] = [row for row in review['content']['rows'] if row['type'] == 'absent_account']
        self.assertEqual((row['account_id'], row['choice']), (account, 'close'))
        with f.owner.engine.begin() as conn:
            decision = json.loads(bytes(f.execute(conn, """
                SELECT canonical_bytes FROM wl_ingestion.decisions WHERE set_id=:id
                ORDER BY revision DESC LIMIT 1
            """, id=set_id).scalar_one()))
        decision.update(operation_id=str(uuid.uuid4()), expected_set_revision=review['set_revision'],
                        closures=decision['closures'] * 2)
        validate(decision, 'Decisions')
        pins = self.set_pins(set_id)
        result = f.client.put(f'/api/v2/import-sets/{set_id}/decisions',
                              json={'set_id': set_id, 'decisions': decision}, headers=f.headers)
        self.assertEqual(result.json()['error']['code'], 'import_invalid')
        self.assertEqual(self.set_pins(set_id), pins)
        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        _, _, review, plan = self.prepare_holdings(
            self.p_file('F6', day=3), p, closures=[{'account_id': account, 'choice': 'close'}])
        self.assert_closure_refused(review, plan, account)
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 1)

    def test_ac_imp_007t_06_intervening_coverage_stales_closure(self):
        """AC-IMP-007T-06: accepting B before A makes A's closure stale.

        PG18.6 peak gateway/worker RSS: 430,548/561,468 KiB.
        """
        _, p, q, _, _ = self.fixture_s()
        account = q['account', '0']
        _, _, review, plan = self.prepare_holdings(
            self.p_file('A'), p, closures=[{'account_id': account, 'choice': 'close'}])
        self.assertEqual((review['state'], plan['version']), ('READY', 2))
        self.paid(holdings_minimal('B', [[('Q', 'category', ('QA', 'QB'))]], day=3), existing=q)
        self.assertEqual(self.confirm(review, plan).json()['error']['code'], 'import_stale')
        self.assertEqual(self.fixture.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)

    def test_ac_imp_007t_06_rejects_hand_built_mapping_and_coverage_rows(self):
        """AC-IMP-007T-06: SQL refuses fabricated rows before storing a preview.

        PG18.6 peak gateway/worker RSS: 412,492/560,204 KiB.
        """
        f = self.fixture
        _, p, q, _, _ = self.fixture_s()
        account = q['account', '0']
        answer = {'account_id': account, 'choice': 'close'}
        set_id, _ = self.upload(self.p_file())
        initial, _ = self.prepare(set_id)
        self.decide(set_id, initial, existing=p, closures=[answer])

        def cover_p(bundle):
            row = self.bundle_row(bundle, 'absent_account')
            row['account_id'] = p['account', '0']
            bundle['plan']['closures'][0]['account_id'] = p['account', '0']

        closing, plan = self.reject_hand_built(set_id, [('covered P closure', cover_p)])
        self.assertEqual((closing['state'], plan['version']), ('READY', 2))
        absent = deepcopy(self.bundle_row({'review': closing}, 'absent_account'))
        self.decide(set_id, closing, existing=p, closures=[answer], omit=[('account', '0')])

        def add_row(bundle, row):
            bundle['review']['content']['rows'].append(deepcopy(row))

        def conflict(bundle, with_absence):
            bundle['review']['state'] = 'CONFLICT'
            if with_absence:
                add_row(bundle, absent)

        review, plan = self.reject_hand_built(set_id, [
            ('unmapped refusal', lambda bundle: add_row(bundle, {'type': 'closure_refused', 'closure': answer})),
            ('unmapped absence', lambda bundle: add_row(bundle, absent)),
            ('unmapped conflict', lambda bundle: conflict(bundle, False)),
            ('unmapped conflict with absence', lambda bundle: conflict(bundle, True)),
        ])
        self.assertEqual((review['state'], plan), ('NEEDS_MAPPING', None))
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)

    def wait_for_raw_window(self):
        """Use ordinary quota windows, without modifying the clock or the quota."""
        f = self.fixture
        with f.owner.engine.begin() as conn:
            seconds = f.execute(conn, """
                SELECT GREATEST(0,EXTRACT(EPOCH FROM window_start+interval '300 seconds'
                                       -pg_catalog.clock_timestamp()))
                FROM wl_ingestion.quotas
                WHERE tenant_id=:tenant AND portfolio_id=:portfolio AND bucket='raw' AND used_count>=10
            """, tenant=f.tenant, portfolio=f.portfolio).scalar_one_or_none()
        if seconds:
            time.sleep(float(seconds))

    def test_ac_imp_007t_03_06_partial_reopening(self):
        """AC-IMP-007T-03, AC-IMP-007T-06, AC-ANL-112-02: Q2 closes two heads and reopens one.

        PG18.6: 11.133 s; worker/gateway peaks 549,864/432,836 KiB,
        maximum basis 0.219 s, reference/rewrite equivalence 0.007/0.003 s.
        Full-run peak gateway/worker RSS: 432,280/553,080 KiB.
        """
        f = self.fixture
        mapped, _, _, _ = self.paid(holdings_minimal('Q2', [
            [('Q2', 'category', ('Q2S',))], [('Q2', 'category', ('CAD',))],
        ]))
        account = mapped['account', '0']

        def q_heads():
            with f.owner.engine.begin() as conn:
                return {scope: {'key_digest': key, 'revision_id': revision} for scope, key, revision in
                        f.execute(conn, """
                    SELECT (convert_from(scope_bytes,'UTF8')::jsonb)->>'category',
                           key_digest,latest_revision_id::text
                    FROM wl_ingestion.snapshot_heads WHERE account_id=:id
                """, id=account)}

        def absent(review):
            row, = [row for row in review['content']['rows'] if row['type'] == 'absent_account']
            self.assertEqual((row['account_id'], row['head_count'], row['position_count']), (account, 2, 2))
            return row

        def after_evidence(at):
            seconds = datetime.fromisoformat(at['token']).timestamp() + 1 - time.time()
            if seconds > 0:
                time.sleep(seconds)

        first = q_heads()
        self.assertEqual(set(first), {'CASH', 'SECURITY'})
        self.assertEqual(self.reader_positions(), {pin['key_digest']: 1 for pin in first.values()})
        old_id, old_at = self.upload(holdings_minimal('Q2-old', [[('Q2', 'all', ('Q2S',))]], day=2))
        old_review, _ = self.prepare(old_id)
        self.assertEqual(old_review['state'], 'NEEDS_MAPPING')
        z2_id, z2_at = self.upload(holdings_minimal('Z2', [[('Z2', 'all', ('Z2A',))]], day=2))
        z2_review, z2_plan = self.prepare(z2_id)
        self.assertEqual((z2_review['state'], z2_plan), ('NEEDS_MAPPING', None))
        after_evidence(z2_at)
        y_map, closed_at, review, plan = self.paid(
            holdings_minimal('Q2-close', [[('Y2', 'all', ('Y2A',))]], day=3),
            closures=[{'account_id': account, 'choice': 'close'}],
        )
        self.assertLess(old_at['token'], closed_at['token'])
        self.assertLess(z2_at['token'], closed_at['token'])
        pins = sorted(first.values(), key=lambda pin: pin['key_digest'])
        row = absent(review)
        self.assertEqual((row['choice'], row['heads']), ('close', pins))
        self.assertEqual(plan['closures'][0]['heads'], pins)
        self.assertEqual(bytes(f.scalar('SELECT heads_bytes FROM wl_ingestion.account_closures')), encode(pins))
        closure_before = f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c')

        after_evidence(closed_at)
        _, cash_at, _, _ = self.paid(
            holdings_minimal('Q2-cash', [[('Q2', 'category', ('CAD',))]], day=4),
            existing={('account', '0'): account, ('instrument', '0'): mapped['instrument', '1']},
        )
        self.assertLess(closed_at['token'], cash_at['token'])
        reopened = q_heads()
        self.assertEqual(reopened['SECURITY'], first['SECURITY'])
        self.assertEqual(reopened['CASH']['key_digest'], first['CASH']['key_digest'])
        self.assertNotEqual(reopened['CASH']['revision_id'], first['CASH']['revision_id'])
        self.assert_holdings_equivalent('Q2 partial reopening', expected_count=3)
        current = {head.key_digest: len(head.positions) for head in self.reader_state().holdings}
        self.assertEqual(current.get(reopened['CASH']['key_digest']), 1)
        self.assertNotIn(first['SECURITY']['key_digest'], current)
        listed = self.reader_calculation().closed_accounts
        self.assertEqual([(item.account_id, item.key_digests) for item in listed],
                         [(account, (first['SECURITY']['key_digest'],))])

        next_id, _ = self.upload(holdings_minimal('Q2-lack', [[('Y2', 'all', ('Y2A',))]], day=5))
        next_review, _ = self.prepare(next_id)
        self.decide(next_id, next_review, existing=y_map)
        next_review, next_plan = self.prepare(next_id)
        self.assertEqual((next_review['state'], next_plan['version']), ('READY', 1))
        row = absent(next_review)
        self.assertEqual(row['heads'], sorted(reopened.values(), key=lambda pin: pin['key_digest']))

        self.decide(old_id, old_review,
                    existing={('account', '0'): account, ('instrument', '0'): mapped['instrument', '0']})
        old_review, old_plan = self.prepare(old_id)
        self.assertEqual((old_review['state'], old_plan), ('CONFLICT', None))
        conflict, = [row for row in old_review['content']['rows']
                     if row['type'] == 'fact' and row['collection'] == 'snapshots']
        self.assertEqual(conflict['required_decision'], 'unsupported')
        self.assertEqual(self.confirm(old_review, None).json()['error']['code'], 'import_conflict')
        self.assertEqual(q_heads(), reopened)
        self.assertEqual(f.scalar('SELECT to_jsonb(c)::text FROM wl_ingestion.account_closures c'), closure_before)
        self.decide(z2_id, z2_review, closures=[{'account_id': account, 'choice': 'close'}])
        z2_review, z2_plan = self.prepare(z2_id)
        self.assertEqual((z2_review['state'], z2_plan['version']), ('READY', 2))
        response = self.confirm(z2_review, z2_plan)
        self.assertEqual(response.status_code, 200, response.text)
        current_heads = q_heads()
        expected_keys = tuple(sorted(pin['key_digest'] for pin in current_heads.values()))
        listed = self.reader_calculation().closed_accounts
        self.assertEqual([(item.account_id, item.closed_at, item.key_digests) for item in listed],
                         [(account, z2_at['token'], expected_keys)])
        from kurafolio.persistence.ingestion_schema import _holdings_summary_sql
        tenant, portfolio = '%(tenant)s::uuid', '%(portfolio)s::uuid'
        with direct_operator(f.configs['migration'].conninfo) as conn:
            closed, closing_time = conn.execute(
                f"""SELECT closed,closing_time FROM ({_holdings_summary_sql(tenant, portfolio)}) s
                    WHERE s.account_id=%(account)s::uuid""",
                {'tenant': f.tenant, 'portfolio': f.portfolio, 'account': account}).fetchone()
        self.assertTrue(closed)
        self.assertEqual(closing_time['token'], z2_at['token'])
        self.assertEqual(closing_time['token'], listed[0].closed_at)

    def test_ac_imp_007t_01_03_mixed_account_versions(self):
        """AC-IMP-007T-01, AC-IMP-007T-03: Q3 versions and fresh-backend memory differential.

        PG18.6 full-run keep/close peaks: 395,392/395,324 KiB.
        Peak gateway/worker RSS across both twins: 406,700/555,620 KiB.
        """
        keep = self.q3_confirmation('keep')
        self.new_portfolio()
        close = self.q3_confirmation('close')
        self.assert_closing_differential(keep, close)

    def q3_confirmation(self, choice):
        """Build and verify K1/K2/K3 through the worker without seeding K2."""
        from kurafolio.ingestion.mapping import MappingIndex, proposed_body

        f = self.fixture
        first = holdings_minimal('K1', [[('Q3', 'category', ('Q3S',))]])
        first['accounts'][0]['label'] = 'Synthetic Q3 original'
        mapped, first_at, _, first_plan = self.paid(first)
        account = mapped['account', '0']
        v1 = next(m['target']['version'] for m in first_plan['mappings'] if m['entity_kind'] == 'account')
        booked_at = f.scalar('SELECT max(created_at) FROM wl_ingestion.source_revisions')
        seconds = booked_at.timestamp() + 1 - time.time()
        if seconds > 0:
            time.sleep(seconds)

        second = holdings_minimal('K2', [[('Q3', 'category', ('CAD',))]], day=2)
        second['accounts'][0]['label'] = 'Synthetic Q3 renamed'
        second_id, second_at = self.upload(second)
        self.assertLess(first_at['token'], second_at['token'])
        review, _ = self.prepare(second_id)
        self.assertEqual(review['state'], 'NEEDS_MAPPING')
        member = next(row['member_id'] for row in review['content']['rows'] if row['type'] == 'source_entity')
        v2 = digest(proposed_body(second, 'account', '0', account, f.tenant, f.portfolio, MappingIndex([], member)))
        self.assertNotEqual(v1, v2)
        self.decide(second_id, review, proposed={
            ('account', '0'): {'id': account, 'version': v2, 'mode': 'proposed'},
        })
        review, plan = self.prepare(second_id)
        self.assertEqual(review['state'], 'READY')
        accepted = self.confirm(review, plan)
        self.assertEqual(accepted.status_code, 200, accepted.text)

        def current():
            with f.owner.engine.begin() as conn:
                return f.execute(conn, """
                    SELECT convert_from(scope_bytes,'UTF8')::jsonb->>'category',account_version,
                           key_digest,latest_revision_id::text,to_jsonb(h)::text
                    FROM wl_ingestion.snapshot_heads h WHERE account_id=:id ORDER BY key_digest COLLATE "C"
                """, id=account).all()

        before = current()
        self.assertEqual({row[0]: row[1] for row in before}, {'SECURITY': v1, 'CASH': v2})
        pins = [{'key_digest': row[2], 'revision_id': row[3]} for row in before]
        self.assert_holdings_equivalent('Q3 after K2', expected_count=2)
        self.assertEqual(self.reader_positions(), {pin['key_digest']: 1 for pin in pins})
        missing, _ = self.upload(holdings_minimal('K3', [[('Y3', 'all', ('Y3A',))]], day=3))
        review, _ = self.prepare(missing)
        self.decide(missing, review)
        review, plan = self.prepare(missing)
        self.assertEqual((review['state'], plan['version']), ('READY', 1))

        def absence(preview):
            row, = [row for row in preview['content']['rows'] if row['type'] == 'absent_account']
            self.assertEqual(tuple(row[k] for k in ('account_id', 'account_version', 'label', 'last_snapshot_at',
                                                   'head_count', 'position_count', 'heads')),
                             (account, v2, 'Synthetic Q3 renamed', second['snapshots'][0]['as_of'], 2, 2, pins))
            return row

        self.assertEqual(absence(review)['choice'], 'keep')
        self.decide(missing, review, closures=[{'account_id': account, 'choice': choice}])
        if choice == 'close':
            review, plan = self.reject_hand_built(missing, [
                ('wrong version in review', lambda bundle:
                 self.bundle_row(bundle, 'absent_account').update(account_version=v1)),
                ('wrong version in Plan', lambda bundle: bundle['plan']['closures'][0].update(account_version=v1)),
            ])
        else:
            review, plan = self.prepare(missing)
        self.assertEqual((review['state'], plan['version']), ('READY', 2 if choice == 'close' else 1))
        self.assertEqual(absence(review)['choice'], choice)
        if choice == 'close':
            self.assertEqual(plan['closures'][0]['account_version'], v2)
            self.assertEqual(plan['closures'][0]['heads'], pins)
        else:
            self.assertNotIn('closures', plan)
        sampled = self.confirm_on_fresh_backend(review, plan)
        if choice == 'close':
            with f.owner.engine.begin() as conn:
                version, raw = f.execute(conn, 'SELECT account_version,heads_bytes FROM wl_ingestion.account_closures').one()
            self.assertEqual((version, bytes(raw)), (v2, encode(pins)))
        else:
            self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)
        self.assertEqual(current(), before)
        return sampled

    def book_z_batches(self, tickers, counts, *, batch_size=Z_BATCH_SIZE, twin=None):
        batch_count = sum((n + batch_size - 1) // batch_size for n in counts)
        self.assertGreaterEqual(batch_count, 5,
                                'Item 43: fewer than five batches at the measured K')
        if twin is not None:
            print(f'ZF2 twin={twin} K={batch_size} batches={batch_count}', flush=True)
        accounts, assets, heads = {}, {}, set()
        for n in counts:
            for start in range(0, n, batch_size):
                batch = tickers[start:min(start + batch_size, n)]
                groups = [[(f'Z{n}', 'instruments', (ticker,))] for ticker in batch]
                minimal = holdings_minimal(f'ZB{n}-{start}', groups)
                existing = {('instrument', str(i)): assets[ticker]
                            for i, ticker in enumerate(batch) if ticker in assets}
                if n in accounts:
                    existing['account', '0'] = accounts[n]
                self.wait_for_raw_window()

                def timed(prepare, confirm, status):
                    report = (f'ZF2 twin={twin} K={batch_size} Z{n}/{start} '
                              f'prepare={prepare:.3f}s confirm={confirm:.3f}s HTTP={status}')
                    print(report, flush=True)
                    if self.calibrate_twin and (status == 503 or prepare >= 10 or confirm >= 2.5):
                        raise TwinCalibrationMiss(report)

                with self.memory.repeated_batch():
                    mapped, _, review, plan = self.paid(minimal, existing=existing,
                                                       timing=timed if twin is not None else None)
                self.assertEqual(plan['version'], 1)
                self.assertEqual(len(plan['new_entities']), 1 + len(batch) - len(existing))
                self.assertTrue(all(r['choice'] == 'keep' for r in review['content']['rows']
                                    if r['type'] == 'absent_account'))
                accounts[n] = mapped['account', '0']
                assets.update((ticker, mapped['instrument', str(i)]) for i, ticker in enumerate(batch))
                head_keys = {h['key_digest'] for h in plan['heads']}
                self.assertEqual(len(head_keys), len(batch))
                self.assertTrue(heads.isdisjoint(head_keys))
                heads.update(head_keys)
                self.worker._cleanup_once()
        self.assertEqual(self.reader_positions(), dict.fromkeys(heads, 1))
        self.assertEqual(len(heads), sum(counts))
        return accounts

    def test_ac_imp_007t_03_06_head_pin_boundaries(self):
        """AC-IMP-007T-03, AC-IMP-007T-06: ZF2 closes Z64 and Z1 together on PG18.6.

        K=8, nine batches per twin. Prepare maximum 2.497 s; batch
        confirmation seconds in booking order (keep / close):
        1. 0.956, 0.976, 0.734, 0.522, 0.497, 0.508, 0.496, 0.541, 0.102 /
           0.957, 0.725, 0.719, 1.070, 0.590, 0.509, 0.553, 0.690, 0.082.
        2. 1.171, 0.654, 0.782, 0.496, 0.531, 0.501, 0.503, 0.572, 0.102 /
           0.853, 0.853, 0.722, 0.548, 0.536, 0.533, 0.524, 0.557, 0.083.
        3. 1.357, 0.640, 0.695, 0.492, 0.504, 0.504, 0.540, 0.571, 0.107 /
           0.989, 0.671, 0.749, 0.610, 0.516, 0.620, 0.545, 0.540, 0.095.
        Fresh closing differentials: +6,760, +4,472 and +6,592 KiB.
        Peak worker/gateway RSS: 562,760/442,184 KiB. Three runs: 257.487 s.
        Full-run peak gateway/worker RSS: 441,076/565,084 KiB; fresh
        differential +4,396 KiB; both twins plateaued over the final batches.
        """
        keep = self.zf2_confirmation('keep')
        self.memory.assert_limits()
        self.sql._database.close()
        self.assertTrue(self.fixture.doCleanups(), 'Could not dispose the keep twin')
        self.new_portfolio()
        close = self.zf2_confirmation('close')
        self.assert_closing_differential(keep, close)

    def zf2_confirmation(self, choice):
        f = self.fixture
        tickers = tuple(f'Z{i:02}' for i in range(1, 66))
        accounts = self.book_z_batches(tickers, (64, 1), batch_size=self.twin_batch_size, twin=choice)
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.snapshot_heads'), 65)
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_pg.instruments'), 64)
        self.assert_holdings_equivalent('Z64 before ZF2', expected_count=65)
        generation = f.scalar('SELECT accepted_generation FROM wl_ingestion.roots')
        self.wait_for_raw_window()
        set_id, _ = self.upload(holdings_minimal('ZF2', [[('Y', 'all', (tickers[64],))]], day=2))
        first, _ = self.prepare(set_id)
        self.assertEqual(first['state'], 'NEEDS_MAPPING')
        self.decide(set_id, first, closures=[
            {'account_id': account, 'choice': choice} for account in sorted(accounts.values())
        ])
        if choice == 'close':
            def omit_pins(bundle):
                row = next(r for r in bundle['review']['content']['rows']
                           if r['type'] == 'absent_account' and r['account_id'] == accounts[64])
                row['heads'] = []

            review, plan = self.reject_hand_built(set_id, [('missing Z64 pins', omit_pins)], python=True)
        else:
            review, plan = self.prepare(set_id)
        self.assertEqual(review['state'], 'READY')
        rows = [row for row in review['content']['rows'] if row['type'] == 'absent_account']
        self.assertEqual([row['account_id'] for row in rows], sorted(accounts.values()))
        self.assertEqual(plan['version'], 2 if choice == 'close' else 1)
        if choice == 'close':
            self.assertEqual([closure['account_id'] for closure in plan['closures']], sorted(accounts.values()))
        else:
            self.assertNotIn('closures', plan)
        sampled = self.confirm_on_fresh_backend(review, plan)
        self.assertEqual(f.scalar('SELECT accepted_generation FROM wl_ingestion.roots'), generation + 1)
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.snapshot_heads'), 66)
        with f.owner.engine.begin() as conn:
            stored = dict(f.execute(conn, "SELECT account_id::text,heads_bytes FROM wl_ingestion.account_closures").all())
        self.assertEqual(set(stored), set(accounts.values()) if choice == 'close' else set())
        counts = {account: count for count, account in accounts.items()}
        for i, row in enumerate(rows):
            account = row['account_id']
            n = counts[account]
            self.assertEqual((row['label'], row['head_count'], row['position_count'], row['choice']),
                             (f'Synthetic Z{n}', n, n, choice))
            self.assertEqual(row['heads'], sorted(row['heads'], key=lambda pin: pin['key_digest']))
            self.assertEqual(len(row['heads']), n)
            if choice == 'close':
                self.assertEqual(plan['closures'][i]['heads'], row['heads'])
                raw = bytes(stored[account])
                self.assertEqual(len(raw), 8641 if n == 64 else 136)
                self.assertEqual(raw, encode(row['heads']))
        return sampled

    def test_ac_imp_007t_06_65_heads_remain_keep_only(self):
        """AC-IMP-007T-05, AC-IMP-007T-06: 65 heads are keep-only across re-decisions.

        PG18.6 final rule: functional checks passed, worker/gateway peaks
        were 564,808/441,588 KiB, and maximum basis time was 2.685 s.
        Re-asserting the recorded batch series under item 43 gave +0.055%
        for the gateway and +0.213% for the worker, below 2%.
        Full-run peak gateway/worker RSS: 445,688/565,336 KiB; final-three
        batch growth 0% gateway and +0.067% worker.
        """
        f = self.fixture
        account = self.book_z_batches(tuple(f'Z{i:02}' for i in range(1, 66)), (65,))[65]
        self.assert_holdings_equivalent('Z65', expected_count=65)
        with f.owner.engine.begin() as conn:
            booked_revisions = set(f.execute(conn, 'SELECT id::text FROM wl_ingestion.source_revisions').scalars())
        set_id, _ = self.upload(holdings_minimal('Z65-lack', [[('Y', 'all', ('YA',))]], day=2))
        head_count_sql = 'SELECT count(*) FROM wl_ingestion.snapshot_heads'

        def step(before, revision=0, control=0):
            actual = self.set_pins(set_id)
            self.assertEqual(actual, (before[0] + revision, before[1] + control, *before[2:]),
                             'Item 39: unlisted revision or generation delta')
            self.assertEqual(f.scalar(head_count_sql), 65)
            return actual

        def check_row(review):
            row, = [r for r in review['content']['rows'] if r['type'] == 'absent_account']
            self.assertEqual((row['account_id'], row['head_count'], row['position_count'], row['heads'], row['choice']),
                             (account, 65, 65, [], 'keep'))

        pins = self.set_pins(set_id)
        initial, plan = self.prepare(set_id)
        self.assertEqual((initial['state'], plan), ('NEEDS_MAPPING', None))
        pins = step(pins)
        close = {'account_id': account, 'choice': 'close'}
        self.decide(set_id, initial, closures=[close])
        pins = step(pins, revision=1, control=1)
        review, plan = self.prepare(set_id)
        pins = step(pins)
        self.assertEqual((review['state'], plan), ('CONFLICT', None))
        check_row(review)
        refused, = [r['closure'] for r in review['content']['rows'] if r['type'] == 'closure_refused']
        self.assertEqual(refused, close)
        denied = self.confirm(review, None)
        self.assertEqual(denied.json()['error']['code'], 'import_conflict')
        pins = step(pins)

        self.decide(set_id, review, closures=[dict(close, choice='keep')])
        pins = step(pins, revision=1, control=1)
        keep_review, keep_plan = self.prepare(set_id)
        keep_pins = step(pins, revision=1)
        self.assertEqual((keep_review['state'], keep_plan['version']), ('READY', 1))
        self.assertNotIn('closures', keep_plan)
        check_row(keep_review)
        self.assertFalse(any(r['type'] == 'closure_refused' for r in keep_review['content']['rows']))
        self.assert_plan_bindings(set_id, keep_review, keep_plan, keep_pins)

        self.decide(set_id, keep_review)
        pins = step(keep_pins, revision=1, control=1)
        with f.owner.engine.begin() as conn:
            too_many = [dict(row) for row in f.execute(conn, """
                SELECT key_digest,latest_revision_id::text AS revision_id
                FROM wl_ingestion.snapshot_heads WHERE account_id=:id ORDER BY key_digest COLLATE "C"
            """, id=account).mappings()]

        def overlarge_closure(bundle):
            row = self.bundle_row(bundle, 'absent_account')
            plan = bundle['plan']
            plan.update(version=2, closures=[{
                **{key: row[key] for key in ('account_id', 'account_version', 'connection_id')},
                'heads': too_many, 'closing_member_id': plan['inputs'][0]['member_id'],
                'closing_time': row['last_snapshot_at'],
            }])

        final_review, final_plan = self.reject_hand_built(set_id, [
            ('Z65 close', lambda bundle: self.bundle_row(bundle, 'absent_account').update(choice='close')),
            ('Z65 truncated pins', lambda bundle: self.bundle_row(bundle, 'absent_account').update(heads=too_many[:64])),
            ('65 pins in a closure', overlarge_closure),
        ], python=True)
        final_pins = step(pins, revision=1)
        self.assertEqual((final_review['state'], final_plan['version']), ('READY', 1))
        self.assertNotIn('closures', final_plan)
        check_row(final_review)
        self.assertFalse(any(r['type'] == 'closure_refused' for r in final_review['content']['rows']))
        self.assert_plan_bindings(set_id, final_review, final_plan, final_pins)
        self.assertEqual(self.normalized_holdings_plan(keep_plan, booked_revisions),
                         self.normalized_holdings_plan(final_plan, booked_revisions))
        self.assertLess(int(keep_review['set_revision']), final_pins[0])
        self.assertEqual(self.confirm(final_review, final_plan).status_code, 200)
        self.assertEqual(self.set_pins(set_id), (final_pins[0] + 1, final_pins[1],
                                                final_pins[2] + 1, final_pins[3] + 1))
        self.assertEqual(f.scalar('SELECT count(*) FROM wl_ingestion.account_closures'), 0)
        self.assertEqual(f.scalar(head_count_sql), 66)
