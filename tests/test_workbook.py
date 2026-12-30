"""Check ODS formulas and self-contained, non-overlapping PNG chart packaging."""
from decimal import Decimal
from pathlib import Path
import copy
import hashlib
import importlib.util
import json
import math
import os
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch
import zipfile
import zlib
import xml.etree.ElementTree as ET
from test_core import FX, write_holdings, synthetic_rows, row
from kurafolio.core import import_holdings, make_payload
from kurafolio.workbook import (BASELINE_CHART_KEYS, FONT_NAME, FONT_PACKAGE_PATH,
                                   FONT_MEDIA_TYPE, FONT_PATH, FONT_LICENSE_PATH,
                                   NS, tag, build_workbook, verify_workbook)
from kurafolio.validation import validate_formula_caches


class WorkbookTests(unittest.TestCase):
    def setUp(self):
        project = Path(__file__).resolve().parents[1]
        self.temp = tempfile.TemporaryDirectory(prefix="ods-test-")
        self.project = Path(self.temp.name)

    def tearDown(self):
        self.temp.cleanup()

    def payload(self, rows=None):
        source = write_holdings(self.project / "input.csv", rows)
        import_holdings(self.project, source, "baseline", FX)
        return make_payload(self.project)

    def chart_fixture(self, keys=BASELINE_CHART_KEYS, directory="chart-source", seed=1):
        """Make small valid RGB PNGs with distinct contents using only stdlib."""
        paths = {}
        folder = self.project / directory
        folder.mkdir(parents=True, exist_ok=True)
        def chunk(kind, data):
            return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data) & 0xFFFFFFFF)
        for index, key in enumerate(keys):
            width, height = 160, 60 + index * 4
            color = bytes([(seed + index * 25) % 256, 120, 180])
            pixels = (b"\x00" + color * width) * height
            data = b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            data += chunk(b"IDAT", zlib.compress(pixels)) + chunk(b"IEND", b"")
            path = folder / f"{key}.png"
            path.write_bytes(data)
            paths[key] = path
        return paths

    def build(self, rows=None):
        payload = self.payload(rows)
        output = self.project / "portfolio.ods"
        build_workbook(payload, output, chart_images=self.chart_fixture())
        return payload, output

    def test_three_currency_summary_and_all_saved_formulas(self):
        payload, output = self.build()
        self.assertEqual(verify_workbook(output, payload["totals"]["total_cad"])["sheets"], 9)
        result = validate_formula_caches(output)
        self.assertGreater(result["independently_evaluated_formulas"], 100)
        self.assertEqual(result["cache_mismatches"], 0)

    def test_corrupted_formula_cache_is_detected(self):
        _, output = self.build()
        with zipfile.ZipFile(output) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        root = ET.fromstring(files["content.xml"])
        namespace = "urn:oasis:names:tc:opendocument:xmlns:table:1.0"
        office = "urn:oasis:names:tc:opendocument:xmlns:office:1.0"
        cell = next(cell for cell in root.iter(f"{{{namespace}}}table-cell")
                    if cell.get(f"{{{namespace}}}formula") and cell.get(f"{{{office}}}value") is not None)
        cell.set(f"{{{office}}}value", "9999999")
        files["content.xml"] = ET.tostring(root)
        corrupt = self.project / "corrupt.ods"
        with zipfile.ZipFile(corrupt, "w") as archive:
            for name, data in files.items():
                archive.writestr(name, data)
        with self.assertRaises(ValueError):
            validate_formula_caches(corrupt)

    def test_nonpositive_cost_does_not_create_return_ratio(self):
        rows = synthetic_rows()
        rows[0] = row("TFSA", "SYNTH-TFSA", "ETF", "CAD", 10, 12, -10)
        _, output = self.build(rows)
        self.assertEqual(validate_formula_caches(output)["cache_mismatches"], 0)

    def test_cash_only_payload_is_valid(self):
        rows = [row("TFSA", "SYNTH-TFSA", "CAD", "CAD", 100, 1, 100, True)]
        payload, output = self.build(rows)
        self.assertEqual(verify_workbook(output, "100")["total_cad"], "100")
        self.assertEqual(validate_formula_caches(output)["cache_mismatches"], 0)

    def test_embedded_pngs_are_exact_source_bytes_with_manifest_and_no_native_objects(self):
        payload = self.payload()
        images = self.chart_fixture()
        output = self.project / "images.ods"
        metadata = build_workbook(payload, output, images)
        self.assertEqual(metadata["native_charts"], 0)
        self.assertEqual(metadata["embedded_charts"], 8)
        checked = verify_workbook(output)
        self.assertEqual(checked["embedded_images"], 8)
        self.assertEqual(checked["chart_mode"], "embedded_png")
        with zipfile.ZipFile(output) as archive:
            content = ET.fromstring(archive.read("content.xml"))
            manifest = ET.fromstring(archive.read("META-INF/manifest.xml"))
            entries = {entry.get(tag("manifest:full-path")): entry.get(tag("manifest:media-type"))
                       for entry in manifest.findall("manifest:file-entry", NS)}
            self.assertFalse(any(name.startswith("Object ") for name in archive.namelist()))
            self.assertEqual(content.findall(".//draw:object", NS), [])
            references = {node.get(tag("xlink:href")) for node in content.findall(".//draw:image", NS)}
            self.assertEqual(references, {f"Pictures/{key}.png" for key in images})
            for key, path in images.items():
                packaged = f"Pictures/{key}.png"
                self.assertEqual(archive.read(packaged), path.read_bytes())
                self.assertEqual(entries[packaged], "image/png")
                self.assertEqual(checked["chart_hashes"][key], hashlib.sha256(path.read_bytes()).hexdigest())
            self.assertGreater(len([node for node in content.findall(".//table:table-cell", NS)
                                    if node.get(tag("table:style-name")) == "heatmap"]), 0)

    def test_chart_frames_preserve_aspect_ratio_and_reserved_rows_do_not_overlap(self):
        _, output = self.build()
        with zipfile.ZipFile(output) as archive:
            root = ET.fromstring(archive.read("content.xml"))
            chart_sheet = next(node for node in root.findall(".//table:table", NS)
                               if node.get(tag("table:name")) == "圖表分析")
            rows = chart_sheet.findall("table:table-row", NS)
            previous_bottom = 0
            count = 0
            for row_index, row_node in enumerate(rows, 1):
                for frame in row_node.findall(".//draw:frame", NS):
                    count += 1
                    self.assertGreater(row_index, previous_bottom + 1)
                    width = Decimal(frame.get(tag("svg:width"))[:-2])
                    height = Decimal(frame.get(tag("svg:height"))[:-2])
                    image_path = frame.find("draw:image", NS).get(tag("xlink:href"))
                    pixel_width, pixel_height = struct.unpack(">II", archive.read(image_path)[16:24])
                    self.assertLess(abs(height / width - Decimal(pixel_height) / pixel_width), Decimal("0.00001"))
                    whole_rows = int(height // Decimal("0.65"))
                    self.assertEqual(frame.get(tag("table:end-cell-address")), f"'圖表分析'.L{row_index + whole_rows}")
                    self.assertEqual(Decimal(frame.get(tag("table:end-y"))[:-2]), height - whole_rows * Decimal("0.65"))
                    previous_bottom = row_index + math.ceil(height / Decimal("0.65"))
                    self.assertLessEqual(previous_bottom, len(rows))
                    for reserved in rows[row_index:previous_bottom]:
                        self.assertEqual(reserved.findall(".//draw:frame", NS), [])
                        self.assertEqual(reserved.findall(".//text:p", NS), [])
            self.assertEqual(count, 8)

    def test_future_history_chart_is_embedded_and_required_for_multiple_dates(self):
        payload = self.payload()
        later = copy.deepcopy(payload["history"][0])
        later["as_of"] = "2026-11-09T22:28:00-05:00"
        payload["history"].append(later)
        output = self.project / "history.ods"
        with self.assertRaisesRegex(ValueError, "09_historical_values"):
            build_workbook(payload, output, self.chart_fixture())
        self.assertFalse(output.exists())
        images = self.chart_fixture((*BASELINE_CHART_KEYS, "09_historical_values"))
        build_workbook(payload, output, images)
        self.assertEqual(verify_workbook(output)["embedded_images"], 9)
        self.assertEqual(validate_formula_caches(output)["cache_mismatches"], 0)

    def test_missing_or_invalid_chart_asset_fails_before_writing_output(self):
        payload = self.payload()
        output = self.project / "invalid.ods"
        images = self.chart_fixture()
        with self.assertRaisesRegex(ValueError, "Missing report chart images"):
            build_workbook(payload, output, {key: value for key, value in images.items() if key != BASELINE_CHART_KEYS[0]})
        self.assertFalse(output.exists())
        image = images[BASELINE_CHART_KEYS[0]]
        image.write_bytes(image.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, "Invalid report chart image"):
            build_workbook(payload, output, images)
        self.assertFalse(output.exists())

    def test_default_api_regenerates_charts_on_every_build(self):
        payload = self.payload()
        first = self.chart_fixture(directory="first", seed=1)
        second = self.chart_fixture(directory="second", seed=2)
        output = self.project / "automatic.ods"
        with patch("kurafolio.reporting._font_path", return_value=self.project / "font.ttf"), \
             patch("kurafolio.reporting._charts", side_effect=[first, second]) as renderer:
            build_workbook(payload, output)
            first_hash = verify_workbook(output)["chart_hashes"][BASELINE_CHART_KEYS[0]]
            build_workbook(payload, output)
            second_hash = verify_workbook(output)["chart_hashes"][BASELINE_CHART_KEYS[0]]
            self.assertEqual(renderer.call_count, 2)
            self.assertNotEqual(first_hash, second_hash)
            self.assertEqual(renderer.call_args.args, (payload, output.parent / "charts", self.project / "font.ttf"))

    def test_broken_image_reference_and_manifest_are_detected(self):
        _, output = self.build()
        with zipfile.ZipFile(output) as archive:
            files = {name: archive.read(name) for name in archive.namelist()}
        for failure in ["image", "manifest"]:
            changed = dict(files)
            if failure == "image":
                changed.pop(f"Pictures/{BASELINE_CHART_KEYS[0]}.png")
            else:
                manifest = ET.fromstring(changed["META-INF/manifest.xml"])
                entry = next(item for item in manifest.findall("manifest:file-entry", NS)
                             if item.get(tag("manifest:full-path")) == f"Pictures/{BASELINE_CHART_KEYS[0]}.png")
                entry.set(tag("manifest:media-type"), "text/xml")
                changed["META-INF/manifest.xml"] = ET.tostring(manifest)
            corrupted = self.project / f"bad-{failure}.ods"
            with zipfile.ZipFile(corrupted, "w") as archive:
                archive.writestr("mimetype", changed.pop("mimetype"), compress_type=zipfile.ZIP_STORED)
                for name, data in changed.items():
                    archive.writestr(name, data)
            with self.assertRaisesRegex(ValueError, "Missing embedded chart image"):
                verify_workbook(corrupted)

    def test_font_asset_license_references_and_asian_styles_are_self_contained(self):
        _, output = self.build()
        with zipfile.ZipFile(output) as archive:
            self.assertEqual(archive.read(FONT_PACKAGE_PATH), FONT_PATH.read_bytes())
            self.assertEqual(archive.read("Fonts/OFL.txt"), FONT_LICENSE_PATH.read_bytes())
            manifest = ET.fromstring(archive.read("META-INF/manifest.xml"))
            entries = {entry.get(tag("manifest:full-path")): entry.get(tag("manifest:media-type"))
                       for entry in manifest.findall("manifest:file-entry", NS)}
            self.assertEqual(entries[FONT_PACKAGE_PATH], FONT_MEDIA_TYPE)
            self.assertEqual(entries["Fonts/OFL.txt"], "text/plain")
            for name in ["content.xml", "styles.xml"]:
                root = ET.fromstring(archive.read(name))
                faces = root.findall("office:font-face-decls/style:font-face", NS)
                face = next(node for node in faces if node.get(tag("style:name")) == FONT_NAME)
                uri = face.find("svg:font-face-src/svg:font-face-uri", NS)
                self.assertEqual(uri.get(tag("xlink:href")), FONT_PACKAGE_PATH)
                self.assertEqual(uri.get(tag("xlink:type")), "simple")
                self.assertEqual(uri.find("svg:font-face-format", NS).get(tag("svg:string")), "truetype")
                for properties in root.findall(".//style:text-properties", NS):
                    self.assertEqual(properties.get(tag("style:font-name")), FONT_NAME)
                    self.assertEqual(properties.get(tag("style:font-name-asian")), FONT_NAME)
                    self.assertEqual(properties.get(tag("style:font-size-asian")), properties.get(tag("fo:font-size")))
                    self.assertEqual(properties.get(tag("style:language-asian")), "zh")
                    self.assertEqual(properties.get(tag("style:country-asian")), "TW")
        checked = verify_workbook(output)
        self.assertEqual(checked["embedded_font"], FONT_NAME)
        self.assertEqual(checked["font_sha256"], hashlib.sha256(FONT_PATH.read_bytes()).hexdigest())

    def test_missing_font_fails_before_writing_report(self):
        payload = self.payload()
        output = self.project / "missing-font.ods"
        with patch("kurafolio.workbook.FONT_PATH", self.project / "missing.ttf"):
            with self.assertRaisesRegex(ValueError, "Missing bundled document font"):
                build_workbook(payload, output, self.chart_fixture())
        self.assertFalse(output.exists())

    def test_removed_embedded_font_is_detected(self):
        _, output = self.build()
        with zipfile.ZipFile(output) as archive:
            files = {name: archive.read(name) for name in archive.namelist() if name != FONT_PACKAGE_PATH}
        corrupted = self.project / "missing-font-package.ods"
        with zipfile.ZipFile(corrupted, "w") as archive:
            archive.writestr("mimetype", files.pop("mimetype"), compress_type=zipfile.ZIP_STORED)
            for name, data in files.items():
                archive.writestr(name, data)
        with self.assertRaisesRegex(ValueError, "Missing embedded document font"):
            verify_workbook(corrupted)


@unittest.skipUnless(importlib.util.find_spec("fastapi") and importlib.util.find_spec("pydantic"),
                     "Optional Web dependencies required")
class PinnedExportWorkbookTests(unittest.TestCase):
    def setUp(self):
        from tests import test_web_v2_exports as exports_fixture
        self.fx = exports_fixture
        self.temp = tempfile.TemporaryDirectory(prefix="export-workbook-test-")
        self.project = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def documents(self, currency="CAD", *, state=None):
        from kurafolio.web_v2.analysis import AnalysisService
        context = (self.fx.analysis_harness(state=state) if state is not None
                   else self.fx.analysis_harness())
        with context as harness:
            _, _, documents = self.fx.pinned_documents(harness, currency)
        return documents

    def book(self, documents, locale="en-CA"):
        from kurafolio.analysis_export.book import build_book
        from kurafolio.i18n import presentation_context
        with presentation_context(locale):
            return build_book(documents)

    def test_ac_03_ods_and_xlsx_hold_the_same_sheets_values_and_formulas(self):
        """AC-RPT-013A-03: parsed ODS and XLSX grids and formulas are equal."""
        from kurafolio.analysis_export.render import render_export
        for currency in ("CAD", "USD"):
            with self.subTest(currency=currency):
                documents = self.documents(currency)
                ods = render_export(documents, "ods", "en-CA", self.project / currency / "ods")
                xlsx = render_export(documents, "xlsx", "en-CA", self.project / currency / "xlsx")
                ods_grid, ods_formulas = self.fx.parse_ods(self.project / currency / "ods" / ods.name)
                xlsx_grid, xlsx_formulas = self.fx.parse_xlsx(
                    self.project / currency / "xlsx" / xlsx.name)
                self.assertEqual(list(ods_grid), list(xlsx_grid))
                self.assertEqual(list(ods_grid), [sheet.title for sheet in self.book(documents).sheets])
                self.assertTrue(self.fx.grids_equal(ods_grid, xlsx_grid))
                self.assertEqual(ods_formulas, xlsx_formulas)
                number_strings = {value for sheet in xlsx_grid.values()
                                  for kind, value in sheet.values() if kind == "number"}
                expected_string = documents["total"]["value"]["known_subtotal"]
                self.assertIn(expected_string, number_strings)
                self.assertEqual(Decimal(expected_string),
                                 Decimal(documents["total"]["value"]["known_subtotal"]))
        documents = self.documents("CAD")
        ods = render_export(documents, "ods", "en-CA", self.project / "cad-check" / "ods")
        xlsx = render_export(documents, "xlsx", "en-CA", self.project / "cad-check" / "xlsx")
        ods_grid, ods_formulas = self.fx.parse_ods(self.project / "cad-check" / "ods" / ods.name)
        xlsx_grid, xlsx_formulas = self.fx.parse_xlsx(self.project / "cad-check" / "xlsx" / xlsx.name)
        self.assertEqual(ods_formulas, xlsx_formulas)
        formulas = ods_formulas["Securities"]
        subtotal_position, formula = next(
            ((position, text) for position, text in formulas.items()
             if Decimal(ods_grid["Securities"][position][1]) == Decimal("2200")), (None, None))
        self.assertIsNotNone(subtotal_position)
        self.assertTrue(formula.startswith("SUM(") and formula.endswith(")"))
        first_ref, last_ref = formula[4:-1].split(":")
        first_column = first_ref.rstrip("0123456789")
        last_column = last_ref.rstrip("0123456789")
        self.assertEqual(first_column, last_column)
        first_row = int(first_ref[len(first_column):])
        last_row = int(last_ref[len(last_column):])
        values = [Decimal(ods_grid["Securities"][(row, 7)][1])
                  for row in range(first_row, last_row + 1)]
        self.assertEqual(values, [Decimal("1400"), Decimal("800")])
        self.assertEqual(Decimal(xlsx_grid["Securities"][subtotal_position][1]), Decimal("2200"))
        self.assertEqual(xlsx_formulas["Securities"][subtotal_position], formula)
        from kurafolio.analysis_export.book import column_widths
        from kurafolio.i18n import presentation_context, tr
        book = self.book(documents)
        notes_sheet = next(sheet for sheet in book.sheets if sheet.key == "notes")
        references = next(table for table in notes_sheet.tables if table.key == "references")
        self.assertEqual(references.rows[0][1].style, "money")
        self.assertTrue(all(row[1].style == "text" for row in references.rows[1:]))
        self.assertEqual([row[0].value for row in references.rows[1:]], ["USD / CAD"])
        self.assertEqual(references.rows[1][1].value, "1.4")
        crypto_sheet = next(sheet for sheet in book.sheets if sheet.key == "crypto")
        detail = next(table for table in crypto_sheet.tables if table.key == "crypto_detail")
        with presentation_context("en-CA"):
            purchase_label = tr("v2_export.field.purchase_rate")
        purchase_rate = next(row for row in detail.rows if row[0].value == purchase_label)
        self.assertEqual(purchase_rate[1].style, "money")
        with zipfile.ZipFile(self.project / "cad-check" / "ods" / ods.name) as package:
            content = ET.fromstring(package.read("content.xml"))
        column_styles = {}
        for node in content.findall(".//style:style", NS):
            if node.get(tag("style:family")) == "table-column":
                props = node.find("style:table-column-properties", NS)
                if props is not None:
                    column_styles[node.get(tag("style:name"))] = props.get(tag("style:column-width"))
        first_table = content.findall(".//table:table", NS)[0]
        first_column = first_table.findall("table:table-column", NS)[0]
        ods_width = column_styles[first_column.get(tag("table:style-name"))]
        chars = column_widths(book.sheets[0])[1]
        expected_width = f"{(Decimal(str(chars)) * Decimal('0.2')).quantize(Decimal('0.01')):.2f}cm"
        self.assertEqual(ods_width, expected_width)

    def test_ac_07_formula_prefixes_and_control_characters_are_escaped(self):
        """AC-RPT-013A-07: spreadsheet text is neutralized while numbers stay numbers."""
        from dataclasses import replace
        from kurafolio.analysis_export.book import build_book
        from kurafolio.analysis_export.render import render_export
        from kurafolio.i18n import presentation_context
        from tests import test_projection_positions as projection
        base = self.fx.base
        accounts = [
            replace(projection.BROKER, id=base.id_(401),
                    label='=HYPERLINK("http://example.invalid")'),
            replace(projection.BROKER, id=base.id_(402), label='-1+2'),
            replace(projection.BROKER, id=base.id_(403), label=' @SUM(1)'),
            replace(projection.BROKER, id=base.id_(404), label='ctrl\x01label'),
            replace(projection.BROKER, id=base.id_(405), label=r'Bad $\frac$ acct'),
        ]
        instruments = [
            replace(projection.A, id=base.id_(411), ticker='+DEMO'),
            replace(projection.B, id=base.id_(412), ticker='DEMO2'),
            replace(projection.B, id=base.id_(413), ticker='DEMO3'),
            replace(projection.B, id=base.id_(414), ticker='DEMO4'),
            replace(projection.B, id=base.id_(415), ticker='DEMO5'),
        ]
        holdings = []
        for index, (account, instrument) in enumerate(zip(accounts, instruments), 1):
            position = projection.position(
                f"bad-{index}", instrument=instrument, account=account,
                value="500" if index == 1 else "800",
                cost="800" if index == 1 else "600",
                currency="USD" if index == 1 else "CAD")
            holdings.append(projection.head((position,), account))
        state = replace(projection.state((), tuple(holdings)),
                        tenant_id=base.id_(201), portfolio_id=base.id_(202))
        documents = self.documents("CAD", state=state)
        ods = render_export(documents, "ods", "en-CA", self.project / "bad" / "ods")
        xlsx = render_export(documents, "xlsx", "en-CA", self.project / "bad" / "xlsx")
        pdf = render_export(documents, "pdf", "en-CA", self.project / "bad" / "pdf")
        self.assertTrue((self.project / "bad" / "pdf" / pdf.name).is_file())
        ods_grid, ods_formulas = self.fx.parse_ods(self.project / "bad" / "ods" / ods.name)
        xlsx_grid, xlsx_formulas = self.fx.parse_xlsx(self.project / "bad" / "xlsx" / xlsx.name)
        from kurafolio.analysis_export.ods import verify_export_ods
        from kurafolio.analysis_export.xlsx import verify_xlsx
        book = self.book(documents)
        verify_export_ods(self.project / "bad" / "ods" / ods.name, book)
        verify_xlsx(self.project / "bad" / "xlsx" / xlsx.name)
        expected = {
            "'=HYPERLINK(\"http://example.invalid\")",
            "'-1+2",
            "' @SUM(1)",
            "ctrl\ufffdlabel",
            "'+DEMO",
            r"Bad $\frac$ acct",
        }
        for grid in (ods_grid, xlsx_grid):
            texts = {value for sheet in grid.values()
                     for kind, value in sheet.values() if kind == "text"}
            self.assertTrue(expected <= texts, expected - texts)
            self.assertNotIn('=HYPERLINK("http://example.invalid")', texts)
            self.assertNotIn("-1+2", texts)
            self.assertNotIn(" @SUM(1)", texts)
            self.assertNotIn("+DEMO", texts)
            negative_numbers = [value for sheet in grid.values()
                                for kind, value in sheet.values()
                                if kind == "number" and Decimal(value) < 0]
            self.assertTrue(negative_numbers)
        expected_formulas = {}
        with presentation_context("en-CA"):
            book = build_book(documents)
        chart_labels = {label for chart in book.charts for label in chart.labels}
        self.assertIn('=HYPERLINK("http://example.invalid")', chart_labels)
        self.assertIn("-1+2", chart_labels)
        self.assertIn(" @SUM(1)", chart_labels)
        self.assertIn("ctrl\x01label", chart_labels)
        self.assertIn(r"Bad $\frac$ acct", chart_labels)
        self.assertNotIn("'=HYPERLINK(\"http://example.invalid\")", chart_labels)
        self.assertNotIn("ctrl\ufffdlabel", chart_labels)
        from pypdf import PdfReader
        pdf_text = "\n".join(page.extract_text() or "" for page in PdfReader(
            str(self.project / "bad" / "pdf" / pdf.name)).pages)
        self.assertIn("Bad $\\frac$ acct", pdf_text)
        for sheet in book.sheets:
            formulas = {}
            for (row, column), cell in sheet.cells().items():
                if cell.formula is not None:
                    letter = chr(64 + cell.formula.column)
                    formulas[(row, column)] = (
                        f"SUM({letter}{cell.formula.first_row}:{letter}{cell.formula.last_row})")
            if formulas:
                expected_formulas[sheet.title] = formulas
        flattened = {sheet: {key: value for key, value in sheet_formulas.items()}
                     for sheet, sheet_formulas in ods_formulas.items() if sheet_formulas}
        self.assertEqual(flattened, expected_formulas)
        self.assertEqual({sheet: {key: value for key, value in sheet_formulas.items()}
                          for sheet, sheet_formulas in xlsx_formulas.items() if sheet_formulas},
                         expected_formulas)
        for sheet_formulas in ods_formulas.values():
            for formula in sheet_formulas.values():
                self.assertTrue(formula.startswith("SUM("))

    def test_ac_04_verify_xlsx_detects_structural_negatives(self):
        """AC-RPT-013A-04: verify_xlsx accepts the good file and rejects each corruption."""
        from kurafolio.analysis_export.render import render_export
        from kurafolio.analysis_export.xlsx import verify_xlsx
        documents = self.documents("CAD")
        before_namespaces = dict(ET._namespace_map)
        xlsx = render_export(documents, "xlsx", "en-CA", self.project / "xlsx-good")
        self.assertEqual(dict(ET._namespace_map), before_namespaces)
        good = self.project / "xlsx-good" / xlsx.name
        self.assertGreater(verify_xlsx(good)["sheets"], 0)
        with zipfile.ZipFile(good) as package:
            workbook_bytes = package.read("xl/workbook.xml")
        self.assertIn(b'xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main"',
                      workbook_bytes)
        self.assertIn(b'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships"',
                      workbook_bytes)
        with zipfile.ZipFile(good) as package:
            original = {name: package.read(name) for name in package.namelist()}

        def write(name, parts):
            target = self.project / f"xlsx-{name}.xlsx"
            with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as package:
                for part, data in parts.items():
                    package.writestr(part, data)
            return target

        missing_type = dict(original)
        missing_type["xl/unlisted.bin"] = b"unlisted"
        with self.assertRaises(ValueError):
            verify_xlsx(write("missing-type", missing_type))

        dangling = dict(original)
        rels = ET.fromstring(dangling["xl/_rels/workbook.xml.rels"])
        rel = next(node for node in rels if node.get("Target", "").startswith("worksheets/"))
        rel.set("Target", "worksheets/missing.xml")
        dangling["xl/_rels/workbook.xml.rels"] = ET.tostring(rels)
        with self.assertRaises(ValueError):
            verify_xlsx(write("dangling", dangling))

        shared = ET.fromstring(original["xl/sharedStrings.xml"])
        bad_index = str(len(shared.findall(
            "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}si")) + 5)
        out_of_range = dict(original)
        out_of_range["xl/worksheets/sheet1.xml"] = self.fx_replaced_first_string(
            original["xl/worksheets/sheet1.xml"].decode("utf-8"), bad_index)
        with self.assertRaises(ValueError):
            verify_xlsx(write("shared-index", out_of_range))

        malformed = dict(original)
        malformed["xl/worksheets/sheet1.xml"] = b"<worksheet><broken"
        with self.assertRaises(ValueError):
            verify_xlsx(write("malformed", malformed))

    @staticmethod
    def fx_replaced_first_string(sheet_xml, bad_index):
        import re
        return re.sub(r'(<c[^>]*t="s"[^>]*><v>)[0-9]+(</v></c>)',
                      lambda match: match.group(1) + bad_index + match.group(2),
                      sheet_xml, count=1).encode("utf-8")

    def test_ac_05_clean_subprocess_renders_ods_and_pdf_without_libreoffice(self):
        """AC-RPT-013A-05: ODS charts/formulas and PDF pagination render with no office app."""
        from pypdf import PdfReader
        from kurafolio.analysis_export.ods import verify_export_ods
        from kurafolio.analysis_export.render import render_export
        documents = self.documents("CAD")
        payload = self.project / "documents.json"
        payload.write_text(json.dumps(documents), encoding="utf-8")
        output = self.project / "subprocess"
        home = self.project / "home"
        home.mkdir()
        script = (
            "import json, sys\n"
            "from pathlib import Path\n"
            "from kurafolio.analysis_export.render import render_export\n"
            "documents=json.loads(Path(sys.argv[1]).read_text(encoding='utf-8'))\n"
            "out=Path(sys.argv[2]); out.mkdir(parents=True, exist_ok=True)\n"
            "ods=render_export(documents, 'ods', 'en-CA', out)\n"
            "pdf=render_export(documents, 'pdf', 'en-CA', out)\n"
            "print(json.dumps({'ods':ods.name, 'pdf':pdf.name}))\n"
        )
        project_root = Path(__file__).resolve().parents[1]
        env = {"PATH": str(Path(sys.executable).parent), "HOME": str(home),
               "PYTHONPATH": str(project_root / "src")}
        result = subprocess.run([sys.executable, "-c", script, str(payload), str(output)],
                                cwd=self.project, env=env, check=True, capture_output=True, text=True)
        names = json.loads(result.stdout.strip().splitlines()[-1])
        ods_path, pdf_path = output / names["ods"], output / names["pdf"]
        book = self.book(documents)
        verify_export_ods(ods_path, book)
        with zipfile.ZipFile(ods_path) as package:
            content = ET.fromstring(package.read("content.xml"))
        tables = content.findall(".//table:table", NS)
        charts_title = next(sheet.title for sheet in book.sheets if sheet.key == "charts")
        charts_table = next(table for table in tables
                            if table.attrib[tag("table:name")] == charts_title)
        self.assertEqual(len(charts_table.findall(".//draw:frame", NS)), 2)
        self.assertEqual(len(charts_table.findall(".//draw:image", NS)), 2)
        import re
        column_style_widths = {}
        for node in content.findall(".//style:style", NS):
            if node.get(tag("style:family")) == "table-column":
                props = node.find("style:table-column-properties", NS)
                if props is not None:
                    column_style_widths[node.get(tag("style:name"))] = Decimal(
                        props.get(tag("style:column-width"))[:-2])
        column_widths_cm = [
            column_style_widths[col.get(tag("table:style-name"))]
            for col in charts_table.findall("table:table-column", NS)]

        def column_number(letters):
            value = 0
            for letter in letters:
                value = value * 26 + ord(letter) - 64
            return value

        for frame in charts_table.findall(".//draw:frame", NS):
            frame_width = Decimal(frame.get(tag("svg:width"))[:-2])
            match = re.search(r"\.([A-Z]+)\d+$", frame.get(tag("table:end-cell-address")))
            self.assertIsNotNone(match)
            end_column = column_number(match.group(1))
            end_x = Decimal(frame.get(tag("table:end-x"))[:-2])
            self.assertEqual(
                sum(column_widths_cm[:end_column - 1], Decimal(0)) + end_x,
                frame_width)
            self.assertGreaterEqual(end_x, 0)
            self.assertLessEqual(end_x, column_widths_cm[end_column - 1])
        formula_cells = [cell for cell in content.findall(".//table:table-cell", NS)
                         if cell.attrib.get(tag("table:formula"))]
        self.assertTrue(formula_cells)
        for cell in formula_cells:
            self.assertEqual(cell.attrib.get(tag("office:value-type")), "float")
            self.assertIsNotNone(cell.attrib.get(tag("office:value")))
            self.assertTrue(cell.attrib[tag("table:formula")].startswith("of:=SUM("))
        reader = PdfReader(str(pdf_path))
        self.assertGreaterEqual(len(reader.pages), 5)
        for index, page in enumerate(reader.pages, 1):
            self.assertIn(f"Page {index}", page.extract_text() or "")
        first = reader.pages[0].extract_text() or ""
        self.assertIn(book.sheets[0].title, first)
        self.assertIn(documents["total"]["calculation_id"], first)
        from kurafolio.analysis_export.charts import axis_limits
        left, right = axis_limits([-10, 20])
        self.assertLess(left, -10)
        self.assertGreater(right, 20)
        left, right = axis_limits([-10, -5])
        self.assertLess(left, -10)
        self.assertGreaterEqual(right, 0)

    def test_ac_08_every_locale_and_format_renders_and_keeps_cjk_bytes(self):
        """AC-RPT-013A-08: three locales verify, embed fonts and keep CJK sheet titles."""
        from kurafolio import i18n
        from kurafolio.analysis_export.ods import verify_export_ods
        from kurafolio.analysis_export.render import render_export
        from kurafolio.analysis_export.xlsx import verify_xlsx
        documents = self.documents("CAD")
        self.assertEqual(i18n.validate_catalogs()["locales"], ["en-CA", "zh-TW", "zh-CN"])
        for locale in ("en-CA", "zh-TW", "zh-CN"):
            with self.subTest(locale=locale):
                book = self.book(documents, locale)
                for sheet in book.sheets:
                    self.assertLessEqual(len(sheet.title), 31)
                    self.assertFalse(any(char in "[]:*?\\/" for char in sheet.title))
                books = {}
                for fmt in ("markdown", "pdf", "xlsx", "ods"):
                    rendered = render_export(documents, fmt, locale,
                                             self.project / locale / fmt)
                    path = self.project / locale / fmt / rendered.name
                    self.assertTrue(path.is_file())
                    books[fmt] = (rendered, path)
                markdown = books["markdown"][0].data.decode("utf-8")
                self.assertIn(book.sheets[0].title, markdown)
                catalog = i18n.catalog(locale)
                for key in ("calculation_id", "valuation_time", "report_currency", "language"):
                    self.assertIn(catalog[f"v2_export.meta.{key}"] + ":", markdown)
                if locale != "en-CA":
                    self.assertNotIn("Calculation ID:", markdown)
                pinned_expected = {
                    "en-CA": "These figures match the analysis shown for calculation {calculation_id}.",
                    "zh-TW": "這些數字與計算 {calculation_id} 所顯示的分析一致。",
                    "zh-CN": "这些数字与计算 {calculation_id} 所显示的分析一致。",
                }[locale]
                self.assertEqual(catalog["v2_export.pinned"], pinned_expected)
                self.assertIn(pinned_expected.replace(
                    "{calculation_id}", documents["total"]["calculation_id"]), markdown)
                verify_xlsx(books["xlsx"][1])
                with zipfile.ZipFile(books["xlsx"][1]) as package:
                    shared = package.read("xl/sharedStrings.xml")
                for sheet in book.sheets:
                    self.assertIn(sheet.title.encode("utf-8"), shared)
                verify_export_ods(books["ods"][1], book)
                with zipfile.ZipFile(books["ods"][1]) as package:
                    content = package.read("content.xml")
                for sheet in book.sheets:
                    self.assertIn(sheet.title.encode("utf-8"), content)
                pdf = books["pdf"][0].data
                self.assertIn(b"/FontFile2", pdf)
                font_name = i18n.registry()["locales"][locale]["font"].split("-")[0]
                self.assertIn(font_name.encode(), pdf)


if __name__ == "__main__":
    unittest.main()
