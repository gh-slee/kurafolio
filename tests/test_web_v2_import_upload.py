"""HTTP and worker transport self-tests for AC-IMP-007U."""
import asyncio
import base64
import copy
from dataclasses import replace
import contextlib
import hashlib
import importlib.util
import io
import json
import logging
from pathlib import Path
import secrets
import socket
import ssl
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_ingestion_worker import INSTANCE, make_peers, native_context
from test_web_v2_imports import FakeAuth, ID, SET

from kurafolio.ingestion.contracts import IngestionError
from kurafolio.ingestion.handoff_server import HandoffServer
from kurafolio.ingestion.runner_client import PeerTLS, unpack_input
from kurafolio.web_v2.__main__ import main
from kurafolio.web_v2.config import HandoffSettings


class HandoffConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.ca, cls.cert, cls.key, _ = make_peers(directory.name, ('api',))['api']

    def test_ac_01_upload_configuration(self):
        """AC-IMP-007U-01: configured upload uses a verified worker peer."""
        settings = HandoffSettings('https://127.0.0.1:32801', 'worker.ingestion.test',
                                   INSTANCE, self.ca, self.cert, self.key)
        self.assertEqual((settings.host, settings.port), ('127.0.0.1', 32801))
        self.assertEqual(settings.peer_tls().peer_role, 'worker')
        self.assertNotIn(str(self.key), repr(settings))
        for field, values in {
            'url': ('http://example.test:12', 'https://example.test', 'https://example.test:0',
                    'https://example.test:65536', 'https://example.test:12/',
                    'https://example.test:12?', 'https://example.test:12#',
                    'https://@example.test:12', 'https://example.test:12\n',
                    'https://[::1]invalid:12'),
            'peer_dns': ('*', 'a\n', ''),
            'instance_id': ('not-a-uuid', '00000000-0000-0000-0000-000000000000'),
            'key_file': (str(self.key), Path(self.key.parent / 'missing.key')),
        }.items():
            for value in values:
                with self.subTest(field=field, value=value):
                    with self.assertRaisesRegex(ValueError, '^Invalid explicit identity configuration$'):
                        replace(settings, **{field: value})

    def test_ac_01_serve_rejects_partial_or_wrong_profile(self):
        """AC-IMP-007U-01: handoff flags are all-or-none and ingestion-only."""
        base = ['serve', '--identity-file', 'unused', '--financial-file', 'unused',
                '--key-file', 'unused', '--origin', 'http://localhost', '--host',
                '127.0.0.1', '--port', '32801']
        flags = ['--handoff-url', 'https://127.0.0.1:32802', '--handoff-peer-dns',
                 'worker.ingestion.test', '--handoff-instance-id', INSTANCE,
                 '--handoff-ca-file', str(self.ca), '--handoff-cert-file', str(self.cert),
                 '--handoff-key-file', str(self.key)]
        for profile, args in [('ingestion', flags[:2]), ('identity', flags), ('sources', flags)]:
            with self.subTest(profile=profile), contextlib.redirect_stderr(io.StringIO()) as stderr:
                with self.assertRaises(SystemExit) as exited:
                    main(base + ['--schema-profile', profile] + args)
                self.assertEqual(exited.exception.code, 2)
                self.assertIn('All six --handoff flags', stderr.getvalue())

    @unittest.skipUnless(importlib.util.find_spec('psycopg'), 'Optional PostgreSQL configuration dependency required')
    def test_ac_01_settings_handoff_requires_ingestion_and_typed_config(self):
        """AC-IMP-007U-01: direct Settings construction enforces the handoff boundary."""
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.web_v2.config import Settings

        configs = [
            PostgresConfig(f'host=127.0.0.1 port=32800 dbname=synthetic user={role} password=synthetic sslmode=disable')
            for role in ('gateway', 'runtime')
        ]
        common = (*configs, b'x' * 32, 'http://localhost')
        catalog = CatalogSnapshot(1, '0', (), (), ())
        handoff = HandoffSettings('https://127.0.0.1:32801', 'worker.ingestion.test',
                                  INSTANCE, self.ca, self.cert, self.key)
        identity = Settings(*common)
        sources = Settings(*common, schema_profile='sources', source_catalog=catalog)
        ingestion = Settings(*common, schema_profile='ingestion', source_catalog=catalog,
                             worker_role='worker', market_role='market', handoff=handoff)
        self.assertIs(ingestion.handoff, handoff)
        for settings, rejected in ((identity, handoff), (sources, handoff), (ingestion, object())):
            with self.subTest(profile=settings.schema_profile):
                with self.assertRaisesRegex(ValueError, '^Invalid explicit identity configuration$'):
                    replace(settings, handoff=rejected)


class UploadDocsTests(unittest.TestCase):
    def test_ac_08_upload_operator_and_client_contract(self):
        """AC-IMP-007U-08: docs describe the route, error map, worker setup and client recovery."""
        doc = (ROOT / 'docs/web-v2-imports.md').read_text().split('## Upload a member file\n', 1)[1]
        doc = doc.split('\n## ', 1)[0]
        for text in (
            'PUT /api/v2/import-sets/{set}/members/{member}/raw',
            'urn:wealth-ledger:instance:<instance_id>:peer:api',
            'Raw rate window used up:', 'Raw slot held:',
            '--handoff-url', '--handoff-peer-dns', '--handoff-instance-id',
            '--handoff-ca-file', '--handoff-cert-file', '--handoff-key-file',
        ):
            self.assertIn(text, doc)
        for status, codes in {
            400: ('invalid_host', 'invalid_headers', 'invalid_length'), 401: ('authentication_required',),
            403: ('origin_rejected', 'csrf_rejected'), 404: ('not_found',), 405: ('method_not_allowed',),
            408: ('request_timeout',),
            409: ('credentials_changed', 'session_changed', 'source_unavailable', 'import_conflict',
                  'import_expired', 'import_reupload_required', 'import_stale'),
            411: ('length_required',), 413: ('import_limit',), 415: ('unsupported_media_type',),
            422: ('invalid_input', 'import_invalid'), 429: ('authentication_busy', 'import_busy'),
            500: ('internal_error',), 503: ('import_commit_uncertain', 'import_runner_unavailable',
                                           'instance_not_ready', 'source_catalog_unavailable'),
        }.items():
            rows = [line for line in doc.splitlines() if line.endswith(f'| {status} |')]
            for code in codes:
                self.assertIn(f'`{code}`', '\n'.join(rows))

    def test_ac_imp_112_06_handoff_budget_docs(self):
        """AC-IMP-112-06: document handoff timing and recovery after an uncertain result."""
        doc = (ROOT / 'docs/web-v2-imports.md').read_text().split('## Upload a member file\n', 1)[1]
        doc = doc.split('\n## ', 1)[0]
        for text in ('20-second handoff budget', '5 seconds', '4.2 Mbit/s',
                     'GET /api/v2/import-sets/{set}', 'normalizing',
                     'cancel the set', 'wait for it to expire'):
            self.assertIn(text, doc)
        for text in ('17 Mbit/s', 'each blocking socket step'):
            self.assertNotIn(text, doc)


ROOT = Path(__file__).resolve().parents[1]
RAW = '/api/v2/import-sets/{set}/members/{member}/raw'
MEMBER = '10000000-0000-4000-8000-000000000002'
JOB = '10000000-0000-4000-8000-000000000003'
INSTANT = {'tag': 'instant', 'token': '2027-01-01T00:00:00+00:00', 'zone': None, 'fractional_digits': 0}
MARKER = ''.join(secrets.choice('abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789')
                 for _ in range(4096)).encode('ascii')
_RECORDS = []


def setUpModule():
    class Capture(logging.Handler):
        def emit(self, record):
            _RECORDS.append(record)
    capture = Capture(logging.DEBUG)
    for name in ('', 'uvicorn', 'fastapi', 'starlette', 'kurafolio'):
        logger = logging.getLogger(name)
        unittest.addModuleCleanup(logger.setLevel, logger.level)
        unittest.addModuleCleanup(logger.removeHandler, capture)
        logger.setLevel(logging.DEBUG)
        logger.addHandler(capture)


async def raw_asgi(app, path, headers, *, method='PUT', chunks=None, query=b''):
    """Send original byte headers and fail if a refused request pulls body."""
    messages = []
    calls = 0
    chunks = iter(chunks) if chunks is not None else None

    async def receive():
        nonlocal calls
        calls += 1
        if chunks is None:
            raise AssertionError('body read')
        delay, message = next(chunks)
        if delay:
            await asyncio.sleep(delay)
        return message

    async def send(message):
        messages.append(message)

    await app({'type': 'http', 'asgi': {'version': '3.0'}, 'http_version': '1.1',
               'method': method, 'scheme': 'http', 'path': path, 'raw_path': path.encode(),
               'query_string': query, 'root_path': '', 'server': ('localhost', 80),
               'client': ('127.0.0.1', 1), 'headers': headers}, receive, send)
    return messages[0]['status'], messages[0]['headers'], json.loads(messages[1]['body']), calls


def chunk(body, more=False, delay=0):
    return delay, {'type': 'http.request', 'body': body, 'more_body': more}


def upload_ack(meta, outcome='owned', **overrides):
    return {'version': 1, 'job_id': meta['job_id'], 'member_id': meta['member_id'],
            'fence': meta['fence'], 'input_owned': outcome != 'reupload_required', 'outcome': outcome,
            'stage_digest': 'a' * 64 if outcome == 'stage_already_admitted' else None} | overrides


class UploadAuth(FakeAuth):
    def __init__(self, settings):
        super().__init__(settings)
        self.context = native_context(JOB, MEMBER, '1')
        self.failures = {}
        self.bind_changes = {}

    def call(self, name, principal, payload, *, deadline):
        self.calls.append((name, copy.deepcopy(payload)))
        if not 19 < deadline - time.monotonic() <= 20:
            raise AssertionError('SQL deadline is not fresh')
        action = payload.get('action', name)
        if action in self.failures:
            raise self.failures[action]
        if action == 'read_set_v1':
            return copy.deepcopy(SET)
        if action == 'reserve':
            return {'action': action, 'set_id': ID, 'member_id': MEMBER, 'lease_id': JOB,
                    'fence': '1', 'raw_deadline': INSTANT, 'offer_expires_at': INSTANT}
        return ({k: v for k, v in payload.items() if k not in {'action', 'handoff_token_digest'}} |
                {'version': 1, 'job_id': JOB, 'context_bytes': len(self.context),
                 'context_sha256': hashlib.sha256(self.context).hexdigest(),
                 'realm_digest': 'a' * 64, 'expires_at': INSTANT, 'raw_deadline': INSTANT,
                 'context_unpadded_base64': base64.b64encode(self.context).decode().rstrip('=')} |
                self.bind_changes)


@unittest.skipUnless(importlib.util.find_spec('fastapi') and importlib.util.find_spec('pwdlib'),
                     'Optional Web dependencies required')
class UploadHttpTests(unittest.TestCase):
    path = RAW.format(set=ID, member=MEMBER)

    @classmethod
    def setUpClass(cls):
        directory = tempfile.TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.peers = make_peers(directory.name, ('api', 'worker', 'intruder'))

    def setUp(self):
        self.secrets = {MARKER, MARKER.hex().encode(), base64.b64encode(MARKER), b'context_unpadded_base64'}
        self.responses = []
        self.record_start = len(_RECORDS)
        self.addCleanup(self.assert_no_private_payload)

    def assert_no_private_payload(self):
        """AC-IMP-007U-06: sensitive values never reach response or log surfaces."""
        surfaces = [json.dumps(body).encode() + repr(headers).encode()
                    for _, headers, body, _ in self.responses]
        surfaces += [(record.getMessage() + (record.exc_text or '') + repr(record.args)).encode()
                     for record in _RECORDS[self.record_start:]]
        for surface in surfaces:
            self.assertFalse(any(value in surface for value in self.secrets), 'Private handoff value escaped')

    def settings(self, port, *, peer_role='worker'):
        ca, cert, key, _ = self.peers['api']
        return HandoffSettings(f'https://127.0.0.1:{port}', self.peers[peer_role][3], INSTANCE, ca, cert, key)

    def app(self, settings=None, *, profile='ingestion'):
        from kurafolio.web_v2.api import create_app
        config = SimpleNamespace(schema_profile=profile, origin='http://localhost', host='localhost',
                                 secure=False, cookie_name='session', handoff=settings)
        with patch('kurafolio.web_v2.api.Auth', UploadAuth):
            app = create_app(config)
        self.addCleanup(app.state.auth.close)
        context = app.state.auth.context
        self.secrets.update((context, json.dumps(context.decode())[1:-1].encode(),
                             base64.b64encode(context).rstrip(b'=')))
        return app

    @staticmethod
    def headers(length=len(MARKER)):
        return [(b'host', b'localhost'), (b'origin', b'http://localhost'), (b'cookie', b'session=' + b'x' * 43),
                (b'x-csrf-token', b'a' * 64), (b'content-type', b'application/octet-stream'),
                (b'content-length', str(length).encode())]

    def request(self, app, *, headers=None, **kwargs):
        result = asyncio.run(raw_asgi(app, kwargs.pop('path', self.path),
                                     self.headers() if headers is None else headers, **kwargs))
        self.responses.append(result)
        return result

    def refusal(self, result, status, code, *, reads=0):
        self.assertEqual((result[0], result[2]['error']['code'], result[3]), (status, code, reads))
        self.assertEqual(set(result[2]), {'error'})
        self.assertEqual(set(result[2]['error']), {'code', 'message', 'request_id'})

    @contextlib.contextmanager
    def worker(self, handler, *, role='worker'):
        ca, cert, key, _ = self.peers[role]
        tls = PeerTLS(ca, cert, key, self.peers['api'][3], INSTANCE, 'api')
        seen = []

        def handoff(meta, ctx, raw):
            self.secrets.add(meta['handoff_token'].encode())
            seen.append((meta, ctx, raw))
            return handler(meta)

        server = HandoffServer(tls, '127.0.0.1', 0, handoff)
        try:
            yield self.settings(server.start()[1], peer_role=role), seen
        finally:
            server.stop()

    def test_ac_01_openapi_method_and_profiles(self):
        """AC-IMP-007U-01: frozen binary upload exists only under ingestion."""
        def rewrite(value):
            if isinstance(value, list):
                return [rewrite(v) for v in value]
            if not isinstance(value, dict):
                return value
            return {k: '#/components/schemas/' + v.split('#/$defs/')[1] if k == '$ref' else rewrite(v)
                    for k, v in value.items()}

        for profile in ('identity', 'sources', 'ingestion'):
            app = self.app(profile=profile)
            doc = self.request(app, path='/api/v2/openapi.json', method='GET')[2]
            app.state.auth.calls.clear()
            if profile != 'ingestion':
                self.assertNotIn(RAW, doc['paths'])
                self.refusal(self.request(app), 404, 'not_found')
                self.assertEqual(app.state.auth.calls, [])
                continue
            operation = doc['paths'][RAW]['put']
            self.assertEqual(operation['requestBody'], {'required': True, 'content': {
                'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}}})
            self.assertEqual(operation['responses']['202']['content']['application/json']['schema'],
                             {'$ref': '#/components/schemas/SetResult'})
            wire = json.loads((ROOT / 'docs/specs/imp-007-r7/wire-contracts.json').read_text())
            self.assertEqual(doc['components']['schemas']['SetResult'], rewrite(wire['$defs']['SetResult']))
            for method in ('POST', 'GET', 'DELETE'):
                result = self.request(app, method=method)
                self.refusal(result, 405, 'method_not_allowed')
                self.assertIn((b'allow', b'PUT'), result[1])
            self.assertEqual(app.state.auth.calls, [])

    def test_ac_02_04_06_07_success(self):
        """AC-IMP-007U-02, AC-IMP-007U-04, AC-IMP-007U-06, AC-IMP-007U-07."""
        with self.worker(upload_ack) as (settings, seen):
            app = self.app(settings)
            from starlette.requests import Request
            with (patch.object(Request, 'body', side_effect=AssertionError('body')),
                  patch.object(Request, 'form', side_effect=AssertionError('form')),
                  patch.object(Request, 'stream', side_effect=AssertionError('stream'))):
                status, _, value, reads = self.request(app, chunks=[chunk(MARKER)])
            self.assertEqual((status, value, reads), (202, SET, 1))
            self.assertEqual(len(seen), 1)
            meta, context, raw = seen[0]
            self.assertEqual(raw, MARKER)
            self.assertEqual(context, app.state.auth.context)
            self.assertRegex(meta['handoff_token'], '^[0-9a-f]{64}$')
            token_digest = hashlib.sha256(bytes.fromhex(meta['handoff_token'])).hexdigest()
            self.assertNotIn('context_unpadded_base64', meta)
            ids = {'set_id': ID, 'member_id': MEMBER}
            calls = app.state.auth.calls
            self.assertEqual(calls, [('resolve', 'x' * 43), ('read_set_v1', {'set_id': ID}),
                                    ('reserve_member_v1', ids | {'action': 'reserve', 'expected_set_revision': '1'}),
                                    ('reserve_member_v1', ids | {'action': 'bind', 'fence': '1',
                                     'raw_sha256': hashlib.sha256(MARKER).hexdigest(), 'raw_bytes': len(MARKER),
                                     'handoff_token_digest': token_digest}), ('read_set_v1', {'set_id': ID})])
            from kurafolio.persistence.ingestion_schema import GATEWAY
            self.assertTrue(all(name in GATEWAY for name, _ in calls[1:]))

    def test_ac_02_no_direct_writes(self):
        """AC-IMP-007U-02: upload code does not write tables directly."""
        for name in ('web_v2/api.py', 'web_v2/handoff.py', 'persistence/ingestion_store.py'):
            source = (ROOT / 'src/kurafolio' / name).read_text()
            for forbidden in ('INSERT ', 'UPDATE ', 'DELETE ', 'TRUNCATE '):
                self.assertNotIn(forbidden, source)

    def test_ac_03_05_auth_and_reservation_precede_receive(self):
        """AC-IMP-007U-03, AC-IMP-007U-05, AC-IMP-007U-06."""
        from kurafolio.web_v2.auth import RequestError
        settings = self.settings(32801)
        for removed, replacement, status, code in (
            (b'cookie', None, 401, 'authentication_required'),
            (b'origin', b'http://other.test', 403, 'origin_rejected'),
            (b'x-csrf-token', None, 403, 'csrf_rejected'),
        ):
            with self.subTest(code=code):
                headers = [(k, v) for k, v in self.headers() if k != removed]
                if replacement is not None:
                    headers.append((removed, replacement))
                app = self.app(settings)
                self.refusal(self.request(app, headers=headers), status, code)
                expected = {'origin_rejected': [], 'authentication_required': [('resolve', None)],
                            'csrf_rejected': [('resolve', 'x' * 43)]}
                self.assertEqual(app.state.auth.calls, expected[code])
        app = self.app()
        self.refusal(self.request(app), 503, 'import_runner_unavailable')
        self.assertEqual(app.state.auth.calls, [('resolve', 'x' * 43)])
        for phase, status, code in (
            ('read_set_v1', 404, 'not_found'), ('reserve', 429, 'import_busy'),
            ('reserve', 409, 'import_stale'), ('reserve', 409, 'import_expired'),
            ('reserve', 409, 'import_conflict'),
        ):
            with self.subTest(code=code):
                app = self.app(settings)
                app.state.auth.failures[phase] = RequestError(code, status)
                self.refusal(self.request(app), status, code)
                self.assertEqual([name for name, _ in app.state.auth.calls],
                                 ['resolve', 'read_set_v1'] + (['reserve_member_v1'] if phase == 'reserve' else []))
        app = self.app(settings)
        self.refusal(self.request(app, query=b'revision=1'), 422, 'invalid_input')
        self.refusal(self.request(app, path=RAW.format(set='invalid', member=MEMBER)), 422, 'invalid_input')

    def test_ac_04_header_bounds_and_encodings(self):
        """AC-IMP-007U-04, AC-IMP-007U-05, AC-IMP-007U-06."""
        app = self.app()
        for remove, additions, status, code in (
            (b'content-length', [(b'content-length', b'10485761')], 413, 'import_limit'),
            (b'content-length', [], 411, 'length_required'),
            (b'content-length', [(b'content-length', b'0')], 400, 'invalid_length'),
            (b'content-length', [(b'content-length', b'01')], 400, 'invalid_length'),
            (None, [(b'content-length', b'1')], 400, 'invalid_length'),
            (None, [(b'transfer-encoding', b'chunked')], 400, 'invalid_length'),
            (None, [(b'content-encoding', b'gzip')], 415, 'unsupported_media_type'),
            (None, [(b'expect', b'100-continue')], 415, 'unsupported_media_type'),
            (None, [(b'content-type', b'application/octet-stream')], 415, 'unsupported_media_type'),
            (b'content-type', [(b'content-type', b'multipart/form-data; boundary=x')], 415, 'unsupported_media_type'),
            (b'content-type', [], 415, 'unsupported_media_type'),
        ):
            with self.subTest(additions=additions, remove=remove):
                headers = [(k, v) for k, v in self.headers() if k != remove] + additions
                self.refusal(self.request(app, headers=headers), status, code)
                self.assertEqual(app.state.auth.calls, [])

    def test_ac_04_short_long_disconnected_and_timed_out_bodies(self):
        """AC-IMP-007U-04, AC-IMP-007U-06."""
        from kurafolio.web_v2 import api, handoff
        self.assertEqual((api.UPLOAD_TOTAL_SECONDS, api.UPLOAD_IDLE_SECONDS,
                          handoff.TOTAL_SECONDS, handoff.MAX_RESPONSE), (30.0, 5.0, 20.0, 16384))
        for chunks, total, idle, status, code, reads in (
            ([chunk(b'x')], 30.0, 5.0, 400, 'invalid_length', 1),
            ([chunk(MARKER + b'x')], 30.0, 5.0, 400, 'invalid_length', 1),
            ([(0, {'type': 'http.disconnect'})], 30.0, 5.0, 400, 'invalid_length', 1),
            ([chunk(b'x', True), chunk(b'y', True, 0.5)], 30.0, 0.2, 408, 'request_timeout', 2),
            ([chunk(b'x', True, 0.1)] * 10, 0.5, 5.0, 408, 'request_timeout', None),
        ):
            with self.subTest(code=code, total=total, idle=idle):
                app = self.app(self.settings(32801))
                with patch.multiple(api, UPLOAD_TOTAL_SECONDS=total, UPLOAD_IDLE_SECONDS=idle):
                    result = self.request(app, chunks=chunks)
                self.refusal(result, status, code, reads=reads if reads is not None else result[3])
                self.assertGreater(result[3], 0)
                self.assertEqual([name for name, _ in app.state.auth.calls],
                                 ['resolve', 'read_set_v1', 'reserve_member_v1'])

    def test_ac_06_bind_data_does_not_escape_on_validation_failure(self):
        """AC-IMP-007U-06: malformed private bind evidence is never forwarded."""
        for changes in ({'context_unpadded_base64': 'a='}, {'context_unpadded_base64': 'a'},
                        {'context_sha256': '0' * 64}, {'fence': '2'}, {'extra': MARKER.decode()}):
            with patch('kurafolio.web_v2.handoff.post_handoff') as handoff:
                app = self.app(self.settings(32801))
                app.state.auth.bind_changes = changes
                self.refusal(self.request(app, chunks=[chunk(MARKER)]), 500, 'internal_error', reads=1)
                handoff.assert_not_called()

    def test_ac_07_failed_read_after_handoff_does_not_resend(self):
        """AC-IMP-007U-06, AC-IMP-007U-07."""
        from kurafolio.web_v2.auth import RequestError
        with self.worker(upload_ack) as (settings, seen):
            app = self.app(settings)
            call = app.state.auth.call

            def fail_final_read(name, principal, payload, *, deadline):
                if name == 'read_set_v1' and seen:
                    raise RequestError('instance_not_ready', 503)
                return call(name, principal, payload, deadline=deadline)

            with patch.object(app.state.auth, 'call', side_effect=fail_final_read):
                self.refusal(self.request(app, chunks=[chunk(MARKER)]), 503, 'instance_not_ready', reads=1)
            self.assertEqual(len(seen), 1)

    def test_ac_07_worker_acknowledgements_and_refusals(self):
        """AC-IMP-007U-06, AC-IMP-007U-07."""
        def refuse(code):
            if code == 'internal_error':
                raise RuntimeError(MARKER.decode())
            raise IngestionError(code)

        success = dict.fromkeys(('owned', 'already_owned', 'stage_already_admitted'), (202, None))
        cases = success | {'reupload_required': (409, 'import_reupload_required'),
                           'wrong_fence': (503, 'import_runner_unavailable'),
                           'wrong_job': (503, 'import_runner_unavailable'),
                           'wrong_member': (503, 'import_runner_unavailable')}
        passed = ('import_reupload_required', 'import_expired', 'import_stale', 'session_changed', 'credentials_changed')
        worker_only = ('import_busy', 'import_invalid', 'source_unavailable', 'lease_margin',
                       'import_runner_unavailable', 'authentication_required', 'not_found', 'internal_error')
        cases.update({code: (409, code) for code in passed})
        cases.update({code: (503, 'import_runner_unavailable') for code in worker_only})
        current = None

        def handle(meta):
            if current in passed + worker_only:
                refuse(current)
            if current == 'wrong_fence':
                return upload_ack(meta, fence='2')
            if current == 'wrong_job':
                return upload_ack(meta, job_id=ID)
            if current == 'wrong_member':
                return upload_ack(meta, member_id=ID)
            return upload_ack(meta, current)

        with self.worker(handle) as (settings, seen):
            for current, (status, code) in cases.items():
                with self.subTest(reply=current):
                    before = len(seen)
                    result = self.request(self.app(settings), chunks=[chunk(MARKER)])
                    if code is None:
                        self.assertEqual((result[0], result[2], result[3]), (202, SET, 1))
                    else:
                        self.refusal(result, status, code, reads=1)
                        self.assertFalse(any(key == b'set-cookie' for key, _ in result[1]))
                    self.assertEqual(len(seen), before + 1)

    @contextlib.contextmanager
    def raw_worker(self, respond):
        ca, cert, key, _ = self.peers['worker']
        tls = PeerTLS(ca, cert, key, self.peers['api'][3], INSTANCE, 'api')
        context = tls.context(server=True)
        errors = []
        with socket.socket() as listener:
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(3)

            def serve():
                try:
                    sock, _ = listener.accept()
                    with sock:
                        sock.settimeout(3)
                        with context.wrap_socket(sock, server_side=True) as conn:
                            tls.verify_peer(conn)
                            with conn.makefile('rb') as request:
                                line = request.readline()
                                fields = {}
                                while (header := request.readline()) not in {b'\r\n', b''}:
                                    key, value = header.split(b':', 1)
                                    fields[key.lower()] = value.strip()
                                self.assertEqual(line, b'POST /internal/v1/handoffs HTTP/1.1\r\n')
                                self.assertEqual(set(fields), {b'host', b'content-type', b'content-length'})
                                self.assertEqual(fields[b'host'], self.peers['worker'][3].encode())
                                self.assertEqual(fields[b'content-type'], b'application/octet-stream')
                                meta, _, _ = unpack_input(request.read(int(fields[b'content-length'])),
                                                          schema='Handoff')
                                self.secrets.add(meta['handoff_token'].encode())
                                conn.sendall(respond(meta))
                except Exception as error:
                    errors.append(error)

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                yield self.settings(listener.getsockname()[1])
            finally:
                thread.join(4)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])

    def test_ac_07_malformed_and_unmapped_worker_responses(self):
        """AC-IMP-007U-06, AC-IMP-007U-07."""
        def response(status, body, lengths=None):
            header = f'HTTP/1.1 {status} Synthetic\r\n'.encode()
            for length in [len(body)] if lengths is None else lengths:
                header += f'Content-Length: {length}\r\n'.encode()
            return header + b'\r\n' + body

        cases = [
            (200, lambda m: json.dumps(upload_ack(m)).encode(), None),
            (202, b'{}', None), (503, b'{"code":"import_stale"}', None),
            (409, b'{"code":"import_stale","extra":1}', None),
            (409, b'{"code":"import_stale","code":"import_stale"}', None),
            (409, MARKER, None), (409, b'x' * 16385, None), (409, b'{}', []),
            (409, b'{}', [1]), (409, b'{}', [3]), (409, b'{}', [2, 2]),
        ]
        cases += [(status, b'{"code":"import_stale"}', None)
                  for status in (400, 401, 404, 405, 408, 411, 413, 422, 429, 500)]
        for status, body, lengths in cases:
            with self.subTest(status=status, lengths=lengths, size=None if callable(body) else len(body)):
                with self.raw_worker(lambda m: response(status, body(m) if callable(body) else body, lengths)) as settings:
                    self.refusal(self.request(self.app(settings), chunks=[chunk(MARKER)]),
                                 503, 'import_runner_unavailable', reads=1)

    def test_ac_07_connection_peer_and_timeout_failures(self):
        """AC-IMP-007U-06, AC-IMP-007U-07."""
        from kurafolio.web_v2 import handoff

        with socket.socket() as sock:
            sock.bind(('127.0.0.1', 0))
            self.refusal(self.request(self.app(self.settings(sock.getsockname()[1])), chunks=[chunk(MARKER)]),
                         503, 'import_runner_unavailable', reads=1)
        with self.worker(upload_ack, role='intruder') as (settings, seen):
            self.refusal(self.request(self.app(settings), chunks=[chunk(MARKER)]),
                         503, 'import_runner_unavailable', reads=1)
            self.assertEqual(seen, [])
        with self.raw_worker(lambda _: b'') as settings:
            self.refusal(self.request(self.app(settings), chunks=[chunk(MARKER)]),
                         503, 'import_runner_unavailable', reads=1)

        def slow(meta):
            time.sleep(0.65)
            return upload_ack(meta)

        with self.worker(slow) as (settings, seen), patch.object(handoff, 'TOTAL_SECONDS', 0.5):
            self.refusal(self.request(self.app(settings), chunks=[chunk(MARKER)]),
                         503, 'import_runner_unavailable', reads=1)
            self.assertEqual(len(seen), 1)

    @contextlib.contextmanager
    def paced_worker(self, pace, respond):
        from kurafolio.ingestion import codec
        from kurafolio.web_v2 import handoff

        ca, cert, key, _ = self.peers['worker']
        tls = PeerTLS(ca, cert, key, self.peers['api'][3], INSTANCE, 'api')
        context = tls.context(server=True)
        # Unread TLS session tickets can turn a client close into a reset.
        context.num_tickets = 0
        seen = {}
        errors = []
        create_connection = handoff.socket.create_connection

        def small_send_buffer(*args, **kwargs):
            sock = create_connection(*args, **kwargs)
            try:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_SNDBUF, 8192)
            except OSError:
                sock.close()
                raise
            return sock

        with socket.socket() as listener:
            listener.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 8192)
            listener.bind(('127.0.0.1', 0))
            listener.listen(1)
            listener.settimeout(5)

            def serve():
                try:
                    sock, _ = listener.accept()
                    with sock:
                        sock.settimeout(5)
                        with context.wrap_socket(sock, server_side=True) as conn:
                            tls.verify_peer(conn)
                            with conn.makefile('rb', buffering=0) as request:
                                line = request.readline()
                                fields = {}
                                while (header := request.readline()) not in {b'\r\n', b''}:
                                    key, value = header.split(b':', 1)
                                    fields[key.lower()] = value.strip()
                            self.assertEqual(line, b'POST /internal/v1/handoffs HTTP/1.1\r\n')
                            self.assertEqual(set(fields), {b'host', b'content-type', b'content-length'})
                            self.assertEqual(fields[b'host'], self.peers['worker'][3].encode())
                            self.assertEqual(fields[b'content-type'], b'application/octet-stream')
                            length = int(fields[b'content-length'])
                            seen['declared'] = length
                            frame = pace(conn, length, seen)
                            if len(frame) == length:
                                meta, _, _ = unpack_input(frame, schema='Handoff')
                                self.secrets.add(meta['handoff_token'].encode())
                                if respond is not None:
                                    body = codec.encode(respond(meta))
                                    head = f'HTTP/1.1 202 Accepted\r\nContent-Length: {len(body)}\r\n\r\n'
                                    conn.sendall(head.encode('ascii') + body)
                except Exception as error:
                    errors.append(error)

            thread = threading.Thread(target=serve, daemon=True)
            thread.start()
            try:
                with patch.object(handoff.socket, 'create_connection', small_send_buffer):
                    yield self.settings(listener.getsockname()[1]), seen
            finally:
                thread.join(8)
                self.assertFalse(thread.is_alive())
                self.assertEqual(errors, [])

    def test_ac_imp_112_01_slow_reader_gets_whole_frame(self):
        """AC-IMP-112-01: a progressing send can outlast the idle limit."""
        from kurafolio.web_v2 import handoff

        def pace(conn, length, seen):
            start = time.monotonic()
            frame = bytearray()
            try:
                while len(frame) < length:
                    # TLS may return fewer bytes than requested. Pace by bytes read.
                    count = min(16384 - len(frame) % 16384, length - len(frame))
                    if not (part := conn.recv(count)):
                        break
                    frame.extend(part)
                    if len(frame) % 16384 == 0 and len(frame) < length:
                        time.sleep(0.01)
            except (ConnectionError, ssl.SSLError):
                pass
            seen.update(received=len(frame), read_seconds=time.monotonic() - start)
            return bytes(frame)

        body = MARKER * 128
        with (self.paced_worker(pace, upload_ack) as (settings, seen),
              patch.multiple(handoff, IDLE_SECONDS=0.2, TOTAL_SECONDS=2.0)):
            app = self.app(settings)
            start = time.monotonic()
            status, _, value, reads = self.request(app, headers=self.headers(len(body)), chunks=[chunk(body)])
            elapsed = time.monotonic() - start
        self.assertEqual((status, value, reads), (202, SET, 1), f'Route took {elapsed:.3f} s')
        self.assertEqual(seen['received'], seen['declared'])
        self.assertGreater(seen['read_seconds'], 0.2)
        self.assertLess(seen['read_seconds'], 2.0)

    def test_ac_imp_112_02_stalled_reader_closes_with_short_frame(self):
        """AC-IMP-112-02: a stalled send fails before the total budget and closes."""
        from kurafolio.web_v2 import handoff

        def pace(conn, length, seen):
            start = time.monotonic()
            frame = bytearray()
            try:
                while len(frame) < length:
                    stop = 65536 if len(frame) < 65536 else length
                    if not (part := conn.recv(min(65536, stop - len(frame)))):
                        break
                    frame.extend(part)
                    if len(frame) == 65536:
                        time.sleep(0.6)
            except (ConnectionError, ssl.SSLError):
                pass
            seen.update(received=len(frame), read_seconds=time.monotonic() - start)
            return bytes(frame)

        body = MARKER * 128
        with (self.paced_worker(pace, None) as (settings, seen),
              patch.multiple(handoff, IDLE_SECONDS=0.2, TOTAL_SECONDS=2.0)):
            app = self.app(settings)
            start = time.monotonic()
            result = self.request(app, headers=self.headers(len(body)), chunks=[chunk(body)])
            elapsed = time.monotonic() - start
        self.refusal(result, 503, 'import_runner_unavailable', reads=1)
        self.assertLess(seen['received'], seen['declared'])
        self.assertLess(elapsed, 1.5)

    def test_ac_imp_112_03_slow_reader_past_budget(self):
        """AC-IMP-112-03: a progressing send still stops at the total budget."""
        from kurafolio.web_v2 import handoff

        def pace(conn, length, seen):
            start = time.monotonic()
            frame = bytearray()
            try:
                while len(frame) < length:
                    count = min(16384 - len(frame) % 16384, length - len(frame))
                    if not (part := conn.recv(count)):
                        break
                    frame.extend(part)
                    if len(frame) % 16384 == 0 and len(frame) < length:
                        time.sleep(0.01)
            except (ConnectionError, ssl.SSLError):
                pass
            seen.update(received=len(frame), read_seconds=time.monotonic() - start)
            return bytes(frame)

        body = MARKER * 1024
        with (self.paced_worker(pace, upload_ack) as (settings, seen),
              patch.multiple(handoff, IDLE_SECONDS=0.2, TOTAL_SECONDS=2.0)):
            app = self.app(settings)
            start = time.monotonic()
            result = self.request(app, headers=self.headers(len(body)), chunks=[chunk(body)])
            elapsed = time.monotonic() - start
        self.refusal(result, 503, 'import_runner_unavailable', reads=1)
        self.assertLess(seen['received'], seen['declared'])
        self.assertGreaterEqual(elapsed, 1.9)
        self.assertLess(elapsed, 3.0)

    def test_ac_imp_112_04_slow_answer_within_and_past_budget(self):
        """AC-IMP-112-04: the worker's answer uses the remaining total budget."""
        from kurafolio.web_v2 import handoff

        for delay in (0.5, 2.5):
            with self.subTest(delay=delay):
                def slow(meta):
                    time.sleep(delay)
                    return upload_ack(meta)

                with (self.worker(slow) as (settings, seen),
                      patch.multiple(handoff, IDLE_SECONDS=0.2, TOTAL_SECONDS=2.0)):
                    app = self.app(settings)
                    start = time.monotonic()
                    result = self.request(app, chunks=[chunk(MARKER)])
                    elapsed = time.monotonic() - start
                    self.assertEqual(len(seen), 1)
                    if delay == 0.5:
                        self.assertEqual((result[0], result[2], result[3]), (202, SET, 1))
                    else:
                        self.refusal(result, 503, 'import_runner_unavailable', reads=1)
                        self.assertLess(elapsed, 2.4)

    def test_ac_imp_112_05_handoff_limits(self):
        """AC-IMP-112-05: pin the handoff time, response and send chunk limits."""
        from kurafolio.web_v2 import handoff

        self.assertEqual((handoff.CONNECT_SECONDS, handoff.IDLE_SECONDS, handoff.TOTAL_SECONDS,
                          handoff.MAX_RESPONSE, handoff.CHUNK_BYTES), (5.0, 5.0, 20.0, 16384, 65536))
