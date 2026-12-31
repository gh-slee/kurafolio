"""Pure conversion paths, rounding and date fallback for MKT-009C."""
from datetime import date, datetime, timezone
from decimal import Decimal, localcontext, ROUND_HALF_UP
import socket
import unittest
from unittest.mock import patch

from kurafolio.market.contract import FxRate
from kurafolio.market.currencies import DISPLAY_CURRENCIES, MINOR_DIGITS, round_minor
from kurafolio.market.fx_paths import path, quotes_for
from kurafolio.projection.model import FxTable, Money
from kurafolio.projection.positions import ARITHMETIC, convert_money, used_rates
from kurafolio.projection.references import ReferenceSnapshot

D = Decimal
DAY = date(2026, 1, 9)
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


def oracle_rates(effective=DAY, *, skip=()):
    return tuple(FxRate(base, quote, D(rate), effective, source)
                 for source, base, quote, rate in ORACLE if (source, base, quote) not in skip)


def fx_table():
    return FxTable(oracle_rates())


class FxPathTests(OfflineTestCase):
    def convert(self, amount, source, target, fx=None):
        with localcontext(ARITHMETIC):
            return convert_money(Money(D(amount), source), target, fx or fx_table())

    def test_ac_mkt_009c_02_path_examples_and_table(self):
        """AC-MKT-009C-02: one directed path per pair and the fixed path oracles."""
        self.assertEqual(self.convert('100', 'EUR', 'TWD'), D('3456.00'))
        self.assertEqual(self.convert('3200', 'TWD', 'USD'), D('100'))
        self.assertEqual(round_minor(self.convert('3200', 'TWD', 'EUR'), 'EUR'), D('92.59'))
        self.assertEqual(round_minor(self.convert('100', 'JPY', 'GBP'), 'GBP'), D('0.49'))
        self.assertEqual(round_minor(self.convert('800', 'CAD', 'JPY'), 'JPY'), D('88889'))
        self.assertEqual(path('CAD', 'CAD'), ())
        self.assertEqual(path('EUR', 'GBP'), (('ecb', 'EUR', 'GBP', 'multiply'),))
        self.assertEqual(path('GBP', 'EUR'), (('ecb', 'EUR', 'GBP', 'divide'),))
        self.assertEqual(path('GBP', 'JPY'),
                         (('ecb', 'EUR', 'GBP', 'divide'), ('ecb', 'EUR', 'JPY', 'multiply')))
        self.assertEqual(path('USD', 'CAD'), (('boc', 'USD', 'CAD', 'multiply'),))
        self.assertEqual(path('CAD', 'USD'), (('boc', 'USD', 'CAD', 'divide'),))
        self.assertEqual(path('EUR', 'CAD'), (('boc', 'EUR', 'CAD', 'multiply'),))
        self.assertEqual(path('CAD', 'EUR'), (('boc', 'EUR', 'CAD', 'divide'),))
        self.assertEqual(path('USD', 'TWD'), (('cbc', 'USD', 'TWD', 'multiply'),))
        self.assertEqual(path('TWD', 'USD'), (('cbc', 'USD', 'TWD', 'divide'),))
        self.assertEqual(path('EUR', 'TWD'),
                         (('ecb', 'EUR', 'USD', 'multiply'), ('cbc', 'USD', 'TWD', 'multiply')))
        self.assertEqual(path('TWD', 'EUR'),
                         (('cbc', 'USD', 'TWD', 'divide'), ('ecb', 'EUR', 'USD', 'divide')))
        self.assertIsNone(path('SEK', 'CAD'))
        self.assertIsNone(path('CAD', 'XXX'))
        for target in DISPLAY_CURRENCIES:
            keys = quotes_for(target)
            self.assertEqual(keys, tuple(sorted(set(keys))))
            allowed = {target}
            for source in DISPLAY_CURRENCIES:
                legs = path(source, target)
                for leg_source, base, quote, operation in legs:
                    self.assertIn(operation, ('multiply', 'divide'))
                    self.assertIn((leg_source, base, quote), keys)
        cad_keys = quotes_for('CAD')
        self.assertEqual(len(cad_keys), 11)
        self.assertTrue(all(source == 'boc' and quote == 'CAD' for source, base, quote in cad_keys))
        self.assertNotIn(('ecb', 'EUR', 'KRW'), cad_keys)

    def test_ac_mkt_009c_02_missing_direct_leg_has_no_second_path(self):
        """AC-MKT-009C-02/03: a missing leg on the stated path gives no conversion."""
        fx = FxTable(tuple(rate for rate in oracle_rates()
                           if (rate.source, rate.base, rate.quote) != ('cbc', 'USD', 'TWD')))
        self.assertIsNone(self.convert('100', 'USD', 'TWD', fx))
        self.assertEqual(round_minor(self.convert('800', 'CAD', 'TWD', fx), 'TWD'), D('18285.71'))
        fx = FxTable(tuple(rate for rate in oracle_rates()
                           if (rate.source, rate.base, rate.quote) != ('boc', 'JPY', 'CAD')))
        self.assertIsNone(self.convert('800', 'CAD', 'JPY', fx))
        self.assertEqual(round_minor(self.convert('2800', 'USD', 'JPY', fx), 'JPY'), D('440741'))

    def test_ac_mkt_009c_02_minor_digits_and_round_half_up(self):
        """AC-MKT-009C-02: minor-unit digits and ROUND_HALF_UP"""
        self.assertEqual(MINOR_DIGITS['JPY'], 0)
        self.assertEqual(MINOR_DIGITS['KRW'], 0)
        for code in DISPLAY_CURRENCIES:
            if code not in ('JPY', 'KRW'):
                self.assertEqual(MINOR_DIGITS[code], 2)
        self.assertEqual(round_minor(D('2.5'), 'JPY'), D('3'))
        self.assertEqual(round_minor(D('0.005'), 'CAD'), D('0.01'))
        self.assertEqual(round_minor(D('0.0049'), 'CAD'), D('0.00'))

    def test_ac_mkt_009c_04_saturday_friday_rate_and_future_row_ignored(self):
        """AC-MKT-009C-04: Saturday uses Friday's rate and ignores a future row."""
        saturday = datetime(2026, 1, 10, 12, tzinfo=timezone.utc)
        rates = (
            FxRate('USD', 'CAD', D('1.40'), date(2026, 1, 9), 'boc'),
            FxRate('USD', 'CAD', D('1.50'), date(2026, 1, 12), 'boc'),
        )
        snapshot = ReferenceSnapshot(saturday, None, rates)
        table = snapshot.inputs('CAD').fx
        self.assertEqual([rate.effective_date for rate in table.rates], [date(2026, 1, 9)])
        with localcontext(ARITHMETIC):
            self.assertEqual(convert_money(Money(D('100'), 'USD'), 'CAD', table), D('140'))
        with localcontext(ARITHMETIC):
            self.assertEqual(used_rates({'USD'}, 'CAD', table)[0].effective_date, date(2026, 1, 9))

    def test_ac_mkt_009c_04_rate_age_ten_days_used_eleven_not(self):
        """AC-MKT-009C-04: the 10-day window is inclusive, 11 days is stale."""
        now = datetime(2026, 1, 15, 12, tzinfo=timezone.utc)
        ten = ReferenceSnapshot(now, None, (FxRate('USD', 'CAD', D('1.40'), date(2026, 1, 5), 'boc'),))
        eleven = ReferenceSnapshot(now, None, (FxRate('USD', 'CAD', D('1.40'), date(2026, 1, 4), 'boc'),))
        ten_table = ten.inputs('CAD').fx
        self.assertIsNotNone(ten_table)
        self.assertEqual(ten_table.rates[0].effective_date, date(2026, 1, 5))
        self.assertIsNone(eleven.inputs('CAD').fx)

    def test_ac_mkt_009c_02_used_rates_distinct(self):
        """AC-MKT-009C-02: used_rates returns only the rates the conversion path used."""
        table = fx_table()
        used = used_rates({'USD', 'CAD', 'EUR'}, 'TWD', table)
        self.assertEqual([(r.source, r.base, r.quote) for r in used],
                         [('boc', 'TWD', 'CAD'), ('cbc', 'USD', 'TWD'),
                          ('ecb', 'EUR', 'USD')])

    def test_ac_mkt_009c_07_no_network_in_path_module(self):
        """AC-MKT-009C-07: path and conversion helpers never open a network connection."""
        self.assertEqual(self.convert('1', 'USD', 'CAD'), D('1.4'))
