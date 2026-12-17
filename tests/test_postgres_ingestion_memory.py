"""Measure one synthetic worker backend across stage admission and acceptance."""
from contextlib import contextmanager
import json
import os
import re
import select
import shutil
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
import uuid

import test_postgres_worker as worker

from kurafolio.ingestion.codec import digest as digest_body
from kurafolio.ingestion.worker_sql import REQUEST_TIMEOUT_MS
from kurafolio.persistence import ingestion_schema


def _parse_rss_value(text: str) -> int | None:
    if isinstance(text, str) and re.fullmatch(r'[0-9]{1,12}', text.removesuffix('\n')):
        return int(text)
    return None


def _context_token(name):
    return name if re.fullmatch(r'[A-Za-z0-9 /_.:-]{1,40}', name) else 'other'


class _RssReader:
    # A new docker exec per sample can take longer than the statement.
    SCRIPT = """
        while IFS= read -r pid; do
            awk '/^RssAnon:/ {print $2; found=1; exit}
                 END {if (!found) print "missing"}' "/proc/$pid/status" 2>/dev/null
        done
    """

    def __init__(self, container):
        self.process = subprocess.Popen(
            ['docker', 'exec', '-i', container, 'sh', '-c', self.SCRIPT],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE,
        )

    def read(self, pid):
        self.process.stdin.write(f'{pid:d}\n'.encode('ascii'))
        self.process.stdin.flush()
        if not select.select([self.process.stdout], [], [], 5)[0]:
            raise AssertionError('RssAnon unreadable')
        value = _parse_rss_value(self.process.stdout.readline().decode('ascii', 'replace'))
        if value is None:
            raise AssertionError('RssAnon unreadable')
        return value

    @contextmanager
    def bracket(self, pid):
        in_flight = []
        errors = []
        stop = threading.Event()
        measurement = SimpleNamespace(peak_kb=self.read(pid), samples=0)

        def sample():
            try:
                while not stop.wait(.02):
                    value = self.read(pid)
                    if not stop.is_set():
                        in_flight.append(value)
            except (AssertionError, OSError) as error:
                errors.append(error)

        thread = threading.Thread(target=sample, name='ingestion-rss')
        thread.start()
        try:
            yield measurement
        finally:
            stop.set()
            thread.join()
            if errors:
                raise AssertionError('RssAnon unreadable') from errors[0]
            measurement.samples = len(in_flight)
            measurement.peak_kb = max(measurement.peak_kb, self.read(pid), *in_flight)

    def close(self):
        try:
            self.process.stdin.close()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait()
                raise
        finally:
            self.process.stdout.close()


class _MeasuredAdmit:
    def __init__(self, sql, reader, pid, record):
        self.sql = sql
        self.reader = reader
        self.pid = pid
        self.record = record

    def call(self, name, request, payload=None, *, token, not_after=None):
        if name != 'admit_stage_v1':
            return self.sql.call(name, request, payload, token=token, not_after=not_after)
        measurement = None
        try:
            with self.reader.bracket(self.pid) as measurement:
                return self.sql.call(name, request, payload, token=token, not_after=not_after)
        finally:
            if measurement is not None:
                self.record('admit', measurement)


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated PostgreSQL ingestion memory acceptance')
class IngestionMemoryPostgresTests(worker.WorkerPostgresTests):
    """AC-IMP-115-01 and AC-IMP-115-02: live admission and acceptance memory."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.sql(cls.served_validators())

    @staticmethod
    def served_validators():
        return ingestion_schema.plan_validator_ddl(closures=True).replace(
            'CREATE FUNCTION ', 'CREATE OR REPLACE FUNCTION ', 1)

    def seed(self, database_name, **kwargs):
        return super().seed(database_name, **{**kwargs, 'login_role': 'postgres'})

    def role_database(self, name):
        from psycopg.conninfo import make_conninfo
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database

        conninfo = make_conninfo(**dict(self.connection, dbname=name))
        config = PostgresConfig(conninfo, 1)
        self.measured = Database(config, schema_mode='sources')
        self.addCleanup(self.measured.close)
        self.preparer = Database(config, schema_mode='sources')
        self.addCleanup(self.preparer.close)
        return self.measured

    def _measured_pid(self):
        with self.measured.engine.connect() as conn:
            return conn.exec_driver_sql('SELECT pg_catalog.pg_backend_pid()').scalar_one()

    def _retained_bytes(self):
        with self.measured.engine.connect() as conn:
            return conn.exec_driver_sql(
                'SELECT pg_catalog.sum(total_bytes)::bigint FROM pg_catalog.pg_backend_memory_contexts'
            ).scalar_one()

    def _top_contexts(self):
        with self.measured.engine.connect() as conn:
            rows = conn.exec_driver_sql(
                'SELECT name, pg_catalog.sum(total_bytes)::bigint FROM pg_catalog.pg_backend_memory_contexts '
                'GROUP BY name ORDER BY 2 DESC, 1 LIMIT 5'
            )
            return [(_context_token(name), size) for name, size in rows]

    def _accept(self, reader, pid, review, stored_plan, catalog, record):
        script = self.accept_statement('accept', {
            'operation_id': str(uuid.uuid4()), 'preview_id': review['id'],
            'preview_digest': digest_body(stored_plan),
        }, catalog)
        block, end, select_result = script.partition('END $accept$;')
        measurement = None
        try:
            with self.measured.engine.begin() as conn:
                conn.exec_driver_sql('SET LOCAL statement_timeout = ' + str(REQUEST_TIMEOUT_MS))
                with reader.bracket(pid) as measurement:
                    # Pass no DBAPI parameter mapping: %ROWTYPE is PL/pgSQL syntax.
                    conn.exec_driver_sql(block + end, execution_options={'no_parameters': True})
                line = conn.exec_driver_sql(select_result).scalar_one()
        finally:
            if measurement is not None:
                record('accept', measurement)
        label, _, value = line.partition(' ')
        self.assertEqual('ACCEPT', label)
        return json.loads(value)

    def _measure(self, provider):
        database, name = self.fresh_database()
        plan, catalog, context_bytes, raw, member_id, profile, install, descriptor = \
            self._example_member(name, provider, '2' * 64)
        realm = self.realm(name)
        isolation = os.environ.get('KURAFOLIO_TEST_ISOLATION', 'wl-imp-115')
        directory = tempfile.mkdtemp(prefix=isolation + '-journal-')
        os.chmod(directory, 0o700)
        self.addCleanup(shutil.rmtree, directory, True)
        set_id = plan['set_id']
        metadata = worker._metadata(context_bytes, raw, 'ab' * 32, realm, set_id, member_id)
        launcher = worker._InProcessLauncher(metadata)
        instance = self._prepare_worker(database, directory, realm, launcher, profile, install,
                                        descriptor)
        reader = _RssReader(self.container)
        self.addCleanup(reader.close)
        pid = self._measured_pid()
        calls = []

        def record(call, measurement):
            retained = self._retained_bytes()
            top = ','.join(f'{name}:{size}' for name, size in self._top_contexts())
            stable = self._measured_pid() == pid
            line = (f'Ingestion memory: provider={provider} call={call} pid_stable={str(stable).lower()} '
                    f'samples={measurement.samples} peak_anon_kb={measurement.peak_kb} '
                    f'retained_bytes={retained} top={top}')
            print(line[:1024], file=sys.stderr)
            calls.append((call, measurement, retained, stable))

        instance.sql = _MeasuredAdmit(instance.sql, reader, pid, record)
        instance.handoff(metadata, context_bytes, raw)
        instance._executor.run()

        with self.preparer.engine.connect() as conn:
            prepare_pid = conn.exec_driver_sql('SELECT pg_catalog.pg_backend_pid()').scalar_one()
        self.assertNotEqual(pid, prepare_pid)
        instance.sql = worker.WorkerSQL(self.preparer, self.WORKER)

        state = "SELECT state FROM wl_ingestion.sets WHERE id='" + set_id + "';"
        loop = threading.Thread(target=instance._prepare_loop, name='test-prepare', daemon=True)
        loop.start()
        try:
            self._wait(name, state, 'NEEDS_MAPPING', 'the first preview')
            review, preview_plan = self._stored_preview(name, set_id)
            self.assertEqual(('NEEDS_MAPPING', None), (review['state'], preview_plan))
            self._decide_proposed(name, set_id, catalog, review)
            self._wait(name, state, 'READY', 'the READY preview')
        finally:
            instance._stop.set()
            loop.join(timeout=15)
        self.assertFalse(loop.is_alive())

        review, stored_plan = self._stored_preview(name, set_id)
        self.assertEqual('READY', review['state'])
        minimal = json.loads(bytes.fromhex(self.scalar(name,
            "SELECT pg_catalog.encode(minimal_bytes,'hex') FROM wl_ingestion.stages "
            "WHERE set_id='" + set_id + "';")))
        accounts_before = self.scalar(name, 'SELECT count(*) FROM wl_pg.accounts;')
        accepted = self._accept(reader, pid, review, stored_plan, catalog, record)
        self.assertIs(accepted['ok'], True, accepted)
        self.assertEqual('COMMITTED', self.scalar(name, state))
        self.assertTrue(self.scalar(name, "SELECT receipt_id IS NOT NULL FROM wl_ingestion.sets "
                                    "WHERE id='" + set_id + "';"))
        accounts = self.scalar(name, 'SELECT count(*) FROM wl_pg.accounts;') - accounts_before
        revisions = self.query(database, "SELECT collection, local_id, "
            "pg_catalog.convert_from(typed_bytes,'UTF8') FROM wl_ingestion.source_revisions")
        self._assert_booked(provider, minimal, accounts, revisions,
                            self.scalar(name, 'SELECT count(*) FROM wl_ingestion.snapshot_heads;'))

        # Check bounds only after both calls, so a baseline failure records both.
        self.assertEqual(['admit', 'accept'], [call for call, *_ in calls])
        for call, measurement, retained, stable in calls:
            with self.subTest(call=call):
                self.assertTrue(stable, 'fresh backend changed')
                self.assertGreaterEqual(measurement.samples, 2, 'sampler did not observe the call')
                self.assertLessEqual(measurement.peak_kb, 131072)
                self.assertLessEqual(retained, 83886080)

    def test_ac_02_bull_example_admit_and_accept_memory_is_bounded(self):
        self._measure('bullbitcoin')

    def test_ac_02_wealthsimple_example_admit_and_accept_memory_is_bounded(self):
        self._measure('wealthsimple')


for _name in dir(worker.WorkerPostgresTests):
    if _name.startswith('test_') and _name not in IngestionMemoryPostgresTests.__dict__:
        setattr(IngestionMemoryPostgresTests, _name, None)


class MemoryOutputParseTests(unittest.TestCase):
    def test_rss_value_parse_keeps_only_digits(self):
        for text, value in [('493348', 493348), ('12\n', 12), ('0', 0)]:
            self.assertEqual(value, _parse_rss_value(text))

    def test_rss_value_parse_rejects_other_text(self):
        for text in ['missing', '1 kB', '-1', '1' * 13, '', None, b'12']:
            self.assertIsNone(_parse_rss_value(text))

    def test_context_token_maps_unknown_text(self):
        for name in ['SPI Exec', 'PL/pgSQL function', 'CachedPlanSource']:
            self.assertEqual(name, _context_token(name))
        for name in ["SELECT 'x'", 'a' * 41]:
            self.assertEqual('other', _context_token(name))
