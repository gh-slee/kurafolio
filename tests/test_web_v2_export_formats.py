"""Pinned-calculation export rendering tests moved from test_source_report.py by ENG-132."""
from decimal import Decimal as D
import importlib.util
from pathlib import Path
import tempfile
import unittest
import zipfile


@unittest.skipUnless(importlib.util.find_spec("fastapi") and importlib.util.find_spec("pydantic"),
                     "Optional Web dependencies required")
class PinnedAnalysisExportTests(unittest.TestCase):
    def setUp(self):
        from tests import test_web_v2_exports as exports_fixture
        self.fx = exports_fixture
        self.temp = tempfile.TemporaryDirectory(prefix="source-export-test-")
        self.project = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def documents(self):
        with self.fx.analysis_harness() as harness:
            _, _, documents = self.fx.pinned_documents(harness, "CAD")
        return documents

    def book(self, documents, locale="en-CA"):
        from kurafolio.analysis_export.book import build_book
        from kurafolio.i18n import presentation_context
        with presentation_context(locale):
            return build_book(documents)

    def test_ac_02_all_four_formats_show_the_pinned_s1_figures(self):
        """AC-RPT-013A-02: newer prices cannot reach any exported format."""
        from pypdf import PdfReader
        from kurafolio.analysis_export.render import render_export
        with self.fx.analysis_harness() as harness:
            identifiers = set()
            for scope in ("securities", "crypto", "total"):
                identifiers.add(harness.service.read(harness.principal, scope, "CAD")["calculation_id"])
            self.assertEqual(len(identifiers), 1)
            s1_id = identifiers.pop()
            harness.references.current = self.fx.snapshot_s2()
            later = harness.service.read(harness.principal, "total", "CAD")
            self.assertNotEqual(later["calculation_id"], s1_id)
            s2_documents = harness.service.pinned_documents(
                harness.principal, harness.service.pin(harness.principal, later["calculation_id"]))
            self.assertEqual(s2_documents["total"]["value"]["complete_total"], "5140.0000")
            pin = harness.service.pin(harness.principal, s1_id)
            self.assertIsNotNone(pin)
            documents = harness.service.pinned_documents(harness.principal, pin)
        rendered = {}
        for fmt in ("markdown", "pdf", "xlsx", "ods"):
            rendered[fmt] = render_export(documents, fmt, "en-CA", self.project / fmt)
        markdown = (self.project / "markdown" / rendered["markdown"].name).read_text(encoding="utf-8")
        pdf_path = self.project / "pdf" / rendered["pdf"].name
        pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(str(pdf_path)).pages)
        ods_grid, _ = self.fx.parse_ods(self.project / "ods" / rendered["ods"].name)
        xlsx_grid, _ = self.fx.parse_xlsx(self.project / "xlsx" / rendered["xlsx"].name)
        for text in (markdown, pdf_text):
            self.assertIn(s1_id, text)
            self.assertIn("2026-01-15 12:00 UTC", text)
            for value in ("4,720.00", "2,520.00", "2,200.00", "3,920.00", "800.00",
                          "46.61%", "53.39%", "73,333.33", "60,000.00", "1.4"):
                self.assertIn(value, text)
            for forbidden in ("5,140.00", "2,940.00"):
                self.assertNotIn(forbidden, text)
        purchase_rate = documents["crypto"]["crypto"]["purchase_rate"]["rate"]["amount"]
        for grid in (ods_grid, xlsx_grid):
            texts = {value for sheet in grid.values()
                     for kind, value in sheet.values() if kind == "text"}
            self.assertIn(s1_id, texts)
            self.assertIn("2026-01-15 12:00 UTC", texts)
            numbers = {D(value) for sheet in grid.values()
                       for kind, value in sheet.values() if kind == "number"}
            for expected in (D("4720"), D("2520"), D("2200"), D("3920"), D("800"),
                             D("320"), D(purchase_rate)):
                self.assertIn(expected, numbers)
            for forbidden in (D("5140"), D("2940"), D("1220"), D("740")):
                self.assertNotIn(forbidden, numbers)
            for sheet in grid.values():
                for kind, value in sheet.values():
                    if kind == "number":
                        self.assertNotEqual(D(value), D("5140"))
                        self.assertNotEqual(D(value), D("2940"))
                        self.assertNotEqual(D(value), D("1220"))
                        self.assertNotEqual(D(value), D("740"))

    def test_ac_mkt_009c_pinned_export_keeps_its_rates_after_newer_rates_arrive(self):
        """AC-MKT-009C: newer stored/live FX rates cannot reach an export pinned earlier."""
        from dataclasses import replace
        from decimal import Decimal
        from kurafolio.market.contract import FxRate
        from kurafolio.projection.references import ReferenceSnapshot
        with self.fx.analysis_harness() as harness:
            first = harness.service.read(harness.principal, "total", "CAD")
            self.assertIn("1.4", [r["rate"] for r in first["references"]["fx"]])
            pin = harness.service.pin(harness.principal, first["calculation_id"])
            self.assertIsNotNone(pin)
            changed = tuple(
                replace(rate, rate=Decimal("9.99"), effective_date=rate.effective_date.replace(day=14))
                if (rate.base, rate.quote) == ("USD", "CAD") else rate
                for rate in self.fx.snapshot_s1().fx
            )
            harness.references.current = ReferenceSnapshot(
                self.fx.snapshot_s1().valuation_time.replace(day=15), None, changed)
            later = harness.service.read(harness.principal, "total", "CAD")
            self.assertNotEqual(later["calculation_id"], first["calculation_id"])
            self.assertIn("9.99", [r["rate"] for r in later["references"]["fx"]])
            documents = harness.service.pinned_documents(harness.principal, pin)
        book = self.book(documents)
        text = self.fx.render_export(documents, "markdown", "en-CA", self.project / "markdown")
        markdown = (self.project / "markdown" / text.name).read_text(encoding="utf-8")
        self.assertIn("USD / CAD", markdown)
        self.assertIn("1.4", markdown)
        self.assertNotIn("9.99", markdown)

    def test_ac_08_three_locales_all_formats_render_with_intact_cjk(self):
        """AC-RPT-013A-08: pinned source documents render in every locale and format."""
        from kurafolio import i18n
        from kurafolio.analysis_export.ods import verify_export_ods
        from kurafolio.analysis_export.render import render_export
        from kurafolio.analysis_export.xlsx import verify_xlsx
        documents = self.documents()
        self.assertEqual(i18n.validate_catalogs()["locales"], ["en-CA", "zh-TW", "zh-CN"])
        for locale in ("en-CA", "zh-TW", "zh-CN"):
            with self.subTest(locale=locale):
                book = self.book(documents, locale)
                for sheet in book.sheets:
                    self.assertLessEqual(len(sheet.title), 31)
                    self.assertFalse(any(char in "[]:*?\\/" for char in sheet.title))
                for fmt in ("markdown", "pdf", "xlsx", "ods"):
                    rendered = render_export(documents, fmt, locale,
                                             self.project / locale / fmt)
                    path = self.project / locale / fmt / rendered.name
                    self.assertTrue(path.is_file())
                    if fmt == "markdown":
                        path.read_text(encoding="utf-8")
                    elif fmt == "pdf":
                        self.assertIn(b"/FontFile2", rendered.data)
                    elif fmt == "xlsx":
                        verify_xlsx(path)
                        with zipfile.ZipFile(path) as package:
                            shared = package.read("xl/sharedStrings.xml")
                        for sheet in book.sheets:
                            self.assertIn(sheet.title.encode("utf-8"), shared)
                    else:
                        verify_export_ods(path, book)
                        with zipfile.ZipFile(path) as package:
                            content = package.read("content.xml")
                        for sheet in book.sheets:
                            self.assertIn(sheet.title.encode("utf-8"), content)
