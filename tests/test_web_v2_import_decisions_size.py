"""Acceptance tests for IMP-119: the decisions request body size limit."""
import asyncio
import importlib.util
import json
import re
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

U = 'ffffffff-ffff-4fff-bfff-ffffffffffff'
H = 'f' * 64
A = '\U0001F4C8'
ID = '10000000-0000-4000-8000-000000000001'
ANON_TOKEN = 'z' * 43
DECISIONS = '/api/v2/import-sets/' + ID + '/decisions'
UPLOAD = '/api/v2/import-sets/' + ID + '/members/' + ID + '/raw'


def mapping():
    return {'member_id': U, 'entity_kind': 'instrument', 'local_id': '99999',
            'target': {'mode': 'existing', 'id': U, 'version': H}}


def entity_proposal():
    return {'member_id': U, 'kind': 'instrument', 'local_id': '99999',
            'id': U, 'version': H}


def evidence():
    return {'form': 'incoming', 'member_id': U, 'collection': 'membership',
            'local_id': '99999'}


def authority():
    return {'kind': 'historical_only', 'left': evidence(), 'right': evidence(),
            'evidence_reference': A * 256}


def parent():
    return {'member_id': U, 'collection': 'membership', 'local_id': '99999',
            'parent_revision_id': U, 'reason': A * 160}


def closure(index):
    return {'account_id': f'{index + 1:08x}-0000-4000-8000-000000000000',
            'choice': 'close'}


def decide_body(*, version, mappings=0, new_entities=0, authorities=0, parents=0,
                closures=0, set_id=ID, operation_id=U,
                expected_set_revision='9223372036854775807'):
    decisions = {
        'version': version,
        'operation_id': operation_id,
        'expected_set_revision': expected_set_revision,
        'mappings': [mapping() for _ in range(mappings)],
        'new_entities': [entity_proposal() for _ in range(new_entities)],
        'authorities': [authority() for _ in range(authorities)],
        'parents': [parent() for _ in range(parents)],
    }
    if version == 2:
        decisions['closures'] = [closure(index) for index in range(closures)]
    return {'set_id': set_id, 'decisions': decisions}


def compact(value):
    return json.dumps(value, ensure_ascii=False, separators=(',', ':')).encode('utf-8')


LARGEST_V1 = decide_body(version=1, mappings=128, new_entities=128, authorities=128,
                         parents=128)
LARGEST_V2 = decide_body(version=2, mappings=128, new_entities=128, authorities=128,
                         parents=128, closures=128)

OTHER_UNSAFE = [
    ('POST', '/api/v2/auth/setup', True),
    ('POST', '/api/v2/auth/register', True),
    ('POST', '/api/v2/auth/login', True),
    ('POST', '/api/v2/auth/invitation-status', True),
    ('POST', '/api/v2/auth/activity', False),
    ('POST', '/api/v2/auth/logout', False),
    ('POST', '/api/v2/auth/password', False),
    ('POST', '/api/v2/admin/invitations', False),
    ('POST', '/api/v2/admin/invitations/{id}/revoke', False),
    ('POST', '/api/v2/source-connections', False),
    ('POST', '/api/v2/import-sets', False),
    ('POST', '/api/v2/import-sets/{id}/cancel', False),
    ('POST', '/api/v2/import-previews/{id}/confirm', False),
    ('POST', '/api/v2/market/refresh', False),
    ('POST', '/api/v2/exports', False),
    ('PUT', '/api/v2/sources/{id}/capabilities/{id}', False),
    ('PUT', '/api/v2/source-connections/{id}', False),
    ('PUT', '/api/v2/me/preferences', False),
]


def concrete(template):
    return template.replace('{id}', ID)


def normalize_route(pattern):
    text = pattern.pattern if hasattr(pattern, 'pattern') else pattern
    if text.endswith(r'\Z'):
        text = text[:-2]
    text = re.sub(r'\[\^/\]\+', '{id}', text)
    return re.sub(r'\{[^/{}]+\}', '{id}', text)


def unsafe_route_tables():
    from kurafolio.web_v2 import api
    found = set()

    def add(path, methods):
        for method in methods:
            if method not in {'GET', 'HEAD', 'OPTIONS'}:
                found.add((method, concrete(normalize_route(path))))

    for path, methods in api.ROUTES.items():
        add(path, methods)
    for pattern, methods in api.DYNAMIC:
        add(pattern, methods)
    for path, methods in api.SOURCE_ROUTES.items():
        add(path, methods)
    for pattern, methods in api.SOURCE_DYNAMIC:
        add(pattern, methods)
    for path, methods in api.IMPORT_ROUTES.items():
        add(path, methods)
    for pattern, methods in api.IMPORT_DYNAMIC:
        add(pattern, methods)
    for path, methods in api.ANALYSIS_ROUTES.items():
        add(path, methods)
    for path, methods in api.MARKET_ROUTES.items():
        add(path, methods)
    for path, methods in api.EXPORT_ROUTES.items():
        add(path, methods)
    for pattern, methods in api.EXPORT_DYNAMIC:
        add(pattern, methods)
    add(api.INVITATION_STATUS, ('POST',))
    add(api.PREFERENCES, ('GET', 'PUT'))
    return found


def auth_class():
    from test_web_v2_imports import FakeAuth

    class SizeAuth(FakeAuth):
        def resolve(self, token):
            if token == ANON_TOKEN:
                self.calls.append(('resolve', token))
                return None
            return super().resolve(token)

        def admin(self, principal):
            pass

    return SizeAuth


@unittest.skipUnless(importlib.util.find_spec('fastapi') and importlib.util.find_spec('pwdlib'),
                     'Optional Web dependencies required')
class DecisionsSizeTests(unittest.TestCase):
    def make_app(self):
        from kurafolio.web_v2.api import create_app
        settings = SimpleNamespace(schema_profile='ingestion', origin='http://localhost',
                                   host='localhost', secure=False, cookie_name='session')
        with patch('kurafolio.web_v2.api.Auth', auth_class()):
            app = create_app(settings)
        self.addCleanup(app.state.auth.close)
        return app, app.state.auth

    def headers(self, *, length=None, token='x' * 43, origin='http://localhost',
                csrf='a' * 64, extra=()):
        items = [(b'host', b'localhost'), (b'origin', origin.encode()),
                 (b'content-type', b'application/json')]
        if token is not None:
            items.append((b'cookie', f'session={token}'.encode()))
        if csrf is not None:
            items.append((b'x-csrf-token', csrf.encode()))
        if length is not None:
            items.append((b'content-length', str(length).encode()))
        return items + list(extra)

    def test_ac_01_maximum_valid_decisions_reach_handler_unchanged(self):
        """AC-IMP-119-01."""
        from test_web_v2_import_upload import chunk, raw_asgi
        cases = [
            ('128 mappings, version 1', decide_body(version=1, mappings=128)),
            ('largest version 1', LARGEST_V1),
            ('largest version 2', LARGEST_V2),
        ]
        self.assertEqual(len(compact(LARGEST_V1)), 332265)
        self.assertEqual(len(compact(LARGEST_V2)), 341366)
        for name, value in cases:
            with self.subTest(case=name):
                app, auth = self.make_app()
                body = compact(value)
                status, _, response, _ = asyncio.run(raw_asgi(
                    app, DECISIONS, self.headers(length=len(body)), chunks=[chunk(body)]))
                self.assertEqual(status, 202, response)
                calls = [(called, payload) for called, payload in auth.calls
                         if called == 'decide_set_v1']
                self.assertEqual(len(calls), 1)
                self.assertEqual(calls[0][1], value)

    def test_ac_02_bound_whitespace_and_oversize_refusals(self):
        """AC-IMP-119-02."""
        from test_web_v2_import_upload import chunk, raw_asgi
        largest = compact(LARGEST_V2)
        self.assertEqual(len(largest), 341366)
        # Valid largest body padded with trailing spaces to exactly the bound.
        app, auth = self.make_app()
        padded = largest + b' ' * (524288 - len(largest))
        self.assertEqual(len(padded), 524288)
        status, _, response, reads = asyncio.run(raw_asgi(
            app, DECISIONS, self.headers(length=len(padded)), chunks=[chunk(padded)]))
        self.assertEqual(status, 202, response)
        self.assertEqual(sum(1 for called, _ in auth.calls if called == 'decide_set_v1'), 1)
        self.assertEqual(reads, 1)
        # Exactly the bound of spaces is read and parsed before failing validation.
        app, auth = self.make_app()
        spaces = b' ' * 524288
        status, _, response, reads = asyncio.run(raw_asgi(
            app, DECISIONS, self.headers(length=len(spaces)), chunks=[chunk(spaces)]))
        self.assertEqual((status, response['error']['code'], reads), (422, 'invalid_input', 1))
        # Declared over the bound: no body byte read.
        app, _ = self.make_app()
        status, _, response, reads = asyncio.run(raw_asgi(
            app, DECISIONS, self.headers(length=524289), chunks=None))
        self.assertEqual((status, response['error']['code'], reads), (413, 'body_too_large', 0))
        chunks = ([chunk(b' ' * 65536, True) for _ in range(8)]
                  + [chunk(b' ', True), chunk(b' ', False)])
        # No Content-Length: reading stops at the chunk crossing the bound.
        app, _ = self.make_app()
        status, _, response, reads = asyncio.run(raw_asgi(
            app, DECISIONS, self.headers(), chunks=chunks))
        self.assertEqual((status, response['error']['code'], reads), (413, 'body_too_large', 9))
        # Understated Content-Length: reading also stops at the crossing chunk.
        app, _ = self.make_app()
        status, _, response, reads = asyncio.run(raw_asgi(
            app, DECISIONS, self.headers(length=100), chunks=chunks))
        self.assertEqual((status, response['error']['code'], reads), (413, 'body_too_large', 9))
        # Content-Length with Transfer-Encoding is refused before any body read.
        app, _ = self.make_app()
        mixed = self.headers(length=len(largest),
                             extra=[(b'transfer-encoding', b'chunked')])
        status, _, response, reads = asyncio.run(raw_asgi(
            app, DECISIONS, mixed, chunks=None))
        self.assertEqual((status, response['error']['code'], reads), (400, 'invalid_length', 0))

    def test_ac_03_other_unsafe_routes_keep_json_bound(self):
        """AC-IMP-119-03."""
        from test_web_v2_import_upload import chunk, raw_asgi
        expected_table = {(method, concrete(template)) for method, template, _ in OTHER_UNSAFE}
        self.assertEqual(unsafe_route_tables(),
                         expected_table | {('PUT', DECISIONS), ('PUT', UPLOAD)})
        self.assertEqual(len(OTHER_UNSAFE), 18)
        spaces = b' ' * 16384
        streamed = [chunk(spaces, True), chunk(b' ', True), chunk(b' ', False)]
        for method, template, anonymous in OTHER_UNSAFE:
            path = concrete(template)
            token = ANON_TOKEN if anonymous else 'x' * 43
            with self.subTest(method=method, path=template, case='declared-over'):
                app, _ = self.make_app()
                status, _, response, reads = asyncio.run(raw_asgi(
                    app, path, self.headers(length=16385, token=token), method=method,
                    chunks=None))
                self.assertEqual((status, response['error']['code'], reads),
                                 (413, 'body_too_large', 0))
            with self.subTest(method=method, path=template, case='declared-bound'):
                app, _ = self.make_app()
                status, _, response, reads = asyncio.run(raw_asgi(
                    app, path, self.headers(length=16384, token=token), method=method,
                    chunks=[chunk(spaces)]))
                self.assertEqual((status, response['error']['code'], reads),
                                 (422, 'invalid_input', 1))
            for case, length in (('streamed-no-length', None),
                                 ('streamed-understated-length', 100)):
                with self.subTest(method=method, path=template, case=case):
                    app, _ = self.make_app()
                    status, _, response, reads = asyncio.run(raw_asgi(
                        app, path, self.headers(length=length, token=token),
                        method=method, chunks=streamed))
                    self.assertEqual((status, response['error']['code'], reads),
                                     (413, 'body_too_large', 2))

    def test_ac_05_refusals_before_read_and_read_timeout(self):
        """AC-IMP-119-05."""
        from test_web_v2_import_upload import chunk, raw_asgi
        from kurafolio.web_v2.auth import RequestError
        cases = [
            ('origin', {'origin': 'http://wrong'}, None, (403, 'origin_rejected')),
            ('session', {'token': None}, None, (401, 'authentication_required')),
            ('csrf', {'csrf': 'b' * 64}, None, (403, 'csrf_rejected')),
            ('admit', {}, RequestError('import_busy', 429), (429, 'import_busy')),
        ]
        for name, header_options, failure, expected in cases:
            with self.subTest(case=name):
                app, auth = self.make_app()
                auth.admit_failure = failure
                headers = self.headers(length=341366, **header_options)
                status, _, response, reads = asyncio.run(raw_asgi(
                    app, DECISIONS, headers, chunks=None))
                self.assertEqual((status, response['error']['code'], reads),
                                 (*expected, 0))
        app, auth = self.make_app()
        clock = {'now': time.monotonic()}

        def timed_chunks():
            clock['now'] += 11
            yield chunk(b' ', True)

        with patch('kurafolio.web_v2.api.time',
                   SimpleNamespace(monotonic=lambda: clock['now'])):
            status, _, response, reads = asyncio.run(raw_asgi(
                app, DECISIONS, self.headers(length=341366), chunks=timed_chunks()))
        self.assertEqual((status, response['error']['code'], reads),
                         (408, 'request_timeout', 1))
        self.assertFalse(any(called == 'decide_set_v1' for called, _ in auth.calls))
