"""PLG-105: Bull Bitcoin sell orders on the V2 import path only.

Covers the grammar opt-in, the V2 adapter, shipped-path compatibility and the
registration split (AC-PLG-105-01 to 05 and the registration part of 08).
"""
from dataclasses import replace
from datetime import datetime
from decimal import Decimal
from pathlib import Path
import hashlib
import json
import tempfile
import unittest

from test_crypto import ASSUMPTIONS
from test_domain_bridge_v1 import BULL_ARCHIVE, BULL_ARCHIVE_SHA256, BULL_RAW
from test_source_builtin import csv_change, fixture

from kurafolio import source_v2 as v2
from kurafolio.crypto import import_bull_orders
from kurafolio.data_sources.compatibility_v1 import builtin_descriptors, import_descriptors
from kurafolio.source_builtin import (BULL_FORMAT, BULL_FORMAT_V2, BullBitcoinOrders, BullBitcoinOrdersV2,
                                      import_registrations, registrations)
from kurafolio.source_context_pipeline import _plan
from kurafolio.source_formats import parse_bull
from kurafolio.source_pipeline import DEFAULT_CONFIG, SourcePlanError
from kurafolio.source_protocol import AccountKey
from kurafolio.source_registry import build_registry

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "tests/fixtures/bull_sales"
WITH_SALES = (FIXTURES / "orders-with-sales.csv").read_bytes()
LIFECYCLE = (FIXTURES / "orders-sale-lifecycle.csv").read_bytes()
CONTEXT = v2.ParseContext(datetime.fromisoformat("2025-02-01T12:00:00+00:00"),
                          "synthetic-sale-fixture", account_alias="synthetic-bull")
CRYPTO = AccountKey("bullbitcoin", "synthetic-bull")
CAD = AccountKey("bullbitcoin", "synthetic-bull:cad")
KEYS = {
    "SYN-BUY-LBTC": "co_42693c6998f9c9587554a84f4a4f4381c74ca824e79b8ea91c03643462c9fdcc",
    "SYN-SELL-LBTC": "co_7073109a0076584f33a3c783250e37fd8978966dfb911b478dc015355287be24",
    "SYN-SELL-BTC": "co_bfa761f946e610a9951d22c60d6896c788138487a9e4fe933216005f9f5b97c0",
    "SYN-BUY-BTC": "co_fe65b47152005ae4b35d936d8cff9abae2e19570b4fff27d00d0049449a25204",
    "SYN-SELL-PEND": "co_17b140bdbe6674287952cbb25b9e0e97b42041fd8c44936e53f7b612a2327c08",
    "SYN-SELL-CANC": "co_fe3ff940efeeb619e6305a29b2411508743f6e43ec534eccf71246ec662f6207",
}
OLD_CONTEXT = v2.ParseContext(datetime.fromisoformat("2024-03-01T12:00:00+00:00"),
                              "fabricated-domain-archive-v1", account_alias="fabricated-bull")


def sell_row(*changes):
    """The SYN-SELL-BTC row (CSV row index 3) with cells changed."""
    return csv_change(WITH_SALES, [(3, column, value) for column, value in changes])


def without_sales(raw):
    lines = raw.decode().splitlines(keepends=True)
    return "".join(line for line in lines if "Sell Bitcoin" not in line).encode()


class GrammarTests(unittest.TestCase):
    def test_ac_04_parse_bull_refuses_a_sell_without_the_opt_in(self):
        """AC-PLG-105-04: the default grammar still raises today's message."""
        raw = without_sales(WITH_SALES).decode().splitlines()[0].encode() + b"\n" + \
            WITH_SALES.decode().splitlines()[3].encode() + b"\n"
        for kwargs in ({}, {"allow_sales": False}):
            with self.subTest(kwargs=kwargs), self.assertRaisesRegex(
                    ValueError, "^Unsupported Bull order type at row 2: Sell Bitcoin$"):
                parse_bull(raw, "synthetic-bull", **kwargs)
        for value in (1, 0, None, "yes"):
            with self.subTest(value=value), self.assertRaisesRegex(TypeError, "allow_sales must be a bool"):
                parse_bull(raw, "synthetic-bull", allow_sales=value)

    def test_ac_04_the_shipped_importer_refuses_a_sell_row_and_writes_nothing(self):
        """AC-PLG-105-04"""
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            path = root / "orders.csv"
            path.write_bytes(WITH_SALES)
            project = root / "project"
            with self.assertRaisesRegex(ValueError, "Unsupported Bull order type at row 4: Sell Bitcoin"):
                import_bull_orders(project, path, opening_assumption=ASSUMPTIONS)
            self.assertFalse(project.exists())

    def test_ac_04_the_shipped_source_pipeline_still_refuses_the_file(self):
        """AC-PLG-105-04"""
        with self.assertRaises(SourcePlanError) as refused:
            _plan((WITH_SALES,), (CONTEXT,), DEFAULT_CONFIG, {},
                  registry=build_registry(builtins=registrations()), environment="a" * 64)
        self.assertEqual("normalization_failed", refused.exception.code)

    def test_ac_03_files_without_sells_parse_identically_with_and_without_the_opt_in(self):
        """AC-PLG-105-03"""
        for raw in (BULL_RAW, fixture("bull-orders.csv"), without_sales(WITH_SALES)):
            self.assertEqual(parse_bull(raw, "synthetic-bull"),
                             parse_bull(raw, "synthetic-bull", allow_sales=True))

    def test_ac_05_unsupported_sale_shapes_are_refused_with_fixed_messages(self):
        """AC-PLG-105-05: grammar and V2 adapter refuse each shape and return no batch."""
        cases = [
            ((("PAYIN_CURRENCY", "ETH"), ("PAYIN_METHOD", "Ethereum")),
             "Unsupported Bitcoin sale currency/network combination"),
            ((("PAYIN_METHOD", "Liquid Network"),), "Unsupported Bitcoin sale currency/network combination"),
            ((("PAYOUT_CURRENCY", "USD"),), "Sell Bitcoin must credit the CAD balance"),
            ((("PAYOUT_METHOD", "Interac e-Transfer (CAD)"),), "Sell Bitcoin must credit the CAD balance"),
            ((("PAYIN_AMOUNT", "0.000000001"),), "BTC/LBTC quantities cannot exceed eight decimal places"),
            ((("PAYIN_AMOUNT", "0"),), "Completed order amounts must be positive"),
            ((("PAYOUT_AMOUNT", "0"),), "Completed order amounts must be positive"),
            ((("ORDER_TYPE", "Withdraw Bitcoin"),), "Unsupported Bull order type at row 4: Withdraw Bitcoin"),
        ]
        for changes, message in cases:
            raw = sell_row(*changes)
            with self.subTest(message=message, changes=changes):
                with self.assertRaisesRegex(ValueError, "^" + message.replace("(", r"\(").replace(")", r"\)") + "$"):
                    parse_bull(raw, "synthetic-bull", allow_sales=True)
                with self.assertRaisesRegex(ValueError, message.replace("(", r"\(").replace(")", r"\)")):
                    BullBitcoinOrdersV2().normalize(raw, export_version=BULL_FORMAT_V2, context=CONTEXT)

    def test_ac_05_the_old_adapter_refuses_any_sell_row(self):
        """AC-PLG-105-05: the shipped adapter never passes the opt-in."""
        with self.assertRaisesRegex(ValueError, "Unsupported Bull order type at row 4: Sell Bitcoin"):
            BullBitcoinOrders().normalize(WITH_SALES, export_version=BULL_FORMAT, context=CONTEXT)


class V2AdapterTests(unittest.TestCase):
    def batch(self, raw=WITH_SALES):
        return BullBitcoinOrdersV2().normalize(raw, export_version=BULL_FORMAT_V2, context=CONTEXT)

    def test_ac_01_sales_become_sale_records_with_a_negative_crypto_and_positive_cad_leg(self):
        """AC-PLG-105-01"""
        batch = self.batch()
        self.assertEqual([KEYS[name] for name in ("SYN-BUY-LBTC", "SYN-SELL-LBTC", "SYN-SELL-BTC", "SYN-BUY-BTC")],
                         [record.key.source_id for record in batch.records])
        sales = [record for record in batch.records if record.type == "sale"]
        self.assertEqual(2, len(sales))
        expected = {KEYS["SYN-SELL-LBTC"]: ("LBTC", "liquid", Decimal("-0.001"), Decimal("110")),
                    KEYS["SYN-SELL-BTC"]: ("BTC", "bitcoin", Decimal("-0.0015"), Decimal("165"))}
        for record in sales:
            symbol, network, sold, proceeds = expected[record.key.source_id]
            crypto_leg, cad_leg = record.legs
            self.assertEqual("completed", record.status)
            self.assertEqual((CRYPTO, symbol, network, sold),
                             (crypto_leg.account, crypto_leg.asset.symbol, crypto_leg.asset.network, crypto_leg.quantity))
            self.assertEqual((CAD, "CAD", "cash", proceeds),
                             (cad_leg.account, cad_leg.asset.symbol, cad_leg.asset.kind, cad_leg.quantity))
            self.assertIsNone(record.acquisition_cost)
            self.assertIsNone(record.acquisition_cost_cad)
            self.assertIsNone(record.fees)
            self.assertEqual("crypto", record.lifecycle.payin.asset.kind)
            self.assertEqual("Sell Bitcoin", record.lifecycle.source_type)

    def test_ac_01_purchases_equal_the_old_adapters_records(self):
        """AC-PLG-105-01"""
        buys = without_sales(WITH_SALES)
        old = BullBitcoinOrders().normalize(buys, export_version=BULL_FORMAT, context=CONTEXT)
        new = self.batch(buys)
        self.assertEqual(old.records, new.records)
        with_sales = [record for record in self.batch().records if record.type == "purchase"]
        self.assertEqual(list(old.records), with_sales)

    def test_ac_01_coverage_membership_and_diagnostics_claim_no_wallet_or_cash_balance(self):
        """AC-PLG-105-01, AC-PLG-105-06: a sale is one more crypto row, nothing is inferred."""
        batch = self.batch()
        self.assertEqual("unknown", batch.membership.status)
        self.assertEqual([("crypto_transactions", CRYPTO, "partial")],
                         [(item.kind, item.account, item.status) for item in batch.coverage])
        self.assertEqual(["wallet_balance_unverified", "wallet_fees_unknown", "observed_order_rows"],
                         [item.code for item in batch.evidence.diagnostics])
        self.assertEqual((("rows", "4"), ("duplicates", "0")), batch.evidence.diagnostics[2].parameters)
        self.assertEqual((), batch.snapshots)

    def test_ac_02_pending_and_cancelled_sales_keep_their_status(self):
        """AC-PLG-105-02"""
        batch = self.batch(LIFECYCLE)
        self.assertEqual([KEYS["SYN-SELL-PEND"], KEYS["SYN-SELL-CANC"]],
                         [record.key.source_id for record in batch.records])
        pending, cancelled = batch.records
        self.assertEqual(("sale", "pending", Decimal("-0.002"), Decimal("220")),
                         (pending.type, pending.status, pending.legs[0].quantity, pending.legs[1].quantity))
        self.assertEqual(("sale", "cancelled", Decimal("-0.0025"), Decimal("275")),
                         (cancelled.type, cancelled.status, cancelled.legs[0].quantity, cancelled.legs[1].quantity))
        self.assertIsNone(pending.lifecycle.completed_at)

    def test_ac_03_the_shipped_adapter_output_is_unchanged(self):
        """AC-PLG-105-03: the frozen canonical bytes and hashes of today's adapter."""
        batch = BullBitcoinOrders().normalize(BULL_RAW, export_version=BULL_FORMAT, context=OLD_CONTEXT)
        canonical = v2.canonical_json(batch).encode()
        self.assertEqual(BULL_ARCHIVE, canonical)
        self.assertEqual(BULL_ARCHIVE_SHA256, hashlib.sha256(canonical).hexdigest())
        self.assertEqual("33d40942af5bd04d4fa8d201bd3261f0baca9e397875a0a1d5702d3cc096350a",
                         dict(batch.evidence.mappings)["legacy_semantic_hash"])
        self.assertEqual(BULL_FORMAT, batch.export_version)
        self.assertEqual(("bullbitcoin-orders-utc-v1",), batch.adapter.export_versions)

    def test_ac_03_the_v2_adapter_matches_the_old_one_on_files_without_sells(self):
        """AC-PLG-105-03: only the adapter and export versions differ."""
        for raw, context in ((BULL_RAW, OLD_CONTEXT), (fixture("bull-orders.csv"), CONTEXT),
                             (without_sales(WITH_SALES), CONTEXT)):
            old = BullBitcoinOrders().normalize(raw, export_version=BULL_FORMAT, context=context)
            new = BullBitcoinOrdersV2().normalize(raw, export_version=BULL_FORMAT_V2, context=context)
            self.assertEqual(replace(new, adapter=old.adapter, export_version=old.export_version), old)
            self.assertEqual((BULL_FORMAT_V2,), new.adapter.export_versions)
            self.assertEqual("0.1.0", new.adapter.adapter_version)
            self.assertEqual(BULL_FORMAT_V2, new.export_version)

    def test_ac_03_the_shipped_pipeline_output_for_the_example_file_is_unchanged(self):
        """AC-PLG-105-03, AC-PLG-105-08: the shipped pipeline keeps the v1 adapter and format."""
        receipt, batches = _plan((fixture("bull-orders.csv"),), (CONTEXT,), DEFAULT_CONFIG, {},
                                 registry=build_registry(builtins=registrations()), environment="a" * 64)
        archive = json.loads(batches[0])
        self.assertEqual(BULL_FORMAT, archive["export_version"])
        self.assertEqual(["bullbitcoin-orders-utc-v1"], archive["adapter"]["export_versions"])

    def test_ac_03_the_v2_adapter_only_detects_its_own_format(self):
        """AC-PLG-105-03"""
        self.assertEqual(BULL_FORMAT, BullBitcoinOrders().detect(WITH_SALES).export_version)
        self.assertEqual(BULL_FORMAT_V2, BullBitcoinOrdersV2().detect(WITH_SALES).export_version)
        with self.assertRaises(ValueError):
            BullBitcoinOrdersV2().normalize(WITH_SALES, export_version=BULL_FORMAT, context=CONTEXT)


class RegistrationTests(unittest.TestCase):
    @staticmethod
    def listing(source):
        return [(r.adapter.info.adapter_id, r.adapter.info.adapter_version, r.adapter.info.export_versions)
                for r in source()]

    def test_ac_08_the_import_catalog_selects_the_new_adapter_and_format(self):
        """AC-PLG-105-08"""
        self.assertEqual([("wealthsimple.holdings", "0.1.0", ("wealthsimple-holdings-footer-v1",)),
                          ("bullbitcoin.orders", "0.1.0", ("bullbitcoin-orders-utc-v2",))],
                         self.listing(import_registrations))
        self.assertIs(BullBitcoinOrdersV2, type(import_registrations()[1].adapter))

    def test_ac_08_the_shipped_registrations_keep_the_old_adapter_and_format(self):
        """AC-PLG-105-08"""
        self.assertEqual([("wealthsimple.holdings", "0.1.0", ("wealthsimple-holdings-footer-v1",)),
                          ("bullbitcoin.orders", "0.1.0", ("bullbitcoin-orders-utc-v1",))],
                         self.listing(registrations))
        self.assertIs(BullBitcoinOrders, type(registrations()[1].adapter))

    def test_ac_08_import_descriptors_name_the_v2_format_and_builtin_descriptors_the_v1(self):
        """AC-PLG-105-08"""
        arguments = dict(package_distribution="kurafolio", package_version="0.1.0", artifact_sha256="1" * 64,
                         execution_image_digest="2" * 64)
        imported = import_descriptors(entry_point_target="kurafolio.source_builtin:import_registrations", **arguments)
        shipped = builtin_descriptors(entry_point_target="kurafolio.source_builtin:registrations", **arguments)
        bull = next(d for d in imported if d.provider_id == "bullbitcoin")
        self.assertEqual(("bullbitcoin-orders-utc-v2",), bull.format_versions)
        self.assertEqual(("bullbitcoin-orders-utc-v1",),
                         next(d for d in shipped if d.provider_id == "bullbitcoin").format_versions)
        same = dict(entry_point_target="x:y", **arguments)
        self.assertEqual(next(d for d in builtin_descriptors(**same) if d.provider_id == "wealthsimple"),
                         next(d for d in import_descriptors(**same) if d.provider_id == "wealthsimple"))


if __name__ == "__main__":
    unittest.main()
