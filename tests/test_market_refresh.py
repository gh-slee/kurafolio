"""Unit oracles for market refresh settings, sessions, splits and Bitcoin fetching.

Every test runs with outbound connections blocked; a test that tries to reach
the network fails.
"""
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal, localcontext
from itertools import permutations
import importlib.util
import json
from pathlib import Path
import socket
import tempfile
import unittest
from unittest.mock import patch

from kurafolio.market.contract import DelayClass, FxBatch, FxRate, Listing, NoData, ProviderError, Quote
from kurafolio.market.fake import (FakeQuoteProvider, ORACLE_AS_OF,
                                  ORACLE_FETCHED_AT)
from kurafolio.market.fx_schedule import fx_due
from kurafolio.market.refresh import NEEDED_CACHE_SECONDS, RefreshRunner
from kurafolio.market.refresh_config import FLOORS, RefreshSettings
from kurafolio.market.service import QuoteService
from kurafolio.market.sessions import due
from kurafolio.market.splits import factor_token, newest_jump_start, previous_close, split_factor
from kurafolio.market.store import MarketError
from kurafolio.projection.positions import ARITHMETIC
from kurafolio.projection.held import held_listings, observed_before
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

    def test_ac_mkt_009b_08_newest_jump_start_oracles(self):
        """AC-MKT-009B-08: one jump starts at the first quote that detected it."""
        def at(text):
            return datetime.fromisoformat(text.replace('Z', '+00:00'))
        self.assertIsNone(newest_jump_start([]))
        before = at('2026-11-05T21:00:00Z')
        rows = [(before, at('2026-11-06T15:00:00Z')),
                (before, at('2026-11-06T19:00:00Z')),
                (before, at('2026-11-06T21:00:00Z'))]
        for ordered in permutations(rows):
            self.assertEqual(newest_jump_start(ordered), at('2026-11-06T15:00:00Z'))
        late_prior = [(at('2026-11-05T20:00:00Z'), at('2026-11-06T15:00:00Z')),
                      (at('2026-11-05T21:00:00Z'), at('2026-11-06T19:00:00Z'))]
        self.assertEqual(newest_jump_start(late_prior), at('2026-11-06T15:00:00Z'))
        late_split_day = late_prior + [(at('2026-11-05T21:00:00Z'),
                                        at('2026-11-06T14:45:00Z'))]
        self.assertEqual(newest_jump_start(late_split_day), at('2026-11-06T14:45:00Z'))
        second_split = late_prior + [(at('2026-11-06T21:00:00Z'),
                                      at('2026-11-09T15:00:00Z'))]
        self.assertEqual(newest_jump_start(second_split), at('2026-11-09T15:00:00Z'))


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
        self.assertEqual((defaults.btc, defaults.fx, defaults.btc_interval_seconds,
                          defaults.securities_interval_seconds, defaults.manual_min_seconds,
                          defaults.idle_after_seconds, defaults.idle_interval_seconds,
                          defaults.max_listings, defaults.lease_seconds, defaults.poll_seconds),
                         (True, True, 300, 900, 60, 86400, 86400, 500, 60, 2))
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
            RefreshSettings.from_mapping({'fx': 'no'}, delay_class=DelayClass.DELAYED)
        self.assertFalse(RefreshSettings.from_mapping(
            {'fx': False}, delay_class=DelayClass.DELAYED).fx)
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

    def test_ac_mkt_009b_08_lease_seconds_minimum(self):
        """AC-MKT-009B-08: lease_seconds accepts 30, refuses 29, default 60."""
        with self.assertRaises(ValueError):
            RefreshSettings(lease_seconds=29)
        self.assertEqual(RefreshSettings(lease_seconds=30).lease_seconds, 30)
        self.assertEqual(RefreshSettings().lease_seconds, 60)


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


class FxScheduleTests(OfflineTestCase):
    def at(self, text):
        return datetime.fromisoformat(text.replace('Z', '+00:00')).astimezone(timezone.utc)

    def check(self, status, text):
        return {'status': status, 'last_checked_at': self.at(text)}

    def test_ac_mkt_009c_04_daily_slots_and_weekend(self):
        """AC-MKT-009C-04: BOC 17:00 Toronto, ECB 17:00 Berlin, CBC 18:00 Taipei."""
        self.assertFalse(fx_due('boc', self.check('fresh', '2026-01-09T21:59:00Z'),
                                date(2026, 1, 9), self.at('2026-01-09T21:59:00Z')))
        self.assertTrue(fx_due('boc', self.check('fresh', '2026-01-09T21:59:00Z'),
                               date(2026, 1, 9), self.at('2026-01-09T22:00:00Z')))
        self.assertFalse(fx_due('boc', self.check('fresh', '2026-01-09T22:00:00Z'),
                                date(2026, 1, 9), self.at('2026-01-12T21:59:00Z')))
        self.assertTrue(fx_due('boc', self.check('fresh', '2026-01-09T22:00:00Z'),
                               date(2026, 1, 9), self.at('2026-01-12T22:00:00Z')))
        self.assertTrue(fx_due('boc', None, None, self.at('2026-01-10T03:00:00Z')))
        self.assertTrue(fx_due('ecb', self.check('fresh', '2026-01-08T16:00:00Z'),
                               date(2026, 1, 8), self.at('2026-01-09T16:00:00Z')))
        self.assertTrue(fx_due('cbc', self.check('fresh', '2026-01-08T10:00:00Z'),
                               date(2026, 1, 8), self.at('2026-01-09T10:00:00Z')))

    def test_ac_mkt_009c_04_failure_retries_hourly_after_sixty_minutes(self):
        """AC-MKT-009C-04: a failure retries after 60 minutes, not 59, and keeps retrying."""
        check = self.check('failed', '2026-01-09T22:00:00Z')
        self.assertFalse(fx_due('boc', check, None, self.at('2026-01-09T22:59:00Z')))
        self.assertTrue(fx_due('boc', check, None, self.at('2026-01-09T23:00:00Z')))
        later = self.check('failed', '2026-01-09T23:00:00Z')
        self.assertFalse(fx_due('boc', later, None, self.at('2026-01-09T23:59:00Z')))
        self.assertTrue(fx_due('boc', later, None, self.at('2026-01-10T00:00:00Z')))

    def test_ac_mkt_009c_04_missing_slot_date_retries_for_four_hours(self):
        """AC-MKT-009C-04: a holiday-style missing date retries hourly up to slot+4h."""
        check = self.check('fresh', '2026-01-09T22:00:00Z')
        self.assertFalse(fx_due('boc', check, date(2026, 1, 8), self.at('2026-01-09T22:30:00Z')))
        self.assertTrue(fx_due('boc', check, date(2026, 1, 8), self.at('2026-01-09T23:00:00Z')))
        self.assertTrue(fx_due('boc', self.check('fresh', '2026-01-10T01:00:00Z'),
                               date(2026, 1, 8), self.at('2026-01-10T02:00:00Z')))
        self.assertFalse(fx_due('boc', self.check('fresh', '2026-01-10T02:00:00Z'),
                                date(2026, 1, 8), self.at('2026-01-10T03:00:00Z')))
        self.assertFalse(fx_due('boc', self.check('fresh', '2026-01-10T02:00:00Z'),
                                date(2026, 1, 8), self.at('2026-01-12T21:59:00Z')))
        self.assertTrue(fx_due('boc', self.check('fresh', '2026-01-10T02:00:00Z'),
                               date(2026, 1, 8), self.at('2026-01-12T22:00:00Z')))

    def test_ac_mkt_009c_04_no_data_uses_missing_date_schedule(self):
        """AC-MKT-009C-04: an answered no-data check follows the missing-date window."""
        check = {'status': 'failed', 'reason': 'no_data',
                 'last_checked_at': self.at('2026-01-10T02:00:00Z')}
        self.assertFalse(fx_due('boc', check, None, self.at('2026-01-10T03:00:00Z')))
        self.assertTrue(fx_due('boc', check, None, self.at('2026-01-12T22:00:00Z')))
        hourly = {'status': 'failed', 'reason': 'no_data',
                  'last_checked_at': self.at('2026-01-09T22:00:00Z')}
        self.assertFalse(fx_due('boc', hourly, None, self.at('2026-01-09T22:59:00Z')))
        self.assertTrue(fx_due('boc', hourly, None, self.at('2026-01-09T23:00:00Z')))
        self.assertTrue(fx_due('boc', hourly, None, self.at('2026-01-10T02:00:00Z')))
        self.assertFalse(fx_due('boc', hourly, None, self.at('2026-01-10T02:01:00Z')))

    def test_ac_mkt_009c_04_toronto_dst_boundary(self):
        """AC-MKT-009C-04: Toronto 17:00 is 22:00Z before DST and 21:00Z after."""
        before = self.check('fresh', '2026-03-06T22:00:00Z')
        self.assertFalse(fx_due('boc', before, date(2026, 3, 6), self.at('2026-03-09T20:59:00Z')))
        self.assertTrue(fx_due('boc', before, date(2026, 3, 6), self.at('2026-03-09T21:00:00Z')))
        after = self.check('fresh', '2026-03-09T21:00:00Z')
        self.assertFalse(fx_due('boc', after, date(2026, 3, 9), self.at('2026-03-10T20:59:00Z')))
        self.assertTrue(fx_due('boc', after, date(2026, 3, 9), self.at('2026-03-10T21:00:00Z')))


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


class FakeStore:
    """In-memory MarketStore used by runner unit tests."""

    def __init__(self, now, needed_items, *, checks=None, activity=None):
        self.now = now
        self.needed_items = list(needed_items)
        self.checks_rows = dict(checks or {})
        self.activity = now if activity is None else activity
        self.calls = []
        self.token = 1
        self.leader = True
        self.manual = False
        self.manual_round = None
        self.last_manual_round = None
        self.next_round = 1
        self.running_round = None
        self.running_kind = None
        self.completed_round = 0
        self.begin_results = []
        self.finish_results = []
        self.released = []
        self.needed_error = None
        self.fail_needed_after_begin = False
        self.checks_error = None
        self.begin_abandoned = None
        self.last_activity_calls = 0
        self.needed_calls = 0
        self.checks_calls = 0

    def acquire(self, holder, settings, *, seconds=None):
        self.calls.append(("acquire", holder, dict(settings), seconds))
        if not self.leader:
            return {"leader": False}
        return {"leader": True, "token": self.token, "now": self.now}

    def release(self, holder, token):
        self.calls.append(("release", holder, token))
        self.released.append((holder, token))
        return {"released": True}

    def manual_pending(self):
        self.calls.append(("manual_pending",))
        return bool(self.manual or self.manual_round is not None)

    def last_activity(self):
        self.calls.append(("last_activity",))
        self.last_activity_calls += 1
        return self.activity

    def needed(self):
        self.calls.append(("needed",))
        self.needed_calls += 1
        if self.needed_error is not None:
            error = self.needed_error
            self.needed_error = None
            raise error
        return [dict(item) for item in self.needed_items]

    def checks(self):
        self.calls.append(("checks",))
        self.checks_calls += 1
        if self.checks_error is not None:
            error = self.checks_error
            self.checks_error = None
            raise error
        return {key: dict(value) for key, value in self.checks_rows.items()}

    def begin(self, holder, token):
        self.calls.append(("begin", holder, token))
        abandoned = self.running_round
        self.begin_abandoned = abandoned
        if self.running_round is not None:
            self.running_round = None
            self.running_kind = None
        if self.manual_round is not None:
            round_value = self.manual_round
            kind = "manual"
        else:
            round_value = self.next_round
            self.next_round += 1
            kind = "scheduled"
        self.running_round = round_value
        self.running_kind = kind
        if self.fail_needed_after_begin:
            self.fail_needed_after_begin = False
            self.needed_error = MarketError("schema_unsupported")
        answer = {"round": round_value, "kind": kind, "now": self.now, "abandoned": abandoned}
        self.begin_results.append(answer)
        return answer

    def finish(self, holder, token, round_value, results):
        self.calls.append(("finish", holder, token, round_value, list(results)))
        self.finish_results.append((round_value, list(results)))
        for item in results:
            if "flag" in item:
                continue
            key = item["key"]
            if item["outcome"] == "quote":
                self.checks_rows[key] = {
                    "kind": item["kind"], "mic": item["mic"], "symbol": item["symbol"],
                    "status": "fresh", "reason": None, "last_checked_at": self.now,
                }
            else:
                existing = key in self.checks_rows
                self.checks_rows[key] = {
                    "kind": item["kind"], "mic": item["mic"], "symbol": item["symbol"],
                    "status": "stale" if existing else "unavailable",
                    "reason": item["reason"], "last_checked_at": self.now,
                }
        self.running_round = None
        self.running_kind = None
        if self.manual_round == round_value:
            self.manual_round = None
            self.last_manual_round = round_value
        self.completed_round = max(self.completed_round, round_value)
        quotes = sum(1 for item in results if item.get("outcome") == "quote")
        checks = sum(1 for item in results if "flag" not in item)
        flags = sum(1 for item in results if "flag" in item)
        return {"quotes": quotes, "checks": checks, "split_flags": flags}

    def recent_quotes(self, keys):
        self.calls.append(("recent_quotes", tuple(keys)))
        return {}


class RunnerTests(OfflineTestCase):
    NOW = NOW

    def make_provider(self, listings, *, batch_size=50):
        latest = {listing: ("10", "CAD") for listing in listings}
        return FakeQuoteProvider(latest=latest, max_batch_size=batch_size)

    def make_runner(self, store, provider=None, *, settings=None, budget=None):
        provider = provider or self.make_provider([])
        service = QuoteService(provider, cache_seconds=0, max_requests=(budget or 30),
                               per_seconds=60, clock=lambda: store.now)
        return RefreshRunner(store, service, settings or RefreshSettings(), btc_fetch=lambda *_: None,
                             request_budget=budget)

    def test_needed_cache_avoids_rounds_and_reloads_for_manual(self):
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}
        checks = {"XOFF:A": {"status": "fresh", "reason": None, "last_checked_at": NOW - timedelta(seconds=10)}}
        store = FakeStore(NOW, [listing], checks=checks)
        provider = self.make_provider([Listing("XOFF", "A")])
        runner = self.make_runner(store, provider)
        for _ in range(30):
            self.assertEqual(runner.tick(), {"leader": True, "round": None})
            store.now += timedelta(seconds=1)
        self.assertNotIn("begin", [call[0] for call in store.calls])
        self.assertEqual(store.needed_calls, 1)
        self.assertEqual(store.last_activity_calls, 1)
        self.assertEqual(store.checks_calls, 1)
        store.now = NOW + timedelta(seconds=31)
        store.manual = True
        store.manual_round = 1
        store.next_round = 2
        before = store.needed_calls
        result = runner.tick()
        self.assertEqual((result["leader"], result["round"], result["kind"]), (True, 1, "manual"))
        self.assertEqual(store.needed_calls, before + 1)
        self.assertEqual(store.last_activity_calls, 2)
        self.assertEqual(store.completed_round, 1)
        self.assertEqual(store.running_round, None)
        self.assertEqual(store.checks_rows["XOFF:A"]["status"], "fresh")
        self.assertEqual(store.checks_rows["XOFF:A"]["last_checked_at"], store.now)

    @unittest.skipUnless(importlib.util.find_spec('sqlalchemy'),
                         'Optional SQLAlchemy dependency required')
    def test_run_survives_operational_error_and_ticks_again(self):
        from sqlalchemy.exc import OperationalError
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}
        store = FakeStore(NOW, [listing])
        store.needed_error = OperationalError("synthetic", {}, Exception("db unavailable"))
        provider = self.make_provider([Listing("XOFF", "A")])
        settings = RefreshSettings(poll_seconds=1)
        runner = self.make_runner(store, provider, settings=settings)

        class StopAfterTwoWaits:
            def __init__(self):
                self.waits = 0
                self.stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                self.waits += 1
                if self.waits >= 2:
                    self.stopped = True
                return self.stopped

        stop = StopAfterTwoWaits()
        with self.assertLogs("kurafolio.market", level="WARNING") as captured:
            runner.run(stop)
        self.assertEqual(store.needed_calls, 2)
        self.assertEqual(store.completed_round, 1)
        self.assertEqual([call[0] for call in store.calls].count("begin"), 1)
        self.assertEqual(len(store.released), 1)
        self.assertTrue(any("code=operation_failed" in line for line in captured.output))

    def test_failed_round_logs_abandoned_and_next_tick_completes_manual(self):
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}
        store = FakeStore(NOW, [listing])
        store.manual_round = 1
        store.next_round = 2
        store.manual = True
        store.fail_needed_after_begin = True
        provider = self.make_provider([Listing("XOFF", "A")])
        runner = self.make_runner(store, provider)
        with self.assertLogs("kurafolio.market", level="WARNING") as captured:
            with self.assertRaises(MarketError) as raised:
                runner.tick()
        self.assertEqual(raised.exception.code, "schema_unsupported")
        self.assertTrue(any("market refresh abandoned round=1 code=schema_unsupported" in line
                            for line in captured.output))
        self.assertEqual(store.finish_results, [])
        self.assertEqual(store.calls[-1][0], "needed")
        self.assertEqual(store.running_round, 1)
        result = runner.tick()
        self.assertEqual((result["round"], result["kind"]), (1, "manual"))
        self.assertEqual(store.begin_results[-1]["abandoned"], 1)
        self.assertEqual(store.running_round, None)
        self.assertEqual(store.manual_round, None)
        self.assertEqual(store.completed_round, 1)

    def test_r3_abandoned_round_closes_when_nothing_is_due(self):
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}
        class FailRecentStore(FakeStore):
            def __init__(self):
                super().__init__(NOW, [listing])
                self.failed = False
                self.fail_recent = False

            def begin(self, holder, token):
                result = super().begin(holder, token)
                if not self.failed:
                    self.fail_recent = True
                return result

            def recent_quotes(self, keys):
                if self.fail_recent:
                    self.fail_recent = False
                    self.failed = True
                    self.needed_items = []
                    raise MarketError("schema_unsupported")
                return super().recent_quotes(keys)

        store = FailRecentStore()
        provider = self.make_provider([Listing("XOFF", "A")])
        runner = self.make_runner(store, provider, settings=RefreshSettings(poll_seconds=1))

        class StopAfterTwoWaits:
            def __init__(self):
                self.waits = 0
                self.stopped = False

            def is_set(self):
                return self.stopped

            def wait(self, seconds):
                self.waits += 1
                if self.waits >= 2:
                    self.stopped = True
                return self.stopped

        with self.assertLogs("kurafolio.market", level="WARNING"):
            runner.run(StopAfterTwoWaits())
        self.assertEqual(len(store.begin_results), 2)
        self.assertEqual(store.begin_results[-1]["abandoned"], 1)
        self.assertEqual(store.finish_results[-1][1], [])
        self.assertEqual(store.running_round, None)
        self.assertEqual(store.completed_round, 2)

    def test_m1_recovery_during_backoff_has_no_targets_after_failed_finish(self):
        listing = Listing("XOFF", "A")
        needed = [{"kind": "security", "mic": "XOFF", "symbol": "A"}]

        class FailFinishStore(FakeStore):
            def __init__(self):
                super().__init__(NOW, needed)
                self.fail_finish = True

            def finish(self, holder, token, round_value, results):
                if self.fail_finish:
                    self.fail_finish = False
                    raise MarketError("schema_unsupported")
                return super().finish(holder, token, round_value, results)

        store = FailFinishStore()
        provider = self.make_provider([listing], batch_size=1)
        service = QuoteService(provider, cache_seconds=0, max_requests=1, per_seconds=60,
                               clock=lambda: store.now)
        self.assertTrue(service.limiter.try_acquire(store.now))
        runner = RefreshRunner(store, service, RefreshSettings(), btc_fetch=lambda *_: None,
                               request_budget=1)
        with self.assertLogs("kurafolio.market", level="WARNING"):
            with self.assertRaises(MarketError) as raised:
                runner.tick()
        self.assertEqual(raised.exception.code, "schema_unsupported")
        self.assertEqual(provider.latest_calls, [])
        self.assertEqual(store.running_round, 1)
        self.assertEqual(store.finish_results, [])
        result = runner.tick()
        self.assertEqual(result["quotes"], 0)
        self.assertEqual(provider.latest_calls, [])
        self.assertEqual(store.finish_results[-1][1], [])
        self.assertEqual(store.running_round, None)

    def test_r4_manual_reload_follows_begin_kind_not_manual_pending_flag(self):
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}
        class ManualRaceStore(FakeStore):
            def manual_pending(self):
                self.calls.append(("manual_pending",))
                return False

            def begin(self, holder, token):
                result = super().begin(holder, token)
                result["kind"] = "manual"
                self.running_kind = "manual"
                return result

        store = ManualRaceStore(NOW, [listing])
        provider = self.make_provider([Listing("XOFF", "A")])
        runner = self.make_runner(store, provider)
        result = runner.tick()
        self.assertEqual(result["kind"], "manual")
        self.assertEqual(store.needed_calls, 2)
        self.assertEqual(store.last_activity_calls, 2)
        self.assertEqual(store.running_round, None)

    def test_rate_limit_budget_windows_oldest_first_and_renews_after_batches(self):
        symbols = ["A", "B", "C", "D", "E"]
        listings = [Listing("XOFF", symbol) for symbol in symbols]
        needed = [{"kind": "security", "mic": "XOFF", "symbol": symbol} for symbol in symbols]
        store = FakeStore(NOW, needed)
        provider = self.make_provider(listings, batch_size=1)
        runner = self.make_runner(store, provider, budget=2)

        first = runner.tick()
        self.assertEqual((first["round"], first["leader"]), (1, True))
        self.assertEqual([tuple(call) for call in provider.latest_calls],
                         [tuple([listings[0]]), tuple([listings[1]])])
        self.assertEqual(set(store.checks_rows), {"XOFF:A", "XOFF:B"})
        self.assertFalse(any("rate_limited" in (row.get("reason") or "")
                             for row in store.checks_rows.values()))
        calls_after_first_tick = [call[0] for call in store.calls]
        begin_at = calls_after_first_tick.index("begin")
        finish_at = calls_after_first_tick.index("finish")
        self.assertEqual(calls_after_first_tick[begin_at + 1:finish_at].count("acquire"), 2)

        store.now = NOW + timedelta(seconds=59)
        self.assertEqual(runner.tick(), {"leader": True, "round": None})
        self.assertEqual(len(provider.latest_calls), 2)
        self.assertEqual(set(store.checks_rows), {"XOFF:A", "XOFF:B"})

        store.now = NOW + timedelta(seconds=61)
        second = runner.tick()
        self.assertEqual(second["round"], 2)
        self.assertEqual([tuple(call) for call in provider.latest_calls[2:]], [
            tuple([listings[2]]), tuple([listings[3]])])
        self.assertEqual(set(store.checks_rows), {"XOFF:A", "XOFF:B", "XOFF:C", "XOFF:D"})
        store.now = NOW + timedelta(seconds=122)
        third = runner.tick()
        self.assertEqual(third["round"], 3)
        self.assertEqual(set(store.checks_rows), {"XOFF:A", "XOFF:B", "XOFF:C", "XOFF:D", "XOFF:E"})
        self.assertEqual(len(provider.latest_calls), 5)
        self.assertEqual(len({call[0] for call in provider.latest_calls}), 5)

    def test_rate_limited_result_is_not_recorded_and_sets_backoff(self):
        listing = Listing("XOFF", "A")
        needed = [{"kind": "security", "mic": "XOFF", "symbol": "A"}]
        store = FakeStore(NOW, needed)
        provider = self.make_provider([listing], batch_size=1)
        service = QuoteService(provider, cache_seconds=0, max_requests=1, per_seconds=60,
                               clock=lambda: store.now)
        self.assertTrue(service.limiter.try_acquire(store.now))
        runner = RefreshRunner(store, service, RefreshSettings(), btc_fetch=lambda *_: None,
                               request_budget=1)
        with self.assertLogs("kurafolio.market", level="WARNING"):
            result = runner.tick()
        self.assertEqual(result["quotes"], 0)
        self.assertEqual(store.finish_results[-1][1], [])
        self.assertEqual(store.checks_rows, {})
        store.now = NOW + timedelta(seconds=59)
        self.assertEqual(runner.tick(), {"leader": True, "round": None})
        store.now = NOW + timedelta(seconds=61)
        result = runner.tick()
        self.assertEqual(result["quotes"], 1)
        self.assertEqual(set(store.checks_rows), {"XOFF:A"})

    def test_quote_validation_turns_bad_source_into_unexpected_shape_failure(self):
        listing = Listing("XOFF", "A")
        bad = Quote(listing, D("10"), "CAD", ORACLE_AS_OF, "Synthetic valid",
                    DelayClass.DELAYED, ORACLE_FETCHED_AT)
        object.__setattr__(bad, "source", "bad/source")

        class BadSourceProvider(FakeQuoteProvider):
            def fetch_latest(self, listings):
                return {item: bad for item in listings}

        provider = BadSourceProvider(latest={listing: ("10", "CAD")}, max_batch_size=1)
        store = FakeStore(NOW, [{"kind": "security", "mic": "XOFF", "symbol": "A"}])
        runner = RefreshRunner(store, QuoteService(provider, cache_seconds=0, max_requests=30,
                                                   clock=lambda: store.now),
                               RefreshSettings(), btc_fetch=lambda *_: None, request_budget=1)
        with self.assertLogs("kurafolio.market", level="WARNING"):
            result = runner.tick()
        self.assertEqual(result["quotes"], 0)
        self.assertEqual(store.finish_results[-1][1][0]["outcome"], "failure")
        self.assertEqual(store.finish_results[-1][1][0]["reason"], "unexpected_shape")
        self.assertEqual(store.checks_rows["XOFF:A"]["status"], "unavailable")
        self.assertEqual(store.checks_rows["XOFF:A"]["reason"], "unexpected_shape")

    def test_renewal_token_change_stops_without_finish_and_logs_market_lease_lost(self):
        listing = Listing("XOFF", "A")
        needed = [{"kind": "security", "mic": "XOFF", "symbol": "A"}]
        class RenewingStore(FakeStore):
            def __init__(self):
                super().__init__(NOW, needed)
                self.acquires = 0

            def acquire(self, holder, settings, *, seconds=None):
                self.calls.append(("acquire", holder, dict(settings), seconds))
                self.acquires += 1
                if self.acquires == 1:
                    return {"leader": True, "token": 1, "now": self.now}
                return {"leader": True, "token": 2, "now": self.now}

        store = RenewingStore()
        provider = self.make_provider([listing], batch_size=1)
        runner = self.make_runner(store, provider, budget=2)
        with self.assertLogs("kurafolio.market", level="WARNING") as captured:
            result = runner.tick()
        self.assertTrue(result.get("lease_lost"))
        self.assertEqual(store.finish_results, [])
        self.assertEqual(store.acquires, 2)
        self.assertTrue(any("market_lease_lost" in line for line in captured.output))

    def test_token_change_reloads_checks_and_needed_cache(self):
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}
        checks = {"XOFF:A": {"status": "fresh", "reason": None,
                             "last_checked_at": NOW - timedelta(seconds=10)}}
        store = FakeStore(NOW, [listing], checks=checks)
        provider = self.make_provider([Listing("XOFF", "A")])
        runner = self.make_runner(store, provider)
        self.assertEqual(runner.tick(), {"leader": True, "round": None})
        self.assertEqual(store.needed_calls, 1)
        self.assertEqual(store.checks_calls, 1)
        store.token = 2
        self.assertEqual(runner.tick(), {"leader": True, "round": None})
        self.assertEqual(store.needed_calls, 2)
        self.assertEqual(store.checks_calls, 2)

    def test_ac_mkt_009c_04_fx_failure_keeps_other_sources_and_price_round(self):
        """AC-MKT-009C-04: one FX source failure is logged and the price round still finishes."""
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}

        class FxStore(FakeStore):
            def __init__(self):
                super().__init__(NOW, [listing])
                self.fx_check_rows = {}
                self.newest = {}
                self.fx_records = []
                self.fx_calls = []
                self.fail_lease = False

            def fx_checks(self):
                self.fx_calls.append('checks')
                return {k: dict(v) for k, v in self.fx_check_rows.items()}

            def fx_newest_dates(self):
                return dict(self.newest)

            def record_fx(self, holder, token, results):
                self.fx_calls.append('record')
                if self.fail_lease:
                    raise MarketError('market_lease_lost')
                self.fx_records.append(results)
                for item in results:
                    source = item['source']
                    if item['status'] == 'fresh':
                        self.fx_check_rows[source] = {
                            'status': 'fresh', 'reason': None,
                            'last_checked_at': self.now, 'last_success_at': self.now}
                        self.newest[source] = max(
                            (date.fromisoformat(rate['effective_date'])
                             for rate in item['rates']), default=None)
                    else:
                        existing = self.fx_check_rows.get(source, {}).get('last_success_at')
                        self.fx_check_rows[source] = {
                            'status': 'failed', 'reason': item['reason'],
                            'last_checked_at': self.now, 'last_success_at': existing}
                return {'ok': True}

        class Source:
            def __init__(self, name, answer):
                self.name = name
                self.answer = answer
                self.calls = []

            def fetch(self, day):
                self.calls.append(day)
                if isinstance(self.answer, Exception):
                    raise self.answer
                return self.answer

        def batch(source, base, quote, rate):
            return FxBatch(source, (FxRate(base, quote, D(rate), date(2026, 11, 6), source),),
                           'https://example.invalid/' + source, NOW, 'a' * 64)

        store = FxStore()
        provider = self.make_provider([Listing("XOFF", "A")])
        runner = RefreshRunner(
            store, QuoteService(provider, cache_seconds=0, clock=lambda: store.now),
            RefreshSettings(), btc_fetch=lambda *_: None, request_budget=30,
            fx_sources=(Source('boc', batch('boc', 'USD', 'CAD', '1.40')),
                        Source('ecb', ProviderError('provider_error')),
                        Source('cbc', batch('cbc', 'USD', 'TWD', '32'))))
        with self.assertLogs('kurafolio.market', level='WARNING') as captured:
            result = runner.tick()
        self.assertEqual(result['round'], 1)
        self.assertEqual(result['quotes'], 1)
        self.assertEqual(len(store.fx_records), 3)
        statuses = {item[0]['source']: item[0]['status'] for item in store.fx_records}
        self.assertEqual(statuses, {'boc': 'fresh', 'ecb': 'failed', 'cbc': 'fresh'})
        self.assertTrue(any('code=provider_error' in line for line in captured.output))
        self.assertEqual(len(provider.latest_calls), 1)

    def test_ac_mkt_009c_04_fx_lost_lease_writes_nothing(self):
        """AC-MKT-009c-04: a lease lost during FX recording stops without a price round."""
        listing = {"kind": "security", "mic": "XOFF", "symbol": "A"}

        class LeaseStore(FakeStore):
            def __init__(self):
                super().__init__(NOW, [listing])
                self.fx_records = []
                self.records = 0
                self.fail_lease = True

            def fx_checks(self):
                return {}

            def fx_newest_dates(self):
                return {}

            def record_fx(self, holder, token, results):
                self.records += 1
                if self.fail_lease:
                    raise MarketError('market_lease_lost')
                self.fx_records.append(results)
                return {'ok': True}

        class Source:
            name = 'boc'

            def __init__(self):
                self.calls = 0

            def fetch(self, day):
                self.calls += 1
                return FxBatch('boc', (FxRate('USD', 'CAD', D('1.4'), date(2026, 11, 6), 'boc'),),
                               'https://example.invalid/boc', NOW, 'a' * 64)

        source = Source()
        store = LeaseStore()
        runner = RefreshRunner(store, QuoteService(None, cache_seconds=0), RefreshSettings(),
                               btc_fetch=lambda *_: None, fx_sources=(source,))
        result = runner.tick()
        self.assertEqual(result, {'leader': True, 'round': None})
        self.assertEqual(store.fx_records, [])
        self.assertEqual(store.records, 1)
        self.assertNotIn('manual_pending', [call[0] for call in store.calls])

    def test_ac_mkt_009c_04_two_runners_fetch_fx_once(self):
        """AC-MKT-009C-04: only the lease holder runs the daily FX fetch."""
        class LeaseStore(FakeStore):
            def __init__(self):
                super().__init__(NOW, [])
                self.holder = None
                self.fx_records = []

            def acquire(self, holder, settings, *, seconds=None):
                self.calls.append(("acquire", holder, dict(settings), seconds))
                if self.holder is None or self.holder == holder:
                    self.holder = holder
                    return {"leader": True, "token": 1, "now": self.now}
                return {"leader": False}

            def fx_checks(self):
                return {}

            def fx_newest_dates(self):
                return {}

            def record_fx(self, holder, token, results):
                self.fx_records.append(results)
                return {"ok": True}

        class Source:
            name = 'boc'

            def __init__(self):
                self.calls = 0

            def fetch(self, day):
                self.calls += 1
                return FxBatch('boc', (FxRate('USD', 'CAD', D('1.4'), date(2026, 11, 6), 'boc'),),
                               'https://example.invalid/boc', NOW, 'a' * 64)

        source = Source()
        store = LeaseStore()
        service = QuoteService(None, cache_seconds=0)
        first = RefreshRunner(store, service, RefreshSettings(), btc_fetch=lambda *_: None,
                              fx_sources=(source,), holder='00000000-0000-4000-8000-000000000001')
        second = RefreshRunner(store, service, RefreshSettings(), btc_fetch=lambda *_: None,
                               fx_sources=(source,), holder='00000000-0000-4000-8000-000000000002')
        self.assertEqual(first.tick()['leader'], True)
        self.assertEqual(source.calls, 1)
        self.assertEqual(len(store.fx_records), 1)
        self.assertFalse(second.tick()['leader'])
        self.assertEqual(source.calls, 1)
        self.assertEqual(len(store.fx_records), 1)

    def test_ac_mkt_009c_04_rejected_fx_payload_records_failed_check(self):
        """AC-MKT-009C-04: a rejected FX result saves a failed check and waits an hour."""
        class RejectStore(FakeStore):
            def __init__(self):
                super().__init__(NOW, [])
                self.rows = {}
                self.observed = []

            def fx_checks(self):
                return {key: dict(value) for key, value in self.rows.items()}

            def fx_newest_dates(self):
                return {}

            def record_fx(self, holder, token, results):
                self.observed.append([dict(item) for item in results])
                item = results[0]
                if item['status'] == 'fresh':
                    raise MarketError('schema_unsupported')
                self.rows[item['source']] = {
                    'status': 'failed', 'reason': item.get('reason'),
                    'last_checked_at': self.now, 'last_success_at': None}
                return {'ok': True}

        class Source:
            name = 'boc'
            def __init__(self):
                self.calls = 0
            def fetch(self, day):
                self.calls += 1
                return FxBatch('boc', (FxRate('USD', 'CAD', D('1.4'),
                                               date(2026, 11, 6), 'boc'),),
                               'https://example.invalid/boc', NOW, 'a' * 64)

        store = RejectStore()
        source = Source()
        runner = RefreshRunner(store, QuoteService(None, cache_seconds=0), RefreshSettings(),
                               btc_fetch=lambda *_: None, fx_sources=(source,))
        with self.assertLogs('kurafolio.market', level='WARNING') as captured:
            runner.tick()
        self.assertEqual(source.calls, 1)
        self.assertEqual(store.rows['boc']['status'], 'failed')
        self.assertEqual(store.rows['boc']['reason'], 'schema_unsupported')
        self.assertEqual(len(store.observed), 2)
        self.assertTrue(any('code=schema_unsupported' in line for line in captured.output))
        self.assertEqual(sum(1 for call in store.calls if call[0] == 'acquire'), 2)
        store.now = NOW + timedelta(seconds=1)
        runner.tick()
        self.assertEqual(source.calls, 1)

    def test_ac_mkt_009c_04_fx_write_failure_pauses_source_for_an_hour_in_memory(self):
        """MKT-009C B4: when both FX writes fail, pause that source for one hour in memory."""
        class Store(FakeStore):
            def __init__(self):
                super().__init__(NOW, [])
                self.fx_rows = {}
                self.newest = {}
                self.boc_fail = True
                self.fx_records = []

            def fx_checks(self):
                return {key: dict(value) for key, value in self.fx_rows.items()}

            def fx_newest_dates(self):
                return dict(self.newest)

            def record_fx(self, holder, token, results):
                item = results[0]
                self.fx_records.append((item['source'], item['status'], item.get('reason')))
                if item['source'] == 'boc' and self.boc_fail:
                    raise MarketError('schema_unsupported')
                if item['status'] == 'fresh':
                    self.fx_rows[item['source']] = {
                        'status': 'fresh', 'reason': None,
                        'last_checked_at': self.now, 'last_success_at': self.now}
                    self.newest[item['source']] = max(
                        (date.fromisoformat(rate['effective_date'])
                         for rate in item['rates']), default=None)
                else:
                    existing = self.fx_rows.get(item['source'], {}).get('last_success_at')
                    self.fx_rows[item['source']] = {
                        'status': 'failed', 'reason': item['reason'],
                        'last_checked_at': self.now, 'last_success_at': existing}
                return {'ok': True}

        class Source:
            def __init__(self, name, base, quote, rate):
                self.name = name
                self.base, self.quote, self.rate = base, quote, rate
                self.calls = 0

            def fetch(self, day):
                self.calls += 1
                return FxBatch(self.name, (FxRate(self.base, self.quote, D(self.rate),
                                                  date(2026, 11, 6), self.name),),
                               'https://example.invalid/' + self.name, NOW, 'a' * 64)

        store = Store()
        boc = Source('boc', 'USD', 'CAD', '1.4')
        cbc = Source('cbc', 'USD', 'TWD', '32')
        runner = RefreshRunner(store, QuoteService(None, cache_seconds=0), RefreshSettings(),
                               btc_fetch=lambda *_: None, fx_sources=(boc, cbc))
        with self.assertLogs('kurafolio.market', level='WARNING'):
            runner.tick()
        self.assertEqual((boc.calls, cbc.calls), (1, 1))
        self.assertEqual(store.fx_records, [
            ('boc', 'fresh', None), ('boc', 'failed', 'schema_unsupported'),
            ('cbc', 'fresh', None)])
        self.assertNotIn('boc', store.fx_rows)
        self.assertEqual(store.fx_rows['cbc']['status'], 'fresh')
        runner._clear_caches()
        store.now = NOW + timedelta(minutes=59)
        runner.tick()
        self.assertEqual((boc.calls, cbc.calls), (1, 1))
        store.now = NOW + timedelta(minutes=60)
        with self.assertLogs('kurafolio.market', level='WARNING'):
            runner.tick()
        self.assertEqual((boc.calls, cbc.calls), (2, 1))
        self.assertEqual(store.fx_records[-2:], [
            ('boc', 'fresh', None), ('boc', 'failed', 'schema_unsupported')])
        # A new runner has no in-memory pause and fetches the still-unstored source.
        restarted = RefreshRunner(store, QuoteService(None, cache_seconds=0), RefreshSettings(),
                                  btc_fetch=lambda *_: None, fx_sources=(boc, cbc))
        with self.assertLogs('kurafolio.market', level='WARNING'):
            restarted.tick()
        self.assertEqual((boc.calls, cbc.calls), (3, 1))

    def test_ac_mkt_009c_04_fx_disabled_makes_no_request(self):
        """AC-MKT-009C-04: fx=false turns off only the FX fetch."""
        class Store(FakeStore):
            def __init__(self):
                super().__init__(NOW, [])
                self.fxCalls = 0

            def fx_checks(self):
                self.fxCalls += 1
                return {}

            def fx_newest_dates(self):
                self.fxCalls += 1
                return {}

            def record_fx(self, holder, token, results):
                raise AssertionError('record_fx must not run when fx is false')

        class Source:
            name = 'boc'

            def fetch(self, day):
                raise AssertionError('fetch must not run when fx is false')

        store = Store()
        runner = RefreshRunner(store, QuoteService(None, cache_seconds=0),
                               RefreshSettings(fx=False), btc_fetch=lambda *_: None,
                               fx_sources=(Source(),))
        runner.tick()
        self.assertEqual(store.fxCalls, 0)

    def test_held_listings_with_no_mic_is_unlisted_not_none_listing(self):
        from dataclasses import replace
        from tests import test_projection_positions as pure
        missing_mic = replace(pure.A, id="missing", mic=None, ticker="VEQT", currency="CAD")
        state = pure.state((), (pure.head((pure.position("missing", missing_mic, "1", "10", "10"),),),))
        held = held_listings(state)
        self.assertEqual(held.securities, frozenset())
        self.assertEqual(held.unlisted, ((None, "VEQT"),))
        self.assertNotIn("NONE:VEQT", {listing.key() for listing in held.securities})


if __name__ == '__main__':
    unittest.main()
