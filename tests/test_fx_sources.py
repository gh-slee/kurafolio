"""Synthetic FX source adapter tests for MKT-009C."""
from datetime import date, datetime, timezone
from decimal import Decimal
import json
import socket
import unittest
from unittest.mock import patch

from kurafolio.market.contract import NoData, ProviderError
from kurafolio.market import fx_sources
from kurafolio.market.fx_sources import (
    BankOfCanadaFx, CbcFx, EcbFx, MAX_RESPONSE_BYTES, TIMEOUT_SECONDS,
)

DAY = date(2026, 1, 10)
NOW = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)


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


class SourceTests(OfflineTestCase):
    def adapter(self, cls, payload, calls=None):
        def fetch(url, timeout):
            if calls is not None:
                calls.append((url, timeout))
            if isinstance(payload, Exception):
                raise payload
            return payload
        return cls(fetch=fetch, clock=lambda: NOW)

    def boc_payload(self):
        return json.dumps({"observations": [
            {"d": "2026-01-09", "FXUSDCAD": {"v": "1.40"},
             "FXJPYCAD": {"v": "0.0090"}, "FXKRWCAD": {"v": "0.0010"},
             "FXTWDCAD": {"v": "0.04375"}},
            {"d": "2026-01-12", "FXUSDCAD": {"v": "9.99"}},
        ]}).encode()

    def test_ac_mkt_009c_02_boc_batch_digits_hash_and_missing_code(self):
        """AC-MKT-009C-02: BOC validates its shape, keeps digits and hashes raw bytes."""
        calls = []
        payload = self.boc_payload()
        batch = self.adapter(BankOfCanadaFx, payload, calls).fetch(DAY)
        self.assertEqual(batch.source, 'boc')
        self.assertEqual(batch.source_url,
                         'https://www.bankofcanada.ca/valet/observations/group/FX_RATES_DAILY/json'
                         '?start_date=2025-12-31&end_date=2026-01-10')
        self.assertEqual(calls[0][1], TIMEOUT_SECONDS)
        self.assertEqual(batch.fetched_at, NOW)
        self.assertEqual(len(batch.evidence_sha256), 64)
        self.assertEqual({(r.base, r.quote) for r in batch.rates},
                         {('USD', 'CAD'), ('JPY', 'CAD'), ('KRW', 'CAD'), ('TWD', 'CAD')})
        by_base = {r.base: r for r in batch.rates}
        self.assertEqual(by_base['KRW'].rate, Decimal('0.0010'))
        self.assertEqual(format(by_base['KRW'].rate, 'f'), '0.0010')
        self.assertEqual(by_base['USD'].effective_date, date(2026, 1, 9))
        self.assertEqual(by_base['USD'].source, 'boc')

    def test_ac_mkt_009c_02_ecb_batch_and_query(self):
        """AC-MKT-009C-02: Frankfurter v2 uses providers=ECB and keeps published digits."""
        calls = []
        payload = json.dumps([
            {"date": "2026-01-09", "base": "EUR", "quote": "USD", "rate": 1.08},
            {"date": "2026-01-09", "base": "EUR", "quote": "JPY", "rate": 170},
            {"date": "2026-01-09", "base": "EUR", "quote": "KRW", "rate": 1500},
            {"date": "2026-01-11", "base": "EUR", "quote": "USD", "rate": 1.09},
        ]).encode()
        batch = self.adapter(EcbFx, payload, calls).fetch(DAY)
        self.assertIn('providers=ECB', calls[0][0])
        self.assertIn('base=EUR', calls[0][0])
        self.assertIn('quotes=USD,GBP,JPY,AUD,CHF,HKD,SGD,CNY,KRW', calls[0][0])
        self.assertEqual({(r.base, r.quote, r.rate) for r in batch.rates},
                         {('EUR', 'USD', Decimal('1.08')), ('EUR', 'JPY', Decimal('170')),
                          ('EUR', 'KRW', Decimal('1500'))})
        self.assertEqual(format(next(r.rate for r in batch.rates if r.quote == 'USD'), 'f'), '1.08')

    def test_ac_mkt_009c_02_cbc_uses_existing_parser(self):
        """AC-MKT-009C-02: CBC adapter calls fx.parse_cbc_html and drops future days."""
        html = ("var chartNum = [[32.01]]; "
                "var chartDate = [['2026/01/09']];")
        batch = self.adapter(CbcFx, html.encode()).fetch(DAY)
        self.assertEqual([(r.base, r.quote, r.rate, r.effective_date) for r in batch.rates],
                         [('USD', 'TWD', Decimal('32.01'), date(2026, 1, 9))])
        future = ("var chartNum = [[32.01,33.0]]; "
                  "var chartDate = [['2026/01/09','2026/01/12']];")
        batch = self.adapter(CbcFx, future.encode()).fetch(DAY)
        self.assertEqual([r.effective_date for r in batch.rates], [date(2026, 1, 9)])

    def test_ac_mkt_009c_04_adapters_drop_future_rows_and_return_no_data(self):
        """AC-MKT-009C-04: never look up a future rate; empty responses are NoData."""
        boc = json.dumps({"observations": [
            {"d": "2026-01-12", "FXUSDCAD": {"v": "2"}},
        ]}).encode()
        self.assertIsInstance(self.adapter(BankOfCanadaFx, boc).fetch(DAY), NoData)
        ecb = json.dumps([
            {"date": "2026-01-12", "base": "EUR", "quote": "USD", "rate": 1.2},
        ]).encode()
        self.assertIsInstance(self.adapter(EcbFx, ecb).fetch(DAY), NoData)
        cbc = ("var chartNum = [[32.0]]; var chartDate = [['2026/01/12']];").encode()
        self.assertIsInstance(self.adapter(CbcFx, cbc).fetch(DAY), NoData)

    def test_ac_mkt_009c_07_negative_shapes_conflicts_and_oversize(self):
        """AC-MKT-009C-07: malformed, conflicting, zero/negative/non-finite and huge responses fail."""
        bad_boc = [
            b'not json',
            b'{"observations": 42}',
            b'{"observations": [{"d": "2026-01-09", "FXUSDCAD": {"v": "0"}}]}',
            b'{"observations": [{"d": "2026-01-09", "FXUSDCAD": {"v": "-1"}}]}',
            b'{"observations": [{"d": "2026-01-09", "FXUSDCAD": {"v": "NaN"}}]}',
            json.dumps({"observations": [
                {"d": "2026-01-09", "FXUSDCAD": {"v": "1.4"}},
                {"d": "2026-01-09", "FXUSDCAD": {"v": "1.5"}},
            ]}).encode(),
            b'x' * (MAX_RESPONSE_BYTES + 1),
        ]
        for payload in bad_boc:
            with self.subTest(payload=payload[:30]):
                with self.assertRaises(ProviderError):
                    self.adapter(BankOfCanadaFx, payload).fetch(DAY)
        bad_ecb = [
            b'{"rate": 1}',
            json.dumps([{"date": "2026-01-09", "base": "USD", "quote": "USD", "rate": 1}]).encode(),
            json.dumps([{"date": "2026-01-09", "base": "EUR", "quote": "TWD", "rate": 32}]).encode(),
            json.dumps([{"date": "2026-01-09", "base": "EUR", "quote": "USD", "rate": 0}]).encode(),
            json.dumps([{"date": "2026-01-09", "base": "EUR", "quote": "USD", "rate": 1},
                        {"date": "2026-01-09", "base": "EUR", "quote": "USD", "rate": 2}]).encode(),
            b'x' * (MAX_RESPONSE_BYTES + 1),
        ]
        for payload in bad_ecb:
            with self.subTest(payload=payload[:30]):
                with self.assertRaises(ProviderError):
                    self.adapter(EcbFx, payload).fetch(DAY)
        bad_cbc = [
            b'unknown page',
            b'var chartDate = [["2026/01/09"]]; var chartNum = [[0]];',
            b'var chartDate = [["2026/01/09","2026/01/09"]]; var chartNum = [[32,33]];',
            b'x' * (MAX_RESPONSE_BYTES + 1),
        ]
        for payload in bad_cbc:
            with self.subTest(payload=payload[:30]):
                with self.assertRaises(ProviderError):
                    self.adapter(CbcFx, payload).fetch(DAY)

    def test_ac_mkt_009c_07_network_errors_are_provider_errors(self):
        """AC-MKT-009C-07: fetch failures map to fixed ProviderError codes."""
        for cls in (BankOfCanadaFx, EcbFx, CbcFx):
            with self.subTest(cls=cls.__name__):
                with self.assertRaises(ProviderError) as caught:
                    self.adapter(cls, TimeoutError()).fetch(DAY)
                self.assertEqual(caught.exception.code, 'provider_error')


    def test_ac_mkt_009c_07_download_client_name_matches_market_adapters(self):
        """AC-MKT-009C-07: FX requests identify as the existing Kurafolio/0.1 client."""
        captured = {}
        class Response:
            status = 200
            def __enter__(self):
                return self
            def __exit__(self, *args):
                return False
            def read(self, limit=-1):
                return b'{}'
        class Opener:
            def open(self, request, timeout):
                captured['agent'] = request.get_header('User-agent')
                captured['timeout'] = timeout
                return Response()
        with patch.object(fx_sources, 'build_opener', return_value=Opener()), \
                patch.object(fx_sources, 'HTTPSHandler'):
            self.assertEqual(fx_sources.download_fx('https://example.invalid', 4), b'{}')
        self.assertEqual(captured, {'agent': 'Kurafolio/0.1', 'timeout': 4})


if __name__ == '__main__':
    unittest.main()
