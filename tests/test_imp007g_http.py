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

from test_imp007g_pg import Imp007gBase
from kurafolio.web_v2.api import create_app
from kurafolio.web_v2.config import HandoffSettings
from test_ingestion_worker import INSTANCE, make_peers
from test_web_v2_import_upload import RAW, chunk, raw_asgi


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
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as directory:
            peers = make_peers(directory, ('api', 'worker'))
            ca, cert, key, dns = peers['api']
            handoff = HandoffSettings('https://127.0.0.1:1', dns, INSTANCE, ca, cert, key)
            settings = replace(self.settings, handoff=handoff)
            app = create_app(settings)
            self.addCleanup(app.state.auth.close)
            token = self.client.cookies.get(self.settings.cookie_name)
            path = RAW.format(set=result['id'], member=result['members'][0]['id'])
            base_headers = [(b'host', b'localhost'), (b'origin', b'http://localhost'),
                            (b'cookie', f'{self.settings.cookie_name}={token}'.encode()),
                            (b'x-csrf-token', app.state.auth.csrf(token).encode()),
                            (b'content-type', b'application/octet-stream')]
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
