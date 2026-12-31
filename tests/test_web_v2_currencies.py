"""Currency list service and HTTP contract tests for MKT-009C."""
from contextlib import contextmanager
from datetime import date, datetime, timezone
from decimal import Decimal
import importlib.util
import json
from pathlib import Path
import socket
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

if not all(importlib.util.find_spec(name) for name in ('fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional Web dependencies required')

from kurafolio.market.contract import FxRate
from kurafolio.market.currencies import CURRENCY_NAMES, DISPLAY_CURRENCIES, MINOR_DIGITS
from kurafolio.market.store import StoredFx
from kurafolio.projection.references import FixedReferences, ReferenceSnapshot
from kurafolio.web_v2 import schemas
from kurafolio.web_v2.currencies import CurrenciesService
from tests.test_web_v2_imports import FakeAuth

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = ROOT / 'tests/fixtures/web_v2/market-openapi.json'
NOW = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
DAY = date(2026, 1, 9)
EXPECTED_CURRENCY_NAMES = {
    'CAD': {'en-CA': 'Canadian dollar', 'zh-TW': '\u52a0\u5e63', 'zh-CN': '\u52a0\u5143'},
    'USD': {'en-CA': 'US dollar', 'zh-TW': '\u7f8e\u5143', 'zh-CN': '\u7f8e\u5143'},
    'TWD': {'en-CA': 'New Taiwan dollar', 'zh-TW': '\u65b0\u53f0\u5e63', 'zh-CN': '\u65b0\u53f0\u5e01'},
    'EUR': {'en-CA': 'Euro', 'zh-TW': '\u6b50\u5143', 'zh-CN': '\u6b27\u5143'},
    'GBP': {'en-CA': 'British pound', 'zh-TW': '\u82f1\u938a', 'zh-CN': '\u82f1\u9551'},
    'JPY': {'en-CA': 'Japanese yen', 'zh-TW': '\u65e5\u5713', 'zh-CN': '\u65e5\u5143'},
    'AUD': {'en-CA': 'Australian dollar', 'zh-TW': '\u6fb3\u5e63', 'zh-CN': '\u6fb3\u5143'},
    'CHF': {'en-CA': 'Swiss franc', 'zh-TW': '\u745e\u58eb\u6cd5\u90ce', 'zh-CN': '\u745e\u58eb\u6cd5\u90ce'},
    'HKD': {'en-CA': 'Hong Kong dollar', 'zh-TW': '\u6e2f\u5e63', 'zh-CN': '\u6e2f\u5143'},
    'SGD': {'en-CA': 'Singapore dollar', 'zh-TW': '\u65b0\u52a0\u5761\u5e63', 'zh-CN': '\u65b0\u52a0\u5761\u5143'},
    'CNY': {'en-CA': 'Chinese yuan', 'zh-TW': '\u4eba\u6c11\u5e63', 'zh-CN': '\u4eba\u6c11\u5e01'},
    'KRW': {'en-CA': 'South Korean won', 'zh-TW': '\u97d3\u5143', 'zh-CN': '\u97e9\u5143'},
}

ORACLE = (
    ("boc", "USD", "CAD", "1.40"), ("boc", "TWD", "CAD", "0.04375"),
    ("boc", "EUR", "CAD", "1.50"), ("boc", "GBP", "CAD", "1.80"),
    ("boc", "JPY", "CAD", "0.0090"), ("boc", "AUD", "CAD", "0.90"),
    ("boc", "CHF", "CAD", "1.60"), ("boc", "HKD", "CAD", "0.18"),
    ("boc", "SGD", "CAD", "1.05"), ("boc", "CNY", "CAD", "0.20"),
    ("boc", "KRW", "CAD", "0.0010"),
    ("ecb", "EUR", "USD", "1.08"), ("ecb", "EUR", "GBP", "0.84"),
    ("ecb", "EUR", "JPY", "170"), ("ecb", "EUR", "AUD", "1.65"),
    ("ecb", "EUR", "CHF", "0.93"), ("ecb", "EUR", "HKD", "8.4"),
    ("ecb", "EUR", "SGD", "1.4"), ("ecb", "EUR", "CNY", "7.6"),
    ("ecb", "EUR", "KRW", "1500"),
    ("cbc", "USD", "TWD", "32"),
)


class NetworkBlocked(BaseException):
    pass


class OfflineTestCase(unittest.TestCase):
    def setUp(self):
        self.network_attempts = []

        def refuse(*args, **kwargs):
            self.network_attempts.append(args[1:2] or args[:1])
            raise NetworkBlocked("Tests must not open network connections")

        for target in ("socket.socket.connect", "socket.socket.connect_ex",
                       "socket.create_connection", "socket.getaddrinfo"):
            patcher = patch(target, refuse)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.addCleanup(self.assert_no_network_attempts)

    def assert_no_network_attempts(self):
        if self.network_attempts:
            self.fail(f"Test attempted {len(self.network_attempts)} network connection(s)")


def oracle_rates(*, skip=(), effective=DAY):
    return tuple(FxRate(base, quote, Decimal(rate), effective, source)
                 for source, base, quote, rate in ORACLE
                 if (source, base, quote) not in skip)


class FakeReader:
    def __init__(self, rates=(), checks=None):
        self.rates = tuple(rates)
        self.checks = dict(checks or {})
        self.days = []

    def fx(self, connection, day):
        self.days.append(day)
        return StoredFx(self.rates, {source: dict(row) for source, row in self.checks.items()})


class FakeDatabase:
    @contextmanager
    def transaction(self, context, *, readonly):
        self.readonly = readonly
        yield SimpleNamespace(connection=object())


class FakeReferences:
    def __init__(self, snapshot, fetched=(), outcomes=None):
        self.snapshot_value = snapshot
        self.fetched = tuple(fetched)
        self.outcomes = dict(outcomes or {})
        self.calls = []

    def snapshot(self):
        return self.snapshot_value

    def rates_with_outcomes(self, sources, now):
        names = (sources,) if isinstance(sources, str) else tuple(sources)
        self.calls.append(tuple(names))
        rates = tuple(rate for rate in self.fetched if rate.source in set(names))
        outcomes = {name: self.outcomes[name] for name in names if name in self.outcomes}
        return rates, outcomes


class CurrenciesServiceTests(OfflineTestCase):
    def service(self, *, stored=(), stored_checks=None, references=None, reader=None):
        references = references or FixedReferences(ReferenceSnapshot(NOW, None, oracle_rates()))
        reader = reader or FakeReader(stored, stored_checks)
        database = FakeDatabase()
        patcher = patch('kurafolio.web_v2.currencies.RequestDatabase', return_value=database)
        patcher.start()
        self.addCleanup(patcher.stop)
        return CurrenciesService(lambda: object(), reader, references), reader, database

    def read(self, service):
        return service.read(SimpleNamespace(context=object()))

    def test_ac_mkt_009c_06_twelve_codes_names_digits_and_rate_date(self):
        """AC-MKT-009C-06: the route lists all approved currencies in order with names and digits."""
        service, reader, database = self.service(
            references=FixedReferences(ReferenceSnapshot(NOW, None, oracle_rates())))
        result = self.read(service)
        items = result['items']
        self.assertEqual(database.readonly, True)
        self.assertEqual(reader.days, [NOW.date()])
        self.assertEqual([item['code'] for item in items], list(DISPLAY_CURRENCIES))
        for item in items:
            code = item['code']
            self.assertEqual(item['names'], EXPECTED_CURRENCY_NAMES[code])
            self.assertEqual(set(item['names']), {'en-CA', 'zh-TW', 'zh-CN'})
            self.assertEqual(item['digits'], MINOR_DIGITS[code])
            self.assertEqual(item['status'], 'available')
            self.assertEqual(item['rate_date'], '2026-01-09')
            self.assertIsNone(item['reason'])
        self.assertEqual({item['code']: item['digits'] for item in items}['JPY'], 0)
        self.assertEqual({item['code']: item['digits'] for item in items}['KRW'], 0)
        self.assertTrue(all(item['digits'] == 2 for item in items
                            if item['code'] not in ('JPY', 'KRW')))
        schemas.Currencies.model_validate(result)

    def test_ac_mkt_009c_06_unavailable_currency_stays_listed(self):
        """AC-MKT-009C-06: without USD/TWD, TWD stays listed as unavailable with a reason."""
        without_twd = oracle_rates(skip={('cbc', 'USD', 'TWD')})
        references = FakeReferences(ReferenceSnapshot(NOW, None, without_twd))
        service, _, _ = self.service(references=references)
        result = self.read(service)
        by_code = {item['code']: item for item in result['items']}
        self.assertEqual([item['code'] for item in result['items']], list(DISPLAY_CURRENCIES))
        self.assertEqual(by_code['TWD']['status'], 'unavailable')
        self.assertIsNone(by_code['TWD']['rate_date'])
        self.assertEqual(by_code['TWD']['reason'], 'not_checked')
        self.assertEqual(references.calls, [('cbc',)])
        self.assertTrue(all(item['status'] == 'available'
                            for code, item in by_code.items() if code != 'TWD'))

    def test_ac_mkt_009c_06_each_unavailable_reason_stored_and_live(self):
        """AC-MKT-009C-06: not_checked, provider_error and rate_expired are distinguished."""
        without_twd = oracle_rates(skip={('cbc', 'USD', 'TWD')})
        cases = [
            ('not_checked', {'checks': {}}, {}, {}, ()),
            ('provider_error-stored', {'checks': {'cbc': {'status': 'failed', 'reason': 'provider_error',
                                                           'last_checked_at': NOW, 'last_success_at': None}}},
             {}, {}, ()),
            ('rate_expired-stored', {'checks': {'cbc': {'status': 'fresh', 'reason': None,
                                                         'last_checked_at': NOW, 'last_success_at': NOW}}},
             {}, {}, ()),
            ('rate_expired-stored-no-data', {'checks': {'cbc': {'status': 'failed', 'reason': 'no_data',
                                                                 'last_checked_at': NOW, 'last_success_at': None}}},
             {}, {}, ()),
            ('provider_error-live', {'checks': {}}, {'outcomes': {'cbc': 'failed'}}, {}, ()),
            ('rate_expired-live', {'checks': {}}, {'outcomes': {'cbc': 'no_data'}}, {}, ()),
            ('rate_expired-live-omitted', {'checks': {}}, {'outcomes': {'cbc': 'ok'}}, {}, ()),
        ]
        expected = {
            'not_checked': 'not_checked',
            'provider_error-stored': 'provider_error',
            'rate_expired-stored': 'rate_expired',
            'rate_expired-stored-no-data': 'rate_expired',
            'provider_error-live': 'provider_error',
            'rate_expired-live': 'rate_expired',
            'rate_expired-live-omitted': 'rate_expired',
        }
        for name, kwargs, ref_kwargs, _, __ in cases:
            with self.subTest(name=name):
                references = FakeReferences(ReferenceSnapshot(NOW, None, without_twd), **ref_kwargs)
                service, _, _ = self.service(references=references,
                                             stored_checks=kwargs['checks'])
                item = next(item for item in self.read(service)['items'] if item['code'] == 'TWD')
                self.assertEqual((item['status'], item['rate_date'], item['reason']),
                                 ('unavailable', None, expected[name]))
        references = FakeReferences(ReferenceSnapshot(NOW, None, without_twd),
                                    fetched=(FxRate('USD', 'TWD', Decimal('32'), DAY, 'cbc'),),
                                    outcomes={'cbc': 'ok'})
        service, _, _ = self.service(references=references)
        item = next(item for item in self.read(service)['items'] if item['code'] == 'TWD')
        self.assertEqual((item['status'], item['rate_date'], item['reason']),
                         ('available', '2026-01-09', None))

    def test_ac_mkt_009c_06_stored_rate_wins_and_live_fills_only_missing(self):
        """AC-MKT-009C-06: a stored usable rate is not replaced; live fetch fills only gaps."""
        stored = oracle_rates(effective=date(2026, 1, 8))
        live = oracle_rates(effective=date(2026, 1, 9))
        references = FakeReferences(ReferenceSnapshot(NOW, None, ()), fetched=live,
                                    outcomes={'boc': 'ok', 'ecb': 'ok', 'cbc': 'ok'})
        service, _, _ = self.service(references=references, stored=stored)
        items = self.read(service)['items']
        self.assertEqual({item['rate_date'] for item in items}, {'2026-01-08'})
        # Every required key was stored, so no live source had to be called.
        self.assertEqual(references.calls, [])
        without_cbc = oracle_rates(skip={('cbc', 'USD', 'TWD')}, effective=date(2026, 1, 8))
        references = FakeReferences(ReferenceSnapshot(NOW, None, ()), fetched=live,
                                    outcomes={'cbc': 'ok'})
        service, _, _ = self.service(references=references, stored=without_cbc)
        items = {item['code']: item for item in self.read(service)['items']}
        self.assertEqual(references.calls, [('cbc',)])
        self.assertEqual((items['TWD']['status'], items['TWD']['rate_date']), ('available', '2026-01-09'))
        self.assertEqual(items['CAD']['rate_date'], '2026-01-08')

    def test_ac_mkt_009c_07_service_makes_no_network_call(self):
        """AC-MKT-009C-07: the currencies service only uses injected stored/live clients."""
        service, _, _ = self.service()
        self.assertEqual(len(self.read(service)['items']), 12)


class CurrenciesHttpTests(OfflineTestCase):
    def payload(self):
        return {'items': [
            {'code': code, 'names': dict(EXPECTED_CURRENCY_NAMES[code]), 'digits': MINOR_DIGITS[code],
             'status': 'available', 'rate_date': '2026-01-09', 'reason': None}
            for code in DISPLAY_CURRENCIES
        ]}

    def client(self, profile='ingestion', *, authenticated=True):
        from fastapi.testclient import TestClient
        from kurafolio.web_v2.api import create_app
        settings = SimpleNamespace(schema_profile=profile, origin='http://localhost',
                                   host='localhost', secure=False, cookie_name='session')
        with patch('kurafolio.web_v2.api.Auth', FakeAuth):
            app = create_app(settings)
        service = SimpleNamespace(calls=[], result=self.payload())

        def read(principal):
            service.calls.append(principal)
            return service.result

        service.read = read
        app.state.currencies = service
        client = TestClient(app, base_url=settings.origin)
        self.addCleanup(client.close)
        if authenticated:
            client.cookies.set('session', 'x' * 43)
        return client, app, service

    def headers(self):
        return {'Origin': 'http://localhost', 'X-CSRF-Token': 'a' * 64}

    def assert_error(self, response, expected):
        self.assertEqual((response.status_code, response.json()['error']['code']), expected)

    def test_ac_mkt_009c_06_route_contract_profiles_and_boundary(self):
        """AC-MKT-009C-06: ingestion GET returns the twelve-item schema; other profiles hide it."""
        for profile in ('identity', 'sources'):
            client, _, service = self.client(profile)
            self.assert_error(client.get('/api/v2/currencies'), (404, 'not_found'))
            self.assertEqual(service.calls, [])
            self.assertNotIn('/api/v2/currencies',
                             client.get('/api/v2/openapi.json').json()['paths'])
        client, _, service = self.client()
        response = client.get('/api/v2/currencies')
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.headers['cache-control'], 'no-store, private')
        validated = schemas.Currencies.model_validate(response.json())
        self.assertEqual([item.code for item in validated.items], list(DISPLAY_CURRENCIES))
        self.assertEqual(len(service.calls), 1)
        post = client.post('/api/v2/currencies', json={}, headers=self.headers())
        self.assertEqual((post.status_code, post.headers['Allow']), (405, 'GET'))
        self.assert_error(client.get('/api/v2/currencies?x=1'), (422, 'invalid_input'))
        self.assertEqual(len(service.calls), 1)
        fresh, _, fresh_service = self.client(authenticated=False)
        self.assert_error(fresh.get('/api/v2/currencies'), (401, 'authentication_required'))
        self.assertEqual(fresh_service.calls, [])

    def test_ac_mkt_009c_06_openapi_market_fixture_contains_currencies(self):
        """AC-MKT-009C-06: the exported market contract includes the currencies route."""
        frozen = json.loads(FIXTURE.read_text())
        self.assertIn('/api/v2/currencies', frozen['paths'])
        self.assertEqual(sorted(frozen['paths']['/api/v2/currencies']), ['get'])
        client, _, _ = self.client()
        live = client.get('/api/v2/openapi.json').json()
        self.assertEqual(live['paths']['/api/v2/currencies'],
                         frozen['paths']['/api/v2/currencies'])
        for name in ('Currencies', 'CurrencyItem', 'CurrencyNames'):
            self.assertEqual(live['components']['schemas'][name],
                             frozen['components']['schemas'][name])


if __name__ == '__main__':
    unittest.main()
