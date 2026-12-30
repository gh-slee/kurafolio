"""HTTP contract tests for the market routes (AC-MKT-009B-06, AC-MKT-009B-09)."""
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if not all(importlib.util.find_spec(name) for name in ('fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional Web dependencies required')

from kurafolio.web_v2 import schemas
from tests.test_web_v2_imports import FakeAuth, ID

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests/fixtures/web_v2/market-openapi.json'
CURRENCIES = '/api/v2/currencies'
STATUS = '/api/v2/market/status'
REFRESH = '/api/v2/market/refresh'


def status_payload():
    return {
        'as_of': '2026-11-06T20:45:00.000000Z',
        'last_checked_at': '2026-11-06T21:00:00.000000Z',
        'running': False,
        'refresh_available': True,
        'completed_round': '1',
        'listings': [
            {'key': 'XTSE:VEQT', 'kind': 'security', 'mic': 'XTSE', 'symbol': 'VEQT',
             'status': 'fresh', 'price': {'amount': '41.27', 'currency': 'CAD'},
             'as_of': '2026-11-06T20:45:00.000000Z',
             'checked_at': '2026-11-06T21:00:00.000000Z', 'reason': None,
             'needs_newer_import': False},
            {'key': None, 'kind': 'security', 'mic': 'XBAD', 'symbol': 'BAD TICKER',
             'status': 'unavailable', 'price': None, 'as_of': None, 'checked_at': None,
             'reason': 'listing_unsupported', 'needs_newer_import': False},
        ],
    }


def refresh_payload():
    return {'outcome': 'queued', 'round': '2',
            'checked_at': '2026-11-06T21:00:00.000000Z', 'running': True}


class FakeMarketService:
    def __init__(self):
        self.calls = []
        self.response = None

    def status(self, principal):
        self.calls.append(('status', principal))
        return status_payload()

    def refresh(self, principal):
        self.calls.append(('refresh', principal))
        if self.response is not None:
            return self.response
        return 202, refresh_payload()


class MarketHttpTests(unittest.TestCase):
    def client(self, profile='ingestion', *, authenticated=True):
        from fastapi.testclient import TestClient
        from kurafolio.web_v2.api import create_app
        settings = SimpleNamespace(schema_profile=profile, origin='http://localhost',
                                   host='localhost', secure=False, cookie_name='session')
        with patch('kurafolio.web_v2.api.Auth', FakeAuth):
            app = create_app(settings)
        service = FakeMarketService()
        app.state.market = service
        client = TestClient(app, base_url=settings.origin)
        self.addCleanup(client.close)
        if authenticated:
            client.cookies.set('session', 'x' * 43)
        return client, app, service

    def headers(self):
        return {'Origin': 'http://localhost', 'X-CSRF-Token': 'a' * 64}

    def assert_error(self, response, expected):
        self.assertEqual((response.status_code, response.json()['error']['code']), expected)

    def test_ac_mkt_009b_09_routes_absent_on_other_profiles_and_response_dtos(self):
        """AC-MKT-009B-09: identity/sources keep 404 without Auth; ingestion validates DTOs."""
        for profile in ('identity', 'sources'):
            client, _, service = self.client(profile)
            for method, path in (('get', STATUS), ('post', REFRESH)):
                kwargs = {} if method == 'get' else {'json': {}, 'headers': self.headers()}
                response = getattr(client, method)(path, **kwargs)
                self.assert_error(response, (404, 'not_found'))
            self.assertEqual(service.calls, [])
            document = client.get('/api/v2/openapi.json').json()
            self.assertNotIn(STATUS, document['paths'])
            self.assertNotIn(REFRESH, document['paths'])
        client, _, service = self.client()
        response = client.get(STATUS)
        self.assertEqual(response.status_code, 200, response.text)
        schemas.MarketStatus.model_validate(response.json())
        self.assertEqual(response.headers['cache-control'], 'no-store, private')
        response = client.post(REFRESH, json={}, headers=self.headers())
        self.assertEqual(response.status_code, 202, response.text)
        schemas.MarketRefresh.model_validate(response.json())
        self.assertEqual([call[0] for call in service.calls], ['status', 'refresh'])
        for outcome, status, code in (('joined', 202, '1'), ('recent', 200, '1'),
                                      ('unavailable', 200, None)):
            service.response = (status, {'outcome': outcome, 'round': code,
                                         'checked_at': None, 'running': outcome in ('joined',)})
            response = client.post(REFRESH, json={}, headers=self.headers())
            self.assertEqual(response.status_code, status)
            schemas.MarketRefresh.model_validate(response.json())

    def test_ac_mkt_009b_06_methods_query_security_and_invalid_body(self):
        """AC-MKT-009B-06: 405 Allow, query 422, origin/CSRF/media/body checks and 401."""
        client, _, service = self.client()
        response = client.get(REFRESH)
        self.assertEqual((response.status_code, response.headers['Allow']), (405, 'POST'))
        response = client.request('POST', STATUS, json={}, headers=self.headers())
        self.assertEqual((response.status_code, response.headers['Allow']), (405, 'GET'))
        for method, path in (('get', STATUS + '?x=1'), ('post', REFRESH + '?x=1')):
            kwargs = {} if method == 'get' else {'json': {}, 'headers': self.headers()}
            self.assert_error(getattr(client, method)(path, **kwargs), (422, 'invalid_input'))
        missing_origin = client.post(REFRESH, json={}, headers={'X-CSRF-Token': 'a' * 64})
        self.assert_error(missing_origin, (403, 'origin_rejected'))
        missing_csrf = client.post(REFRESH, json={}, headers={'Origin': 'http://localhost'})
        self.assert_error(missing_csrf, (403, 'csrf_rejected'))
        wrong_media = client.post(REFRESH, content=b'{}',
                                  headers=self.headers() | {'Content-Type': 'text/plain'})
        self.assert_error(wrong_media, (415, 'unsupported_media_type'))
        extra = client.post(REFRESH, json={'x': 1}, headers=self.headers())
        self.assert_error(extra, (422, 'invalid_input'))
        non_object = client.post(REFRESH, json=[], headers=self.headers())
        self.assert_error(non_object, (422, 'invalid_input'))
        self.assertEqual(service.calls, [])
        fresh, _, _ = self.client(authenticated=False)
        self.assert_error(fresh.get(STATUS), (401, 'authentication_required'))
        self.assert_error(fresh.post(REFRESH, json={}, headers=self.headers()),
                          (401, 'authentication_required'))

    def test_ac_mkt_009b_09_market_openapi_matches_frozen_fixture(self):
        """AC-MKT-009B-09: the market contract matches the exported fixture."""
        with TemporaryDirectory() as directory:
            output = Path(directory) / 'market.json'
            subprocess.run([sys.executable, str(ROOT / 'scripts/export_web_v2_market_schema.py'),
                            '--output', str(output)], check=True, capture_output=True)
            self.assertEqual(output.read_bytes(), FIXTURE.read_bytes())
        frozen = json.loads(FIXTURE.read_text())
        self.assertEqual(set(frozen['paths']), {STATUS, REFRESH, CURRENCIES})
        self.assertEqual(sorted(frozen['paths'][STATUS]), ['get'])
        self.assertEqual(sorted(frozen['paths'][REFRESH]), ['post'])
        self.assertEqual(sorted(frozen['paths'][CURRENCIES]), ['get'])
        client, _, _ = self.client()
        live = client.get('/api/v2/openapi.json').json()
        for path in (STATUS, REFRESH, CURRENCIES):
            self.assertEqual(live['paths'][path], frozen['paths'][path])
        for name in ('MarketListing', 'MarketRefresh', 'MarketRefreshRequest', 'MarketStatus',
                     'Currencies', 'CurrencyItem', 'CurrencyNames'):
            self.assertEqual(live['components']['schemas'][name],
                             frozen['components']['schemas'][name])
        self.assertEqual(
            set(frozen['components']['schemas']['MarketStatus']['properties']),
            {'as_of', 'last_checked_at', 'running', 'refresh_available', 'completed_round', 'listings'})
        self.assertEqual(
            set(frozen['components']['schemas']['MarketListing']['properties']),
            {'key', 'kind', 'mic', 'symbol', 'status', 'price', 'as_of', 'checked_at',
             'reason', 'needs_newer_import'})
        self.assertEqual(
            set(frozen['components']['schemas']['MarketRefresh']['properties']),
            {'outcome', 'round', 'checked_at', 'running'})


class MarketRefreshCliWiringTests(unittest.TestCase):
    def test_refresh_market_uses_fx_runtime_check(self):
        """F1: refresh-market calls the 0012 market runtime check, not an earlier copy."""
        import contextlib
        import os
        from types import SimpleNamespace
        from kurafolio.web_v2.__main__ import _refresh_market

        calls = []

        class Engine:
            @contextlib.contextmanager
            def begin(self):
                yield object()

        class Store:
            engine = Engine()
            def close(self):
                calls.append('close')

        class Runner:
            def __init__(self, *args, **kwargs):
                calls.append('runner')
            def tick(self):
                return {'leader': True, 'round': 1}

        def fx_check(conn):
            calls.append(('fx', conn))

        def streams_check(conn):
            calls.append(('streams', conn))

        args = SimpleNamespace(market_file=Path('market.conninfo'),
                               market_config=Path('market.json'),
                               refresh_config=None, once=True)
        env = {key: '' for key in os.environ if key.startswith('PG')}
        with patch.dict(os.environ, env, clear=False), \
                patch('kurafolio.market.config.MarketSettings.from_file',
                      return_value=SimpleNamespace(max_requests_per_minute=1)), \
                patch('kurafolio.market.config.build_quote_service',
                      return_value=SimpleNamespace(provider=None)), \
                patch('kurafolio.market.refresh_config.RefreshSettings.from_mapping',
                      return_value=SimpleNamespace(lease_seconds=90)), \
                patch('kurafolio.persistence.config.PostgresConfig.from_secret_file',
                      return_value=object()), \
                patch('kurafolio.market.store.MarketStore.from_config',
                      return_value=Store()), \
                patch('kurafolio.market.refresh.RefreshRunner', Runner), \
                patch('kurafolio.persistence.fx_migration.verify_market_runtime',
                      fx_check), \
                patch('kurafolio.persistence.streams_migration.verify_market_runtime',
                      streams_check), \
                patch('kurafolio.persistence.scale_migration.verify_market_runtime',
                      scale_check), \
                patch('builtins.print'):
            self.assertEqual(0, _refresh_market(args))
        self.assertEqual([item[0] if isinstance(item, tuple) else item for item in calls],
                         ['fx', 'runner', 'close'])


if __name__ == '__main__':
    unittest.main()
