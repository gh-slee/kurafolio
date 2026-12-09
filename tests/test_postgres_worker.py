"""Real-PostgreSQL acceptance for the dedicated ingestion worker.

Opt-in with ``KURAFOLIO_INGESTION_TEST=1`` and a local Docker engine. The class
reuses the seed helpers of ``tests/test_postgres_migration.py`` but runs the
worker's real ``WorkerSQL`` against a disposable PostgreSQL instance published
only on loopback, with a fake launcher standing in for the child engine.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import json
import logging
import multiprocessing
import os
from pathlib import Path
import re
import secrets
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
import uuid
from unittest import mock

from kurafolio.ingestion import worker as worker_module
from kurafolio.ingestion import runner_client
from kurafolio.ingestion.codec import digest as digest_body, encode, sha256, validate
from kurafolio.ingestion.contracts import IngestionError
from kurafolio.ingestion.worker import ImportWorker
from kurafolio.ingestion.launcher_engine import ENTRY, DockerEngine
from kurafolio.ingestion.launcher_journal import LauncherJournal
from kurafolio.ingestion.worker_journal import WorkerJournal
from kurafolio.ingestion.worker_sql import WorkerCallError, WorkerSQL
from tests.test_ingestion_worker import FakeLauncher
from tests import test_postgres_migration as pg

ORACLE = pg.ORACLE
schema = pg.schema

UTC = timezone.utc


def _instant(value):
    return validate({'tag': 'instant', 'token': value.astimezone(UTC).isoformat(timespec='seconds'),
                     'zone': None, 'fractional_digits': 0}, 'Instant')


def _metadata(context, raw, handoff_token, realm, set_id, member_id, fence='1'):
    value = json.loads(bytes(context))
    return validate({'version': 1, 'job_id': value['job_id'], 'set_id': set_id,
                     'member_id': member_id, 'fence': fence,
                     'raw_sha256': sha256(raw), 'raw_bytes': len(raw),
                     'context_sha256': sha256(context), 'context_bytes': len(context),
                     'handoff_token': handoff_token, 'realm_digest': realm,
                     'expires_at': _instant(datetime.now(UTC) + timedelta(minutes=5)),
                     'raw_deadline': _instant(datetime.now(UTC) + timedelta(seconds=90))},
                    'Handoff')


def _minimal(context, raw_sha, discovery_sha):
    """The projected minimal document a real parser-2 child would return."""
    document = deepcopy(ORACLE['minimal-parser2.json'])
    provenance = document['provenance']
    provenance['raw_sha256'] = raw_sha
    provenance['discovery_sha256'] = discovery_sha
    provenance['installation_id'] = context['installation_id']
    provenance['wrapper_profile_digest'] = context['wrapper_profile_digest']
    provenance['image_digest'] = context['image_digest']
    provenance['format_selection'] = context['format_version']
    provenance['export_version'] = context['format_version']
    provenance['evidence_reference'] = context['parser_context']['source_reference']
    provenance['evidence_at'] = {'tag': 'instant', 'token': context['parser_context']['evidence_at'],
                                 'zone': None, 'fractional_digits': 0}
    return encode(validate(document, 'Minimal'))


def _crash_child(conninfo, journal_directory, realm, metadata, context, raw, profile,
                 descriptor, minimal, step):
    import os
    from kurafolio.persistence.config import PostgresConfig
    from kurafolio.persistence.context import Database

    class CrashSQL(WorkerSQL):
        def call(self, name, request, payload=None, *, token):
            value = super().call(name, request, payload, token=token)
            if name == step:
                os.kill(os.getpid(), signal.SIGKILL)
            return value

    database = Database(PostgresConfig(conninfo), schema_mode='sources')
    launcher = FakeLauncher(metadata, payload=b'{"synthetic":true}', payload_kind='parser_v2')
    config = _Config(journal_directory, realm, '70000000-0000-4000-8000-000000000002')
    worker = ImportWorker(config, sql=CrashSQL(database, 'c7000000-0000-4000-8000-000000000001'),
                          launcher=launcher, profiles=[profile], descriptors=[descriptor])
    worker._executor = _Inline()
    if step == 'handle':
        original = worker.journal.set_handle
        def set_handle(*args):
            original(*args)
            os.kill(os.getpid(), signal.SIGKILL)
        worker.journal.set_handle = set_handle
    if step == 'result':
        worker._admit = lambda *args: os.kill(os.getpid(), signal.SIGKILL)
    from unittest import mock
    with mock.patch.object(worker_module.discovery, 'admit_parser2', return_value=minimal):
        worker.handoff(metadata, context, raw)
        worker._executor.run()




class _MappedEngine(DockerEngine):
    """DockerEngine with the reviewed fake digest mapped to one real image."""

    def __init__(self, image_id, reference):
        super().__init__()
        self.image_id = image_id
        self.real_reference = reference

    def image(self, value):
        return self.image_id

    def create(self, *, reference, labels, entry=ENTRY):
        return super().create(reference=self.real_reference, labels=labels, entry=entry)

def _paused_worker_child(conninfo, marker, results, claim, admit, finish, token, minimal):
    from kurafolio.persistence.config import PostgresConfig
    from kurafolio.persistence.context import Database

    database = Database(PostgresConfig(conninfo), schema_mode='sources')
    sql = WorkerSQL(database, 'c7000000-0000-4000-8000-000000000001')
    Path(marker).write_text(sql.call('claim_member_v1', claim, token=token)['outcome'])
    os.kill(os.getpid(), signal.SIGSTOP)
    codes = {}
    for name, request in (('admit_stage_v1', admit), ('finish_member_v1', finish)):
        try:
            sql.call(name, request, payload=minimal if name == 'admit_stage_v1' else None,
                     token=token)
            codes[name] = 'ok'
        except WorkerCallError as error:
            codes[name] = error.code
    Path(results).write_text(json.dumps(codes))


def _launcher_child(config, start, context, raw, marker, entry, image_id, real_reference):
    """Start one real container, publish its handle, then wait to be killed."""
    from kurafolio.ingestion.launcher import Launcher

    launcher = Launcher(config, _MappedEngine(image_id, real_reference))
    launcher.entry = entry
    status = launcher.start(start, context, raw)
    Path(marker).write_text(json.dumps({'handle': status['handle'],
                                        'job_id': status['job_id'],
                                        'fence': status['fence']}))
    time.sleep(300)


class _Inline:
    def __init__(self):
        self.jobs = []

    def submit(self, function, *args):
        self.jobs.append((function, args))

    def run(self):
        while self.jobs:
            function, args = self.jobs.pop(0)
            function(*args)

    def shutdown(self, wait=False, cancel_futures=False):
        return None


class _Config:
    def __init__(self, journal_directory, realm_digest, instance_id):
        self.journal_directory = journal_directory
        self.realm_digest = realm_digest
        self.credential_epoch = '1'
        self.instance_id = instance_id
        self.database = None
        self.worker_id = None


SAMPLE_FIELDS = ('current', 'anon', 'shmem', 'file', 'kernel', 'wal_kb', 'base_kb', 'proc_anon_kb')
SAMPLE_SCRIPT = (
    'echo "CUR $(cat /sys/fs/cgroup/memory.current)";'
    "grep -E '^(anon|shmem|file|kernel) ' /sys/fs/cgroup/memory.stat | sed 's/^/STAT /';"
    'du -sk "$PGDATA/pg_wal" "$PGDATA/base" | sed \'s/^/DU /\';'
    "for p in /proc/[0-9]*; do grep -E '^(Name|Pid|RssAnon):' \"$p/status\" 2>/dev/null;"
    "printf 'CMD '; tr '\\000' ' ' 2>/dev/null < \"$p/cmdline\"; printf '\\nENDPROC\\n'; done")


def _parse_container_sample(stdout):
    """Read only the fixed counters of one sample; anything else is ignored or unavailable."""
    sample = {key: 'unavailable' for key in SAMPLE_FIELDS}
    sample['proc_comm'] = 'unavailable'
    if type(stdout) is not str:
        return sample
    best = None
    name = None
    for line in stdout.splitlines():
        match = re.fullmatch(r'CUR (\d{1,15})', line)
        if match:
            sample['current'] = int(match.group(1))
        match = re.fullmatch(r'STAT (anon|shmem|file|kernel) (\d{1,15})', line)
        if match:
            sample[match.group(1)] = int(match.group(2))
        match = re.fullmatch(r'DU (\d{1,15})\s+\S*/(pg_wal|base)', line)
        if match:
            sample['wal_kb' if match.group(2) == 'pg_wal' else 'base_kb'] = int(match.group(1))
        match = re.fullmatch(r'Name:\s+(\S{1,40})', line)
        if match:
            name = match.group(1)
        match = re.fullmatch(r'RssAnon:\s+(\d{1,15}) kB', line)
        if match and (best is None or int(match.group(1)) > best[0]):
            best = (int(match.group(1)), name)
    if best is not None:
        sample['proc_anon_kb'] = best[0]
        sample['proc_comm'] = best[1] if re.fullmatch(r'[a-z_-]{1,15}', best[1] or '') else 'other'
    return sample


def _process_tokens(name, cmd):
    if re.fullmatch(r'postgres(?: -c .+)?', cmd):
        return ('postmaster', '-', '-', '-', '-')
    if cmd.startswith('postgres: '):
        title = cmd.removeprefix('postgres: ')
        aux = {
            'checkpointer': 'checkpointer', 'background writer': 'bgwriter', 'walwriter': 'walwriter',
            'autovacuum launcher': 'av_launcher', 'autovacuum worker': 'av_worker',
            'logical replication launcher': 'logical_launcher',
        }
        if title.startswith('io worker'):
            return ('aux', 'io_worker', '-', '-', '-')
        if title.startswith('autovacuum worker '):
            return ('aux', 'av_worker', '-', '-', '-')
        if title in aux:
            return ('aux', aux[title], '-', '-', '-')
        parts = title.split(maxsplit=3)
        if len(parts) == 4:
            role, db, client, state = parts
            role = {'postgres': 'postgres', 'wl007f_worker': 'worker', 'wl007f_runtime': 'runtime',
                    'wl007f_gateway': 'gateway'}.get(role, 'other')
            db = 'postgres' if db == 'postgres' else 'test' if re.fullmatch(r'wl_worker_[0-9a-f]{12}', db) else 'other'
            client = ('local' if client == '[local]' else
                      'tcp' if re.fullmatch(r'(?:[0-9]{1,3}\.){3}[0-9]{1,3}\([0-9]+\)', client) else 'other')
            if state == 'idle':
                pass
            elif state in ('idle in transaction', 'idle in transaction (aborted)'):
                state = 'idle_in_tx'
            else:
                state = 'active' if state.split()[0].isupper() else 'other'
            return ('backend', role, db, client, state)
        return ('aux', 'aux_other', '-', '-', '-')
    return ('psql' if name == 'psql' else 'other', '-', '-', '-', '-')


def _parse_top_processes(stdout, limit=3) -> str:
    """Rank complete process samples without emitting raw process titles."""
    if not isinstance(stdout, str):
        return 'unavailable'
    records = []
    fields = {}
    for line in stdout.splitlines():
        match = re.fullmatch(r'(Pid|RssAnon|Name):\s*(.*)', line)
        if match:
            fields[match[1]] = match[2].strip()
        elif line.startswith('CMD '):
            fields['cmd'] = line[4:].strip()
        elif line == 'ENDPROC':
            pid = re.fullmatch(r'[0-9]{1,15}', fields.get('Pid', ''))
            rss = re.fullmatch(r'([0-9]{1,15}) kB', fields.get('RssAnon', ''))
            if pid and rss:
                records.append((int(pid[0]), int(rss[1]),
                                _process_tokens(fields.get('Name', ''), fields.get('cmd', ''))))
            fields.clear()
    records.sort(key=lambda record: (-record[1], record[0]))
    return ','.join(f"{pid}:{':'.join(tokens)}:{rss}" for pid, rss, tokens in records[:limit]) or 'unavailable'


def _container_sample(command, container):
    """One bounded docker exec; every field is unavailable if it cannot run."""
    text = None
    try:
        result = command(['docker', 'exec', container, 'sh', '-c', SAMPLE_SCRIPT], timeout=5)
        if result.returncode == 0:
            text = result.stdout.decode('utf-8', 'replace')
    except (OSError, subprocess.SubprocessError):
        pass
    return dict(_parse_container_sample(text), top=_parse_top_processes(text))


class _AcceptSampler:
    """Sample the worker container every 0.2 s while one accept call runs."""

    def __init__(self, command, container):
        self._command = command
        self._container = container
        self._stop = threading.Event()
        self.before = _container_sample(command, container)
        self.peak_current = self.before['current']
        self.peak_top = self.before['top'] if type(self.peak_current) is int else 'unavailable'
        self.maximum = {key: 'unavailable' for key in SAMPLE_FIELDS}
        self.comm = 'unavailable'
        self.samples = 0
        self._thread = threading.Thread(target=self._run, name='accept-sampler', daemon=True)

    def start(self):
        self._thread.start()

    def _run(self):
        while not self._stop.is_set():
            sample = _container_sample(self._command, self._container)
            self.samples += 1
            current = sample['current']
            if type(current) is int and (type(self.peak_current) is not int or current > self.peak_current):
                self.peak_current, self.peak_top = current, sample['top']
            for key in SAMPLE_FIELDS:
                value = sample[key]
                if type(value) is int and (type(self.maximum[key]) is not int or value > self.maximum[key]):
                    self.maximum[key] = value
                    if key == 'proc_anon_kb':
                        self.comm = sample['proc_comm']
            self._stop.wait(0.2)

    def stop(self):
        self._stop.set()
        self._thread.join(timeout=10)

    def line(self, provider, server):
        before, top = self.before, self.maximum
        text = ('Synthetic accept memory: provider=%s server=%s samples=%s before_current=%s before_anon=%s '
                'before_shmem=%s before_wal_kb=%s before_base_kb=%s max_current=%s max_anon=%s max_shmem=%s '
                'max_file=%s max_kernel=%s max_wal_kb=%s max_base_kb=%s max_proc_anon_kb=%s max_proc_comm=%s'
                % (provider, server, self.samples, before['current'], before['anon'], before['shmem'],
                   before['wal_kb'], before['base_kb'], top['current'], top['anon'], top['shmem'],
                   top['file'], top['kernel'], top['wal_kb'], top['base_kb'], top['proc_anon_kb'], self.comm))
        return (text + f" before_top={before['top']} peak_current={self.peak_current} peak_top={self.peak_top}")[:1024]


class ContainerSampleParseTests(unittest.TestCase):
    """No Docker: the accept sampler reads only its fixed counters."""

    OUTPUT = (
        'CUR 1000\nSTAT anon 400\nSTAT file 300\nSTAT kernel 50\nSTAT shmem 7\nSTAT slab 9\n'
        'DU 262144\t/var/lib/postgresql/data/pg_wal\nDU 2048\t/var/lib/postgresql/data/base\n'
        'Name:\tpostgres\nRssAnon:\t   1024 kB\nENDPROC\n'
        'Name:\tpsql\nRssAnon:\t   4096 kB\nENDPROC\nsurprise 12\n')

    def test_parse_reads_only_the_fixed_counters(self):
        self.assertEqual({'current': 1000, 'anon': 400, 'shmem': 7, 'file': 300, 'kernel': 50,
                          'wal_kb': 262144, 'base_kb': 2048, 'proc_anon_kb': 4096, 'proc_comm': 'psql'},
                         _parse_container_sample(self.OUTPUT))

    def test_parse_marks_malformed_fields_unavailable(self):
        sample = _parse_container_sample('CUR 5\nSTAT anon x\nDU 9\tpg_wal\nName:\tPostgres 9\n')
        self.assertEqual(5, sample['current'])
        for key in ('anon', 'shmem', 'file', 'kernel', 'wal_kb', 'base_kb', 'proc_anon_kb', 'proc_comm'):
            self.assertEqual('unavailable', sample[key], key)
        self.assertEqual(_parse_container_sample(None), _parse_container_sample(b'bytes'))

    def test_top_processes_classify_without_echoing_text(self):
        """AC-IMP-113-01: classify and rank the largest anonymous RSS samples."""
        output = (
            'Name:\tpostgres\nPid:\t1\nRssAnon:\t8192 kB\nCMD postgres\nENDPROC\n'
            'Name:\tpostgres\nPid:\t101\nRssAnon:\t491484 kB\n'
            'CMD postgres: postgres wl_worker_0123456789ab [local] SELECT\nENDPROC\n'
            'Name:\tpostgres\nPid:\t102\nRssAnon:\t300000 kB\n'
            'CMD postgres: wl007f_worker wl_worker_0123456789ab 172.17.0.1(51234) idle\nENDPROC\n'
            'Name:\tpostgres\nPid:\t103\nRssAnon:\t2048 kB\nCMD postgres: checkpointer\nENDPROC\n'
            'Name:\tpsql\nPid:\t104\nRssAnon:\t4096 kB\n'
            'CMD psql -X -A -t -U postgres -d wl_worker_0123456789ab\nENDPROC\n')
        self.assertEqual('101:backend:postgres:test:local:active:491484,'
                         '102:backend:worker:test:tcp:idle:300000,1:postmaster:-:-:-:-:8192',
                         _parse_top_processes(output))

    def test_top_processes_map_unknown_text_to_fixed_tokens(self):
        """AC-IMP-113-01: replace unknown role and database names with fixed tokens."""
        output = (
            'Name:\tpostgres\nPid:\t7\nRssAnon:\t10 kB\n'
            'CMD postgres: alice bank_db 10.0.0.1(1) idle in transaction\nENDPROC\n'
            'Name:\tpostgres\nPid:\tx\nRssAnon:\t50 kB\nCMD postgres\nENDPROC\n')
        self.assertEqual('7:backend:other:other:tcp:idle_in_tx:10', _parse_top_processes(output))

    def test_top_processes_unavailable(self):
        """AC-IMP-113-01: no usable process records yields unavailable."""
        for output in (None, b'bytes', 'Name:\tpostgres\nPid:\t7\nCMD postgres\nENDPROC\n'):
            with self.subTest(output=output):
                self.assertEqual('unavailable', _parse_top_processes(output))


class _InProcessLauncher(FakeLauncher):
    """Runs the reviewed child's own logic here; the worker still admits the result for real."""

    def start(self, metadata, context, raw):
        from kurafolio import source_v2
        from kurafolio.data_sources import contract_v1 as source
        from kurafolio.ingestion import runner_child
        from kurafolio.ingestion.codec import decode
        from kurafolio.source_builtin import import_registrations, registrations

        value = decode(bytes(context), 'ParserChildContext', limit=1024 * 1024)
        binding = source.decode(source_v2.ParseContext, value['parser_context'])
        adapter = runner_child._fixed_adapter(registrations() + import_registrations(),
                                              metadata['format_version'])
        batch = adapter.normalize(bytes(raw), export_version=metadata['format_version'], context=binding)
        self.payload = source_v2.canonical_json(batch).encode()
        return super().start(metadata, context, raw)


class _LogTap(logging.Handler):
    """Collect every record of the kurafolio loggers, from any thread."""

    def __init__(self):
        super().__init__(logging.DEBUG)
        self.records = []

    def emit(self, record):
        self.records.append(record)

    def __enter__(self):
        self.logger = logging.getLogger('kurafolio')
        self.level = self.logger.level
        self.logger.setLevel(logging.DEBUG)
        self.logger.addHandler(self)
        return self

    def __exit__(self, *exc):
        self.logger.removeHandler(self)
        self.logger.setLevel(self.level)


class _Recorder:
    """Wrap a WorkerSQL: record each call and result, with one-shot hooks before and after."""

    def __init__(self, inner):
        self.inner = inner
        self.calls = []
        self.results = {}
        self.pages = []
        self.before = {}
        self.after = None

    def call(self, name, request, payload=None, *, token, not_after=None):
        self.calls.append((name, request, payload, token))
        hook = self.before.pop(name, None)
        if hook is not None:
            hook()
        value = self.inner.call(name, request, payload, token=token, not_after=not_after)
        self.results[name] = value
        if name == 'read_plan_basis_v1':
            self.pages.append(value)
        if self.after is not None:
            self.after(name, request, value)
        return value


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion worker PostgreSQL acceptance')
class WorkerPostgresTests(pg.IngestionAppendOnlyPostgresTests):
    """AC-IMP-007F-01/03/05/07 worker database acceptance on real PostgreSQL."""

    @classmethod
    def setUpClass(cls):
        from kurafolio.persistence import schema as foundation, identity_schema, source_schema

        cls.failure_seen = True
        cls.directory = tempfile.TemporaryDirectory(prefix='wl-imp-007f-worker-pg-' + uuid.uuid4().hex[:8])
        cls.addClassCleanup(cls.directory.cleanup)
        secret = Path(cls.directory.name) / 'bootstrap.txt'
        descriptor = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(secrets.token_urlsafe(32) + '\n')
        cls.secret = secret.read_text().strip()
        cls.owner = uuid.uuid4().hex
        cls.container = 'wl007f-worker-' + cls.owner[:12]
        cls.addClassCleanup(cls.remove_owned_container)
        cls.addClassCleanup(cls.report_memory_diagnostics)
        requested = int(os.environ.get('KURAFOLIO_PORT_BASE', '54200'))
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            try:
                probe.bind(('127.0.0.1', requested))
            except OSError:
                probe.bind(('127.0.0.1', 0))
            port = probe.getsockname()[1]
        cls.port = port
        result = cls.command(['docker', 'run', '-d', '--pull', 'never', '--name', cls.container,
            '--label', 'kurafolio.test=ingestion-worker',
            '--label', 'kurafolio.test-owner=' + cls.owner,
            '--publish', '127.0.0.1:' + str(port) + ':5432',
            '--memory', cls.MEMORY, '--cpus', '1', '--pids-limit', '128',
            '--tmpfs', '/var/lib/postgresql:rw,nosuid,nodev,size=512m',
            '--mount', 'type=bind,source=' + str(secret) + ',target=/run/secrets/bootstrap,readonly',
            '-e', 'POSTGRES_PASSWORD_FILE=/run/secrets/bootstrap', cls.IMAGE])
        if result.returncode:
            raise AssertionError('Exact cached PostgreSQL test image and Docker daemon required')
        deadline = time.monotonic() + 45
        while True:
            process = cls.command(['docker', 'exec', cls.container, 'cat', '/proc/1/comm'], timeout=5)
            ready = cls.command(['docker', 'exec', cls.container, 'pg_isready', '-U', 'postgres'], timeout=5)
            if process.stdout.strip() == b'postgres' and ready.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise AssertionError('Synthetic PostgreSQL startup deadline')
            time.sleep(.2)
        cls.sql('CREATE SCHEMA wl_pg;\n' + foundation.ddl()[0] + '\n' + identity_schema.ddl()
                + '\n' + source_schema.ddl() + '\n' + schema.tables_ddl() + '\n' + schema.IMMUTABLE_DDL
                + '\n' + schema.OUTBOX_GUARD_DDL + '\n' + schema.user_guard_ddl()
                + '\n' + schema.minimal_validator_ddl() + '\n' + schema.plan_validator_ddl() + '\n'
                + schema.reference_validator_ddl() + '\n' + schema.REPLAY_DDL
                + '\n' + schema.TRANSITION_DDL + '\n' + schema.HEAD_DDL + '\n' + schema.effects_ddl()
                + '\n' + schema.ACCEPT_DDL + '\n' + schema.QUOTA_DDL + '\n' + schema.ADMIT_RATE_DDL
                + '\n' + schema.PURGE_DDL
                + '\n' + schema.CANCEL_DDL + '\n' + schema.DECIDE_DDL
                + '\n' + schema.READ_SET_DDL + '\n' + schema.READ_RECEIPT_DDL
                + '\n' + schema.READ_SETS_DDL + '\n' + schema.READ_PREVIEW_DDL
                + '\n' + schema.worker_guard_ddl() + '\n' + schema.CREATE_DDL
                + '\n' + schema.RESERVE_DDL + '\n' + schema.CLAIM_DDL + '\n' + schema.RENEW_DDL
                + '\n' + schema.ADMIT_DDL + '\n' + schema.FINISH_DDL
                + '\n' + schema.CLAIM_PLAN_DDL + '\n' + schema.CLEANUP_SET_DDL
                + '\n' + schema.read_plan_basis_ddl() + '\n' + schema.prepare_preview_ddl())
        cls.sql('CREATE TABLE wl_pg.alembic_version(version_num text PRIMARY KEY);')
        settings = cls.sql("SELECT current_setting('server_version_num')||' '||current_setting('shared_buffers')"
                           "||' '||current_setting('max_wal_size');")
        cls.server_settings = settings if re.fullmatch(r'[0-9]+ [0-9A-Za-z]+ [0-9A-Za-z]+', settings or '') \
            else 'unavailable'
        for trigger in schema.inventory()['triggers']:
            if trigger['function'] == '_immutable_v1':
                cls.sql('CREATE TRIGGER ' + trigger['name'] + ' BEFORE INSERT OR UPDATE OR DELETE ON '
                        'wl_ingestion.' + trigger['table'] + ' FOR EACH ROW EXECUTE FUNCTION '
                        'wl_ingestion._immutable_v1();')
        cls.sql('CREATE TRIGGER outbox_guard BEFORE INSERT OR UPDATE OR DELETE ON '
                'wl_ingestion.outbox FOR EACH ROW EXECUTE FUNCTION wl_ingestion._outbox_guard_v1();')
        cls.role = 'wl007f_worker'
        cls.runtime_role = 'wl007f_runtime'
        cls.gateway_role = 'wl007f_gateway'
        cls.role_secret = 'example-worker-only'
        for role in (cls.role, cls.runtime_role, cls.gateway_role):
            suffix = " LOGIN PASSWORD '" + cls.role_secret + "' NOSUPERUSER NOINHERIT"
            cls.sql("DO $role$ BEGIN IF NOT EXISTS(SELECT 1 FROM pg_catalog.pg_roles WHERE rolname='"
                    + role + "') THEN CREATE ROLE " + role + suffix + "; END IF; END $role$;")
        cls.addClassCleanup(cls.drop_role)
        # The reviewed migration matrix, not an ad-hoc test grant.
        from sqlalchemy import create_engine
        from kurafolio.persistence import ingestion_migration
        engine = create_engine('postgresql+psycopg://', connect_args={
            'host': '127.0.0.1', 'port': port, 'dbname': 'postgres',
            'user': 'postgres', 'password': cls.secret})
        with engine.begin() as connection:
            ingestion_migration.grants(connection, cls.runtime_role, cls.gateway_role, cls.role)
        engine.dispose()
        cls.connection = {'host': '127.0.0.1', 'port': port, 'dbname': 'postgres',
                          'user': 'postgres', 'password': cls.secret, 'connect_timeout': 5}
        cls.failure_seen = False

    @classmethod
    def drop_role(cls):
        for role in (cls.role, cls.runtime_role, cls.gateway_role):
            try:
                cls.sql('DROP OWNED BY ' + role + ';')
            except Exception:
                pass
            try:
                cls.sql('DROP ROLE IF EXISTS ' + role + ';')
            except Exception:
                pass

    # ---------------------------------------------------------------- helpers

    def sql_on(self, database, statement):
        return self.command(['docker', 'exec', '-i', self.container, 'psql', '-X', '-A', '-t',
            '-U', 'postgres', '-d', database, '-v', 'ON_ERROR_STOP=1'],
            input=statement.encode())

    def run_on(self, database, statement):
        result = self.sql_on(database, statement)
        if result.returncode:
            raise AssertionError('Synthetic PostgreSQL statement failed: '
                                 + result.stderr.decode()[:400])
        return result.stdout.decode().strip()

    def connect(self, database_name):
        """A TCP connection, matching the realm the worker itself sees."""
        import psycopg
        return psycopg.connect(**dict(self.connection, dbname=database_name), autocommit=True)

    def run_sql(self, database_name, statement):
        with self.connect(database_name) as connection:
            connection.execute(statement)

    def scalar(self, database_name, statement):
        with self.connect(database_name) as connection:
            return connection.execute(statement).fetchone()[0]

    def fresh_database(self):
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database
        from psycopg.conninfo import make_conninfo
        name = 'wl_worker_' + uuid.uuid4().hex[:12]
        self.sql('CREATE DATABASE ' + name + ' TEMPLATE postgres;')
        conninfo = make_conninfo(**dict(self.connection, dbname=name))
        database = Database(PostgresConfig(conninfo), schema_mode='sources')
        database.name = name
        self.addCleanup(lambda: (database.close(), self.sql('DROP DATABASE IF EXISTS ' + name
                                                           + ' WITH (FORCE);')))
        return database, name

    def seed(self, database_name, *, count=1, login_role=None, bind=True,
             projection='parser2-minimal-v1'):
        """Commit one bound native set and return its worker-visible context."""
        plan, pin, seed, catalog = self.create_seed(projection=projection)
        raw = ('synthetic,raw\n' + self.owner + '\n').encode()
        token_digest = sha256(bytes.fromhex('ab' * 32))
        # The set is committed here, so the deferred installation FK is checked
        # at COMMIT. accept_seed retargets accepted_inputs to a synthetic ID
        # table for the same rolled-back fixture reason; members needs the same
        # treatment, in its own transaction so no trigger events are pending.
        self.run_sql(database_name,
            "CREATE TABLE wl_sources.synthetic_worker_installation_ids(id text PRIMARY KEY);"
            "INSERT INTO wl_sources.synthetic_worker_installation_ids VALUES('" + pin['installation_id'] + "');"
            "ALTER TABLE wl_ingestion.members DROP CONSTRAINT members_installation_fk;"
            "ALTER TABLE wl_ingestion.members ADD CONSTRAINT members_installation_fk "
            "FOREIGN KEY(installation_id) REFERENCES wl_sources.synthetic_worker_installation_ids(id) "
            "DEFERRABLE INITIALLY DEFERRED;")
        seed += self.row('workers', {'id': self.WORKER, 'login_role': login_role or self.role,
                                     'peer_identity': 'peer-a', 'enabled': True,
                                     'credential_epoch': 1})
        seed += self.gateway_statement('create_set_v1', 'create',
                                       self.create_payload(pin, count=count), catalog)
        seed += self.reserve_call('reserve', catalog)
        if bind:
            seed += self.reserve_call('bind', catalog, action='bind',
                                      raw_sha256="'" + sha256(raw) + "'", raw_bytes=str(len(raw)),
                                      handoff_token_digest="'" + token_digest + "'")
        self.run_sql(database_name, 'BEGIN;' + seed + 'COMMIT;')
        row = self.scalar(database_name, "SELECT pg_catalog.encode(m.context_bytes,'hex')||' '||"
            "m.id::text||' '||x.id::text FROM wl_ingestion.members m "
            "JOIN wl_ingestion.sets x ON x.id=m.set_id "
            "WHERE x.creation_operation_id='53000000-0000-4000-8000-000000000001' "
            "ORDER BY m.ordinal LIMIT 1;")
        context_hex, member_id, set_id = row.split()
        plan['set_id'] = set_id
        return plan, pin, catalog, raw, bytes.fromhex(context_hex), member_id

    def worker_conninfo(self, name):
        from psycopg.conninfo import make_conninfo
        return make_conninfo(**dict(self.connection, dbname=name, user=self.role,
                                    password='example-worker-only'))

    def role_database(self, name):
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database
        from psycopg.conninfo import make_conninfo
        conninfo = make_conninfo(**dict(self.connection, dbname=name, user=self.role,
                                        password='example-worker-only'))
        database = Database(PostgresConfig(conninfo), schema_mode='sources')
        self.addCleanup(database.close)
        return database

    def realm(self, database):
        return self.scalar(database, "SELECT " + self.worker_realm()
                           + " FROM wl_pg.instance_state st WHERE st.id=1;")

    def labelled_on(self, database_name, script):
        result = self.sql_on(database_name, script)
        if result.returncode:
            raise AssertionError('Synthetic PostgreSQL statement failed: '
                                 + result.stderr.decode()[:400])
        out = {}
        for line in result.stdout.decode().splitlines():
            label, _, value = line.partition(' ')
            if label.isupper() and value.startswith(('{', '[')):
                out[label] = json.loads(value)
        return out

    def role_sql(self, database):
        return WorkerSQL(self.role_database(database.name), self.WORKER)

    def worker(self, database, journal_directory, realm, launcher, profiles, descriptors):
        config = _Config(journal_directory, realm, self.INCARNATION)
        instance = ImportWorker(config, sql=self.role_sql(database),
                                launcher=launcher, profiles=profiles,
                                descriptors=descriptors)
        instance._executor = _Inline()
        return instance

    def profile(self, context):
        value = deepcopy(ORACLE['wrapper-parser2.json'])
        assert value['installation_id'] == context['installation_id']
        assert value['profile_digest'] == context['wrapper_profile_digest']
        assert context['format_version'] in value['format_versions']
        return validate(value, 'WrapperProfile')

    def query(self, database, statement):
        from sqlalchemy import text
        with database.engine.connect() as connection:
            return connection.execute(text(statement)).all()

    # ------------------------------------------------------------------ cases

    def test_ac_01_request_id_replay_returns_the_same_claim(self):
        """AC-IMP-007F-01: a lost acknowledgement replays the same request."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        request = {'version': 1, 'realm_digest': self.realm(name), 'credential_epoch': '1',
                   'job_id': context['job_id'], 'set_id': plan['set_id'],
                   'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                   'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
                   'context_digest': sha256(context_bytes)}
        sql = self.role_sql(database)
        first = sql.call('claim_member_v1', request, token='ab' * 32)
        second = sql.call('claim_member_v1', request, token='ab' * 32)
        self.assertEqual(('claimed', 'already_claimed'),
                         (first['outcome'], second['outcome']))
        self.assertEqual(first['source_fingerprint'], second['source_fingerprint'])

    def test_ac_01_worker_role_reads_and_gateway_functions_are_denied(self):
        """AC-IMP-007F-01: the real worker login can call only worker functions."""
        import psycopg
        from psycopg import sql
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name, login_role=self.role)
        context = json.loads(context_bytes)
        role_database = self.role_database(name)
        role_sql = WorkerSQL(role_database, self.WORKER)
        request = {'version': 1, 'realm_digest': self.realm(name), 'credential_epoch': '1',
                   'job_id': context['job_id'], 'set_id': plan['set_id'],
                   'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                   'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
                   'context_digest': sha256(context_bytes)}
        ack = role_sql.call('claim_member_v1', request, token='ab' * 32)
        self.assertEqual('claimed', ack['outcome'])
        with psycopg.connect(**dict(self.connection, dbname=name, user=self.role,
                                    password='example-worker-only'), autocommit=True) as connection:
            with self.assertRaises(psycopg.errors.InsufficientPrivilege) as caught:
                connection.execute("SELECT count(*) FROM wl_ingestion.sets")
            self.assertEqual('42501', caught.exception.sqlstate)
            for function in ('create_set_v1', 'accept_preview_v1'):
                with self.subTest(function=function):
                    value = connection.execute(
                        "SELECT has_function_privilege(%s, %s, 'EXECUTE')",
                        (self.role, schema.signature(function))).fetchone()[0]
                    self.assertFalse(value)

    def test_ac_03_normalize_admits_and_finishes_through_the_real_worker(self):
        """AC-IMP-007F-01/03: claim, admit and fenced finish carry absent proof."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        payload = b'{"synthetic":true}'
        minimal = _minimal(context, sha256(raw), sha256(payload))
        launcher = FakeLauncher(_metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'], member_id),
                                     payload=payload, payload_kind='parser_v2')
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-journal-') as directory:
            os.chmod(directory, 0o700)
            worker = self.worker(database, directory, realm, launcher,
                                 [self.profile(context)], [(context['installation_id'], b'descriptor')])
            with mock.patch.object(worker_module.discovery, 'admit_parser2', return_value=minimal):
                ack = worker.handoff(_metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'], member_id), context_bytes, raw)
                self.assertEqual('owned', ack['outcome'])
                worker._executor.run()
            self.assertEqual([], worker.journal.records())
            state = self.query(database,
                "SELECT x.state, x.cleanup_state, (SELECT count(*) FROM wl_ingestion.members m "
                "WHERE m.set_id=x.id AND m.state='admitted'), "
                "(SELECT count(*) FROM wl_ingestion.stages g WHERE g.set_id=x.id), "
                "(SELECT count(*) FROM wl_ingestion.previews v WHERE v.set_id=x.id), "
                "(SELECT count(*) FROM wl_ingestion.leases l WHERE l.set_id=x.id AND l.work_kind='prepare') "
                "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")[0]
            self.assertEqual(('NORMALIZING', 'not_needed', 1, 1, 0, 0), tuple(state))
            lease = self.query(database,
                "SELECT l.state, l.work_kind FROM wl_ingestion.leases l "
                "WHERE l.set_id='" + plan['set_id'] + "' ORDER BY l.created_at")
            self.assertEqual([('finished', 'normalize')], [tuple(row) for row in lease])
            self.assertTrue(any(control['operation'] == 'forget' for control in launcher.controls))

    def test_ac_01_normalized_set_waits_and_cleanup_purges_after_cancel(self):
        """AC-IMP-007F-01/07: no prepare claim, then cancel and purge once."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        payload = b'{"synthetic":true}'
        minimal = _minimal(context, sha256(raw), sha256(payload))
        launcher = FakeLauncher(_metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'], member_id),
                                     payload=payload, payload_kind='parser_v2')
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-journal-') as directory:
            os.chmod(directory, 0o700)
            worker = self.worker(database, directory, realm, launcher,
                                 [self.profile(context)], [(context['installation_id'], b'descriptor')])
            with mock.patch.object(worker_module.discovery, 'admit_parser2', return_value=minimal):
                worker.handoff(_metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'], member_id), context_bytes, raw)
                worker._executor.run()
            # A normalized set is not cleanup work while it is still NORMALIZING.
            for _ in range(30):
                worker._cleanup_once()
            self.assertEqual([], [row for row in self.query(database,
                "SELECT l.work_kind FROM wl_ingestion.leases l WHERE l.set_id='" + plan['set_id'] + "'")
                if row[0] == 'cleanup'])
            self.assertEqual([], [row for row in self.query(database,
                "SELECT l.work_kind FROM wl_ingestion.leases l WHERE l.work_kind='prepare'")])
            self.run_sql(name, 'BEGIN;' + self.cancel_call(catalog) + 'COMMIT;')
            worker._cleanup_once()
            worker._cleanup_once()
            rows = self.query(database,
                "SELECT x.state, x.cleanup_state, (SELECT count(*) FROM wl_ingestion.stages g "
                "WHERE g.set_id=x.id), (SELECT count(*) FROM wl_ingestion.previews v "
                "WHERE v.set_id=x.id), (SELECT reserved_bytes FROM wl_ingestion.quotas q "
                "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage') "
                "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")[0]
            self.assertEqual(('CANCELLED', 'complete', 0, 0, 0), tuple(rows))
            self.assertEqual(1, int(self.scalar(name,
                "SELECT count(*) FROM wl_ingestion.leases l WHERE l.set_id='" +
                plan['set_id'] + "' AND l.work_kind='cleanup';")))

    def test_ac_07_pending_then_failed_proof_keeps_capacity(self):
        """AC-IMP-007F-07: a pending proof keeps storage until absence."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        payload = b'{"synthetic":true}'
        minimal = _minimal(context, sha256(raw), sha256(payload))
        metadata = _metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'], member_id)
        metadata = validate({**metadata, 'raw_deadline': _instant(
            datetime.now(UTC) + timedelta(seconds=6))}, 'Handoff')
        launcher = FakeLauncher(metadata, payload=payload, payload_kind='parser_v2',
                                cleanup=('cleanup_pending', False))
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-journal-') as directory:
            os.chmod(directory, 0o700)
            worker = self.worker(database, directory, realm, launcher,
                                 [self.profile(context)], [(context['installation_id'], b'descriptor')])
            with mock.patch.object(worker_module.discovery, 'admit_parser2', return_value=minimal):
                worker.handoff(metadata, context_bytes, raw)
                worker._executor.run()
            self.run_sql(name, 'BEGIN;' + self.cancel_call(catalog) + 'COMMIT;')
            worker._cleanup_once()
            failed = self.query(database,
                "SELECT x.cleanup_state, (SELECT reserved_bytes FROM wl_ingestion.quotas q "
                "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage') "
                "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")[0]
            self.assertEqual('failed', failed[0])
            self.assertGreater(int(failed[1]), 0)
            # Owner decision: a failed cleanup backs off 30 s before the next try.
            self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                          "UPDATE wl_ingestion.leases SET created_at=created_at-interval '1 minute' "
                          "WHERE set_id='" + plan['set_id'] + "' AND work_kind='cleanup';"
                          "SET LOCAL session_replication_role=origin;COMMIT;")
            launcher.cleanup = ('finished', True)
            worker._cleanup_once()
            released = self.query(database,
                "SELECT x.cleanup_state, (SELECT reserved_bytes FROM wl_ingestion.quotas q "
                "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage') "
                "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")[0]
            self.assertEqual(('complete', 0), tuple(released))
            worker._cleanup_once()
            remaining = len(worker.journal.records())
            after = self.query(database,
                "SELECT (SELECT reserved_bytes FROM wl_ingestion.quotas q "
                "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage'), "
                "(SELECT count(*) FROM wl_ingestion.leases l WHERE l.set_id=x.id "
                "AND l.work_kind='cleanup') FROM wl_ingestion.sets x "
                "WHERE x.id='" + plan['set_id'] + "'")[0]
        state = self.query(database,
            "SELECT x.state, x.cleanup_state, (SELECT reserved_bytes FROM wl_ingestion.quotas q "
            "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage') FROM wl_ingestion.sets x "
            "WHERE x.id='" + plan['set_id'] + "'")[0]
        self.assertEqual(('CANCELLED', 'complete', 0), tuple(state))
        self.assertEqual((0, 2), (int(after[0]), int(after[1])))
        self.assertEqual(0, remaining)

    EXAMPLES = {
        'wealthsimple': {'format': 'wealthsimple-holdings-footer-v1', 'file': 'wealthsimple-holdings.csv',
                         'identity_policy': 'snapshot_semantic', 'alias': None},
        'bullbitcoin': {'format': 'bullbitcoin-orders-utc-v2', 'file': 'bull-orders.csv',
                        'identity_policy': 'provider_scoped_stable', 'alias': 'synthetic-bull'},
    }

    def _wealthsimple_member(self, name, child_image):
        """Rebuild a seeded member for the real Wealthsimple child."""
        return self._example_member(name, 'wealthsimple', child_image.removeprefix('sha256:'))

    def _example_member(self, name, provider, image_digest):
        """Rebuild a seeded member for one public example file and its reviewed child."""
        from kurafolio import source_v2 as parser
        from kurafolio.data_sources.compatibility_v1 import builtin_descriptors, import_descriptors
        from kurafolio.data_sources.contract_v1 import installation_id, primitive
        from kurafolio.ingestion.codec import digest, encode
        from pathlib import Path

        example = self.EXAMPLES[provider]
        make = builtin_descriptors if provider == 'wealthsimple' else import_descriptors
        descriptors = make(package_distribution='kurafolio',
            package_version='0.1.0', artifact_sha256='1' * 64,
            execution_image_digest=image_digest,
            entry_point_target='kurafolio.ingestion.runner_child:main')
        descriptor = next(item for item in descriptors if item.provider_id == provider)
        install = installation_id(descriptor)
        profile = {'version': 1, 'installation_id': install, 'image_digest': image_digest,
            'wrapper_sha256': '3' * 64, 'distribution': 'kurafolio',
            'entry_point': 'kurafolio.ingestion.runner_child:main',
            'projection': 'parser2-minimal-v1',
            'format_versions': [example['format']],
            'identity_policy': example['identity_policy']}
        profile['profile_digest'] = digest(profile)
        plan, pin, catalog, _, old_context, member_id = self.seed(name)
        old = json.loads(old_context)
        binding = parser.ParseContext(
            datetime.fromisoformat('2026-02-02T13:00:00+00:00'),
            '70000000-0000-4000-8000-000000000001', account_alias=example['alias'],
            format_selection=example['format'])
        context = encode({'version': 1, 'job_id': old['job_id'], 'member_id': member_id,
            'fence': '1', 'installation_id': install, 'image_digest': image_digest,
            'wrapper_profile_digest': profile['profile_digest'],
            'format_version': example['format'], 'payload_kind': 'parser_v2',
            'parser_context': primitive(binding)})
        raw = (Path(__file__).resolve().parents[1] / 'examples/data' / example['file']).read_bytes()
        wrappers = encode([profile])
        availability = encode({'availability': [{'availability_generation': '1',
            'installation_id': install, 'status': 'ACTIVE'}]})
        self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
            "INSERT INTO wl_sources.synthetic_worker_installation_ids VALUES('" + install + "');"
            "INSERT INTO wl_sources.synthetic_installation_ids VALUES('" + install + "') ON CONFLICT DO NOTHING;"
            "UPDATE wl_sources.enablements SET installation_id='" + install + "';"
            "UPDATE wl_sources.connection_lifecycle SET installation_id='" + install + "';"
            "UPDATE wl_ingestion.instance_state SET wrapper_catalog_bytes=decode('" + wrappers.hex()
            + "','hex'),wrapper_catalog_digest='" + sha256(wrappers) + "';"
            "UPDATE wl_sources.catalog_state SET bundle_bytes=decode('" + availability.hex()
            + "','hex'),digest='" + sha256(availability) + "';"
            "UPDATE wl_ingestion.members SET installation_id='" + install
            + "',wrapper_profile_digest='" + profile['profile_digest']
            + "',format_version='" + example['format'] + "',context_bytes=decode('"
            + context.hex() + "','hex'),context_digest='" + sha256(context)
            + "',raw_digest='" + sha256(raw) + "',raw_bytes=" + str(len(raw))
            + " WHERE id='" + member_id + "';"
            "SET LOCAL session_replication_role=origin;COMMIT;")
        # The catalog digest the gateway functions compare is the one just written.
        return plan, sha256(availability), context, raw, member_id, profile, install, primitive(descriptor)

    def test_ac_02_real_child_reaches_stage_admitted_through_the_worker(self):
        """AC-IMP-007F-02: real worker, launcher and child admit one member."""
        import subprocess
        from types import SimpleNamespace
        from kurafolio.ingestion.launcher import Launcher

        child_image = os.environ.get('KURAFOLIO_LAUNCHER_CHILD_IMAGE', '')
        if not child_image:
            self.skipTest('KURAFOLIO_LAUNCHER_CHILD_IMAGE is required')
        database, name = self.fresh_database()
        plan, catalog, context_bytes, raw, member_id, profile, install, descriptor = \
            self._wealthsimple_member(name, child_image)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-launcher-') as root, \
                tempfile.TemporaryDirectory(prefix='wl-imp-007f-worker-') as worker_dir:
            os.chmod(root, 0o700)
            os.chmod(worker_dir, 0o700)
            journal = Path(root) / 'journal'; journal.mkdir(mode=0o700)
            profiles = Path(root) / 'profiles.json'
            profiles.write_text(json.dumps([profile])); os.chmod(profiles, 0o600)
            config = SimpleNamespace(instance_id=self.INCARNATION, credential_epoch='1',
                journal_directory=journal, image_repository='kurafolio-child',
                profiles_file=profiles, bind_address='127.0.0.1', bind_port=0,
                server_tls=None)
            launcher = Launcher(config, _MappedEngine(child_image, child_image))
            self.addCleanup(launcher.stop)
            worker = self.worker(database, worker_dir, realm, launcher, [profile],
                                 [(install, descriptor)])
            metadata = _metadata(context_bytes, raw, 'ab' * 32, realm,
                                 plan['set_id'], member_id)
            captured = {}
            original = worker_module.discovery.admit_parser2
            def capture(*args, **kwargs):
                captured['minimal'] = original(*args, **kwargs)
                return captured['minimal']
            with mock.patch.object(worker_module.discovery, 'admit_parser2', side_effect=capture):
                worker.handoff(metadata, context_bytes, raw)
                worker._executor.run()
            remaining_journal = len(worker.journal.records())
        rows = self.query(database,
            "SELECT m.state, x.state, (SELECT count(*) FROM wl_ingestion.stages g "
            "WHERE g.set_id=x.id), (SELECT raw_slot FROM wl_ingestion.leases l "
            "WHERE l.set_id=x.id AND l.work_kind='normalize'), m.error_code, "
            "(SELECT digest FROM wl_ingestion.stages g WHERE g.set_id=x.id) "
            "FROM wl_ingestion.sets x JOIN wl_ingestion.members m ON m.set_id=x.id "
            "WHERE x.id='" + plan['set_id'] + "'")[0]
        self.assertEqual(('admitted', 'NORMALIZING', 1, 'released', None,
                          sha256(captured['minimal'])), tuple(rows))
        self.assertEqual(0, remaining_journal)
        remaining = subprocess.run(['docker', 'ps', '--all', '--quiet', '--filter',
            'label=kurafolio.launcher.instance=' + self.INCARNATION],
            capture_output=True, text=True, check=True).stdout.strip()
        self.assertEqual('', remaining)

    def test_ac_10_native_context_is_rejected_before_any_launch(self):
        """AC-IMP-007F-10, AC-IMP-008-01, AC-IMP-008-02: refuse before launch and clean up once."""
        from unittest import mock
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(
            name, projection='domain1-minimal-v1')
        context = json.loads(context_bytes)
        self.assertEqual('native_discovery_v1', context['payload_kind'])
        realm = self.realm(name)
        launcher = FakeLauncher(_metadata(context_bytes, raw, 'ab' * 32, realm,
                                          plan['set_id'], member_id))
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-journal-') as directory:
            os.chmod(directory, 0o700)
            worker = self.worker(database, directory, realm, launcher, [], [])
            with mock.patch.object(worker_module.discovery, 'admit_native',
                                   side_effect=AssertionError('native admission must not run')):
                worker.handoff(_metadata(context_bytes, raw, 'ab' * 32, realm,
                                         plan['set_id'], member_id), context_bytes, raw)
                worker._executor.run()
            self.assertEqual([], launcher.starts)
            self.assertEqual([], launcher.controls)
            first = self.query(database,
                "SELECT x.state, x.cleanup_state, m.state, m.error_code, "
                "(SELECT reserved_bytes FROM wl_ingestion.quotas q "
                "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage'), "
                "(SELECT raw_slot FROM wl_ingestion.leases l WHERE l.set_id=x.id "
                "AND l.work_kind='normalize') FROM wl_ingestion.sets x "
                "JOIN wl_ingestion.members m ON m.set_id=x.id WHERE x.id='"
                + plan['set_id'] + "'")[0]
            self.assertEqual(('REJECTED', 'pending', 'rejected', 'import_evidence_unsupported'),
                             tuple(first)[:4])
            self.assertGreater(int(first[4]), 0)
            self.assertEqual('held', first[5])
            worker._cleanup_once()
            worker._cleanup_once()
            second = self.query(database,
                "SELECT x.cleanup_state, (SELECT reserved_bytes FROM wl_ingestion.quotas q "
                "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage') "
                "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")[0]
            self.assertEqual(('failed', int(first[4])), (second[0], int(second[1])))

            self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                "UPDATE wl_ingestion.leases SET created_at=created_at-interval '3 minutes',"
                "expires_at=expires_at-interval '3 minutes' WHERE work_kind IN ('normalize','cleanup') "
                "AND set_id='" + plan['set_id'] + "';SET LOCAL session_replication_role=origin;COMMIT;")
            cleanup_state = (
                "SELECT x.state, x.cleanup_state, "
                "(SELECT raw_slot FROM wl_ingestion.leases l WHERE l.set_id=x.id AND l.work_kind='normalize'), "
                "(SELECT reserved_bytes FROM wl_ingestion.quotas q WHERE q.tenant_id=x.tenant_id "
                "AND q.portfolio_id=x.portfolio_id AND q.bucket='storage'), "
                "(SELECT lease_count FROM wl_ingestion.quotas q WHERE q.tenant_id=x.tenant_id "
                "AND q.portfolio_id=x.portfolio_id AND q.bucket='raw'), "
                "(SELECT count(*) FROM wl_ingestion.leases l WHERE l.set_id=x.id AND l.work_kind='cleanup') "
                "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")
            worker._cleanup_once()
            cleaned = tuple(self.query(database, cleanup_state)[0])
            self.assertEqual(('REJECTED', 'complete', 'released', 0, 0), cleaned[:5])
            self.assertEqual([], worker.journal.for_set(plan['set_id']))
            worker._cleanup_once()
            self.assertEqual(cleaned, tuple(self.query(database, cleanup_state)[0]))
            self.assertEqual([], worker.journal.for_set(plan['set_id']))
            self.assertEqual([], launcher.starts)
            self.assertEqual([], launcher.controls)

    def test_ac_03_record_without_handle_keeps_cleanup_pending(self):
        """AC-IMP-007F-03: a record without a handle yields no proof."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        self.run_sql(name, 'BEGIN;' + self.cancel_call(catalog) + 'COMMIT;')
        context = json.loads(context_bytes)
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-journal-') as directory:
            os.chmod(directory, 0o700)
            journal = WorkerJournal(directory)
            journal.record(plan['set_id'], context['job_id'], member_id, '1')
            launcher = FakeLauncher(_metadata(context_bytes, raw, 'ab' * 32, self.realm(name),
                                              plan['set_id'], member_id), payload=b'x')
            worker = self.worker(database, directory, self.realm(name), launcher,
                                 [self.profile(context)],
                                 [(context['installation_id'], b'descriptor')])
            worker._cleanup_once()
            self.assertEqual(1, len(worker.journal.records()))

    def test_ac_03_sigkill_at_each_normalize_step_is_recoverable(self):
        """AC-IMP-007F-03: SIGKILL leaves only the documented recoverable states."""
        for step in ('claim_member_v1', 'handle', 'result', 'admit_stage_v1', 'finish_member_v1'):
            with self.subTest(step=step):
                database, name = self.fresh_database()
                plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
                context = json.loads(context_bytes)
                realm = self.realm(name)
                payload = b'{"synthetic":true}'
                minimal = _minimal(context, sha256(raw), sha256(payload))
                with tempfile.TemporaryDirectory(prefix='wl-imp-007f-crash-') as directory:
                    os.chmod(directory, 0o700)
                    process = multiprocessing.get_context('fork').Process(
                        target=_crash_child,
                        args=(self.worker_conninfo(name), directory, realm,
                              _metadata(context_bytes, raw, 'ab' * 32, realm,
                                        plan['set_id'], member_id),
                              context_bytes, raw, self.profile(context),
                              (context['installation_id'], b'descriptor'), minimal, step))
                    process.start()
                    process.join(20)
                    self.assertEqual(-signal.SIGKILL, process.exitcode)
                    records = WorkerJournal(directory).records()
                    if step == 'finish_member_v1':
                        state = self.query(database,
                            "SELECT x.state, m.state FROM wl_ingestion.sets x JOIN wl_ingestion.members m "
                            "ON m.set_id=x.id WHERE x.id='" + plan['set_id'] + "'")[0]
                        self.assertEqual(('NORMALIZING', 'admitted'), tuple(state))
                        continue
                    # The old producer cannot finish after its fence lapses.
                    self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                                      "UPDATE wl_ingestion.leases SET created_at=created_at-interval '2 minutes',"
                                      "expires_at=pg_catalog.clock_timestamp()-interval '1 second' "
                                      "WHERE work_kind='normalize';"
                                      "SET LOCAL session_replication_role=origin;COMMIT;")
                    finish = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                              'job_id': context['job_id'], 'set_id': plan['set_id'],
                              'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                              'request_id': str(uuid.uuid4()), 'outcome': 'stage_admitted',
                              'error_code': None, 'cleanup_proofs': []}
                    with self.assertRaises(WorkerCallError) as caught:
                        self.role_sql(database).call('finish_member_v1', finish,
                                                              token='ab' * 32)
                    self.assertEqual('import_stale', caught.exception.code)
                    self.run_sql(name, 'BEGIN;' + self.cancel_call(catalog) + 'COMMIT;')
                    launcher = FakeLauncher(_metadata(context_bytes, raw, 'ab' * 32, realm,
                                                      plan['set_id'], member_id),
                                            payload=payload, payload_kind='parser_v2')
                    if records:
                        launcher.handle = records[0].handle or secrets.token_hex(32)
                    worker = self.worker(database, directory, realm, launcher,
                                         [self.profile(context)],
                                         [(context['installation_id'], b'descriptor')])
                    worker._cleanup_once()
                    row = self.query(database,
                        "SELECT x.state, x.cleanup_state FROM wl_ingestion.sets x WHERE x.id='"
                        + plan['set_id'] + "'")[0]
                    self.assertEqual('CANCELLED', row[0])
                    if step == 'claim_member_v1':
                        self.assertEqual(('failed', 1), (row[1], len(worker.journal.records())))
                    else:
                        self.assertEqual(('complete', 0), (row[1], len(worker.journal.records())))

    def _terminal_purge(self, scenario):
        expected_state = {'cancelled_reception': 'CANCELLED',
                          'cancelled_after_launch': 'CANCELLED',
                          'expired': 'EXPIRED', 'committed': 'COMMITTED'}[scenario]
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(
            name, bind=scenario != 'cancelled_reception')
        context = json.loads(context_bytes)
        realm = self.realm(name)
        payload = b'{"synthetic":true}'
        minimal = _minimal(context, sha256(raw), sha256(payload))
        launcher = FakeLauncher(_metadata(context_bytes, raw, 'ab' * 32, realm,
                                          plan['set_id'], member_id),
                                payload=payload, payload_kind='parser_v2')
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-journal-') as directory:
            os.chmod(directory, 0o700)
            worker = self.worker(database, directory, realm, launcher,
                                 [self.profile(context)],
                                 [(context['installation_id'], b'descriptor')])
            if scenario != 'cancelled_reception':
                with mock.patch.object(worker_module.discovery, 'admit_parser2',
                                       return_value=minimal):
                    worker.handoff(_metadata(context_bytes, raw, 'ab' * 32, realm,
                                             plan['set_id'], member_id),
                                   context_bytes, raw)
                    worker._executor.run()
            if scenario in ('cancelled_reception', 'cancelled_after_launch'):
                self.run_sql(name, 'BEGIN;' + self.cancel_call(catalog) + 'COMMIT;')
            elif scenario == 'expired':
                self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                              "UPDATE wl_ingestion.sets SET state='EXPIRED',cleanup_state='pending',"
                              "prepare_session_digest=NULL,prepare_credential_version=NULL "
                              "WHERE id='" + plan['set_id'] + "';"
                              "UPDATE wl_ingestion.members SET state='expired' "
                              "WHERE set_id='" + plan['set_id'] + "';"
                              "SET LOCAL session_replication_role=origin;COMMIT;")
            else:
                # A committed set names one ACCEPT receipt; the receipt and
                # its accepted plan form a deferrable pair.
                self.run_sql(name,
                    "BEGIN;SET LOCAL session_replication_role=replica;"
                    "INSERT INTO wl_ingestion.accepted_plans(tenant_id,portfolio_id,id,preview_id,"
                    "codec,canonical_bytes,digest,receipt_id,created_at) "
                    "SELECT tenant_id,portfolio_id,'d1000000-0000-4000-8000-000000000001',"
                    "gen_random_uuid(),'acceptance-plan-v1',decode('7b7d','hex'),'"
                    + sha256(b'{}') + "','e1000000-0000-4000-8000-000000000001',"
                    "pg_catalog.clock_timestamp() FROM wl_ingestion.sets WHERE id='"
                    + plan['set_id'] + "';"
                    "INSERT INTO wl_ingestion.receipts(tenant_id,portfolio_id,id,incarnation,"
                    "restore_epoch,operation_id,operation_kind,request_digest,preview_id,"
                    "accepted_plan_id,plan_digest,result_bytes,created_at) "
                    "SELECT tenant_id,portfolio_id,'e1000000-0000-4000-8000-000000000001',"
                    "incarnation,restore_epoch,gen_random_uuid(),'ACCEPT','" + 'a' * 64
                    + "',gen_random_uuid(),'d1000000-0000-4000-8000-000000000001','"
                    + 'b' * 64 + "',decode('7b7d','hex'),pg_catalog.clock_timestamp() "
                    "FROM wl_ingestion.sets WHERE id='" + plan['set_id'] + "';"
                    "UPDATE wl_ingestion.sets SET state='COMMITTED',revision=revision+1,"
                    "receipt_id='e1000000-0000-4000-8000-000000000001',"
                    "cleanup_state='pending',prepare_session_digest=NULL,"
                    "prepare_credential_version=NULL WHERE id='" + plan['set_id'] + "';"
                    "UPDATE wl_ingestion.members SET state='committed' "
                    "WHERE set_id='" + plan['set_id'] + "';"
                    "SET LOCAL session_replication_role=origin;COMMIT;")
            self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                          "UPDATE wl_ingestion.leases SET "
                          "created_at=created_at-interval '3 minutes',"
                          "expires_at=pg_catalog.clock_timestamp()-interval '1 second' "
                          "WHERE set_id='" + plan['set_id'] + "' AND work_kind='normalize' "
                          "AND state NOT IN ('finished');"
                          "SET LOCAL session_replication_role=origin;COMMIT;")
            worker._cleanup_once()
            worker._cleanup_once()
            remaining = len(worker.journal.records())
        rows = self.query(database,
            "SELECT x.state, x.cleanup_state, (SELECT count(*) FROM wl_ingestion.stages g "
            "WHERE g.set_id=x.id), (SELECT count(*) FROM wl_ingestion.previews v "
            "WHERE v.set_id=x.id), (SELECT reserved_bytes FROM wl_ingestion.quotas q "
            "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage') "
            "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")[0]
        self.assertEqual((expected_state, 'complete', 0, 0, 0), tuple(rows))
        self.assertEqual(0, remaining)
        self.assertEqual('no_work', worker.sql.call('claim_plan_v1',
            {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
             'work_kind': 'cleanup', 'claim_request_id': str(uuid.uuid4())},
            token='ef' * 32)['outcome'])
        self.assertEqual(0, int(self.scalar(name,
            "SELECT reserved_bytes FROM wl_ingestion.quotas WHERE bucket='storage';")))

    def test_ac_07_cancelled_reception_purges_and_releases_once(self):
        """AC-IMP-007F-07: a set cancelled before its handoff is purged."""
        self._terminal_purge('cancelled_reception')

    def test_ac_07_cancelled_after_launch_purges_and_releases_once(self):
        """AC-IMP-007F-07: a set cancelled after normalization is purged."""
        self._terminal_purge('cancelled_after_launch')

    def test_ac_07_expired_set_purges_and_releases_once(self):
        """AC-IMP-007F-07: an expired set is purged and released once."""
        self._terminal_purge('expired')

    def test_ac_07_committed_set_purges_and_releases_once(self):
        """AC-IMP-007F-07: a committed set is purged and released once."""
        self._terminal_purge('committed')

    def test_ac_05_a_paused_worker_cannot_publish_its_stale_admit_or_finish(self):
        """AC-IMP-007F-05: a paused worker's late admit and finish are stale."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        token = 'ab' * 32
        minimal = _minimal(context, sha256(raw), sha256(b'{"synthetic":true}'))
        claim = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                 'job_id': context['job_id'], 'set_id': plan['set_id'],
                 'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                 'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
                 'context_digest': sha256(context_bytes)}
        admit = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                 'job_id': context['job_id'], 'set_id': plan['set_id'],
                 'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                 'request_id': str(uuid.uuid4()), 'stage_digest': sha256(minimal),
                 'raw_digest': sha256(raw), 'discovery_digest': sha256(b'{"synthetic":true}'),
                 'payload_bytes': len(minimal)}
        finish = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                  'job_id': context['job_id'], 'set_id': plan['set_id'],
                  'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                  'request_id': str(uuid.uuid4()), 'outcome': 'stage_admitted',
                  'error_code': None, 'cleanup_proofs': []}
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-paused-') as directory:
            marker = Path(directory) / 'claimed'
            results = Path(directory) / 'results.json'
            child = multiprocessing.get_context('fork').Process(
                target=_paused_worker_child,
                args=(self.worker_conninfo(name), marker, results, claim, admit, finish,
                      token, minimal))
            child.start()
            self.addCleanup(lambda: child.is_alive() and child.kill())
            deadline = time.monotonic() + 20
            while not marker.exists():
                if time.monotonic() >= deadline:
                    self.fail('paused worker did not claim')
                time.sleep(.05)
            self.assertEqual('claimed', marker.read_text())
            self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                          "UPDATE wl_ingestion.leases SET created_at=created_at-interval '3 minutes',"
                          "expires_at=pg_catalog.clock_timestamp()-interval '1 second' "
                          "WHERE work_kind='normalize' AND state='active';"
                          "SET LOCAL session_replication_role=origin;COMMIT;")
            os.kill(child.pid, signal.SIGCONT)
            child.join(20)
            self.assertEqual(0, child.exitcode)
            self.assertEqual({'admit_stage_v1': 'import_stale',
                              'finish_member_v1': 'import_stale'},
                             json.loads(results.read_text()))
        rows = self.query(database,
            "SELECT (SELECT count(*) FROM wl_ingestion.stages g WHERE g.set_id='" + plan['set_id']
            + "'), (SELECT state FROM wl_ingestion.members WHERE id='" + member_id
            + "'), (SELECT state FROM wl_ingestion.sets WHERE id='" + plan['set_id'] + "')")[0]
        self.assertEqual((0, 'normalizing', 'RECEIVING'), tuple(rows))

    def test_ac_05_a_second_worker_at_the_new_fence_wins(self):
        """AC-IMP-007F-05: a re-upload advances the fence and only it publishes."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        token = 'ab' * 32
        minimal = _minimal(context, sha256(raw), sha256(b'{"synthetic":true}'))
        proof = validate({'job_id': context['job_id'], 'fence': '1', 'state': 'absent',
                          'launcher_instance_id': self.INCARNATION,
                          'proof_digest': '1' * 64,
                          'checked_at': _instant(datetime.now(UTC))}, 'CleanupProof')
        first = self.role_sql(database)
        first.call('claim_member_v1', {'version': 1, 'realm_digest': realm,
                   'credential_epoch': '1', 'job_id': context['job_id'],
                   'set_id': plan['set_id'], 'member_id': member_id,
                   'work_kind': 'normalize', 'fence': '1',
                   'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
                   'context_digest': sha256(context_bytes)}, token=token)
        first.call('finish_member_v1', {'version': 1, 'realm_digest': realm,
                   'credential_epoch': '1', 'job_id': context['job_id'],
                   'set_id': plan['set_id'], 'member_id': member_id,
                   'work_kind': 'normalize', 'fence': '1',
                   'request_id': str(uuid.uuid4()), 'outcome': 'reupload_required',
                   'error_code': 'import_runner_unavailable',
                   'cleanup_proofs': [proof]}, token=token)
        self.assertEqual('reupload_required', self.scalar(name,
            "SELECT state FROM wl_ingestion.members WHERE id='" + member_id + "';"))
        # The recovery path a new upload takes today: reserve, then bind fence 2.
        result = self.sql_on(name, "BEGIN;" + self.reserve_call('reserve', catalog,
            set_id="'" + plan['set_id'] + "'", member_id="'" + member_id + "'",
            expected_set_revision="'1'") + "COMMIT;")
        self.assertIn('"ok": true', result.stdout.decode())
        self.run_sql(name, "BEGIN;" + self.reserve_call('bind', catalog, action='bind',
            set_id="'" + plan['set_id'] + "'", member_id="'" + member_id + "'",
            fence="(SELECT fence::text FROM wl_ingestion.members WHERE id='" + member_id + "')",
            raw_sha256="'" + sha256(raw) + "'", raw_bytes=str(len(raw)),
            handoff_token_digest="'" + sha256(bytes.fromhex(token)) + "'") + "COMMIT;")
        self.assertEqual('2', self.scalar(name,
            "SELECT fence::text FROM wl_ingestion.members WHERE id='" + member_id + "';"))
        fresh = bytes.fromhex(self.scalar(name,
            "SELECT pg_catalog.encode(context_bytes,'hex') FROM wl_ingestion.members "
            "WHERE id='" + member_id + "';"))
        value = json.loads(fresh)
        fresh_minimal = _minimal(value, sha256(raw), sha256(b'{"synthetic":true}'))
        second = self.role_sql(database)
        ack = second.call('claim_member_v1', {'version': 1, 'realm_digest': realm,
            'credential_epoch': '1', 'job_id': value['job_id'], 'set_id': plan['set_id'],
            'member_id': member_id, 'work_kind': 'normalize', 'fence': '2',
            'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
            'context_digest': sha256(fresh)}, token=token)
        self.assertEqual(('claimed', '2'), (ack['outcome'], ack['fence']))
        second.call('admit_stage_v1', {'version': 1, 'realm_digest': realm,
            'credential_epoch': '1', 'job_id': value['job_id'], 'set_id': plan['set_id'],
            'member_id': member_id, 'work_kind': 'normalize', 'fence': '2',
            'request_id': str(uuid.uuid4()), 'stage_digest': sha256(fresh_minimal),
            'raw_digest': sha256(raw), 'discovery_digest': sha256(b'{"synthetic":true}'),
            'payload_bytes': len(fresh_minimal)}, payload=fresh_minimal, token=token)
        self.assertEqual('admitted', second.call('finish_member_v1', {
            'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
            'job_id': value['job_id'], 'set_id': plan['set_id'], 'member_id': member_id,
            'work_kind': 'normalize', 'fence': '2', 'request_id': str(uuid.uuid4()),
            'outcome': 'stage_admitted', 'error_code': None,
            'cleanup_proofs': []}, token=token)['state'])
        for call, request in (('admit_stage_v1', {'version': 1, 'realm_digest': realm,
                 'credential_epoch': '1', 'job_id': context['job_id'],
                 'set_id': plan['set_id'], 'member_id': member_id,
                 'work_kind': 'normalize', 'fence': '1', 'request_id': str(uuid.uuid4()),
                 'stage_digest': sha256(minimal), 'raw_digest': sha256(raw),
                 'discovery_digest': sha256(b'{"synthetic":true}'),
                 'payload_bytes': len(minimal)}),
                ('finish_member_v1', {'version': 1, 'realm_digest': realm,
                 'credential_epoch': '1', 'job_id': context['job_id'],
                 'set_id': plan['set_id'], 'member_id': member_id,
                 'work_kind': 'normalize', 'fence': '1', 'request_id': str(uuid.uuid4()),
                 'outcome': 'stage_admitted', 'error_code': None,
                 'cleanup_proofs': []})):
            with self.subTest(late=call):
                with self.assertRaises(WorkerCallError) as caught:
                    first.call(call, request,
                               payload=minimal if call == 'admit_stage_v1' else None,
                               token=token)
                self.assertEqual('import_stale', caught.exception.code)
        rows = self.query(database,
            "SELECT (SELECT count(*) FROM wl_ingestion.stages g WHERE g.set_id='" + plan['set_id']
            + "'), (SELECT state FROM wl_ingestion.members WHERE id='" + member_id
            + "'), (SELECT state FROM wl_ingestion.sets WHERE id='" + plan['set_id'] + "')")[0]
        self.assertEqual((1, 'admitted', 'NORMALIZING'), tuple(rows))

    def test_ac_03_finish_confirmation_replays_but_a_new_request_is_stale(self):
        """AC-IMP-007F-03: a confirmed finish replays once and only for its request."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        minimal = _minimal(context, sha256(raw), sha256(b'{"synthetic":true}'))
        sql = self.role_sql(database)
        token = 'ab' * 32
        sql.call('claim_member_v1', {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                 'job_id': context['job_id'], 'set_id': plan['set_id'],
                 'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                 'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
                 'context_digest': sha256(context_bytes)}, token=token)
        sql.call('admit_stage_v1', {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                 'job_id': context['job_id'], 'set_id': plan['set_id'],
                 'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                 'request_id': str(uuid.uuid4()), 'stage_digest': sha256(minimal),
                 'raw_digest': sha256(raw), 'discovery_digest': sha256(b'{"synthetic":true}'),
                 'payload_bytes': len(minimal)}, payload=minimal, token=token)
        finish = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                  'job_id': context['job_id'], 'set_id': plan['set_id'],
                  'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                  'request_id': str(uuid.uuid4()), 'outcome': 'stage_admitted',
                  'error_code': None, 'cleanup_proofs': []}
        self.assertEqual('admitted', sql.call('finish_member_v1', finish, token=token)['state'])
        first = sql.call('finish_member_v1', finish, token=token)
        second = sql.call('finish_member_v1', finish, token=token)
        self.assertEqual(first, second)
        self.assertEqual(('admitted', False), (first['state'], first['cleanup_complete']))
        with self.assertRaises(WorkerCallError) as caught:
            sql.call('finish_member_v1', dict(finish, request_id=str(uuid.uuid4())), token=token)
        self.assertEqual('import_stale', caught.exception.code)
        self.assertEqual(1, int(self.scalar(name,
            "SELECT count(*) FROM wl_ingestion.stages g WHERE g.set_id='" + plan['set_id'] + "';")))

    def test_ac_03_confirming_the_same_preview_twice_books_once(self):
        """AC-IMP-007F-03: a preview confirm replays and books no extra rows."""
        from kurafolio.ingestion.codec import digest
        database, name = self.fresh_database()
        plan, seed, catalog = self.accept_seed()
        installation = plan['pinned_sources'][0]['installation_id']
        seed = ("CREATE TABLE wl_sources.synthetic_worker_installation_ids(id text PRIMARY KEY);"
                "INSERT INTO wl_sources.synthetic_worker_installation_ids VALUES('" + installation + "');"
                "ALTER TABLE wl_ingestion.members DROP CONSTRAINT members_installation_fk;"
                "ALTER TABLE wl_ingestion.members ADD CONSTRAINT members_installation_fk "
                "FOREIGN KEY(installation_id) REFERENCES wl_sources.synthetic_worker_installation_ids(id) "
                "DEFERRABLE INITIALLY DEFERRED;") + seed
        payload = {'operation_id': '50000000-0000-4000-8000-000000000001',
                   'preview_id': plan['preview_id'], 'preview_digest': digest(plan)}
        out = self.labelled_on(name, 'BEGIN;' + seed
            + self.accept_statement('first', payload, catalog) + self.STATE
            + self.accept_statement('again', payload, catalog)
            + self.accept_statement('fresh', dict(
                payload, operation_id='50000000-0000-4000-8000-000000000002'), catalog)
            + self.STATE.replace("'STATE '", "'AFTER '") + 'COMMIT;')
        first = out['FIRST']
        self.assertTrue(first['ok'], first)
        self.assertEqual(first, out['AGAIN'])
        self.assertEqual(first, out['FRESH'])
        self.assertEqual(1, out['STATE']['receipts'])
        self.assertEqual(out['STATE'], out['AFTER'])

    def test_ac_03_launcher_kill_under_postgres_and_docker_reconciles(self):
        """AC-IMP-007F-03: a killed launcher leaves no container and purges once."""
        import subprocess
        from types import SimpleNamespace
        from kurafolio.ingestion.launcher import Launcher

        digest = subprocess.check_output(
            ['docker', 'image', 'inspect', '--format', '{{index .RepoDigests 0}}', self.IMAGE],
            text=True).strip()
        repository, _, _ = digest.partition('@sha256:')
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-launcher-') as launcher_root, \
                tempfile.TemporaryDirectory(prefix='wl-imp-007f-worker-') as worker_directory:
            os.chmod(launcher_root, 0o700)
            os.chmod(worker_directory, 0o700)
            journal = Path(launcher_root) / 'journal'
            journal.mkdir(mode=0o700)
            profiles = Path(launcher_root) / 'profiles.json'
            profiles.write_text(json.dumps([self.profile(context)]))
            os.chmod(profiles, 0o600)
            config = SimpleNamespace(instance_id=self.INCARNATION, credential_epoch='1',
                                     journal_directory=journal, image_repository=repository,
                                     profiles_file=profiles, bind_address='127.0.0.1',
                                     bind_port=0, server_tls=None)
            instance = self.INCARNATION
            self.addCleanup(lambda: subprocess.run(
                ['sh', '-c', 'ids=$(docker ps -aq --filter label=kurafolio.launcher.instance='
                 + instance + '); [ -z "$ids" ] || docker rm --force $ids >/dev/null'], check=False))
            start = {'version': 1, 'operation': 'start', 'job_id': context['job_id'],
                     'member_id': member_id, 'fence': '1', 'instance_id': self.INCARNATION,
                     'realm_digest': realm, 'credential_epoch': '1',
                     'installation_id': context['installation_id'],
                     'image_digest': context['image_digest'],
                     'wrapper_profile_digest': context['wrapper_profile_digest'],
                     'format_version': context['format_version'],
                     'context_sha256': sha256(context_bytes), 'context_bytes': len(context_bytes),
                     'raw_sha256': sha256(raw), 'raw_bytes': len(raw),
                     'deadline': _instant(datetime.now(UTC) + timedelta(seconds=120)),
                     'nonce': secrets.token_hex(32)}
            self.role_sql(database).call('claim_member_v1', {
                'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                'job_id': context['job_id'], 'set_id': plan['set_id'],
                'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
                'context_digest': sha256(context_bytes)}, token='ab' * 32)
            marker = Path(launcher_root) / 'started.json'
            child = multiprocessing.get_context('fork').Process(
                target=_launcher_child,
                args=(config, start, context_bytes, raw, marker,
                      ('/bin/sh', '-c', 'sleep 30'), context['image_digest'], digest))
            child.start()
            self.addCleanup(lambda: child.is_alive() and child.kill())
            deadline = time.monotonic() + 30
            while not marker.exists():
                if time.monotonic() >= deadline:
                    self.fail('launcher child did not start')
                time.sleep(.1)
            started = json.loads(marker.read_text())
            record = LauncherJournal(journal).get(start['job_id'], '1')
            self.assertEqual('started', record.state)
            self.assertIsNotNone(DockerEngine().inspect(record.engine_id))
            child.kill()
            child.join(10)
            self.assertEqual(-signal.SIGKILL, child.exitcode)
            restarted = Launcher(config, _MappedEngine(context['image_digest'], digest))
            self.assertIsNone(DockerEngine().inspect(record.engine_id))
            recovered = LauncherJournal(journal).get(start['job_id'], '1')
            self.assertEqual(('finished', 'cancelled', True),
                             (recovered.state, recovered.outcome, recovered.cleanup_complete))
            self.run_sql(name, 'BEGIN;' + self.cancel_call(catalog) + 'COMMIT;')
            worker_journal = WorkerJournal(worker_directory)
            worker_journal.record(plan['set_id'], start['job_id'], member_id, '1')
            worker_journal.set_handle(start['job_id'], '1', started['handle'])
            worker = self.worker(database, worker_directory, realm, restarted,
                                 [self.profile(context)],
                                 [(context['installation_id'], b'descriptor')])
            worker._cleanup_once()
            worker._cleanup_once()
            remaining = len(worker.journal.records())
            launcher_remaining = len(LauncherJournal(journal).records())
        rows = self.query(database,
            "SELECT x.state, x.cleanup_state, (SELECT reserved_bytes FROM wl_ingestion.quotas q "
            "WHERE q.portfolio_id=x.portfolio_id AND q.bucket='storage') "
            "FROM wl_ingestion.sets x WHERE x.id='" + plan['set_id'] + "'")[0]
        self.assertEqual(('CANCELLED', 'complete', 0), tuple(rows))
        self.assertEqual(0, remaining)
        self.assertEqual(0, launcher_remaining)

    def test_ac_06_real_launcher_wall_limit_finishes_rejected(self):
        """AC-IMP-007F-06: a real launcher limit ends with a rejected member."""
        import subprocess
        from types import SimpleNamespace
        from kurafolio.ingestion.launcher import Launcher

        digest = subprocess.check_output(
            ['docker', 'image', 'inspect', '--format', '{{index .RepoDigests 0}}', self.IMAGE],
            text=True).strip()
        repository, _, _ = digest.partition('@sha256:')
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        class TestEngine(DockerEngine):
            def __init__(self, reference):
                super().__init__()
                self.reference = reference

            def image(self, reference):
                return context['image_digest']

            def create(self, *, reference, labels, entry=ENTRY):
                return super().create(reference=self.reference, labels=labels, entry=entry)

        with tempfile.TemporaryDirectory(prefix='wl-imp-007f-launcher-') as launcher_directory, \
                tempfile.TemporaryDirectory(prefix='wl-imp-007f-worker-') as worker_directory:
            os.chmod(launcher_directory, 0o700)
            os.chmod(worker_directory, 0o700)
            journal = Path(launcher_directory) / 'journal'
            journal.mkdir(mode=0o700)
            profiles = Path(launcher_directory) / 'profiles.json'
            profiles.write_text(json.dumps([self.profile(context)]))
            os.chmod(profiles, 0o600)
            config = SimpleNamespace(instance_id=self.INCARNATION, credential_epoch='1',
                                     journal_directory=journal,
                                     image_repository=repository, profiles_file=profiles,
                                     bind_address='127.0.0.1', bind_port=0, server_tls=None)
            launcher = Launcher(config, _MappedEngine(context['image_digest'], digest))
            launcher.entry = ('/bin/sh', '-c', 'sleep 20')
            self.addCleanup(launcher.stop)
            deadline = _instant(datetime.now(UTC) + timedelta(seconds=40))
            metadata = _metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'],
                                 member_id)
            metadata = validate({**metadata, 'raw_deadline': deadline}, 'Handoff')
            worker = self.worker(database, worker_directory, realm, launcher,
                                 [self.profile(context)],
                                 [(context['installation_id'], b'descriptor')])
            with mock.patch.object(worker_module.discovery, 'admit_parser2',
                                   side_effect=AssertionError('child must not admit')):
                worker.handoff(metadata, context_bytes, raw)
                worker._executor.run()
        state = self.query(database,
            "SELECT x.state, m.state, m.error_code FROM wl_ingestion.sets x "
            "JOIN wl_ingestion.members m ON m.set_id=x.id WHERE x.id='"
            + plan['set_id'] + "'")[0]
        self.assertEqual(('REJECTED', 'rejected', 'import_limit'), tuple(state))

    def test_ac_05_expired_normalize_lease_refuses_late_admit_and_finish(self):
        """AC-IMP-007F-05: a lapsed lease makes both worker calls import_stale."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        payload = b'{"synthetic":true}'
        minimal = _minimal(context, sha256(raw), sha256(payload))
        sql = self.role_sql(database)
        token = 'ab' * 32
        claim = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                 'job_id': context['job_id'], 'set_id': plan['set_id'],
                 'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                 'request_id': str(uuid.uuid4()), 'raw_digest': sha256(raw),
                 'context_digest': sha256(context_bytes)}
        ack = sql.call('claim_member_v1', claim, token=token)
        self.assertEqual('claimed', ack['outcome'])
        self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                          "UPDATE wl_ingestion.leases SET created_at=created_at-interval '2 minutes',expires_at=pg_catalog.clock_timestamp()"
                          "-interval '1 second' WHERE work_kind='normalize' AND state='active';"
                          "SET LOCAL session_replication_role=origin;COMMIT;")
        admit = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                 'job_id': context['job_id'], 'set_id': plan['set_id'],
                 'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                 'request_id': str(uuid.uuid4()), 'stage_digest': sha256(minimal),
                 'raw_digest': sha256(raw), 'discovery_digest': sha256(payload),
                 'payload_bytes': len(minimal)}
        finish = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
                  'job_id': context['job_id'], 'set_id': plan['set_id'],
                  'member_id': member_id, 'work_kind': 'normalize', 'fence': '1',
                  'request_id': str(uuid.uuid4()), 'outcome': 'stage_admitted',
                  'error_code': None, 'cleanup_proofs': []}
        for name_, request in (('admit_stage_v1', admit), ('finish_member_v1', finish)):
            with self.subTest(call=name_):
                with self.assertRaises(WorkerCallError) as caught:
                    sql.call(name_, request, payload=minimal if name_ == 'admit_stage_v1' else None,
                             token=token)
                self.assertIn(caught.exception.code, {'import_stale', 'import_reupload_required'})
        self.assertEqual(0, int(self.scalar(name,
            "SELECT count(*) FROM wl_ingestion.stages g WHERE g.set_id='" + plan['set_id'] + "';")))

    def test_ac_05_cleanup_lease_lapses_and_the_next_claim_fences_it(self):
        """AC-IMP-007F-05: cleanup fence + 1, the late fence is refused, purge once."""
        database, name = self.fresh_database()
        plan, pin, catalog, raw, context_bytes, member_id = self.seed(name)
        context = json.loads(context_bytes)
        realm = self.realm(name)
        self.run_sql(name, 'BEGIN;' + self.cancel_call(catalog) + 'COMMIT;')
        sql = self.role_sql(database)
        token = 'cd' * 32
        proof = validate({'job_id': context['job_id'], 'fence': '1', 'state': 'absent',
                          'launcher_instance_id': 'c0000000-0000-4000-8000-000000000003',
                          'proof_digest': '1' * 64,
                          'checked_at': _instant(datetime.now(UTC))}, 'CleanupProof')

        def claim():
            return sql.call('claim_plan_v1', {'version': 1, 'realm_digest': realm,
                'credential_epoch': '1', 'work_kind': 'cleanup',
                'claim_request_id': str(uuid.uuid4())}, token=token)

        first = claim()
        self.assertEqual('claimed', first['outcome'])
        self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
                          "UPDATE wl_ingestion.leases SET created_at=created_at-interval '2 minutes',expires_at=pg_catalog.clock_timestamp()"
                          "-interval '1 second' WHERE work_kind='cleanup' AND state='active';"
                          "SET LOCAL session_replication_role=origin;COMMIT;")
        second = claim()
        self.assertEqual('claimed', second['outcome'])
        self.assertEqual(int(first['lease']['fence']) + 1, int(second['lease']['fence']))
        old = {'version': 1, 'realm_digest': realm, 'credential_epoch': '1',
               'job_id': first['lease']['job_id'], 'set_id': first['lease']['set_id'],
               'member_id': None, 'work_kind': 'cleanup', 'fence': first['lease']['fence'],
               'request_id': str(uuid.uuid4()), 'cleanup_proofs': [proof]}
        with self.assertRaises(WorkerCallError) as caught:
            sql.call('cleanup_set_v1', old, token=token)
        self.assertEqual('import_stale', caught.exception.code)
        current = dict(old, fence=second['lease']['fence'], job_id=second['lease']['job_id'],
                       request_id=str(uuid.uuid4()))
        ack = sql.call('cleanup_set_v1', current, token=token)
        self.assertEqual('purged', ack['outcome'])
        self.assertEqual('no_work', claim()['outcome'])
        self.assertEqual(0, int(self.scalar(name,
            "SELECT reserved_bytes FROM wl_ingestion.quotas WHERE bucket='storage';")))

    # ------------------------------------------------- IMP-007V prepare step

    def _prepare_worker(self, database, directory, realm, launcher, profile, install, descriptor, *,
                        clock=None):
        """A worker whose WorkerSQL and loop share one clock; never started, driven by the test."""
        kwargs = {} if clock is None else {'clock': clock}
        config = _Config(directory, realm, self.INCARNATION)
        instance = ImportWorker(config, sql=WorkerSQL(self.role_database(database.name), self.WORKER,
                                                      **kwargs),
                                launcher=launcher, profiles=[profile],
                                descriptors=[(install, descriptor)], **kwargs)
        instance._executor = _Inline()
        return instance

    def _normalized(self, provider='wealthsimple', *, clock=None):
        """Seed one example set, normalize it in process and return what the tests need."""
        database, name = self.fresh_database()
        plan, catalog, context_bytes, raw, member_id, profile, install, descriptor = \
            self._example_member(name, provider, '2' * 64)
        realm = self.realm(name)
        directory = tempfile.mkdtemp(prefix='wl-imp-007v-journal-')
        os.chmod(directory, 0o700)
        self.addCleanup(shutil.rmtree, directory, True)
        metadata = _metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'], member_id)
        launcher = _InProcessLauncher(metadata)
        worker = self._prepare_worker(database, directory, realm, launcher, profile, install,
                                      descriptor, clock=clock)
        worker.handoff(metadata, context_bytes, raw)
        worker._executor.run()
        return types.SimpleNamespace(database=database, name=name, plan=plan, catalog=catalog,
                                     set_id=plan['set_id'], worker=worker, realm=realm, raw=raw,
                                     context=context_bytes, member_id=member_id, profile=profile,
                                     install=install, descriptor=descriptor)

    def _wait(self, name, query, expected, label, timeout=30):
        deadline = time.monotonic() + timeout
        value = None
        while time.monotonic() < deadline:
            value = self.scalar(name, query)
            if value == expected:
                return
            time.sleep(0.2)
        self.fail('Timed out waiting for ' + label + ': ' + repr(value))

    def _set_row(self, name, set_id):
        return self.scalar(name, "SELECT pg_catalog.jsonb_build_array(state,revision::text)::text "
                           "FROM wl_ingestion.sets WHERE id='" + set_id + "';")

    def _preview_count(self, name, set_id):
        return int(self.scalar(name, "SELECT count(*) FROM wl_ingestion.previews WHERE set_id='"
                               + set_id + "';"))

    def _stored_preview(self, name, set_id):
        row = self.scalar(name, "SELECT pg_catalog.encode(review_bytes,'hex')||' '||"
            "COALESCE(pg_catalog.encode(plan_bytes,'hex'),'-') FROM wl_ingestion.previews "
            "WHERE set_id='" + set_id + "' ORDER BY created_at DESC LIMIT 1;")
        review_hex, plan_hex = row.split()
        review = json.loads(bytes.fromhex(review_hex))
        return review, None if plan_hex == '-' else json.loads(bytes.fromhex(plan_hex))

    def _decide_proposed(self, name, set_id, catalog, review, operation=None):
        """Answer the review's questions as proposed_ready does: map every proposed candidate."""
        candidates = [row['candidate'] for row in review['content']['rows']
                      if row['type'] == 'target_candidate'
                      and row['candidate']['target']['mode'] == 'proposed']
        decisions = {'version': 1, 'operation_id': operation or str(uuid.uuid4()),
                     'expected_set_revision': review['set_revision'],
                     'mappings': [{k: c[k] for k in ('member_id', 'entity_kind', 'local_id', 'target')}
                                  for c in candidates],
                     'new_entities': [{'member_id': c['member_id'], 'kind': c['entity_kind'],
                                       'local_id': c['local_id'], 'id': c['target']['id'],
                                       'version': c['target']['version']} for c in candidates],
                     'authorities': [], 'parents': []}
        out = self.labelled_on(name, 'BEGIN;' + self.gateway_statement(
            'decide_set_v1', 'decide', {'set_id': set_id, 'decisions': decisions}, catalog) + 'COMMIT;')
        self.assertTrue(out['DECIDE']['ok'], out['DECIDE'])
        return out['DECIDE']

    def _force_lapse(self, name):
        self.run_sql(name, "BEGIN;SET LOCAL session_replication_role=replica;"
            "UPDATE wl_ingestion.leases SET created_at=created_at-interval '2 minutes',"
            "expires_at=pg_catalog.clock_timestamp()-interval '1 second' "
            "WHERE work_kind='prepare' AND state='active';"
            "SET LOCAL session_replication_role=origin;COMMIT;")

    def _assert_content_free(self, records, worker, minimal):
        """AC-IMP-007V-07: only the three fixed formats, no basis value, nothing in the journal."""
        lines = [record.getMessage() for record in records
                 if record.name == 'kurafolio.ingestion.worker'
                 and record.getMessage().startswith('prepare_')]
        formats = (
            r'prepare_finished function=prepare_preview_v1 request_id=[0-9a-f-]{36} '
            r'set_id=[0-9a-f-]{36} code=(needs_mapping|conflict|ready)',
            r'prepare_refused function=\S+ request_id=[0-9a-f-]{36} set_id=([0-9a-f-]{36}|none) code=[a-z_]+',
            r'prepare_gave_up function=\S+ request_id=[0-9a-f-]{36} set_id=[0-9a-f-]{36} '
            r'code=(lease_margin|stopping)')
        for line in lines:
            self.assertTrue(any(re.fullmatch(pattern, line) for pattern in formats), line)
        scoped = [record for record in records
                  if record.name in ('kurafolio.ingestion.worker', 'kurafolio.ingestion.worker_sql')
                  and (record.name.endswith('worker_sql') or record.getMessage().startswith('prepare_'))]
        for record in scoped:
            if record.name.endswith('worker_sql'):
                self.assertRegex(record.getMessage(), r'^worker_call function=\S+ request_id=\S+ code=[a-z_]+$')
        text = '\n'.join(record.getMessage() for record in scoped)
        self.assertIsNone(re.search(r'\b[0-9a-f]{64}\b', text))
        self.assertIsNone(re.search(r'\d\.\d', text))
        for account in minimal['accounts']:
            for key in ('label', 'source_account_key'):
                value = account.get(key)
                if type(value) is str and len(value) > 3:
                    self.assertNotIn(value, text)
        self.assertEqual([], worker.journal.records())

    def _drive_example(self, provider, name, database, worker, plan, catalog, context_bytes, raw,
                       member_id, realm):
        """AC-IMP-007V-01: upload to preview with no test step, decide, confirm and check the facts."""
        set_id = plan['set_id']
        metadata = _metadata(context_bytes, raw, 'ab' * 32, realm, set_id, member_id)
        loop = threading.Thread(target=worker._prepare_loop, name='test-prepare', daemon=True)
        try:
            with _LogTap() as tap:
                loop.start()
                worker.handoff(metadata, context_bytes, raw)
                worker._executor.run()
                self._wait(name, "SELECT state FROM wl_ingestion.sets WHERE id='" + set_id + "';",
                           'NEEDS_MAPPING', 'the first preview')
                review, plan_bytes = self._stored_preview(name, set_id)
                self.assertEqual(('NEEDS_MAPPING', None), (review['state'], plan_bytes))
                self._decide_proposed(name, set_id, catalog, review)
                self._wait(name, "SELECT state FROM wl_ingestion.sets WHERE id='" + set_id + "';",
                           'READY', 'the READY preview')
        finally:
            worker._stop.set()
            loop.join(timeout=15)
        self.assertFalse(loop.is_alive())
        review, stored_plan = self._stored_preview(name, set_id)
        self.assertEqual('READY', review['state'])
        minimal = json.loads(bytes.fromhex(self.scalar(name, "SELECT pg_catalog.encode(minimal_bytes,'hex') "
            "FROM wl_ingestion.stages WHERE set_id='" + set_id + "';")))
        self._assert_content_free(tap.records, worker, minimal)
        accounts_before = int(self.scalar(name, 'SELECT count(*) FROM wl_pg.accounts;'))
        sampler = _AcceptSampler(self.command, self.container)
        sampler.start()
        failed = True
        try:
            accepted = self.labelled_on(name, 'BEGIN;' + self.accept_statement('accept', {
                'operation_id': str(uuid.uuid4()), 'preview_id': review['id'],
                'preview_digest': digest_body(stored_plan)}, catalog) + 'COMMIT;')
            failed = accepted['ACCEPT']['ok'] is not True
        finally:
            sampler.stop()
            if failed:
                print(sampler.line(provider, self.server_settings), file=sys.stderr)
        self.assertTrue(accepted['ACCEPT']['ok'], accepted['ACCEPT'])
        self.assertEqual('["COMMITTED"]', self.scalar(name, "SELECT pg_catalog.jsonb_build_array(state)::text "
            "FROM wl_ingestion.sets WHERE id='" + set_id + "';"))
        self.assertTrue(self.scalar(name, "SELECT receipt_id IS NOT NULL FROM wl_ingestion.sets "
                                    "WHERE id='" + set_id + "';"))
        accounts = int(self.scalar(name, 'SELECT count(*) FROM wl_pg.accounts;')) - accounts_before
        revisions = [(row[0], row[1], row[2]) for row in self.query(database,
            "SELECT collection, local_id, pg_catalog.convert_from(typed_bytes,'UTF8') "
            "FROM wl_ingestion.source_revisions")]
        self._assert_booked(provider, minimal, accounts, revisions,
                            int(self.scalar(name, 'SELECT count(*) FROM wl_ingestion.snapshot_heads;')))

    def _assert_booked(self, provider, minimal, accounts, revisions, snapshot_heads):
        staged = {('records', row['local_id']): row for row in minimal['records']}
        staged.update({('snapshots', row['local_id']): row for row in minimal['snapshots']})
        staged.update({('coverage', row['local_id']): row for row in minimal['coverage']})
        staged[('membership', '0')] = minimal['membership']
        booked = {}
        for collection, local_id, typed in revisions:
            self.assertIn((collection, local_id), staged)
            self.assertEqual(encode(staged[(collection, local_id)]).decode(), typed)
            booked.setdefault(collection, []).append(json.loads(typed))
        if provider == 'wealthsimple':
            expected = ORACLE['builtin-inputs.json']['wealthsimple_expected']
            self.assertEqual(expected['accounts'], accounts)
            records = booked['records']
            self.assertEqual(expected['positions'], len(records))
            self.assertTrue(all(row['record_type'] == 'position' for row in records))
            sums = {'CAD': Decimal(0), 'USD': Decimal(0)}
            for row in records:
                sums[row['market_value']['currency']] += Decimal(row['market_value']['amount'])
            self.assertEqual(Decimal(expected['cad_native_positions_sum']), sums['CAD'])
            self.assertEqual(Decimal(expected['usd_native_positions_sum']), sums['USD'])
            self.assertEqual([expected['as_of']], [row['as_of']['token'] for row in booked['snapshots']])
            self.assertTrue(all(row['status'] == expected['coverage'] for row in booked['coverage']))
            self.assertEqual([expected['membership']], [row['status'] for row in booked['membership']])
            return
        expected = ORACLE['builtin-inputs.json']['bull_expected']
        self.assertEqual(expected['accounts'], accounts)
        records = booked['records']
        completed = [row for row in records if row['status'] == 'completed']
        self.assertEqual(expected['completed_orders'], len(completed))
        buys = [row for row in completed if row['kind'] == 'BUY']
        self.assertEqual(expected['completed_buys'], len(buys))
        self.assertEqual({'BUY', 'FUNDING'}, {row['kind'] for row in records})
        totals = {'BTC': Decimal(0), 'LBTC': Decimal(0)}
        for row in buys:
            for leg in row['legs']:
                if leg['role'] == 'ACQUISITION':
                    totals[minimal['assets'][int(leg['asset_local_id'])]['symbol']] += Decimal(leg['quantity'])
        self.assertEqual(Decimal(expected['btc']), totals['BTC'])
        self.assertEqual(Decimal(expected['lbtc']), totals['LBTC'])
        self.assertEqual(Decimal(expected['purchase_cost_cad']),
                         sum(Decimal(row['acquisition_cost_cad']['amount']) for row in buys))
        funding = [row for row in records if row['kind'] == 'FUNDING']
        self.assertEqual(Decimal(expected['funding_cad']),
                         sum(Decimal(row['cash_flow']['cash_amount']['amount']) for row in funding))
        self.assertTrue(all(row['cash_flow']['boundary'] == expected['contribution_boundary']
                            and row['legs'] == [] for row in funding))
        self.assertNotIn('snapshots', booked)
        self.assertEqual(0, snapshot_heads)

    def _example_in_process(self, provider):
        database, name = self.fresh_database()
        plan, catalog, context_bytes, raw, member_id, profile, install, descriptor = \
            self._example_member(name, provider, '2' * 64)
        realm = self.realm(name)
        with tempfile.TemporaryDirectory(prefix='wl-imp-007v-journal-') as directory:
            os.chmod(directory, 0o700)
            metadata = _metadata(context_bytes, raw, 'ab' * 32, realm, plan['set_id'], member_id)
            worker = self._prepare_worker(database, directory, realm, _InProcessLauncher(metadata),
                                          profile, install, descriptor)
            self._drive_example(provider, name, database, worker, plan, catalog, context_bytes, raw,
                                member_id, realm)

    def test_ac_01_wealthsimple_example_reaches_a_preview_and_books(self):
        """AC-IMP-007V-01: the example holdings file reaches a preview and books its facts."""
        self._example_in_process('wealthsimple')

    def test_ac_01_bull_example_reaches_a_preview_and_books(self):
        """AC-IMP-007V-01: the example orders file reaches a preview and books its facts."""
        self._example_in_process('bullbitcoin')

    def test_ac_01_examples_through_the_real_launcher_and_child(self):
        """AC-IMP-007V-01: the same values through the real launcher and child container."""
        import subprocess
        from types import SimpleNamespace
        from kurafolio.ingestion.launcher import Launcher

        child_image = os.environ.get('KURAFOLIO_LAUNCHER_CHILD_IMAGE', '')
        if not child_image:
            self.skipTest('KURAFOLIO_LAUNCHER_CHILD_IMAGE is required')
        for provider in ('wealthsimple', 'bullbitcoin'):
            with self.subTest(provider=provider):
                database, name = self.fresh_database()
                plan, catalog, context_bytes, raw, member_id, profile, install, descriptor = \
                    self._example_member(name, provider, child_image.removeprefix('sha256:'))
                realm = self.realm(name)
                with tempfile.TemporaryDirectory(prefix='wl-imp-007v-launcher-') as root, \
                        tempfile.TemporaryDirectory(prefix='wl-imp-007v-worker-') as worker_dir:
                    os.chmod(root, 0o700)
                    os.chmod(worker_dir, 0o700)
                    journal = Path(root) / 'journal'
                    journal.mkdir(mode=0o700)
                    profiles = Path(root) / 'profiles.json'
                    profiles.write_text(json.dumps([profile]))
                    os.chmod(profiles, 0o600)
                    config = SimpleNamespace(instance_id=self.INCARNATION, credential_epoch='1',
                        journal_directory=journal, image_repository='kurafolio-child',
                        profiles_file=profiles, bind_address='127.0.0.1', bind_port=0,
                        server_tls=None)
                    launcher = Launcher(config, _MappedEngine(child_image, child_image))
                    self.addCleanup(launcher.stop)
                    worker = self._prepare_worker(database, worker_dir, realm, launcher, profile,
                                                  install, descriptor)
                    self._drive_example(provider, name, database, worker, plan, catalog,
                                        context_bytes, raw, member_id, realm)
                remaining = subprocess.run(['docker', 'ps', '--all', '--quiet', '--filter',
                    'label=kurafolio.launcher.instance=' + self.INCARNATION],
                    capture_output=True, text=True, check=True).stdout.strip()
                self.assertEqual('', remaining)

    def test_ac_02_a_stalled_worker_cannot_publish_after_expiry(self):
        """AC-IMP-007V-02: the first worker's late publication is refused; one preview exists."""
        for order in ('b_first', 'a_first'):
            with self.subTest(order=order):
                state = self._normalized()
                a = state.worker
                a.sql = _Recorder(a.sql)
                journal_b = tempfile.mkdtemp(prefix='wl-imp-007v-journal-b-')
                os.chmod(journal_b, 0o700)
                self.addCleanup(shutil.rmtree, journal_b, True)
                b = self._prepare_worker(state.database, journal_b, state.realm,
                                         _InProcessLauncher(None), state.profile, state.install,
                                         state.descriptor)
                b.sql = _Recorder(b.sql)

                def lapse_then_maybe_b():
                    self._force_lapse(state.name)
                    if order == 'b_first':
                        self.assertEqual('prepared', b._prepare_once())

                a.sql.before['prepare_preview_v1'] = lapse_then_maybe_b
                with self.assertLogs('kurafolio.ingestion.worker', 'DEBUG') as logs:
                    self.assertEqual('refused', a._prepare_once())
                self.assertTrue(any('prepare_refused function=prepare_preview_v1' in line
                                    and line.endswith('code=import_stale') for line in logs.output))
                if order == 'a_first':
                    self.assertEqual('prepared', b._prepare_once())
                self.assertEqual(['prepare_preview_v1'], [n for n, *_ in a.sql.calls][-1:])
                self.assertEqual(1, [n for n, *_ in a.sql.calls].count('prepare_preview_v1'))
                lease_a = a.sql.results['claim_plan_v1']['lease']
                lease_b = b.sql.results['claim_plan_v1']['lease']
                self.assertEqual(int(lease_a['fence']) + 1, int(lease_b['fence']))
                self.assertEqual(1, self._preview_count(state.name, state.set_id))
                self.assertEqual(b.sql.results['prepare_preview_v1']['preview_id'],
                                 self.scalar(state.name, "SELECT id::text FROM wl_ingestion.previews "
                                             "WHERE set_id='" + state.set_id + "';"))

    def test_ac_03_one_unrenewed_lease_then_a_fresh_basis(self):
        """AC-IMP-007V-03: with 4.999 s left nothing more is sent; a later claim reads from inputs."""
        late = {'at': None}

        def clock():
            return datetime.now(UTC) if late['at'] is None else late['at']

        state = self._normalized(clock=clock)
        worker = state.worker
        worker.sql = _Recorder(worker.sql)

        def after(name, request, value):
            if name == 'read_plan_basis_v1' and request['resource'] == 'inputs':
                expires = datetime.fromisoformat(
                    worker.sql.results['claim_plan_v1']['lease']['expires_at']['token'])
                late['at'] = expires - timedelta(seconds=4, milliseconds=999)

        worker.sql.after = after
        with _LogTap() as tap:
            self.assertEqual('gave_up', worker._prepare_once())
        self.assertEqual(['claim_plan_v1', 'read_plan_basis_v1'], [n for n, *_ in worker.sql.calls])
        self.assertEqual(0, self._preview_count(state.name, state.set_id))
        leases = self.query(state.database, "SELECT state, expires_at FROM wl_ingestion.leases "
                            "WHERE work_kind='prepare'")
        self.assertEqual(['active'], [row[0] for row in leases])
        lease = worker.sql.results['claim_plan_v1']['lease']
        self.assertEqual(datetime.fromisoformat(lease['expires_at']['token'].replace('Z', '+00:00')),
                         leases[0][1])
        self.assertTrue(any(line.getMessage().startswith('prepare_gave_up function=read_plan_basis_v1')
                            for line in tap.records))
        minimal = json.loads(bytes.fromhex(self.scalar(state.name, "SELECT pg_catalog.encode("
            "minimal_bytes,'hex') FROM wl_ingestion.stages WHERE set_id='" + state.set_id + "';")))
        self._assert_content_free(tap.records, worker, minimal)
        late['at'] = None
        worker.sql.after = None
        self._force_lapse(state.name)
        worker.sql.calls.clear()
        self.assertEqual('prepared', worker._prepare_once())
        fresh = worker.sql.results['claim_plan_v1']['lease']
        self.assertEqual(int(lease['fence']) + 1, int(fresh['fence']))
        reads = [request for n, request, *_ in worker.sql.calls if n == 'read_plan_basis_v1']
        self.assertEqual(('inputs', None), (reads[0]['resource'], reads[0]['cursor']))
        self.assertEqual(1, self._preview_count(state.name, state.set_id))

    def test_ac_04_decisions_reconcile_and_the_worker_prepares_the_new_revision(self):
        """AC-IMP-007V-04: the new revision is prepared; the earlier fence is refused."""
        state = self._normalized()
        worker = state.worker
        worker.sql = _Recorder(worker.sql)
        self.assertEqual('prepared', worker._prepare_once())
        first = [(n, request, payload, token) for n, request, payload, token in worker.sql.calls]
        publish = next(call for call in first if call[0] == 'prepare_preview_v1')
        token = publish[3]
        review, _ = self._stored_preview(state.name, state.set_id)
        self.assertEqual('NEEDS_MAPPING', review['state'])
        revision = int(review['set_revision'])
        before = self.scalar(state.name, "SELECT control_generation::text FROM wl_ingestion.roots;")
        self._decide_proposed(state.name, state.set_id, state.catalog, review)
        self.assertEqual(['RECONCILING', str(revision + 1)], json.loads(self._set_row(state.name,
                                                                                      state.set_id)))
        self.assertEqual(int(before) + 1, int(self.scalar(state.name,
            "SELECT control_generation FROM wl_ingestion.roots;")))
        inner = worker.sql.inner
        with self.assertRaises(WorkerCallError) as caught:
            inner.call('prepare_preview_v1', publish[1], publish[2], token=token)
        self.assertEqual('import_stale', caught.exception.code)
        stale_read = dict(next(call[1] for call in first if call[0] == 'read_plan_basis_v1'),
                          request_id=str(uuid.uuid4()))
        with self.assertRaises(WorkerCallError) as caught:
            inner.call('read_plan_basis_v1', stale_read, token=token)
        self.assertEqual('import_stale', caught.exception.code)
        worker.sql.calls.clear()
        worker.sql.pages.clear()
        self.assertEqual('prepared', worker._prepare_once())
        lease = worker.sql.results['claim_plan_v1']['lease']
        self.assertEqual(int(publish[1]['fence']) + 1, int(lease['fence']))
        terminal = {page['resource'] for page in worker.sql.pages if page['next_cursor'] is None}
        self.assertEqual(set(worker_module.BASIS_ORDER), terminal)
        self.assertTrue(all(page['set_revision'] == str(revision + 1) for page in worker.sql.pages))
        self.assertEqual(['READY', str(revision + 2)], json.loads(self._set_row(state.name, state.set_id)))
        self.assertEqual('READY', self._stored_preview(state.name, state.set_id)[0]['state'])

    def test_ac_05_refused_bundle_is_never_sent_and_the_set_is_claimed_again(self):
        """AC-IMP-007V-05: a refusal leaves the set as it was; it is claimed again after the lapse."""
        for label, target, function in (
                ('builder', (worker_module.review_bundle, 'build_review_bundle'), 'build_review_bundle'),
                ('check', (worker_module.approval, 'validate_review_bundle'), 'validate_review_bundle')):
            with self.subTest(label=label):
                state = self._normalized()
                worker = state.worker
                worker.sql = _Recorder(worker.sql)
                generations = "SELECT pg_catalog.jsonb_build_array(accepted_generation,mapping_generation," \
                              "control_generation)::text FROM wl_ingestion.roots;"
                before = (self._set_row(state.name, state.set_id), self.scalar(state.name, generations))
                minimal = json.loads(bytes.fromhex(self.scalar(state.name, "SELECT pg_catalog.encode("
                    "minimal_bytes,'hex') FROM wl_ingestion.stages WHERE set_id='" + state.set_id + "';")))
                with mock.patch.object(*target, side_effect=IngestionError('import_invalid', '$.basis.x')):
                    with _LogTap() as tap:
                        self.assertEqual('refused', worker._prepare_once())
                        first = [r.getMessage() for r in tap.records
                                 if r.getMessage().startswith('prepare_')]
                        self.assertEqual(1, len(first))
                        self.assertIn('function=' + function, first[0])
                        self.assertTrue(first[0].endswith('code=import_invalid'))
                        self.assertEqual('no_work', worker._prepare_once())
                        self._force_lapse(state.name)
                        self.assertEqual('refused', worker._prepare_once())
                        second = [r.getMessage() for r in tap.records
                                  if r.getMessage().startswith('prepare_')]
                        self.assertEqual(2, len(second))
                self.assertNotIn('prepare_preview_v1', [n for n, *_ in worker.sql.calls])
                self.assertEqual(0, self._preview_count(state.name, state.set_id))
                self.assertEqual(before, (self._set_row(state.name, state.set_id),
                                          self.scalar(state.name, generations)))
                fences = [int(r['fence']) for n, r, *_ in worker.sql.calls if n == 'read_plan_basis_v1']
                self.assertEqual({1, 2}, set(fences))
                self._assert_content_free(tap.records, worker, minimal)


# Disable the inherited fragment cases: this class only runs its own real-driver
# acceptance methods on the loopback-published instance.
for _name in dir(pg.IngestionAppendOnlyPostgresTests):
    if _name.startswith('test_') and _name not in WorkerPostgresTests.__dict__:
        setattr(WorkerPostgresTests, _name, None)
del _name


if __name__ == '__main__':
    unittest.main()
