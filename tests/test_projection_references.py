"""Synthetic reference-source and cache checks for AC-ANL-012A-03."""
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from decimal import Decimal
from io import StringIO
import json
import logging
import os
from pathlib import Path
import tempfile
from threading import Event
import time
import unittest
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse
from unittest.mock import patch

from kurafolio.market.contract import FxBatch, FxRate
from kurafolio.projection.references import (
    FixedReferences, LiveReferences, NoReferences, ReferenceSnapshot,
)


NOW = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
BTC = 'api.exchange.coinbase.com'
CAD = 'www.bankofcanada.ca'
TWD = 'www.cbc.gov.tw'


class ReferenceTests(unittest.TestCase):
    def setUp(self):
        self.now = NOW
        self.calls = []
        self.changes = {}
        self.reader = LiveReferences(fetch=self.fetch, clock=lambda: self.now)

    def fetch(self, url, timeout):
        parsed = urlparse(url)
        self.calls.append((parsed, timeout))
        fallback = {BTC: self.candle(), CAD: self.cad(), TWD: self.twd()}
        value = self.changes.get(parsed.hostname, fallback[parsed.hostname])
        if isinstance(value, Exception):
            raise value
        return value

    def candle(self, age=300):
        start = self.now - timedelta(seconds=age + 60)
        return f'[[{int(start.timestamp())}, 1, 2, 3, 60000.123456789123456789, 4]]'.encode()

    def cad(self, age=2):
        day = self.now.date() - timedelta(days=age)
        return json.dumps({'observations': [{'d': str(day), 'FXUSDCAD': {'v': '1.4'}}]}).encode()

    def twd(self, age=3):
        day = self.now.date() - timedelta(days=age)
        return f'var chartDate = [["{day:%Y/%m/%d}"]]; var chartNum = [[32.01]];'.encode()

    def rates(self, reader=None, sources=('boc', 'cbc')):
        return (reader or self.reader).rates(sources, self.now)

    def test_ac_anl_012a_03_sources_and_inputs(self):
        snapshot = self.reader.snapshot()
        self.assertEqual(snapshot.valuation_time, NOW)
        self.assertEqual(snapshot.btc.price, Decimal('60000.123456789123456789'))
        self.assertEqual(snapshot.btc.as_of, NOW - timedelta(minutes=5))
        self.assertEqual(snapshot.btc.source, 'Coinbase Exchange')
        self.assertEqual(snapshot.fx, ())
        rates = self.rates()
        self.assertEqual([(rate.base, rate.quote, rate.rate, rate.effective_date, rate.source)
                          for rate in rates],
                         [('USD', 'CAD', Decimal('1.4'), date(2026, 1, 13), 'boc'),
                          ('USD', 'TWD', Decimal('32.01'), date(2026, 1, 12), 'cbc')])
        loaded = replace(snapshot, fx=rates)
        cad_inputs = loaded.inputs('CAD')
        self.assertEqual(cad_inputs.report_currencies, ('CAD',))
        self.assertEqual(cad_inputs.crypto_quotes, {'BTC': snapshot.btc})
        self.assertEqual(cad_inputs.security_quotes, {})
        self.assertEqual([(rate.base, rate.quote, rate.source) for rate in cad_inputs.fx.rates],
                         [('USD', 'CAD', 'boc')])
        twd_inputs = loaded.inputs('TWD')
        self.assertEqual([(rate.base, rate.quote, rate.source) for rate in twd_inputs.fx.rates],
                         [('USD', 'TWD', 'cbc')])
        usd_inputs = loaded.inputs('USD')
        self.assertEqual({(rate.base, rate.quote, rate.source) for rate in usd_inputs.fx.rates},
                         {('USD', 'CAD', 'boc'), ('USD', 'TWD', 'cbc')})
        self.assertEqual([(url.hostname, timeout) for url, timeout in self.calls],
                         [(BTC, 4), (CAD, 4), (TWD, 4)])
        self.assertEqual(parse_qs(self.calls[0][0].query), {
            'start': [(NOW - timedelta(minutes=10)).isoformat()], 'end': [NOW.isoformat()],
            'granularity': ['60'],
        })
        self.assertEqual(self.calls[1][0].path, '/valet/observations/group/FX_RATES_DAILY/json')
        self.assertEqual(parse_qs(self.calls[1][0].query), {
            'start_date': ['2026-01-05'], 'end_date': ['2026-01-15'],
        })
        injected = FixedReferences(loaded)
        self.assertIs(injected.snapshot(), loaded)
        self.assertEqual(injected.rates(['boc'], NOW), (rates[0],))

    def test_ac_anl_012a_03_old_data_is_omitted_independently(self):
        self.changes.update({BTC: self.candle(age=301), TWD: self.twd(age=11)})
        snapshot = self.reader.snapshot()
        self.assertIsNone(snapshot.btc)
        rates = self.rates()
        self.assertEqual([(rate.base, rate.quote, rate.source) for rate in rates],
                         [('USD', 'CAD', 'boc')])

    def test_ac_anl_012a_03_failures_are_isolated(self):
        errors = {
            BTC: [b'{not json', OSError(), TimeoutError(), b"[[1]]",
                  HTTPError('https://example.invalid', 500, '', {}, None)],
            CAD: [b'{"observations": 42}', b'{"observations": [{"d":"2026-01-15","FXUSDCAD":{"v":"0"}}]}'],
            TWD: [b'unknown page', b'var chartDate = [["2026/01/14"]]; var chartNum = [[NaN]];'],
        }
        omitted = {CAD: 'boc', TWD: 'cbc'}
        for host, cases in errors.items():
            for error in cases:
                with self.subTest(host=host, error=error):
                    self.changes = {host: error}
                    reader = LiveReferences(fetch=self.fetch, clock=lambda: self.now)
                    snapshot = reader.snapshot()
                    self.assertEqual(snapshot.btc is None, host == BTC)
                    rates = reader.rates(['boc', 'cbc'], self.now)
                    self.assertEqual({rate.source for rate in rates},
                                     {'boc', 'cbc'} - ({omitted[host]} if host in omitted else set()))

    def test_ac_anl_012a_03_snapshot_and_pair_expiry(self):
        first = self.reader.snapshot()
        first_rates = self.rates()
        self.now += timedelta(seconds=59)
        self.assertIs(self.reader.snapshot(), first)
        self.assertEqual(self.rates(), first_rates)
        self.now += timedelta(seconds=2)
        self.assertEqual(self.reader.snapshot().valuation_time, self.now)
        self.assertEqual(self.rates(), first_rates)
        self.assertEqual(Counter(url.hostname for url, _ in self.calls),
                         {BTC: 2, CAD: 1, TWD: 1})
        self.now += timedelta(hours=1)
        self.reader.snapshot()
        self.rates()
        self.assertEqual(Counter(url.hostname for url, _ in self.calls),
                         {BTC: 3, CAD: 2, TWD: 2})

    def test_ac_anl_012a_03_failed_source_waits_to_retry(self):
        self.changes[TWD] = OSError()
        reader = LiveReferences(fetch=self.fetch, clock=lambda: self.now, snapshot_seconds=10)
        self.assertEqual([rate.source for rate in reader.rates(['boc', 'cbc'], self.now)], ['boc'])
        del self.changes[TWD]
        self.now += timedelta(seconds=11)
        self.assertEqual([rate.source for rate in reader.rates(['boc', 'cbc'], self.now)], ['boc'])
        self.now += timedelta(seconds=51)
        self.assertEqual(sorted(rate.source for rate in reader.rates(['boc', 'cbc'], self.now)),
                         ['boc', 'cbc'])
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 2)

    def test_ac_anl_012a_03_unexpected_provider_failure_obeys_retry_window(self):
        reader = LiveReferences(fetch=self.fetch, clock=lambda: self.now, snapshot_seconds=10)
        first = reader.snapshot()
        self.assertIsNotNone(first.btc)
        self.now += timedelta(seconds=11)
        self.changes[BTC] = RuntimeError('synthetic provider failure')
        failed = reader.snapshot()
        self.assertIsNone(failed.btc)
        self.assertEqual(failed.valuation_time, self.now)
        del self.changes[BTC]
        self.now += timedelta(seconds=11)
        self.assertIsNone(reader.snapshot().btc)
        self.assertEqual(Counter(url.hostname for url, _ in self.calls), {BTC: 2})
        self.now += timedelta(seconds=50)
        self.assertIsNotNone(reader.snapshot().btc)
        self.assertEqual(Counter(url.hostname for url, _ in self.calls), {BTC: 3})

    def test_ac_anl_012a_03_old_snapshot_served_during_refresh(self):
        entered = Event()
        release = Event()

        def fetch(url, timeout):
            if self.now != NOW and urlparse(url).hostname == BTC:
                entered.set()
                if not release.wait(5):
                    raise TimeoutError()
            return self.fetch(url, timeout)

        reader = LiveReferences(fetch=fetch, clock=lambda: self.now)
        first = reader.snapshot()
        self.now += timedelta(seconds=61)
        with ThreadPoolExecutor(2) as pool:
            refreshing = pool.submit(reader.snapshot)
            try:
                self.assertTrue(entered.wait(3))
                self.assertIs(pool.submit(reader.snapshot).result(timeout=2), first)
            finally:
                release.set()
            self.assertEqual(refreshing.result(timeout=2).valuation_time, self.now)

    def test_ac_anl_012a_03_no_writes_or_logs(self):
        stream = StringIO()
        handler = logging.StreamHandler(stream)
        logger = logging.getLogger()
        logger.addHandler(handler)
        self.addCleanup(logger.removeHandler, handler)
        with tempfile.TemporaryDirectory() as directory:
            original = Path.cwd()
            try:
                os.chdir(directory)
                self.reader.snapshot()
                self.now += timedelta(seconds=61)
                self.changes[BTC] = TimeoutError('hidden payload')
                self.reader.snapshot()
                self.assertEqual(list(Path(directory).iterdir()), [])
            finally:
                os.chdir(original)
        self.assertEqual(stream.getvalue(), '')

    def test_ac_anl_012a_03_no_fetch_provider_reuses_empty_snapshot(self):
        reader = NoReferences(clock=lambda: self.now)
        with patch('kurafolio.projection.references._download', side_effect=AssertionError):
            first = reader.snapshot()
            self.assertEqual((first.btc, first.fx), (None, ()))
            self.assertEqual(reader.rates(['boc'], self.now), ())
            self.assertIsNone(first.inputs('USD').fx)
            self.now += timedelta(seconds=59)
            self.assertIs(reader.snapshot(), first)
            self.now += timedelta(seconds=2)
            self.assertEqual(reader.snapshot().valuation_time, self.now)

    def test_reference_rates_outcomes_and_failure_cache(self):
        """MKT-009C: rates cache one hour on success and 60s on failure, with outcomes."""
        self.changes[TWD] = OSError()
        reader = LiveReferences(fetch=self.fetch, clock=lambda: self.now)
        self.assertEqual(reader.rates_with_outcomes(['cbc'], self.now), ((), {'cbc': 'failed'}))
        self.now += timedelta(seconds=59)
        self.assertEqual(reader.rates_with_outcomes(['cbc'], self.now)[1], {'cbc': 'failed'})
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 1)
        self.now += timedelta(seconds=1)
        del self.changes[TWD]
        rates, outcomes = reader.rates_with_outcomes(['cbc'], self.now)
        self.assertEqual(len(rates), 1)
        self.assertEqual(outcomes, {'cbc': 'ok'})
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 2)
        self.now += timedelta(seconds=3599)
        self.assertEqual(reader.rates_with_outcomes(['cbc'], self.now)[1], {'cbc': 'ok'})
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 2)
        self.now += timedelta(seconds=1)
        reader.rates_with_outcomes(['cbc'], self.now)
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 3)


    def test_mkt_009c_concurrent_rates_share_one_inflight_source_fetch(self):
        """MKT-009C A3: concurrent FX reads perform one source fetch, not one each."""
        entered = Event()
        second_entered = Event()
        release = Event()
        calls = []
        class Source:
            name = 'boc'
            def fetch(self, day):
                calls.append(day)
                if len(calls) > 1:
                    second_entered.set()
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('synthetic fetch wait')
                return FxBatch('boc', (FxRate('USD', 'CAD', Decimal('1.4'),
                                                date(2026, 1, 15), 'boc'),),
                               'https://example.invalid/boc', NOW, 'a' * 64)
        reader = LiveReferences(fetch=lambda *_: None, clock=lambda: NOW,
                                fx_sources=(Source(),))
        with ThreadPoolExecutor(2) as pool:
            first = pool.submit(reader.rates, ['boc'], NOW)
            self.assertTrue(entered.wait(3))
            second = pool.submit(reader.rates, ['boc'], NOW)
            second_entered.wait(0.5)
            self.assertFalse(second_entered.is_set(),
                             'second concurrent read started a duplicate fetch')
            release.set()
            self.assertEqual(len(first.result(timeout=5)), 1)
            self.assertEqual(len(second.result(timeout=5)), 1)
        self.assertEqual(len(calls), 1)

    def test_mkt_009c_fx_retry_counts_from_actual_attempt_not_snapshot_time(self):
        """MKT-009C A3: a failure cached at t0+59 is not retried at t0+61."""
        self.changes[TWD] = OSError()
        reader = LiveReferences(fetch=self.fetch, clock=lambda: self.now)
        first = reader.snapshot()
        self.now += timedelta(seconds=59)
        self.assertEqual(reader.rates(['cbc'], first.valuation_time), ())
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 1)
        self.now += timedelta(seconds=2)
        second = reader.snapshot()
        self.assertNotEqual(second.valuation_time, first.valuation_time)
        self.assertEqual(reader.rates(['cbc'], second.valuation_time), ())
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 1,
                         'failure was retried after two seconds instead of 60')
        self.now += timedelta(seconds=58)
        reader.rates(['cbc'], self.now)
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 2)

    def test_mkt_009c_fx_success_cache_counts_from_actual_attempt(self):
        """MKT-009C A3: a success cached at t0+59 is still fresh at t0+3601."""
        reader = LiveReferences(fetch=self.fetch, clock=lambda: self.now)
        first = reader.snapshot()
        self.now += timedelta(seconds=59)
        self.assertEqual(len(reader.rates(['cbc'], first.valuation_time)), 1)
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 1)
        self.now += timedelta(seconds=3542)
        later = reader.snapshot()
        self.assertEqual(later.valuation_time, self.now)
        self.assertEqual(len(reader.rates(['cbc'], later.valuation_time)), 1)
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 1,
                         'success was retried before one hour from its actual attempt')
        self.now += timedelta(seconds=59)
        reader.rates(['cbc'], self.now)
        self.assertEqual(sum(url.hostname == TWD for url, _ in self.calls), 2)


    def test_mkt_009c_waiting_reader_returns_at_timeout_without_new_fetch(self):
        """MKT-009C B1: a waiter returns empty at the fetch limit without another call."""
        entered = Event()
        release = Event()
        calls = []
        class Source:
            name = 'boc'
            def fetch(self, day):
                calls.append(day)
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('synthetic fetch wait')
                return FxBatch('boc', (FxRate('USD', 'CAD', Decimal('1.4'),
                                                date(2026, 1, 15), 'boc'),),
                               'https://example.invalid/boc', NOW, 'a' * 64)
        reader = LiveReferences(fetch=lambda *_: None, clock=lambda: NOW,
                                fx_sources=(Source(),), timeout=0.05)
        with ThreadPoolExecutor(2) as pool:
            owner = pool.submit(reader.rates, ['boc'], NOW)
            try:
                self.assertTrue(entered.wait(3))
                waiter = pool.submit(reader.rates, ['boc'], NOW)
                try:
                    result = waiter.result(timeout=0.5)
                except TimeoutError:
                    result = 'blocked'
            finally:
                release.set()
            self.assertEqual(len(owner.result(timeout=5)), 1)
        self.assertEqual(result, ())
        self.assertEqual(len(calls), 1)

    def test_mkt_009c_waiting_reader_returns_failed_outcome_at_limit(self):
        """MKT-009C B1: outcomes belong to the timed-out waiter's own call."""
        entered = Event()
        release = Event()
        calls = []
        class Source:
            name = 'boc'
            def fetch(self, day):
                calls.append(day)
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('synthetic fetch wait')
                return FxBatch('boc', (FxRate('USD', 'CAD', Decimal('1.4'),
                                                date(2026, 1, 15), 'boc'),),
                               'https://example.invalid/boc', NOW, 'a' * 64)
        reader = LiveReferences(fetch=lambda *_: None, clock=lambda: NOW,
                                fx_sources=(Source(),), timeout=0.05)
        with ThreadPoolExecutor(2) as pool:
            owner = pool.submit(reader.rates_with_outcomes, ['boc'], NOW)
            try:
                self.assertTrue(entered.wait(3))
                waiter = pool.submit(reader.rates_with_outcomes, ['boc'], NOW)
                rates, outcomes = waiter.result(timeout=2)
                self.assertEqual(rates, ())
                self.assertEqual(outcomes, {'boc': 'failed'})
                self.assertFalse(owner.done())
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
            owner_rates, owner_outcomes = owner.result(timeout=5)
        self.assertEqual(len(owner_rates), 1)
        self.assertEqual(owner_outcomes, {'boc': 'ok'})
        cached_rates, cached_outcomes = reader.rates_with_outcomes(['boc'], NOW)
        self.assertEqual(len(cached_rates), 1)
        self.assertEqual(cached_outcomes, {'boc': 'ok'})
        self.assertEqual(len(calls), 1)

    def test_mkt_009c_reader_after_wait_limit_does_not_wait(self):
        """MKT-009C B1: a reader after the monotonic fetch limit returns immediately."""
        entered = Event()
        release = Event()
        calls = []
        monotonic_now = [0.0]
        class Source:
            name = 'boc'
            def fetch(self, day):
                calls.append(day)
                entered.set()
                if not release.wait(5):
                    raise TimeoutError('synthetic fetch wait')
                return FxBatch('boc', (FxRate('USD', 'CAD', Decimal('1.4'),
                                                date(2026, 1, 15), 'boc'),),
                               'https://example.invalid/boc', NOW, 'a' * 64)
        reader = LiveReferences(fetch=lambda *_: None, clock=lambda: NOW,
                                fx_sources=(Source(),), timeout=4,
                                monotonic=lambda: monotonic_now[0])
        with ThreadPoolExecutor(2) as pool:
            owner = pool.submit(reader.rates_with_outcomes, ['boc'], NOW)
            try:
                self.assertTrue(entered.wait(3))
                monotonic_now[0] = 5.0
                started = time.monotonic()
                result = reader.rates_with_outcomes(['boc'], NOW)
                elapsed = time.monotonic() - started
                self.assertEqual(result, ((), {'boc': 'failed'}))
                self.assertLess(elapsed, 1.0)
                self.assertEqual(len(calls), 1)
            finally:
                release.set()
            self.assertEqual(len(owner.result(timeout=5)[0]), 1)

    def test_mkt_009c_two_blocked_sources_still_return_third_rate(self):
        """MKT-009C B1: one request gives up on two blocked sources and keeps the third."""
        class Source:
            def __init__(self, name, base, quote, *, blocked):
                self.name = name
                self.base, self.quote = base, quote
                self.blocked = blocked
                self.calls = 0
                self.entered = Event()
                self.release = Event()
            def fetch(self, day):
                self.calls += 1
                if self.blocked:
                    self.entered.set()
                    if not self.release.wait(5):
                        raise TimeoutError('synthetic fetch wait')
                return FxBatch(self.name, (FxRate(self.base, self.quote,
                                                 Decimal('1.4'), date(2026, 1, 15), self.name),),
                               'https://example.invalid/' + self.name, NOW, 'a' * 64)
        boc = Source('boc', 'USD', 'CAD', blocked=True)
        ecb = Source('ecb', 'EUR', 'USD', blocked=True)
        cbc = Source('cbc', 'USD', 'TWD', blocked=False)
        reader = LiveReferences(fetch=lambda *_: None, clock=lambda: NOW,
                                fx_sources=(boc, ecb, cbc), timeout=0.05)
        with ThreadPoolExecutor(3) as pool:
            first = pool.submit(reader.rates_with_outcomes, ['boc'], NOW)
            second = pool.submit(reader.rates_with_outcomes, ['ecb'], NOW)
            try:
                self.assertTrue(boc.entered.wait(3))
                self.assertTrue(ecb.entered.wait(3))
                rates, outcomes = reader.rates_with_outcomes(['boc', 'ecb', 'cbc'], NOW)
                self.assertEqual([rate.source for rate in rates], ['cbc'])
                self.assertEqual(outcomes, {'boc': 'failed', 'ecb': 'failed', 'cbc': 'ok'})
            finally:
                boc.release.set()
                ecb.release.set()
            first.result(timeout=5)
            second.result(timeout=5)
        self.assertEqual((boc.calls, ecb.calls, cbc.calls), (1, 1, 1))

    def test_mkt_009c_fx_failure_window_counts_from_end_of_slow_attempt(self):
        """MKT-009C B2: a 60-second failure pause starts after the failed attempt."""
        calls = []
        def slow_fetch(url, timeout):
            calls.append(url)
            self.now += timedelta(seconds=10)
            raise OSError('synthetic slow failure')
        reader = LiveReferences(fetch=slow_fetch, clock=lambda: self.now)
        started = self.now
        self.assertEqual(reader.rates(['cbc'], started), ())
        self.assertEqual(len(calls), 1)
        self.now = started + timedelta(seconds=60)
        self.assertEqual(reader.rates(['cbc'], self.now), ())
        self.assertEqual(len(calls), 1,
                         'failure pause counted from the start instead of the end')
        self.now = started + timedelta(seconds=70)
        reader.rates(['cbc'], self.now)
        self.assertEqual(len(calls), 2)

    def test_mkt_009c_fx_success_window_counts_from_end_of_slow_attempt(self):
        """MKT-009C B2: the one-hour success cache starts after the successful attempt."""
        calls = []
        def slow_fetch(url, timeout):
            calls.append(url)
            self.now += timedelta(seconds=10)
            return self.twd()
        reader = LiveReferences(fetch=slow_fetch, clock=lambda: self.now)
        started = self.now
        self.assertEqual(len(reader.rates(['cbc'], started)), 1)
        self.assertEqual(len(calls), 1)
        self.now = started + timedelta(seconds=3600)
        self.assertEqual(len(reader.rates(['cbc'], self.now)), 1)
        self.assertEqual(len(calls), 1,
                         'success cache counted from the start instead of the end')
        self.now = started + timedelta(seconds=3610)
        reader.rates(['cbc'], self.now)
        self.assertEqual(len(calls), 2)


if __name__ == '__main__':
    unittest.main()
