"""IMP-007G HTTP acceptance: A07-18, A07-28 and A07-36."""
import asyncio
from dataclasses import replace
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
import uuid

from contextlib import contextmanager
from test_imp007g_pg import Imp007gBase, ORACLE
from test_imp007g_support import ROOT
from kurafolio.web_v2.api import create_app
from kurafolio.web_v2.config import HandoffSettings
from kurafolio.ingestion.handoff_server import HandoffServer
from kurafolio.ingestion.runner_client import PeerTLS
from kurafolio.persistence.context import execute
from test_ingestion_worker import INSTANCE, make_peers
from test_web_v2_import_upload import RAW, chunk, raw_asgi, upload_ack


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion HTTP acceptance')
class Imp007gHttpTests(Imp007gBase):
    def _ready(self):
        set_result = self.create_set()
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'])
        return set_result, review, plan

    @contextmanager
    def handoff_app(self, handler=None):
        from dataclasses import replace
        directory = tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-')
        try:
            peers = make_peers(directory.name, ('api', 'worker'))
            ca, cert, key, dns = peers['worker']
            tls = PeerTLS(ca, cert, key, peers['api'][3], INSTANCE, 'api')
            seen = []

            def accept(meta, context, raw):
                seen.append((meta, context, raw))
                return (handler or upload_ack)(meta)
            server = HandoffServer(tls, '127.0.0.1', 0, accept)
            try:
                _, port = server.start()
                ca, cert, key, _ = peers['api']
                settings = HandoffSettings(f'https://127.0.0.1:{port}', dns, INSTANCE, ca, cert, key)
                app = create_app(replace(self.settings, handoff=settings))
                self.addCleanup(app.state.auth.close)
                yield app, seen
            finally:
                server.stop()
        finally:
            directory.cleanup()

    def upload_headers(self, app, *, length=None, token=None, extra=()):
        token = token or self.client.cookies.get(self.settings.cookie_name)
        headers = [(b'host', b'localhost'), (b'origin', b'http://localhost'),
                   (b'cookie', f'{self.settings.cookie_name}={token}'.encode()),
                   (b'x-csrf-token', app.state.auth.csrf(token).encode()),
                   (b'content-type', b'application/octet-stream')]
        if length is not None:
            headers.append((b'content-length', str(length).encode()))
        return headers + list(extra)

    def observe_native_upload(self, family, raw):
        """Drive the real upload route and in-process worker for a native member."""
        from types import SimpleNamespace
        from test_postgres_worker import _Inline
        from test_ingestion_worker import FakeLauncher
        from kurafolio.ingestion.worker import ImportWorker
        from kurafolio.data_sources.contract_v1 import primitive
        self.provision(family)
        result = self.create_set()
        path = RAW.format(set=result['id'], member=result['members'][0]['id'])

        def handler(meta, context, raw_body):
            launcher = FakeLauncher(meta)
            worker = ImportWorker(
                SimpleNamespace(realm_digest=meta['realm_digest'], journal_directory=self.journal,
                                credential_epoch='1', instance_id=INSTANCE),
                sql=self.worker_sql(), launcher=launcher, profiles=[self.profile],
                descriptors=[(self.installation, primitive(self.descriptor))])
            worker._executor = _Inline()
            ack = worker.handoff(meta, context, raw_body)
            worker._executor.run()
            return ack

        with self.handoff_app(handler) as (app, seen):
            headers = self.upload_headers(app, length=len(raw))
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers, chunks=[chunk(raw)]))
        with self.owner_db.engine.begin() as conn:
            state, code = execute(conn, """SELECT state,error_code FROM wl_ingestion.members
                WHERE set_id=:s""", s=result['id']).one()
        return status, state, code, len(seen)

    @unittest.expectedFailure
    def test_a07_01_native_upload_branch_imp_125(self):
        """A07-01; AC-IMP-007G-01; IMP-125 (IMP-007Z): native upload must book."""
        status, state, code, seen = self.observe_native_upload('native', ORACLE['trade.csv'].encode())
        self.assertEqual((202, 1), (status, seen))
        self.assertEqual(('admitted', None), (state, code),
                         f'observed state={state} code={code}')

    @unittest.expectedFailure
    def test_a07_06_upload_branches_imp_125(self):
        """A07-06; AC-IMP-007G-01; IMP-125 (IMP-007Z): C1-C4 upload branches must book."""
        from test_imp007g_support import materialize
        for branch in ('C1', 'C2', 'C3', 'C4'):
            with self.subTest(branch=branch):
                row, = materialize('A07-06', branch)
                status, state, code, seen = self.observe_native_upload('snapshot', row['raw'])
                self.assertEqual((202, 1), (status, seen), f'{branch} status={status} seen={seen}')
                self.assertEqual(('admitted', None), (state, code),
                                 f'{branch} observed state={state} code={code}')

    @unittest.expectedFailure
    def test_a07_07_upload_branches_imp_125(self):
        """A07-07; AC-IMP-007G-01; IMP-125 (IMP-007Z): V1-V5 upload branches must book."""
        from test_imp007g_support import materialize
        for variant in ('V1', 'V2', 'V3', 'V4', 'V5'):
            with self.subTest(variant=variant):
                first, _ = materialize('A07-07', variant)
                status, state, code, seen = self.observe_native_upload('snapshot', first['raw'])
                self.assertEqual((202, 1), (status, seen), f'{variant} status={status} seen={seen}')
                self.assertEqual(('admitted', None), (state, code),
                                 f'{variant} observed state={state} code={code}')

    def test_a07_18_credential_disable_denies_without_private_body(self):
        """A07-18; AC-IMP-007G-01, AC-IMP-007G-06: live guard denies after credential change."""
        self.provision('parser2')
        set_result, review, plan = self._ready()
        token = self.client.cookies.get(self.settings.cookie_name)
        with self.owner_db.engine.begin() as conn:
            from kurafolio.persistence.context import execute
            execute(conn, """UPDATE wl_identity.users SET credential_version=credential_version+1
                WHERE username_key='syntheticadmin'""")
        before = self.counts()
        response = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': 'a' * 64})
        self.assertIn(response.status_code, (401, 409))
        body = response.json()
        self.assertEqual({'error'}, set(body))
        self.assertIn(body['error']['code'], ('credentials_changed', 'session_changed',
                                              'authentication_required'))
        self.assertNotIn('700.00', response.text)
        self.assertNotIn(token, response.text)
        self.assertEqual(before, self.counts())

    def test_a07_28_upload_framing_thresholds(self):
        """A07-28; AC-IMP-007G-01, AC-IMP-007G-06: raw framing statuses at the boundaries."""
        self.provision('parser2')
        result = self.create_set()
        path = RAW.format(set=result['id'], member=result['members'][0]['id'])
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as directory:
            peers = make_peers(directory, ('api', 'worker'))
            ca, cert, key, dns = peers['api']
            handoff = HandoffSettings('https://127.0.0.1:1', dns, INSTANCE, ca, cert, key)
            settings = replace(self.settings, handoff=handoff)
            app = create_app(settings)
            self.addCleanup(app.state.auth.close)
            base_headers = self.upload_headers(app)
            # Missing Content-Length is 411.
            status, _, body, _ = asyncio.run(raw_asgi(app, path, base_headers,
                                                      chunks=[chunk(b'x', more=True)]))
            self.assertEqual(411, status, body)
            # A duplicate/conflicting framing header is rejected as bad framing.
            headers = base_headers + [(b'content-length', b'1'), (b'transfer-encoding', b'chunked')]
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers, chunks=[chunk(b'x')]))
            self.assertEqual(400, status, body)
            # Unsupported encoding is 415.
            headers = base_headers + [(b'content-length', b'1'), (b'content-encoding', b'gzip')]
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers, chunks=[chunk(b'x')]))
            self.assertEqual(415, status, body)
            # Oversize raw limit is 413 at +1 and never decoded.
            headers = base_headers + [(b'content-length', b'10485761')]
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers,
                                                      chunks=[chunk(b'x' * 10485761)]))
            self.assertEqual(413, status, body)
            # Short body is 400.
            headers = base_headers + [(b'content-length', b'5')]
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers, chunks=[chunk(b'12')]))
            self.assertEqual(400, status, body)
        # Deadline without a byte is 408.
        timeout_set = self.create_set()
        timeout_path = RAW.format(set=timeout_set['id'], member=timeout_set['members'][0]['id'])
        self.admin_replica_updates([
            ('UPDATE wl_ingestion.quotas SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ()),
            ('UPDATE wl_ingestion.instance_budgets SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ())])
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as directory:
            peers = make_peers(directory, ('api', 'worker'))
            ca, cert, key, dns = peers['api']
            handoff = HandoffSettings('https://127.0.0.1:1', dns, INSTANCE, ca, cert, key)
            app = create_app(replace(self.settings, handoff=handoff))
            self.addCleanup(app.state.auth.close)
            headers = self.upload_headers(app, length=5)
            status, _, body, _ = asyncio.run(raw_asgi(
                app, timeout_path, headers,
                chunks=[chunk(b'12', True), (5.2, {'type': 'http.request', 'body': b'345', 'more_body': False})]))
            self.assertEqual(408, status, body)
        # Below and at the raw limit reach the worker once; chunked streaming works.
        ok_set = self.create_set()
        ok_path = RAW.format(set=ok_set['id'], member=ok_set['members'][0]['id'])
        self.admin_replica_updates([
            ('UPDATE wl_ingestion.quotas SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ()),
            ('UPDATE wl_ingestion.instance_budgets SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ())])
        with self.handoff_app() as (app, seen):
            headers = self.upload_headers(app, length=3)
            status, _, body, _ = asyncio.run(raw_asgi(app, ok_path, headers, chunks=[chunk(b'abc')]))
            self.assertEqual(202, status, body)
            self.assertEqual(1, len(seen))
        # Exact raw limit 10 MiB in a fresh instance is accepted as two streamed chunks.
        self.provision('parser2')
        limit_set = self.create_set()
        limit_path = RAW.format(set=limit_set['id'], member=limit_set['members'][0]['id'])
        with self.handoff_app() as (app, seen):
            body_limit = b'v' * 10485760
            headers = self.upload_headers(app, length=len(body_limit))
            status, _, body, _ = asyncio.run(raw_asgi(
                app, limit_path, headers,
                chunks=[(0, {'type': 'http.request', 'body': body_limit[:5000000], 'more_body': True}),
                        (0, {'type': 'http.request', 'body': body_limit[5000000:], 'more_body': False})]))
            self.assertEqual(202, status, body)
            self.assertEqual(10485760, len(seen[-1][2]))
        # Over-limit output is refused before decoding.
        from kurafolio.ingestion.contracts import IngestionError
        from kurafolio.ingestion.runner_client import MAX_CHILD_HEADER, MAX_MINIMAL, unpack_result
        oversized = b'x' * (4 + MAX_CHILD_HEADER + MAX_MINIMAL + 1)
        with self.assertRaises(IngestionError) as caught:
            unpack_result(oversized, {}, child=True)
        self.assertEqual('import_limit', caught.exception.code)

    def test_a07_27_guessed_handles_and_paths_do_not_leak(self):
        """A07-27; AC-IMP-007G-01, AC-IMP-007G-06: guessed handles/paths reveal nothing."""
        self.provision('parser2')
        result = self.create_set()
        before = self.counts()
        guessed_set, guessed_member = str(uuid.uuid4()), str(uuid.uuid4())
        with self.handoff_app() as (app, seen):
            for set_id, member_id in ((guessed_set, guessed_member),
                                      (result['id'], guessed_member)):
                path = RAW.format(set=set_id, member=member_id)
                headers = self.upload_headers(app, length=1)
                status, _, body, reads = asyncio.run(raw_asgi(app, path, headers, chunks=None))
                self.assertEqual(404, status, body)
                self.assertEqual('not_found', body['error']['code'])
                self.assertEqual(0, reads)
                self.assertNotIn(guessed_set, json.dumps(body))
                self.assertNotIn('/etc/passwd', json.dumps(body))
            self.assertEqual([], seen)
        # Unknown fields and path-like aliases are closed input errors.
        bad = dict(self.create_body)
        bad['unknown'] = '/etc/passwd'
        response = self.client.post('/api/v2/import-sets', headers=self.headers, json=bad)
        self.assertEqual(422, response.status_code)
        self.assertNotIn('/etc/passwd', response.text)
        realm = self.client.get('/api/v2/sources').json()['realm']
        evil = self.client.post('/api/v2/source-connections', headers=self.headers, json={
            'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
            'plugin_id': self.plugin_id, 'capability': 'FILE_IMPORT',
            'installation_id': self.installation, 'display_label': 'Synthetic',
            'parser_source_alias': '../../etc/passwd'})
        self.assertIn(evil.status_code, (409, 422), evil.text)
        self.assertNotIn('/etc/passwd', evil.text)
        # Symlink path in a filename-style field is never read or reflected.
        symlink = Path(self.path) / 'synthetic-link'
        try:
            symlink.symlink_to('/etc/hostname')
        except OSError:
            symlink = None
        if symlink is not None:
            denied = self.client.post('/api/v2/source-connections', headers=self.headers, json={
                'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
                'plugin_id': self.plugin_id, 'capability': 'FILE_IMPORT',
                'installation_id': self.installation, 'display_label': str(symlink),
                'parser_source_alias': None})
            self.assertIn(denied.status_code, (201, 422))
            self.assertNotIn('/etc/hostname', denied.text)
        self.assertEqual(before, self.counts())

    def test_a07_36_two_api_processes_share_quotas(self):
        """A07-36; AC-IMP-007G-01, AC-IMP-007G-06: two API processes share user/instance limits."""
        import concurrent.futures
        import http.client
        import subprocess
        import sys
        import time
        from kurafolio.data_sources.contract_v1 import canonical, primitive
        from kurafolio.web_v2.config import private_bytes
        self.provision('parser2')
        files = self.path / ('serve-' + uuid.uuid4().hex[:8])
        files.mkdir(mode=0o700)
        identity_file = files / 'identity.conninfo'
        runtime_file = files / 'runtime.conninfo'
        catalog_file = files / 'catalog.json'
        for path, value in ((identity_file, self.conninfo('identity', self.dbname).encode()),
                            (runtime_file, self.conninfo('runtime', self.dbname).encode()),
                            (catalog_file, canonical(primitive(self.catalog)))):
            descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(descriptor, 'wb') as stream:
                stream.write(value)
        ports = (self.port_base + 1, self.port_base + 2)
        processes = []
        env = {**os.environ, 'PYTHONPATH': 'src'}
        try:
            for port in ports:
                process = subprocess.Popen(
                    [sys.executable, '-m', 'kurafolio.web_v2', 'serve',
                     '--identity-file', str(identity_file), '--financial-file', str(runtime_file),
                     '--key-file', str(self.key_path), '--origin', f'http://127.0.0.1:{port}',
                     '--host', '127.0.0.1', '--port', str(port), '--schema-profile', 'ingestion',
                     '--source-catalog-file', str(catalog_file),
                     '--worker-role', self.roles['worker']],
                    cwd=str(ROOT), env=env, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE)
                processes.append(process)
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    if process.poll() is not None:
                        raise AssertionError('API process exited: ' + process.stderr.read().decode()[:400])
                    try:
                        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=1)
                        conn.request('GET', '/healthz')
                        if conn.getresponse().status == 200:
                            conn.close()
                            break
                        conn.close()
                    except OSError:
                        time.sleep(.1)
                else:
                    raise AssertionError('API process did not become ready')

            def call(port, method, path, body=None, headers=None):
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=20)
                conn.request(method, path, body=json.dumps(body) if body is not None else None,
                             headers=headers or {})
                response = conn.getresponse()
                data = response.read()
                result = response.status, {k.lower(): v for k, v in response.getheaders()}, data
                conn.close()
                return result

            sessions = []
            for port in ports:
                origin = f'http://127.0.0.1:{port}'
                status, headers, data = call(port, 'GET', '/api/v2/auth/csrf',
                                             headers={'Origin': origin})
                self.assertEqual(200, status, data)
                csrf = json.loads(data)['csrf_token']
                csrf_cookie = headers.get('set-cookie', '').split(';', 1)[0]
                login_headers = {'Origin': origin, 'X-CSRF-Token': csrf,
                                 'Content-Type': 'application/json'}
                if csrf_cookie:
                    login_headers['Cookie'] = csrf_cookie
                status, headers, data = call(
                    port, 'POST', '/api/v2/auth/login',
                    {'username': 'syntheticadmin', 'password': 'Synthetic import password 123'},
                    login_headers)
                self.assertEqual(200, status, data)
                cookie = headers.get('set-cookie', '').split(';', 1)[0]
                sessions.append((origin, cookie, json.loads(data)['csrf_token']))

            members = [dict(self.create_body['members'][0])]
            def create(index):
                port = ports[index % 2]
                origin, cookie, csrf = sessions[index % 2]
                status, _, data = call(
                    port, 'POST', '/api/v2/import-sets',
                    {'operation_id': str(uuid.uuid4()), 'members': members},
                    {'Origin': origin, 'Cookie': cookie, 'X-CSRF-Token': csrf,
                     'Content-Type': 'application/json'})
                return status, json.loads(data)
            with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                results = list(pool.map(create, range(10)))
            created = [r for r in results if r[0] == 201]
            limited = [r for r in results if r[0] == 413 and r[1]['error']['code'] == 'import_limit']
            self.assertEqual((8, 2), (len(created), len(limited)), results)
            with self.owner_db.engine.begin() as conn:
                self.assertEqual(8, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.sets').scalar_one()))
                self.assertEqual(8, int(execute(conn, """SELECT outstanding_sets FROM wl_ingestion.instance_budgets
                    WHERE bucket='storage'""").scalar_one()))
        finally:
            for process in processes:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)

    def test_a07_36_shared_bounds_and_code_only_errors(self):
        """A07-36; AC-IMP-007G-01, AC-IMP-007G-06: set quota, code-only errors and locales."""
        self.provision('parser2')
        # Per-user outstanding sets cap is 8.
        for _ in range(8):
            self.create_set()
        before = self.counts()
        over = self.create_set(expect=413)
        self.assertEqual('import_limit', over.json()['error']['code'])
        self.assertEqual(before, self.counts())
        # Error DTO carries fixed code/message/request id only; no float finance.
        error = over.json()
        self.assertEqual({'error'}, set(error))
        self.assertEqual({'code', 'message', 'request_id'}, set(error['error']))
        self.assertNotRegex(over.text, r'\d+\.\d+')
        for locale in ('en-CA', 'zh-TW', 'zh-CN'):
            path = Path(__file__).resolve().parents[1] / 'src/kurafolio/locales' / f'{locale}.json'
            self.assertTrue(path.is_file(), locale)


if __name__ == '__main__':
    unittest.main()
