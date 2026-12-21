"""Unit oracles for market refresh settings, sessions, splits and Bitcoin fetching.

Every test runs with outbound connections blocked; a test that tries to reach
the network fails.
"""
from datetime import datetime, timedelta, timezone
from decimal import Decimal, localcontext
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from kurafolio.market.contract import DelayClass, Listing
from kurafolio.market.refresh_config import FLOORS, RefreshSettings
from kurafolio.market.sessions import due
from kurafolio.market.splits import factor_token, previous_close, split_factor
from kurafolio.projection.positions import ARITHMETIC
from kurafolio.projection.held import observed_before
from kurafolio.projection.references import LiveReferences, btc_quote

D = Decimal
NOW = datetime(2026, 11, 6, 21, 0, tzinfo=timezone.utc)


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


class SplitTests(OfflineTestCase):
    def test_ac_mkt_009b_08_split_factor_oracles(self):
        """AC-MKT-009B-08: forward, approximate and reverse split ratios within 3%."""
        self.assertEqual(split_factor(D('100'), D('50')), D('2'))
        for previous, new in ((100, 51), (100, 33.5), (100, 1000)):
            with self.subTest(previous=previous, new=new):
                factor = split_factor(D(previous), D(new))
                self.assertIsNotNone(factor)
                with localcontext(ARITHMETIC):
                    self.assertEqual(factor, D(previous) / D(new))
        self.assertEqual(split_factor(D('100'), D('1000')), D('0.1'))
        self.assertIsNone(split_factor(D('100'), D('48')))
        self.assertIsNone(split_factor(D('100'), D('60')))
        for bad in (D('0'), D('-1'), Decimal('NaN')):
            with self.assertRaises(ValueError):
                split_factor(D('100'), bad)
        with self.assertRaises(ValueError):
            split_factor(100, D('50'))

    def test_ac_mkt_009b_08_factor_token_and_previous_close(self):
        """AC-MKT-009B-08: factor tokens are plain decimals; previous closes use local dates."""
        self.assertEqual(factor_token(D('2.0')), '2')
        self.assertEqual(factor_token(D('1') / D('3')), '0.333333333333333333333333')
        class Quote:
            def __init__(self, price, as_of):
                self.price = price
                self.as_of = as_of
        thursday = Quote(D('100'), datetime(2026, 11, 5, 21, 0, tzinfo=timezone.utc))
        friday = Quote(D('50'), datetime(2026, 11, 6, 21, 0, tzinfo=timezone.utc))
        target = datetime(2026, 11, 6, 21, 0, tzinfo=timezone.utc)
        self.assertEqual(previous_close([friday, thursday], target, 'America/New_York'),
                         (D('100'), thursday.as_of))
        self.assertIsNone(previous_close([friday], target, 'America/New_York'))
        self.assertEqual(previous_close([thursday], target, None),
                         (D('100'), thursday.as_of))


class ObservedBeforeTests(OfflineTestCase):
    def test_ac_mkt_009b_08_observed_before_oracles(self):
        """AC-MKT-009B-08: instant, date-only and legacy source times."""
        flag = datetime(2026, 11, 6, 21, 0, tzinfo=timezone.utc)
        self.assertFalse(observed_before(
            {'tag': 'instant', 'token': '2026-11-06T20:00:00-05:00', 'zone': None}, flag))
        self.assertTrue(observed_before(
            {'tag': 'instant', 'token': '2026-11-06T15:00:00-05:00', 'zone': None}, flag))
        self.assertTrue(observed_before(
            {'tag': 'date_only', 'token': '2026-11-06', 'zone': None}, flag))
        self.assertFalse(observed_before(
            {'tag': 'date_only', 'token': '2026-11-07', 'zone': None}, flag))
        self.assertTrue(observed_before(
            {'tag': 'legacy_datetime', 'token': '2026-11-05T12:00:00', 'zone': None}, flag))
        self.assertTrue(observed_before(
            {'tag': 'instant', 'token': 'not-a-time', 'zone': None}, flag))
        self.assertTrue(observed_before(
            {'tag': 'instant', 'token': '2026-11-06T12:00:00', 'zone': None}, flag))


class SettingsTests(OfflineTestCase):
    def test_ac_mkt_009b_08_defaults_and_floors(self):
        """AC-MKT-009B-08: owner defaults, bounds and licensed-delay floors."""
        defaults = RefreshSettings()
        self.assertEqual((defaults.btc, defaults.btc_interval_seconds,
                          defaults.securities_interval_seconds, defaults.manual_min_seconds,
                          defaults.idle_after_seconds, defaults.idle_interval_seconds,
                          defaults.max_listings, defaults.lease_seconds, defaults.poll_seconds),
                         (True, 300, 900, 60, 86400, 86400, 500, 60, 2))
        self.assertEqual(FLOORS, {DelayClass.REAL_TIME: 60, DelayClass.DELAYED: 900,
                                  DelayClass.END_OF_DAY: 86400})
        with self.assertRaises(ValueError):
            RefreshSettings.from_mapping({'securities_interval_seconds': 600},
                                         delay_class=DelayClass.DELAYED)
        self.assertEqual(RefreshSettings.from_mapping({}, delay_class=DelayClass.END_OF_DAY)
                         .securities_interval_seconds, 86400)
        with self.assertRaises(ValueError):
            RefreshSettings.from_mapping({'manual_min_seconds': 10}, delay_class=DelayClass.DELAYED)
        with self.assertRaises(ValueError):
            RefreshSettings.from_mapping({'unknown': 1}, delay_class=DelayClass.DELAYED)
        with self.assertRaises(ValueError):
            RefreshSettings.from_mapping({'btc': 1}, delay_class=DelayClass.DELAYED)
        with self.assertRaises(ValueError):
            RefreshSettings.from_mapping({'btc_interval_seconds': 59}, delay_class=DelayClass.REAL_TIME)
        self.assertEqual(RefreshSettings.from_mapping(
            {'securities_interval_seconds': 600, 'poll_seconds': 30},
            delay_class=DelayClass.REAL_TIME).securities_interval_seconds, 600)
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'refresh.json'
            path.write_text('{"btc": false, "manual_min_seconds": 120}')
            self.assertEqual(RefreshSettings.from_file(path, delay_class=DelayClass.DELAYED).manual_min_seconds, 120)
            path.write_bytes(b'x' * 4097)
            with self.assertRaises(ValueError):
                RefreshSettings.from_file(path, delay_class=DelayClass.DELAYED)


class SessionTests(OfflineTestCase):
    def test_ac_mkt_009b_08_exchange_sessions_and_due_times(self):
        """AC-MKT-009B-08: exchange hours, DST and due times."""
        settings = RefreshSettings()
        xnys = {'kind': 'security', 'mic': 'XNYS'}
        utc = timezone.utc
        def at(text):
            return datetime.fromisoformat(text).astimezone(utc)
        # 2026-10-30 13:31Z is 09:31 EDT on a Friday: open.
        self.assertTrue(due(xnys, at('2026-10-30T13:15:00Z'), at('2026-10-30T13:31:00Z'), settings, False))
        self.assertFalse(due(xnys, at('2026-10-30T13:20:00Z'), at('2026-10-30T13:31:00Z'), settings, False))
        # 2026-11-02 14:00Z is 09:00 EST: closed; 14:31Z is 09:31 EST: open.
        self.assertFalse(due(xnys, at('2026-11-02T13:00:00Z'), at('2026-11-02T14:00:00Z'), settings, False))
        self.assertTrue(due(xnys, at('2026-11-02T14:00:00Z'), at('2026-11-02T14:31:00Z'), settings, False))
        # Saturday 2026-10-31 is closed outside the post-close window.
        self.assertFalse(due(xnys, at('2026-10-31T16:00:00Z'), at('2026-10-31T16:00:00Z'), settings, False))
        # After the 2026-11-02 close (21:00Z), due at 21:15Z once, then not before the next open.
        self.assertTrue(due(xnys, at('2026-11-02T20:50:00Z'), at('2026-11-02T21:15:00Z'), settings, False))
        self.assertFalse(due(xnys, at('2026-11-02T21:15:00Z'), at('2026-11-03T14:00:00Z'), settings, False))
        self.assertTrue(due(xnys, at('2026-11-02T21:15:00Z'), at('2026-11-03T14:30:00Z'), settings, False))
        # XTSE follows America/Toronto on the same DST transitions.
        xtse = {'kind': 'security', 'mic': 'XTSE'}
        self.assertFalse(due(xtse, at('2026-11-02T13:00:00Z'), at('2026-11-02T14:00:00Z'), settings, False))
        self.assertTrue(due(xtse, at('2026-11-02T14:00:00Z'), at('2026-11-02T14:31:00Z'), settings, False))
        # An unknown MIC is due on the interval at any time of day.
        unknown = {'kind': 'security', 'mic': 'XOFF'}
        self.assertTrue(due(unknown, at('2026-11-02T02:45:00Z'), at('2026-11-02T03:00:00Z'), settings, False))
        self.assertFalse(due(unknown, at('2026-11-02T02:50:00Z'), at('2026-11-02T03:00:00Z'), settings, False))
        # Idle gives one check per idle interval (24 hours by default).
        self.assertTrue(due(unknown, at('2026-11-02T03:00:00Z') - timedelta(hours=24),
                            at('2026-11-02T03:00:00Z'), settings, True))
        self.assertFalse(due(unknown, at('2026-11-02T03:00:00Z') - timedelta(hours=23, minutes=59),
                             at('2026-11-02T03:00:00Z'), settings, True))


class BitcoinQuoteTests(OfflineTestCase):
    def test_ac_mkt_009b_08_btc_quote_matches_live_references(self):
        """AC-MKT-009B-08: btc_quote returns the same quote and response bytes as _btc did."""
        start = NOW - timedelta(minutes=5 + 1)
        raw = f'[[{int(start.timestamp())}, 1, 2, 3, 60000.123456789123456789, 4]]'.encode()
        calls = []

        def fetch(url, timeout):
            calls.append((url, timeout))
            return raw

        quote, data = btc_quote(fetch, NOW, 4)
        self.assertEqual(data, raw)
        live = LiveReferences(fetch=fetch, clock=lambda: NOW)
        expected = live._btc(NOW)
        self.assertEqual(quote, expected)
        self.assertEqual((quote.price, quote.currency, quote.source),
                         (Decimal('60000.123456789123456789'), 'USD', 'Coinbase Exchange'))
        self.assertEqual(quote.as_of, NOW - timedelta(minutes=5))
        self.assertTrue(calls[0][0].startswith('https://api.exchange.coinbase.com/products/BTC-USD/candles?'))
        self.assertEqual(calls[0][1], 4)


if __name__ == '__main__':
    unittest.main()
