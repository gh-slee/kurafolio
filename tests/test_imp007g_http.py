"""IMP-007G HTTP acceptance: A07-18, A07-28 and A07-36."""
import asyncio
from copy import deepcopy
from dataclasses import replace
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import tempfile
import unittest
import uuid

if not all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'psycopg', 'fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional PostgreSQL and Web dependencies required')

from contextlib import contextmanager
from test_imp007g_pg import Imp007gBase, OPTIONAL_IMPORTS_AVAILABLE as PG_OPTIONAL, ORACLE
from test_imp007g_support import ROOT, expected
from kurafolio.ingestion import codec
from kurafolio.web_v2.config import HandoffSettings
from kurafolio.ingestion.handoff_server import HandoffServer
from kurafolio.ingestion.runner_client import PeerTLS
from kurafolio.persistence.context import execute
from test_ingestion_worker import INSTANCE, make_peers
from test_web_v2_import_upload import RAW, chunk, raw_asgi, upload_ack

try:
    from kurafolio.web_v2.api import create_app
except ModuleNotFoundError:
    create_app = None
OPTIONAL_IMPORTS_AVAILABLE = PG_OPTIONAL and create_app is not None


@unittest.skipUnless(OPTIONAL_IMPORTS_AVAILABLE and os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion HTTP acceptance with optional dependencies')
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
                if handler is not None:
                    return handler(meta, context, raw)
                return upload_ack(meta)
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

    def observe_native_upload(self, family, raw, *, setup=None, connection=None,
                              existing=None, provision=True):
        """Drive the real upload route, then prepare/confirm an admitted member."""
        from types import SimpleNamespace
        from test_postgres_worker import _Inline
        from test_ingestion_worker import FakeLauncher
        from kurafolio.ingestion.worker import ImportWorker
        from kurafolio.data_sources.contract_v1 import primitive
        if provision:
            self.provision(family)
        prior = setup() if setup is not None else None
        result = self.create_set(
            members=None if connection is None else self.new_set_body(connection))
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

        before = self.counts()
        with self.handoff_app(handler) as (app, seen):
            headers = self.upload_headers(app, length=len(raw))
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers, chunks=[chunk(raw)]))
        with self.owner_db.engine.begin() as conn:
            state, code = execute(conn, """SELECT state,error_code FROM wl_ingestion.members
                WHERE set_id=:s""", s=result['id']).one()
        booking = None
        if state == 'admitted':
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                outcome = worker._prepare_once()
            self.assertEqual('prepared', outcome, logs.output)
            preview_id, review, plan = self.preview(result['id'])
            decisions = None
            if review['state'] == 'NEEDS_MAPPING':
                decisions = self.decide_proposed(result['id'], review, existing=existing)
                with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                    outcome = worker._prepare_once()
                self.assertEqual('prepared', outcome, logs.output)
                preview_id, review, plan = self.preview(result['id'])
            response = None
            if review['state'] == 'READY' and plan is not None:
                response = self.accept(review, plan)
            booking = {'result': result, 'review': review, 'plan': plan,
                       'response': response, 'decisions': decisions,
                       'prior': prior, 'before': before, 'after': self.counts()}
        return status, state, code, len(seen), booking

    def test_defect_a07_01_native_upload_observed_imp_125(self):
        """IMP-125 defect signature (delete when native upload is admitted)."""
        status, state, code, seen, _ = self.observe_native_upload('native', ORACLE['trade.csv'].encode())
        self.assertEqual((202, 'rejected', 'import_evidence_unsupported', 1),
                         (status, state, code, seen))

    @unittest.expectedFailure
    def test_a07_01_native_upload_branch_imp_125(self):
        """A07-01; AC-IMP-007G-01; IMP-125 (IMP-007Z): native upload must book."""
        status, state, code, seen, booking = self.observe_native_upload(
            'native', ORACLE['trade.csv'].encode())
        self.assertEqual(202, status)
        self.assertEqual(1, seen)
        self.assertEqual('admitted', state)
        self.assertIsNone(code)
        self.assertEqual(200, booking['response'].status_code, booking['response'].text)
        after = self.counts()
        derived = expected('A07-01', 'native_first_use')
        self.assertEqual(derived['source_revisions'], after['source_revisions'])
        self.assertEqual(derived['lineage'], after['lineage'])

    def test_defect_a07_06_upload_branches_observed_imp_125(self):
        """IMP-125 defect signature (delete when C1-C4 upload is admitted)."""
        from test_imp007g_support import materialize
        for branch in ('C1', 'C2', 'C3', 'C4'):
            with self.subTest(branch=branch):
                row, = materialize('A07-06', branch)
                status, state, code, seen, _ = self.observe_native_upload('snapshot', row['raw'])
                self.assertEqual((202, 'rejected', 'import_evidence_unsupported', 1),
                                 (status, state, code, seen))

    @unittest.expectedFailure
    def test_a07_06_upload_branches_imp_125(self):
        """A07-06; AC-IMP-007G-01; IMP-125 (IMP-007Z): C1-C4 upload branches must book."""
        from decimal import Decimal
        from test_imp007g_support import materialize
        for branch in ('C1', 'C2', 'C3', 'C4'):
            with self.subTest(branch=branch):
                row, = materialize('A07-06', branch)
                status, state, code, seen, booking = self.observe_native_upload(
                    'snapshot', row['raw'],
                    setup=lambda: self.book('snapshot-t1-minimal.json', 'snapshot-t1.csv',
                                            'snapshot-t1-discovery.json'))
                self.assertEqual(202, status)
                self.assertEqual(1, seen)
                self.assertEqual('admitted', state)
                self.assertIsNone(code)
                response = booking['response']
                self.assertEqual('READY', booking['review']['state'], booking['review'])
                self.assertEqual(200, response.status_code, response.text)
                derived = expected('A07-06', branch)
                prior_plan = booking['prior'][2]
                self.assertEqual({k: Decimal(v) for k, v in self.plan_items(prior_plan).items()},
                                 derived['all_items'])
                self.assertEqual({k: Decimal(v) for k, v in self.plan_items(booking['plan']).items()},
                                 derived['items'])
                heads = self.snapshot_heads()
                self.assertIn((derived['all_latest'], derived['all_latest']), heads)
                self.assertIn((derived['latest'], derived['complete_base']), heads)
                with self.owner_db.engine.begin() as conn:
                    zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                        WHERE collection='records' AND (pg_catalog.convert_from(typed_bytes,'UTF8')::jsonb->>'quantity') ~ '^0(\\.0+)?$'""").scalar_one()
                self.assertEqual(derived['stored_synthetic_zero_rows'], int(zero_rows))

    def test_defect_a07_07_upload_branches_observed_imp_125(self):
        """IMP-125 defect signature (delete when V1-V5 upload is admitted)."""
        from test_imp007g_support import materialize
        for variant in ('V1', 'V2', 'V3', 'V4', 'V5'):
            with self.subTest(variant=variant):
                first, _ = materialize('A07-07', variant)
                status, state, code, seen, _ = self.observe_native_upload('snapshot', first['raw'])
                self.assertEqual((202, 'rejected', 'import_evidence_unsupported', 1),
                                 (status, state, code, seen))

    @unittest.expectedFailure
    def test_a07_07_upload_branches_imp_125(self):
        """A07-07; AC-IMP-007G-01; IMP-125 (IMP-007Z): V1-V5 upload branches must book."""
        from decimal import Decimal
        from test_imp007g_support import materialize
        for variant in ('V1', 'V2', 'V3', 'V4', 'V5'):
            with self.subTest(variant=variant):
                first, second = materialize('A07-07', variant)
                status1, state1, code1, seen1, booking1 = self.observe_native_upload(
                    'snapshot', first['raw'],
                    setup=lambda: self.book('snapshot-t1-minimal.json', 'snapshot-t1.csv',
                                            'snapshot-t1-discovery.json'))
                self.assertEqual(202, status1)
                self.assertEqual(1, seen1)
                self.assertEqual('admitted', state1)
                self.assertIsNone(code1)
                response1 = booking1['response']
                self.assertEqual(200, response1.status_code, response1.text)
                delta1 = self.deltas(booking1['before'], booking1['after'])
                existing = self.existing_targets(booking1['decisions'])
                connection = self.new_connection() if variant in ('V3', 'V4') else None
                before2 = self.counts()
                status2, state2, code2, seen2, booking2 = self.observe_native_upload(
                    'snapshot', second['raw'], provision=False, connection=connection,
                    existing=existing)
                self.assertEqual(202, status2)
                self.assertEqual(1, seen2)
                self.assertEqual('admitted', state2)
                self.assertIsNone(code2)
                derived = expected('A07-07', variant)
                if derived['set_2'] == 'CONFLICT':
                    self.assertIsNone(booking2['response'], booking2['review'])
                    self.assertEqual('CONFLICT', booking2['review']['state'])
                    self.assertIsNone(booking2['plan'])
                    delta2 = self.deltas(before2, self.counts())
                    self.assertEqual(
                        (0, 0, 0, 0, 0, 0),
                        (delta2['ACCEPT_audit'], delta2['ACCEPT_receipts'],
                         delta2['accepted_financial_rows'], delta2['accepted_generation_delta'],
                         delta2['mapping_generation_delta'], delta2['outbox']))
                else:
                    response2 = booking2['response']
                    self.assertEqual(200, response2.status_code, response2.text)
                    delta2 = self.deltas(before2, self.counts())
                    self.assertEqual(derived['set_1'], 'COMMITTED')
                    self.assertEqual(derived['set_2'], 'COMMITTED')
                    self.assertEqual(derived['receipts_per_set'],
                                     (delta1['ACCEPT_receipts'], delta2['ACCEPT_receipts']))
                    head_pairs = self.snapshot_heads()
                    heads = dict(head_pairs)
                    self.assertLessEqual(set(derived['partial_heads']), set(heads))
                    self.assertEqual(derived['complete_base'], heads.get(derived['complete_base']))
                    self.assertIn((derived['complete_base'], derived['complete_base']), head_pairs)
                    items1 = self.plan_items(booking1['plan'])
                    items2 = self.plan_items(booking2['plan'])
                    self.assertEqual(derived['A_latest'], Decimal(items1['A']))
                    self.assertEqual(derived['empty_items'], items2)
                    for partial_head in derived['partial_heads']:
                        self.assertIsNone(heads[partial_head])
                    with self.owner_db.engine.begin() as conn:
                        base_rows = execute(conn, """SELECT pg_catalog.convert_from(base.typed_bytes,'UTF8')
                            FROM wl_ingestion.snapshot_heads h
                            JOIN wl_ingestion.source_revisions base
                              ON (base.tenant_id,base.portfolio_id,base.id)=(h.tenant_id,h.portfolio_id,h.complete_base_revision_id)
                            WHERE pg_catalog.convert_from(h.scope_bytes,'UTF8')::jsonb->>'tag'='all'""").scalars().all()
                        base_observations = {json.loads(row)['source_id'] for row in base_rows}
                        self.assertIn(derived['complete_base'], base_observations)
                        last_seen_rows = execute(conn, """SELECT pg_catalog.convert_from(r.typed_bytes,'UTF8')
                            FROM wl_ingestion.source_revisions r
                            WHERE r.collection='records' AND
                              pg_catalog.convert_from(r.typed_bytes,'UTF8')::jsonb->'identity'->>'observation_id' = ANY(CAST(:obs AS text[]))""",
                            obs=list(base_observations)).scalars().all()
                        last_seen = {json.loads(row)['identity']['source_id']: json.loads(row)['quantity']
                                     for row in last_seen_rows}
                        self.assertEqual(derived['B_last_seen'], Decimal(last_seen['B']))
                        partial_latest = execute(conn, """SELECT pg_catalog.convert_from(latest.typed_bytes,'UTF8')
                            FROM wl_ingestion.snapshot_heads h
                            JOIN wl_ingestion.source_revisions latest
                              ON (latest.tenant_id,latest.portfolio_id,latest.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)""").scalars().all()
                        current_observations = {json.loads(row)['source_id'] for row in partial_latest
                                                if json.loads(row)['source_id'] in derived['partial_heads']}
                        self.assertEqual(set(derived['partial_heads']), current_observations)
                        current_rows = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                            FROM wl_ingestion.source_revisions WHERE collection='records'""").scalars().all()
                        observed_b_current = next(
                            (json.loads(row)['quantity'] for row in current_rows
                             if json.loads(row)['identity']['observation_id'] in current_observations
                             and json.loads(row)['identity']['source_id'] == 'B'), None)
                        self.assertEqual(derived['B_current'], observed_b_current)
                        zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                            WHERE collection='records' AND
                              (pg_catalog.convert_from(typed_bytes,'UTF8')::jsonb->>'quantity') ~ '^0(\\.0+)?$'""").scalar_one()
                    self.assertEqual(derived['stored_synthetic_zero_rows'], int(zero_rows))

    def test_a07_18_credential_disable_denies_without_private_body(self):
        """A07-18; AC-IMP-007G-01, AC-IMP-007G-06: live guard denies after credential change."""
        self.provision('parser2')
        set_result, review, plan = self._ready()
        token = self.client.cookies.get(self.settings.cookie_name)
        from kurafolio.persistence.identity import IdentityStore
        operator = IdentityStore(self.configs['migration'], schema_mode='ingestion')
        try:
            operator.call('set_user_enabled_v1', self.tenant, False)
        finally:
            operator.close()
        before = self.counts()
        before_rows = self.financial_rows()
        response = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': 'a' * 64})
        # r7 permits the closed 401/409 union and credential code set; pin observed values.
        self.assertEqual(401, response.status_code, response.text)
        body = response.json()
        self.assertEqual({'error'}, set(body))
        self.assertEqual('authentication_required', body['error']['code'], body)
        self.assertNotIn('700.00', response.text)
        self.assertNotIn(token, response.text)
        self.assert_financial_prestate(before_rows, before)
        # Credential (password) change through the real product route denies a live preview.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        token = self.client.cookies.get(self.settings.cookie_name)
        before = self.counts()
        before_rows = self.financial_rows()
        changed_password = self.client.post(
            '/api/v2/auth/password', headers=self.headers,
            json={'current_password': 'Synthetic import password 123',
                  'new_password': 'New synthetic password 456'})
        self.assertEqual(204, changed_password.status_code, changed_password.text)
        self.client.cookies.set(self.settings.cookie_name, token)
        stale = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(401, stale.status_code, stale.text)
        self.assertEqual({'error'}, set(stale.json()))
        self.assertEqual('authentication_required', stale.json()['error']['code'], stale.text)
        self.assertNotIn('700.00', stale.text)
        self.assertNotIn(token, stale.text)
        self.assert_financial_prestate(before_rows, before)
        # Real logout path denies a live preview without private body.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        token = self.client.cookies.get(self.settings.cookie_name)
        logout = self.client.post('/api/v2/auth/logout', headers=self.headers, json={})
        self.assertEqual(204, logout.status_code, logout.text)
        before = self.counts()
        before_rows = self.financial_rows()
        denied = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(401, denied.status_code, denied.text)
        self.assertEqual({'error'}, set(denied.json()))
        self.assertEqual('authentication_required', denied.json()['error']['code'], denied.text)
        self.assertNotIn('700.00', denied.text)
        self.assertNotIn(token, denied.text)
        self.assert_financial_prestate(before_rows, before)
        # One microsecond before expiry is unexpired and confirms.
        from datetime import timedelta
        self.provision('parser2')
        set_result, review, plan = self._ready()
        with self.owner_db.engine.begin() as conn:
            expires_at = execute(conn, 'SELECT expires_at FROM wl_ingestion.sets WHERE id=:id',
                                 id=set_result['id']).scalar_one()
        with self.clock_at(expires_at - timedelta(microseconds=1)):
            self.login('syntheticadmin', 'Synthetic import password 123')
            fresh = self.client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
                json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, fresh.status_code, fresh.text)
        # Expiry equality is expired: DB clock exactly at set.expires_at refuses with no effect.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        with self.owner_db.engine.begin() as conn:
            expires_at = execute(conn, 'SELECT expires_at FROM wl_ingestion.sets WHERE id=:id',
                                 id=set_result['id']).scalar_one()
        before = self.counts()
        before_rows = self.financial_rows()
        with self.clock_at(expires_at):
            self.login('syntheticadmin', 'Synthetic import password 123')
            expired = self.client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
                json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(409, expired.status_code, expired.text)
        self.assertEqual('import_expired', expired.json()['error']['code'], expired.text)
        self.assert_financial_prestate(before_rows, before)
        # One microsecond after expiry equality is also expired.
        from datetime import timedelta
        self.provision('parser2')
        set_result, review, plan = self._ready()
        with self.owner_db.engine.begin() as conn:
            expires_at = execute(conn, 'SELECT expires_at FROM wl_ingestion.sets WHERE id=:id',
                                 id=set_result['id']).scalar_one()
        before = self.counts()
        before_rows = self.financial_rows()
        with self.clock_at(expires_at + timedelta(microseconds=1)):
            self.login('syntheticadmin', 'Synthetic import password 123')
            just_after = self.client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
                json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(409, just_after.status_code, just_after.text)
        self.assertEqual('import_expired', just_after.json()['error']['code'], just_after.text)
        self.assert_financial_prestate(before_rows, before)

    def test_a07_28_upload_framing_thresholds(self):
        """A07-28; AC-IMP-007G-01, AC-IMP-007G-06: raw framing statuses at the boundaries."""
        def fresh_path():
            self.provision('parser2')
            result = self.create_set()
            return RAW.format(set=result['id'], member=result['members'][0]['id'])

        def rejected(app, path, headers, chunks, expected, code=None):
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers, chunks=chunks))
            self.assertEqual(expected, status, body)
            if code is not None:
                self.assertEqual(code, body['error']['code'], body)

        # Missing Content-Length is 411 length_required.
        self.provision('parser2')
        result = self.create_set()
        path = RAW.format(set=result['id'], member=result['members'][0]['id'])
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as directory:
            peers = make_peers(directory, ('api', 'worker'))
            ca, cert, key, dns = peers['api']
            handoff = HandoffSettings('https://127.0.0.1:1', dns, INSTANCE, ca, cert, key)
            app = create_app(replace(self.settings, handoff=handoff))
            self.addCleanup(app.state.auth.close)
            base_headers = self.upload_headers(app)
            rejected(app, path, base_headers, None, 411, 'length_required')
            # Duplicate Content-Length is 400 invalid_length before body read.
            duplicate = base_headers + [(b'content-length', b'1'), (b'content-length', b'1')]
            rejected(app, path, duplicate, None, 400, 'invalid_length')
            # CL+TE, duplicate CL+TE, and gzip encoding are closed header refusals.
            for extra, expected, code in (
                    ([(b'content-length', b'1'), (b'transfer-encoding', b'chunked')],
                     400, 'invalid_length'),
                    ([(b'content-length', b'1'), (b'content-encoding', b'gzip')],
                     415, 'unsupported_media_type'),
                    ([(b'content-length', b'1'), (b'expect', b'100-continue')],
                     415, 'unsupported_media_type')):
                with self.subTest(extra=extra):
                    path = fresh_path()
                    with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as directory2:
                        peers = make_peers(directory2, ('api', 'worker'))
                        ca, cert, key, dns = peers['api']
                        handoff = HandoffSettings('https://127.0.0.1:1', dns, INSTANCE, ca, cert, key)
                        app2 = create_app(replace(self.settings, handoff=handoff))
                        self.addCleanup(app2.state.auth.close)
                        headers = self.upload_headers(app2) + extra
                        rejected(app2, path, headers, None, expected, code)
        # Oversize raw limit +1 is 413 import_limit and never reaches handoff/body.
        path = fresh_path()
        with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as directory:
            peers = make_peers(directory, ('api', 'worker'))
            ca, cert, key, dns = peers['api']
            handoff = HandoffSettings('https://127.0.0.1:1', dns, INSTANCE, ca, cert, key)
            app = create_app(replace(self.settings, handoff=handoff))
            self.addCleanup(app.state.auth.close)
            headers = self.upload_headers(app, length=10485761)
            rejected(app, path, headers, None, 413, 'import_limit')
        # Extra body beyond Content-Length and short body are 400 invalid_length;
        # timeout is 408 request_timeout. Each case uses a fresh instance because
        # a failed body read leaves its reservation for that set.
        for length, chunks, expected, code, delay in (
                (1, [chunk(b'x', True), chunk(b'y')], 400, 'invalid_length', 0),
                (5, [chunk(b'12')], 400, 'invalid_length', 0),
                (5, [chunk(b'12', True),
                     (5.2, {'type': 'http.request', 'body': b'345', 'more_body': False})],
                 408, 'request_timeout', 5.2)):
            with self.subTest(length=length, expected=expected, delay=delay):
                path = fresh_path()
                with tempfile.TemporaryDirectory(prefix=self.isolation + '-tls-') as directory:
                    peers = make_peers(directory, ('api', 'worker'))
                    ca, cert, key, dns = peers['api']
                    handoff = HandoffSettings('https://127.0.0.1:1', dns, INSTANCE, ca, cert, key)
                    app = create_app(replace(self.settings, handoff=handoff))
                    self.addCleanup(app.state.auth.close)
                    headers = self.upload_headers(app, length=length)
                    rejected(app, path, headers, chunks, expected, code)
        # Total 30 s receive deadline: drip chunks under the 5 s idle limit using
        # product clock injection past 30 s; expect 408 with nothing handed off/booked.
        from types import SimpleNamespace
        from unittest.mock import patch
        path = fresh_path()
        before = self.counts()
        before_rows = self.financial_rows()
        with self.handoff_app() as (app, seen):
            import time as clock_module
            clock = {'now': clock_module.monotonic() + 1.0}
            def drip_chunks():
                for _ in range(8):
                    clock['now'] += 4
                    yield chunk(b'x', True)
            headers = self.upload_headers(app, length=8)
            with patch('kurafolio.web_v2.imports.time',
                       SimpleNamespace(monotonic=lambda: clock['now'])):
                status, _, body, reads = asyncio.run(raw_asgi(
                    app, path, headers, chunks=drip_chunks()))
            self.assertEqual((408, 'request_timeout'),
                             (status, body['error']['code']), body)
            self.assertEqual(8, reads)
            self.assertEqual([], seen)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
        self.assert_financial_prestate(before_rows, before)
        # Below-deadline control under the same fake clock: 7 chunks (+28 s) are
        # accepted 202 so the patched clock itself does not cause the 408 above.
        path = fresh_path()
        with self.handoff_app() as (app, seen):
            import time as clock_module
            clock = {'now': clock_module.monotonic() + 1.0}
            def control_chunks():
                for index in range(7):
                    clock['now'] += 4
                    yield chunk(b'x', index < 6)
            headers = self.upload_headers(app, length=7)
            with patch('kurafolio.web_v2.imports.time',
                       SimpleNamespace(monotonic=lambda: clock['now'])):
                status, _, body, reads = asyncio.run(raw_asgi(
                    app, path, headers, chunks=control_chunks()))
            self.assertEqual(202, status, body)
            self.assertEqual(7, reads)
            self.assertEqual(1, len(seen))
            self.assertEqual(b'x' * 7, seen[0][2])
        # Invalid UTF-8 JSON and duplicate control keys are 422 invalid_input.
        token = self.client.cookies.get(self.settings.cookie_name)
        csrf = self.app.state.auth.csrf(token)
        control_headers = [
            (b'host', b'localhost'), (b'origin', b'http://localhost'),
            (b'cookie', f'{self.settings.cookie_name}={token}'.encode()),
            (b'x-csrf-token', csrf.encode()),
            (b'content-type', b'application/json')]
        for label, raw_body in (
                ('invalid_utf8', b'\xff'),
                ('duplicate_keys', b'{"operation_id":"a","operation_id":"b"}')):
            with self.subTest(control=label):
                status, _, body, _ = asyncio.run(raw_asgi(
                    self.app, '/api/v2/import-sets', control_headers +
                    [(b'content-length', str(len(raw_body)).encode())],
                    method='POST', chunks=[chunk(raw_body)]))
                self.assertEqual((422, 'invalid_input'),
                                 (status, body['error']['code']), body)
        # Duplicate authority headers are 400 invalid_headers before body read.
        for header in (b'host', b'origin', b'x-csrf-token', b'cookie'):
            with self.subTest(duplicate=header.decode()):
                pair = next((k, v) for k, v in control_headers if k == header)
                status, _, body, _ = asyncio.run(raw_asgi(
                    self.app, '/api/v2/import-sets',
                    control_headers + [(b'content-length', b'2'), pair],
                    method='POST', chunks=None))
                self.assertEqual((400, 'invalid_headers'),
                                 (status, body['error']['code']), body)
        # Declared-bytes schema header bounds: limit -1/equal accepted, +1 refused 422.
        declared = []
        for index, value in enumerate((10485759, 10485760)):
            body = deepcopy(self.create_body)
            body['operation_id'] = str(uuid.uuid4())
            body['members'] = [dict(self.create_body['members'][0], declared_bytes=value)]
            response = self.client.post('/api/v2/import-sets', headers=self.headers, json=body)
            self.assertEqual(201, response.status_code, (value, response.text))
            declared.append(response.json()['id'])
        over_body = deepcopy(self.create_body)
        over_body['operation_id'] = str(uuid.uuid4())
        over_body['members'] = [dict(self.create_body['members'][0], declared_bytes=10485761)]
        over_declared = self.client.post('/api/v2/import-sets', headers=self.headers,
                                         json=over_body)
        self.assertEqual((422, 'import_invalid'),
                         (over_declared.status_code, over_declared.json()['error']['code']),
                         over_declared.text)
        # Below, equal and above 10 MiB raw limits; chunked streaming exact limit.
        path = fresh_path()
        with self.handoff_app() as (app, seen):
            headers = self.upload_headers(app, length=3)
            status, _, body, _ = asyncio.run(raw_asgi(app, path, headers, chunks=[chunk(b'abc')]))
            self.assertEqual(202, status, body)
            self.assertEqual(1, len(seen))
        path = fresh_path()
        with self.handoff_app() as (app, seen):
            body_limit = b'w' * 10485759
            headers = self.upload_headers(app, length=len(body_limit))
            status, _, body, _ = asyncio.run(raw_asgi(
                app, path, headers, chunks=[chunk(body_limit)]))
            self.assertEqual(202, status, body)
            self.assertEqual(10485759, len(seen[-1][2]))
        path = fresh_path()
        with self.handoff_app() as (app, seen):
            body_limit = b'v' * 10485760
            headers = self.upload_headers(app, length=len(body_limit))
            status, _, body, _ = asyncio.run(raw_asgi(
                app, path, headers,
                chunks=[(0, {'type': 'http.request', 'body': body_limit[:5000000], 'more_body': True}),
                        (0, {'type': 'http.request', 'body': body_limit[5000000:], 'more_body': False})]))
            self.assertEqual(202, status, body)
            self.assertEqual(10485760, len(seen[-1][2]))
        # Output payload thresholds from r7 A07-28: 4194304 bytes is the limit.
        from kurafolio.ingestion.contracts import IngestionError
        from kurafolio.ingestion.runner_client import pack_result, unpack_result
        base_header = deepcopy(ORACLE['child-result-cases.json']['cases'][0]['result'])
        expected_binding = {key: base_header[key] for key in (
            'job_id', 'member_id', 'fence', 'installation_id', 'image_digest',
            'wrapper_profile_digest', 'raw_sha256', 'context_sha256', 'payload_kind')}
        for size in (4194303, 4194304):
            with self.subTest(payload_bytes=size):
                payload = b'x' * size
                header = dict(base_header, payload_bytes=size,
                              payload_sha256=hashlib.sha256(payload).hexdigest())
                frame = pack_result(header, payload, child=True)
                unpacked_header, unpacked = unpack_result(frame, expected_binding, child=True)
                self.assertEqual(size, unpacked_header['payload_bytes'])
                self.assertEqual(payload, unpacked)
        with self.subTest(payload_bytes=4194305):
            payload = b'x' * 4194305
            header = dict(base_header, payload_bytes=4194304,
                          payload_sha256=hashlib.sha256(payload).hexdigest())
            with self.assertRaises(IngestionError) as caught:
                pack_result(header, payload, child=True)
            self.assertEqual('import_limit', caught.exception.code)
            oversized = b'x' * (4 + 4096 + 4194304 + 1)
            with self.assertRaises(IngestionError) as caught:
                unpack_result(oversized, {}, child=True)
            self.assertEqual('import_limit', caught.exception.code)
        # LaunchResult header limit is 4 KiB: a canonical header packs/unpacks,
        # noncanonical padded 4095/4096-byte headers fail import_invalid at decode,
        # and a 4097-byte declared header fails import_limit before decode.
        import struct
        launch_header = dict(base_header, handle='a' * 64, payload_bytes=1,
                             payload_sha256=hashlib.sha256(b'x').hexdigest())
        launch_expected = dict(expected_binding, handle=launch_header['handle'])
        canonical_header = codec.encode(codec.validate(launch_header, 'LaunchResult'))
        self.assertLessEqual(len(canonical_header), 4096)
        unpack_result(pack_result(launch_header, b'x', child=False),
                      launch_expected, child=False)
        for size, expected_code in ((4095, 'import_invalid'), (4096, 'import_invalid'),
                                    (4097, 'import_limit')):
            with self.subTest(launch_header_bytes=size):
                padded = canonical_header + b' ' * (size - len(canonical_header))
                frame = struct.pack('!I', size) + padded + b'x'
                with self.assertRaises(IngestionError) as caught:
                    unpack_result(frame, launch_expected, child=False)
                self.assertEqual(expected_code, caught.exception.code)
        # Control JSON limit 16384 bytes: -1 and equal accepted, +1 refused before body read.
        self.provision('parser2')
        token = self.client.cookies.get(self.settings.cookie_name)
        csrf = self.app.state.auth.csrf(token)
        control_limit_headers = [
            (b'host', b'localhost'), (b'origin', self.settings.origin.encode()),
            (b'cookie', f'{self.settings.cookie_name}={token}'.encode()),
            (b'x-csrf-token', csrf.encode()),
            (b'content-type', b'application/json')]
        for size in (16383, 16384):
            with self.subTest(control_bytes=size):
                body = deepcopy(self.create_body)
                body['operation_id'] = str(uuid.uuid4())
                body['members'] = [dict(self.create_body['members'][0])]
                raw_body = json.dumps(body, sort_keys=True,
                                      separators=(',', ':')).encode()
                raw_body = raw_body + b' ' * (size - len(raw_body))
                self.assertEqual(size, len(raw_body))
                status, _, response, reads = asyncio.run(raw_asgi(
                    self.app, '/api/v2/import-sets',
                    control_limit_headers + [(b'content-length', str(size).encode())],
                    method='POST', chunks=[chunk(raw_body)]))
                self.assertEqual(201, status, response)
                self.assertEqual(1, reads)
        body = deepcopy(self.create_body)
        body['operation_id'] = str(uuid.uuid4())
        body['members'] = [dict(self.create_body['members'][0])]
        raw_body = json.dumps(body, sort_keys=True, separators=(',', ':')).encode()
        raw_body = raw_body + b' ' * (16385 - len(raw_body))
        status, _, response, reads = asyncio.run(raw_asgi(
            self.app, '/api/v2/import-sets',
            control_limit_headers + [(b'content-length', b'16385')],
            method='POST', chunks=None))
        self.assertEqual((413, 'body_too_large', 0),
                         (status, response['error']['code'], reads), response)

        # 16 KiB handoff header frame boundary through the product frame parser.
        from kurafolio.ingestion.runner_client import pack_input, unpack_input
        from kurafolio.ingestion.contracts import IngestionError as FrameError
        context = codec.encode(ORACLE['child-context-parser2.json'])
        child_context = json.loads(context)
        instant = {'tag': 'instant', 'token': '2026-01-01T00:00:00+00:00',
                   'zone': None, 'fractional_digits': 0}
        handoff_metadata = {
            'version': 1, 'job_id': child_context['job_id'],
            'set_id': '20000000-0000-4000-8000-000000000002',
            'member_id': child_context['member_id'], 'fence': child_context['fence'],
            'raw_sha256': hashlib.sha256(b'x').hexdigest(), 'raw_bytes': 1,
            'context_sha256': codec.sha256(context), 'context_bytes': len(context),
            'handoff_token': 'a' * 64, 'realm_digest': 'b' * 64,
            'expires_at': instant, 'raw_deadline': instant}
        valid_frame = pack_input(handoff_metadata, context, b'x', schema='Handoff')
        parsed_metadata, parsed_context, parsed_raw = unpack_input(valid_frame, schema='Handoff')
        self.assertEqual(handoff_metadata, parsed_metadata)
        self.assertEqual((context, b'x'), (parsed_context, parsed_raw))
        canonical_handoff = codec.encode(codec.validate(handoff_metadata, 'Handoff'))
        self.assertLessEqual(len(canonical_handoff), 16384)
        for size, expected_code in ((16383, 'import_invalid'),
                                    (16384, 'import_invalid'),
                                    (16385, 'import_limit')):
            with self.subTest(handoff_header_bytes=size):
                padded = canonical_handoff + b' ' * (size - len(canonical_handoff))
                frame = struct.pack('!I', size) + padded + context + b'x'
                with self.assertRaises(FrameError) as caught:
                    unpack_input(frame, schema='Handoff')
                self.assertEqual(expected_code, caught.exception.code)
        with self.assertRaises(FrameError) as caught:
            unpack_input(struct.pack('!I', 16385), schema='Handoff')
        self.assertEqual('import_limit', caught.exception.code)

    def test_a07_19_isolation_with_handoff_ownership(self):
        """A07-19; AC-IMP-007G-01, AC-IMP-007G-06: handoff ownership isolates foreign handles."""
        from fastapi.testclient import TestClient
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError
        from kurafolio.persistence.context import Database
        self.provision('parser2')
        minimal = deepcopy(ORACLE['minimal-parser2.json'])
        raw = ORACLE['trade.csv'].encode()
        discovery = ORACLE['parser2.json']
        set_result, review, plan = self._ready()
        receipt = self.accept(review, plan)
        self.assertEqual(200, receipt.status_code, receipt.text)
        member = self.product_member(1)
        b_client, b_headers = self.member_client(member)
        b_set, b_review, b_plan, b_confirm, b_decisions, b_principal = \
            self.accept_member_fixture(member, b_client, b_headers, minimal, raw, discovery)
        self.assertIsNotNone(b_decisions)
        before = self.counts()
        before_rows = self.financial_rows()
        with self.handoff_app() as (app, seen):
            with TestClient(app, base_url='http://localhost',
                            client=('127.0.1.2', 1234)) as other:
                token = member['token']
                other.cookies.set(self.settings.cookie_name, token)
                headers = {'Origin': self.settings.origin,
                           'X-CSRF-Token': app.state.auth.csrf(token)}
                own = other.get(f"/api/v2/import-sets/{b_set['id']}", headers=headers)
                self.assertEqual(200, own.status_code, own.text)
                real_paths = [f"/api/v2/import-sets/{set_result['id']}",
                              f"/api/v2/import-previews/{review['id']}",
                              f"/api/v2/import-receipts/{receipt.json()['id']}"]
                random_paths = [f"/api/v2/import-sets/{uuid.uuid4()}",
                                f"/api/v2/import-previews/{uuid.uuid4()}",
                                f"/api/v2/import-receipts/{uuid.uuid4()}"]
                real_raw = RAW.format(set=set_result['id'],
                                      member=set_result['members'][0]['id'])
                random_raw = RAW.format(set=uuid.uuid4(), member=uuid.uuid4())

                def foreign_handle_checks():
                    for real_path, random_path in zip(real_paths, random_paths, strict=True):
                        real_response = other.get(real_path, headers=headers)
                        random_response = other.get(random_path, headers=headers)
                        self.assertEqual((404, 'not_found'),
                                         (real_response.status_code,
                                          real_response.json()['error']['code']),
                                         real_response.text)
                        self.assertEqual((404, 'not_found'),
                                         (random_response.status_code,
                                          random_response.json()['error']['code']),
                                         random_response.text)
                        self.assertNotIn(set_result['id'], real_response.text)
                        self.assertNotIn(review['id'], real_response.text)
                        self.assertNotIn(receipt.json()['id'], real_response.text)
                    for label, path in (('foreign', real_raw), ('random', random_raw)):
                        with self.subTest(raw_handle=label):
                            status, _, body, reads = asyncio.run(raw_asgi(
                                app, path, self.upload_headers(app, length=1, token=token),
                                chunks=None))
                            self.assertEqual((404, 'not_found', 0),
                                             (status, body['error']['code'], reads), body)
                            self.assertNotIn(set_result['id'], json.dumps(body))
                            self.assertNotIn('/etc/passwd', json.dumps(body))

                foreign_handle_checks()
                pooled = Database(self.configs['runtime'], schema_mode='ingestion')
                try:
                    # Savepoint rollback in a scoped transaction; repeat foreign checks.
                    with pooled.engine.connect() as conn:
                        trans = conn.begin()
                        execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                            set_config('ledger.portfolio_id',:p,true)""",
                            t=self.tenant, p=self.portfolio)
                        savepoint = conn.begin_nested()
                        with self.assertRaises(DBAPIError) as caught:
                            conn.execute(text('SELECT 1/0'))
                        self.assertEqual('22012', caught.exception.orig.sqlstate)
                        savepoint.rollback()
                        trans.commit()
                    foreign_handle_checks()
                    with pooled.engine.connect() as conn:
                        with self.assertRaises(DBAPIError) as caught:
                            conn.execute(text(
                                'SELECT count(*) FROM wl_ingestion.sets')).scalar_one()
                        self.assertEqual('42501', caught.exception.orig.sqlstate)
                        conn.rollback()
                    # Failed transaction rollback; repeat foreign checks.
                    with pooled.engine.connect() as conn:
                        trans = conn.begin()
                        execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                            set_config('ledger.portfolio_id',:p,true)""",
                            t=b_principal.user_id, p=b_principal.portfolio_id)
                        with self.assertRaises(DBAPIError) as caught:
                            conn.execute(text('SELECT 1/0'))
                        self.assertEqual('22012', caught.exception.orig.sqlstate)
                        trans.rollback()
                    foreign_handle_checks()
                    with pooled.engine.connect() as conn:
                        with self.assertRaises(DBAPIError) as caught:
                            conn.execute(text(
                                'SELECT count(*) FROM wl_ingestion.sets')).scalar_one()
                        self.assertEqual('42501', caught.exception.orig.sqlstate)
                        conn.rollback()
                finally:
                    pooled.close()
            self.assertEqual([], seen)
        self.assert_financial_prestate(before_rows, before)

    def test_a07_27_guessed_handles_and_paths_do_not_leak(self):
        """A07-27; AC-IMP-007G-01, AC-IMP-007G-06: guessed handles/paths reveal nothing."""
        self.provision('parser2')
        result = self.create_set()
        other = self.create_set()
        before = self.counts()
        before_rows = self.financial_rows()
        guessed_set, guessed_member = str(uuid.uuid4()), str(uuid.uuid4())
        with self.handoff_app() as (app, seen):
            pairs = ((guessed_set, guessed_member),
                     (result['id'], guessed_member),
                     (result['id'], other['members'][0]['id']),
                     (other['id'], result['members'][0]['id']))
            for set_id, member_id in pairs:
                path = RAW.format(set=set_id, member=member_id)
                headers = self.upload_headers(app, length=1)
                status, _, body, reads = asyncio.run(raw_asgi(app, path, headers, chunks=None))
                self.assertEqual(404, status, body)
                self.assertEqual('not_found', body['error']['code'])
                self.assertEqual(0, reads)
                self.assertNotIn(set_id, json.dumps(body))
                self.assertNotIn(member_id, json.dumps(body))
                self.assertNotIn('/etc/passwd', json.dumps(body))
            # Percent-encoded ..%2F traversal on the raw route is a closed 404 with zero reads.
            traversal = RAW.format(
                set=result['id'], member=result['members'][0]['id']) + '/..%2Fraw'
            headers = self.upload_headers(app, length=1)
            status, _, body, reads = asyncio.run(raw_asgi(app, traversal, headers, chunks=None))
            self.assertEqual(404, status, body)
            self.assertEqual('not_found', body['error']['code'])
            self.assertEqual(0, reads)
            self.assertNotIn(result['id'], json.dumps(body))
            self.assertEqual([], seen)
        # Unknown fields and path-like aliases are closed input errors.
        bad = dict(self.create_body)
        bad['unknown'] = '/etc/passwd'
        response = self.client.post('/api/v2/import-sets', headers=self.headers, json=bad)
        self.assertEqual((422, 'import_invalid'),
                         (response.status_code, response.json()['error']['code']), response.text)
        self.assertNotIn('/etc/passwd', response.text)
        docker_flags = dict(self.create_body)
        docker_flags['docker_flags'] = '--privileged --volume /var/run/docker.sock:/var/run/docker.sock'
        flags_response = self.client.post('/api/v2/import-sets', headers=self.headers,
                                          json=docker_flags)
        self.assertEqual((422, 'import_invalid'),
                         (flags_response.status_code, flags_response.json()['error']['code']),
                         flags_response.text)
        self.assertNotIn('docker.sock', flags_response.text)
        realm = self.client.get('/api/v2/sources').json()['realm']
        evil = self.client.post('/api/v2/source-connections', headers=self.headers, json={
            'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
            'plugin_id': self.plugin_id, 'capability': 'FILE_IMPORT',
            'installation_id': self.installation, 'display_label': 'Synthetic',
            'parser_source_alias': '../../etc/passwd'})
        self.assertEqual((409, 'source_context_incompatible'),
                         (evil.status_code, evil.json()['error']['code']), evil.text)
        self.assertNotIn('/etc/passwd', evil.text)
        # Symlink path supplied as display_label: pin the observed outcome instead
        # of skipping or accepting a union; the symlink target is never reflected.
        symlink = Path(self.path) / 'synthetic-link'
        symlink.symlink_to('/etc/hostname')
        self.assertTrue(symlink.is_symlink())
        observed = self.client.post('/api/v2/source-connections', headers=self.headers, json={
            'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
            'plugin_id': self.plugin_id, 'capability': 'FILE_IMPORT',
            'installation_id': self.installation, 'display_label': str(symlink),
            'parser_source_alias': None})
        self.assertEqual(201, observed.status_code, observed.text)
        self.assertEqual(str(symlink), observed.json()['resource']['display_label'])
        self.assertNotIn('/etc/hostname', observed.text)
        self.assert_financial_prestate(before_rows, before)

    @contextmanager
    def two_api_processes(self, *, with_handoff=False, handler=None):
        """Start two real API processes against this disposable instance."""
        import http.client
        import subprocess
        import sys
        import time
        from kurafolio.data_sources.contract_v1 import canonical, primitive
        from test_web_v2_import_upload import upload_ack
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
        seen = []
        directory = None
        server = None
        handoff_args = []
        if with_handoff:
            directory = tempfile.TemporaryDirectory(prefix=self.isolation + '-http-tls-')
            peers = make_peers(directory.name, ('api', 'worker'))
            ca, cert, key, dns = peers['worker']
            tls = PeerTLS(ca, cert, key, peers['api'][3], INSTANCE, 'api')
            def accept(meta, context, raw):
                seen.append((meta, context, raw))
                if handler is not None:
                    return handler(meta, context, raw)
                return upload_ack(meta)
            server = HandoffServer(tls, '127.0.0.1', 0, accept)
            _, handoff_port = server.start()
            api_ca, api_cert, api_key, _ = peers['api']
            handoff_args = [
                '--handoff-url', f'https://127.0.0.1:{handoff_port}',
                '--handoff-peer-dns', dns, '--handoff-instance-id', INSTANCE,
                '--handoff-ca-file', str(api_ca), '--handoff-cert-file', str(api_cert),
                '--handoff-key-file', str(api_key)]
        env = {**os.environ, 'PYTHONPATH': 'src'}
        try:
            for port in ports:
                process = subprocess.Popen(
                    [sys.executable, '-m', 'kurafolio.web_v2', 'serve',
                     '--identity-file', str(identity_file), '--financial-file', str(runtime_file),
                     '--key-file', str(self.key_path), '--origin', f'http://127.0.0.1:{port}',
                     '--host', '127.0.0.1', '--port', str(port), '--schema-profile', 'ingestion',
                     '--source-catalog-file', str(catalog_file),
                     '--worker-role', self.roles['worker'],
                     '--market-role', self.roles['market'], *handoff_args],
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

            def call(port, method, path, body=None, headers=None, timeout=30):
                conn = http.client.HTTPConnection('127.0.0.1', port, timeout=timeout)
                conn.request(method, path, body=json.dumps(body) if body is not None else None,
                             headers=headers or {})
                response = conn.getresponse()
                data = response.read()
                result = response.status, {k.lower(): v for k, v in response.getheaders()}, data
                conn.close()
                return result

            yield ports, call, seen
        finally:
            for process in processes:
                process.terminate()
                try:
                    process.wait(timeout=5)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=5)
                try:
                    process.stderr.close()
                except Exception:
                    pass
            if server is not None:
                server.stop()
            if directory is not None:
                directory.cleanup()

    def api_login(self, call, port):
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
        return origin, cookie, json.loads(data)['csrf_token']

    def product_member(self, index):
        """Create a separate user/portfolio and connection through product routes."""
        from fastapi.testclient import TestClient
        from kurafolio.persistence.identity import IdentityStore
        from kurafolio.web_v2.auth import digest as auth_digest
        invite = secrets.token_urlsafe(32)
        operator = IdentityStore(self.configs['migration'], schema_mode='ingestion')
        try:
            operator.call('issue_invite_v1', auth_digest(invite))
        finally:
            operator.close()
        username = f'SyntheticMember{index}'
        passphrase = 'Synthetic import password 123'
        with TestClient(self.app, base_url='http://localhost',
                        client=(f'127.0.1.{index + 1}', 1234)) as member:
            status = member.get('/api/v2/auth/csrf')
            self.assertEqual(200, status.status_code, status.text)
            csrf = status.json()['csrf_token']
            registered = member.post(
                '/api/v2/auth/register',
                headers={'Origin': 'http://localhost', 'X-CSRF-Token': csrf},
                json={'invite_token': invite, 'username': username, 'password': passphrase})
            self.assertEqual(201, registered.status_code, registered.text)
            csrf = member.get('/api/v2/auth/csrf').json()['csrf_token']
            login = member.post(
                '/api/v2/auth/login',
                headers={'Origin': 'http://localhost', 'X-CSRF-Token': csrf},
                json={'username': username, 'password': passphrase})
            self.assertEqual(200, login.status_code, login.text)
            cookie = login.headers.get('set-cookie', '').split(';', 1)[0]
            self.assertTrue(cookie.startswith(self.settings.cookie_name + '='), cookie)
            csrf_token = login.json()['csrf_token']
            headers = {'Origin': 'http://localhost', 'X-CSRF-Token': csrf_token}
            realm = member.get('/api/v2/sources', headers=headers).json()['realm']
            common = dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm)
            enabled = member.put(
                f'/api/v2/sources/{self.plugin_id}/capabilities/FILE_IMPORT',
                headers=headers,
                json=common | dict(enabled=True, installation_id=self.installation))
            self.assertEqual(200, enabled.status_code, enabled.text)
            created = member.post(
                '/api/v2/source-connections', headers=headers,
                json=common | dict(operation_id=str(uuid.uuid4()), plugin_id=self.plugin_id,
                                   capability='FILE_IMPORT', installation_id=self.installation,
                                   display_label=f'Synthetic member {index}',
                                   parser_source_alias=None))
            self.assertEqual(201, created.status_code, created.text)
            return {'username': username, 'cookie': cookie, 'csrf': csrf_token,
                    'token': cookie.split('=', 1)[1],
                    'connection': created.json()['resource']['id']}

    def api_create_set(self, call, ports, index, session):
        port = ports[index % 2]
        origin = f'http://127.0.0.1:{port}'
        status, _, data = call(
            port, 'POST', '/api/v2/import-sets',
            {'operation_id': str(uuid.uuid4()), 'members': [{
                'connection_id': session['connection'], 'installation_id': self.installation,
                'format_version': self.format_version, 'declared_bytes': None}]},
            {'Origin': origin, 'Cookie': session['cookie'], 'X-CSRF-Token': session['csrf'],
             'Content-Type': 'application/json'})
        return status, json.loads(data)

    def reset_quotas(self, session, created_sets):
        """Cancel round sets through the product gateway and run the real cleanup worker."""
        import time
        from kurafolio.persistence.identity import REALM_KEYS
        principal = self.app.state.auth.resolve(session['token'])
        for body in created_sets:
            cancelled = self.app.state.auth.imports.call(
                'cancel_set_v1', principal,
                {'operation_id': str(uuid.uuid4()),
                 'expected_set_revision': str(body['revision']), 'set_id': body['id']},
                deadline=time.monotonic() + 20)
            self.assertEqual('CANCELLED', cancelled['state'])
        self._worker_context = codec.digest(dict(zip(REALM_KEYS, principal.realm)))
        worker = self.worker()
        outstanding = None
        for _ in range(40):
            with self.owner_db.engine.begin() as conn:
                outstanding = int(execute(conn, """SELECT outstanding_sets FROM wl_ingestion.instance_budgets
                    WHERE bucket='storage'""").scalar_one())
            if outstanding == 0:
                break
            worker._cleanup_once()
        self.assertEqual(0, outstanding)

    def test_a07_36_two_api_processes_share_quotas(self):
        """A07-36; AC-IMP-007G-01, AC-IMP-007G-06: two API processes share user/instance limits in 20 rounds."""
        import concurrent.futures
        import threading
        from kurafolio.persistence.context import execute
        self.provision('parser2')
        members = [self.product_member(index) for index in range(7)]
        with self.two_api_processes() as (ports, call, _):
            for iteration in range(20):
                with self.subTest(iteration=iteration):
                    session = members[iteration // 3]
                    barrier = threading.Barrier(10)
                    def create_synchronized(index):
                        barrier.wait(timeout=10)
                        port = ports[index % 2]
                        origin = f'http://127.0.0.1:{port}'
                        status, _, data = call(
                            port, 'POST', '/api/v2/import-sets',
                            {'operation_id': str(uuid.uuid4()), 'members': [{
                                'connection_id': session['connection'],
                                'installation_id': self.installation,
                                'format_version': self.format_version,
                                'declared_bytes': None}]},
                            {'Origin': origin, 'Cookie': session['cookie'],
                             'X-CSRF-Token': session['csrf'],
                             'Content-Type': 'application/json'})
                        return status, json.loads(data)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as pool:
                        results = list(pool.map(create_synchronized, range(10)))
                    created = [body for status, body in results if status == 201]
                    limited = [body for status, body in results
                               if status == 413 and body['error']['code'] == 'import_limit']
                    self.assertEqual((8, 2), (len(created), len(limited)), results)
                    with self.owner_db.engine.begin() as conn:
                        self.assertEqual(8, int(execute(conn, "SELECT count(*) FROM wl_ingestion.sets WHERE state NOT IN ('CANCELLED','EXPIRED','COMMITTED','REJECTED')").scalar_one()))
                        self.assertEqual(8, int(execute(conn, """SELECT outstanding_sets FROM wl_ingestion.instance_budgets
                            WHERE bucket='storage'""").scalar_one()))
                    self.reset_quotas(session, created)

    def test_a07_36_instance_raw_four_across_portfolios(self):
        """A07-36; O07-20: six concurrent different-user uploads across two processes give 4x202 and 2x429, 20 rounds."""
        import concurrent.futures
        import http.client
        import threading
        import time as time_module
        from test_web_v2_import_upload import upload_ack
        for iteration in range(20):
            with self.subTest(iteration=iteration):
                self.provision('parser2')
                members = [self.product_member(index) for index in range(6)]
                entered, entered_lock = [], threading.Lock()
                release = threading.Event()
                def handler(meta, context, raw):
                    with entered_lock:
                        entered.append(meta['job_id'])
                    return upload_ack(meta) if release.wait(timeout=15) else upload_ack(meta)
                with self.two_api_processes(with_handoff=True, handler=handler) as (ports, call, seen):
                    sets = []
                    for index, session in enumerate(members):
                        status, body = self.api_create_set(call, ports, index, session)
                        self.assertEqual(201, status, body)
                        sets.append(body)
                    def upload(index):
                        port = ports[index % 2]
                        origin = f'http://127.0.0.1:{port}'
                        session = members[index]
                        path = RAW.format(set=sets[index]['id'], member=sets[index]['members'][0]['id'])
                        body = f'synthetic raw {index}'.encode()
                        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=40)
                        conn.request('PUT', path, body=body, headers={
                            'Origin': origin, 'Cookie': session['cookie'],
                            'X-CSRF-Token': session['csrf'],
                            'Content-Type': 'application/octet-stream',
                            'Content-Length': str(len(body))})
                        response = conn.getresponse()
                        data = response.read()
                        status = response.status
                        conn.close()
                        return status, json.loads(data) if data else None
                    barrier = threading.Barrier(6)
                    def upload_synchronized(index):
                        barrier.wait(timeout=10)
                        return upload(index)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=6) as pool:
                        futures = [pool.submit(upload_synchronized, index) for index in range(6)]
                        deadline = time_module.monotonic() + 15
                        while time_module.monotonic() < deadline:
                            with entered_lock:
                                arrived = len(entered)
                            done = sum(1 for future in futures if future.done())
                            if arrived == 4 and done >= 2:
                                break
                            time_module.sleep(0.02)
                        release.set()
                        results = [future.result(timeout=30) for future in futures]
                    self.assertEqual(4, len(entered))
                    self.assertEqual(4, len(seen))
                    statuses = sorted(status for status, _ in results)
                    self.assertEqual([202] * 4 + [429] * 2, statuses, results)
                    busy = [body for status, body in results if status == 429]
                    self.assertEqual(['import_busy'] * 2, [b['error']['code'] for b in busy])
                    with self.owner_db.engine.begin() as conn:
                        self.assertEqual(4, int(execute(conn, """SELECT lease_count FROM wl_ingestion.instance_budgets
                            WHERE bucket='raw'""").scalar_one()))

    def test_a07_36_instance_sets_64_across_portfolios(self):
        """A07-36; AC-IMP-007G-01, AC-IMP-007G-06: instance outstanding sets limit is 64 across portfolios."""
        import concurrent.futures
        import threading
        self.provision('parser2')
        members = [self.product_member(index) for index in range(9)]
        with self.two_api_processes() as (ports, call, _):
            for index in range(8):
                for _ in range(7):
                    status, body = self.api_create_set(call, ports, index, members[index])
                    self.assertEqual(201, status, body)
            with self.owner_db.engine.begin() as conn:
                self.assertEqual(56, int(execute(conn, """SELECT outstanding_sets FROM wl_ingestion.instance_budgets
                    WHERE bucket='storage'""").scalar_one()))
            barrier = threading.Barrier(9)
            def create_synchronized(index):
                barrier.wait(timeout=10)
                return self.api_create_set(call, ports, index, members[index])
            with concurrent.futures.ThreadPoolExecutor(max_workers=9) as pool:
                results = list(pool.map(create_synchronized, range(9)))
            created = [body for status, body in results if status == 201]
            limited = [body for status, body in results
                       if status == 413 and body['error']['code'] == 'import_limit']
            self.assertEqual((8, 1), (len(created), len(limited)), results)
            with self.owner_db.engine.begin() as conn:
                self.assertEqual(64, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.sets').scalar_one()))
                self.assertEqual(64, int(execute(conn, """SELECT outstanding_sets FROM wl_ingestion.instance_budgets
                    WHERE bucket='storage'""").scalar_one()))

    def test_a07_36_same_user_raw_parallel_is_one(self):
        """A07-36; O07-20: two concurrent same-user uploads across two processes give one 202 and one 429, 20 rounds."""
        import concurrent.futures
        import http.client
        import threading
        import time as time_module
        from test_web_v2_import_upload import upload_ack
        for iteration in range(20):
            with self.subTest(iteration=iteration):
                self.provision('parser2')
                member = dict(self.create_body['members'][0])
                set_result = self.create_set(members=[member, dict(member)])
                entered, entered_lock = [], threading.Lock()
                release = threading.Event()
                def handler(meta, context, raw):
                    with entered_lock:
                        entered.append(meta['job_id'])
                    return upload_ack(meta) if release.wait(timeout=15) else upload_ack(meta)
                with self.two_api_processes(with_handoff=True, handler=handler) as (ports, call, seen):
                    sessions = [self.api_login(call, port) for port in ports]
                    def upload(port_index):
                        port = ports[port_index]
                        origin, cookie, csrf = sessions[port_index]
                        member_id = set_result['members'][port_index]['id']
                        path = RAW.format(set=set_result['id'], member=member_id)
                        body = b'synthetic same-user raw'
                        conn = http.client.HTTPConnection('127.0.0.1', port, timeout=40)
                        conn.request('PUT', path, body=body, headers={
                            'Origin': origin, 'Cookie': cookie, 'X-CSRF-Token': csrf,
                            'Content-Type': 'application/octet-stream',
                            'Content-Length': str(len(body))})
                        response = conn.getresponse()
                        data = response.read()
                        status = response.status
                        conn.close()
                        return status, json.loads(data) if data else None
                    barrier = threading.Barrier(2)
                    def upload_synchronized(index):
                        barrier.wait(timeout=10)
                        return upload(index)
                    with concurrent.futures.ThreadPoolExecutor(max_workers=2) as pool:
                        futures = [pool.submit(upload_synchronized, index) for index in range(2)]
                        deadline = time_module.monotonic() + 15
                        while time_module.monotonic() < deadline:
                            with entered_lock:
                                arrived = len(entered)
                            done = sum(1 for future in futures if future.done())
                            if arrived == 1 and done >= 1:
                                break
                            time_module.sleep(0.02)
                        release.set()
                        results = [future.result(timeout=30) for future in futures]
                    self.assertEqual(1, len(entered))
                    self.assertEqual(1, len(seen))
                    statuses = sorted(status for status, _ in results)
                    self.assertEqual([202, 429], statuses, results)
                    busy = [body for status, body in results if status == 429][0]
                    self.assertEqual('import_busy', busy['error']['code'])
                    with self.owner_db.engine.begin() as conn:
                        self.assertEqual(1, int(execute(conn, """SELECT lease_count FROM wl_ingestion.quotas
                            WHERE tenant_id=:t AND portfolio_id=:p AND bucket='raw'""",
                            t=self.tenant, p=self.portfolio).scalar_one()))

    def test_a07_36_rate_sharing_two_api_processes(self):
        """A07-36; AC-IMP-007G-01, AC-IMP-007G-06: user read rate is shared by two API processes."""
        self.provision('parser2')
        with self.two_api_processes() as (ports, call, _):
            sessions = [self.api_login(call, port) for port in ports]
            for index in range(60):
                port_index = index % 2
                port = ports[port_index]
                origin, cookie, _ = sessions[port_index]
                status, _, data = call(port, 'GET', '/api/v2/import-sets',
                                       headers={'Origin': origin, 'Cookie': cookie})
                self.assertEqual(200, status, data)
            for port_index, port in enumerate(ports):
                origin, cookie, _ = sessions[port_index]
                status, _, data = call(port, 'GET', '/api/v2/import-sets',
                                       headers={'Origin': origin, 'Cookie': cookie})
                self.assertEqual(429, status, data)
                self.assertEqual('import_busy', json.loads(data)['error']['code'])

    def test_a07_36_shared_bounds_and_code_only_errors(self):
        """A07-36; AC-IMP-007G-01, AC-IMP-007G-06: quotas, rates, locales and worker restart."""
        self.provision('parser2')
        # Read rate: 60 user admissions per window, then generic import_busy.
        for index in range(60):
            self.assertEqual(200, self.client.get('/api/v2/import-sets').status_code, index)
        limited = self.client.get('/api/v2/import-sets')
        self.assertEqual(429, limited.status_code, limited.text)
        self.assertEqual('import_busy', limited.json()['error']['code'])
        self.provision('parser2')
        # Per-user outstanding sets cap is 8.
        for _ in range(8):
            self.create_set()
        before = self.counts()
        before_rows = self.financial_rows()
        over = self.create_set(expect=413)
        self.assertEqual('import_limit', over.json()['error']['code'])
        self.assert_financial_prestate(before_rows, before)
        # Error DTO carries fixed code/message/request id only; no float finance.
        error = over.json()
        self.assertEqual({'error'}, set(error))
        self.assertEqual({'code', 'message', 'request_id'}, set(error['error']))
        self.assertNotRegex(over.text, r'\d+\.\d+')
        self.assertNotIn('/api/', over.text)
        # Cleanup after restart releases the storage reservation exactly once.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        accepted = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, accepted.status_code, accepted.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('pending', execute(conn, """SELECT cleanup_state FROM wl_ingestion.sets
                WHERE id=:id""", id=set_result['id']).scalar_one())
            quota = execute(conn, """SELECT outstanding_sets,reserved_bytes FROM wl_ingestion.quotas
                WHERE tenant_id=:t AND portfolio_id=:p AND bucket='storage'""",
                            t=self.tenant, p=self.portfolio).one()
            self.assertEqual((1, 16777216), (int(quota[0]), int(quota[1])))
        restarted = self.worker()
        restarted._cleanup_once()
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('complete', execute(conn, """SELECT cleanup_state FROM wl_ingestion.sets
                WHERE id=:id""", id=set_result['id']).scalar_one())
            quota = execute(conn, """SELECT outstanding_sets,reserved_bytes FROM wl_ingestion.quotas
                WHERE tenant_id=:t AND portfolio_id=:p AND bucket='storage'""",
                            t=self.tenant, p=self.portfolio).one()
            self.assertEqual((0, 0), (int(quota[0]), int(quota[1])))
        restarted._cleanup_once()
        # Preview and receipt DTOs carry financial amounts/counters as strings and no floats.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        preview_dto = self.client.get(
            f"/api/v2/import-previews/{review['id']}", headers=self.headers)
        self.assertEqual(200, preview_dto.status_code, preview_dto.text)
        preview_json = json.loads(
            preview_dto.text,
            parse_float=lambda _: (_ for _ in ()).throw(AssertionError('preview float')))
        accepted = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, accepted.status_code, accepted.text)
        receipt_json = json.loads(
            accepted.text,
            parse_float=lambda _: (_ for _ in ()).throw(AssertionError('receipt float')))
        receipt_get = self.client.get(
            f"/api/v2/import-receipts/{accepted.json()['id']}", headers=self.headers)
        self.assertEqual(200, receipt_get.status_code, receipt_get.text)
        receipt_get_json = json.loads(
            receipt_get.text,
            parse_float=lambda _: (_ for _ in ()).throw(AssertionError('receipt get float')))
        decimal_keys = {'amount', 'quantity', 'cost', 'price'}
        counter_keys = {'accepted_generation', 'mapping_generation', 'new_facts',
                        'historical_facts', 'duplicates'}
        def check_strings(node):
            if isinstance(node, dict):
                for key, child in node.items():
                    if key in decimal_keys and child is not None:
                        self.assertIs(type(child), str, (key, child))
                    if key in counter_keys:
                        self.assertIs(type(child), str, (key, child))
                    check_strings(child)
            elif isinstance(node, list):
                for child in node:
                    check_strings(child)
        for document in (preview_json, receipt_json, receipt_get_json):
            check_strings(document)
        # Locale catalogs are valid complete contracts for all three locales.
        from kurafolio import i18n
        self.assertEqual({'locales': ['en-CA', 'zh-TW', 'zh-CN'],
                          'messages': len(i18n.catalog('en-CA'))}, i18n.validate_catalogs())
        titles = {}
        for locale in ('en-CA', 'zh-TW', 'zh-CN'):
            self.assertEqual(locale, i18n.normalize_locale(locale))
            with i18n.presentation_context(locale):
                titles[locale] = i18n.sheet_title('資產總覽')
                metadata = i18n.current_context().metadata()
                self.assertEqual(locale, metadata['locale'])
                self.assertEqual(1, metadata['catalog_schema_version'])
        self.assertEqual('Overview', titles['en-CA'])
        self.assertEqual('資產總覽', titles['zh-TW'])
        self.assertEqual('资产总览', titles['zh-CN'])


if __name__ == '__main__':
    unittest.main()
