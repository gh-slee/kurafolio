---
id: RPT-013A
title: Render exports on demand from a pinned calculation
priority: P0
status: done
type: feature
parent: RPT-013
depends_on: [ANL-012A]
resources: [export-contract, report-rendering]
risk: high
size: L
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-11-12, scope as written, with the go-live formats PDF, Excel (.xlsx), ODS and Markdown; CSV, JSON, PNG and ZIP move to RPT-101"
review: independent
branch: ticket/rpt-013a-render-exports-on-demand-from-a-pinned-c
pr: https://github.com/gh-slee/kurafolio/pull/224
spec:
spec_approved: sha256:97e3e0e50ece6a0568b4b743ef67e5ba9b710522928dc9dfa51ba057b5c49aac
updated: 2026-12-21
---

# RPT-013A: Render exports on demand from a pinned calculation

## Goal

V2 produces PDF, Excel, ODS and Markdown only when the user asks, from exactly the figures on screen. This child carries the service and routes of RPT-013; the download panel is RPT-013B.

## Context

### Current behaviour

- The shipped application renders report files during import publication (`src/kurafolio/source_publication.py`, `publishing.py`) and serves them as artifacts (`src/kurafolio/web/api.py:336-350`, `web/exports.py:130-137`).
- Renderers: `src/kurafolio/workbook.py`, `reporting.py`, `source_workbook.py`. They need no LibreOffice. The ODS writer builds the package with `zipfile` and `xml.etree` only (`workbook.py`); there is no Excel writer and no spreadsheet library in the lock files.
- No `/api/v2/exports` route exists.

### Findings from the merged code (`main` at `cd785aa`, checked 2026-12-20)

- ANL-012A is `done` (PR #127). It provides the pinned identifier this ticket uses:
  - `projection.model.calculation_id(state, inputs)` (`model.py:241`) hashes the tenant, portfolio, `accepted_generation`, `mapping_generation`, valuation time, report currencies, FX table and quotes. Each analysis response carries it as `calculation_id`. It differs per currency, because each read calculates for one currency.
  - `AnalysisService` (`web_v2/analysis.py:325`) takes one reference snapshot, reads the accepted state and the current entities in one read-only transaction, calculates, builds the document with `build_document` (`:263`), validates it and caches it in memory. Nothing is persisted. The live snapshot is replaced every 60 seconds, so a later request cannot rebuild an earlier `calculation_id` from the live references.
  - The accepted-state reader reads only the current generation. After an import raises `accepted_generation`, the facts behind an earlier calculation can no longer be read.
  - The three scope documents of one read share one `calculation_id`; the identifier does not include the scope.
  - The analysis pages (ANL-012B, 012C and 012D) are `done`. They show the contract figures and derive a few views in the browser: weights (`share()` in `frontend/src/v2/analysis-format.ts:36`, part × 100 / whole), allocation groups, and monthly and cumulative Bitcoin tables that bucket source times in the browser's time zone (`crypto-model.ts:163`, `:242`).
- The V2 API (`web_v2/api.py`):
  - It runs as one uvicorn process (`web_v2/__main__.py` calls `uvicorn.run` with no workers).
  - `Boundary` admits eight requests at a time. For a POST it checks the origin, the CSRF token, a JSON content type and a 16 KiB body. On the `ingestion` profile it looks up `IMPORT_ROUTES` and then `ANALYSIS_ROUTES` (`:226-234`). A route outside the import and analysis branches must have no query string (`:316`).
  - `error_response` turns a code outside `schemas.ERROR_CODES` into 503 `instance_not_ready` (`:84`). `ERROR_CODES` ends with `analysis_unavailable`.
  - `DYNAMIC` already serves `GET /api/v2/jobs/{id}` for the foundation `Job` model, whose `kind` is only `'foundation'` (`schemas.py:167`). No export job kind, table, worker or route exists. An export kind on the PostgreSQL queue of `docs/postgres-foundation.md` ("Transactions and jobs") would need a migration after `0008_bounded_validators`, grants and a worker process.
- Renderers:
  - `workbook.write_package` (`workbook.py:996`) ends with `verify_workbook`, which requires the V1 sheet set and V1 chart keys (`:1072`), so the export cannot call it unchanged. Its lower-level helpers are reusable: `element`, `tag`, `xml_bytes`, `font_declarations`, `common_styles`, `load_document_font`, `document_font_package`, `MIME` and `FONT_MEDIA_TYPE`. The ODS package embeds the locale's full font: about 7 MB for Noto Sans TC and 10.5 MB for Noto Sans SC.
  - `reporting._pdf(sections, payload, output, font_path)` (`reporting.py:783`) renders `ReportSection` and `ReportTable` lists to an A4 PDF with a page break per section and a "Page N" footer. It does not read `payload`. `reporting._markdown` reads `payload['meta']['as_of']` and links charts as separate files, so it does not fit a single-file download.
  - Charts are Matplotlib PNGs rendered behind `reporting._with_render_cache` and its lock (`:86-127`). Neither ODS nor PDF uses LibreOffice.
  - Formula-injection precedent: `csv_cell` in `web/exports.py:24-32` prefixes `'` to text that starts with `=`, `+`, `-`, `@`, a tab, CR or LF.
  - `formatting.money`, `quantity` and `percent` (`formatting.py`) give the locale's display strings.
- Locale catalogs are `src/kurafolio/locales/{en-CA,zh-TW,zh-CN}.json`; `i18n.validate_catalogs` requires the same keys in all three. The frontend wording for every analysis reason code is in `frontend/src/locales/*.json` under the `anl012b.reason*` keys (`investments-model.ts:188`).

## Requirements

### Expected behaviour

- `POST /api/v2/exports` with a calculation identifier, format, currency and locale creates a job; `GET` returns status; a completed job serves the file to its owner only.
- Formats for go-live, chosen by the owner on 2026-11-12: PDF, Excel (`.xlsx`), ODS and Markdown. CSV, JSON, PNG and ZIP are RPT-101.
- The Excel file carries the same sheets, values, formulas and number formats as the ODS file, and opens without repair in Microsoft Excel and LibreOffice.
- The file matches the pinned calculation even if newer prices arrive during rendering.
- Import and refresh create no export job or file.

### Scope

- In scope: service, routes, job handling, formula-injection escaping, an optional bounded private cache, tests.
- Out of scope: the panel UI (RPT-013B), legacy editions (RPT-020).

### Implementation notes

- Job and lease patterns: [postgres-foundation.md](../docs/postgres-foundation.md). Report contracts: [report-spec.md](../docs/report-spec.md), [workbook.md](../docs/workbook.md).
- Preserve the en-CA, zh-TW and zh-CN contracts, bundled fonts and unknown semantics (AGENTS.md).
- Write the Excel package the way the ODS writer works: standard library `zipfile` and XML, one shared table model feeding both spreadsheet writers so their figures cannot drift. Adding a spreadsheet library instead needs the lock files, `scripts/dependency_inventory.py --require-declared` and a reason in the PR.
- Native Excel charts are optional for go-live. If they are left out, each chart's data stays as a table on its sheet and the PR says so; file a follow-up ticket.
- Excel converts text that looks like a number or date. Write identifiers, symbols and account labels as strings.

## Acceptance criteria

- [ ] AC-RPT-013A-01: Given an import or a refresh, then no export job or file exists until a request is made.
- [ ] AC-RPT-013A-02: Given a pinned calculation and a later price change, then all four formats show the pinned figures.
- [ ] AC-RPT-013A-03: Given the same calculation, then the Excel and ODS files hold the same sheets and the same cell values; a test compares them cell by cell.
- [ ] AC-RPT-013A-04: The Excel file passes a structural check (content types, relationships, shared strings, well-formed XML) and opens without a repair prompt; the PR records the application and version used for the manual open.
- [ ] AC-RPT-013A-05: ODS charts and formulas and PDF pagination render in a clean environment without LibreOffice.
- [ ] AC-RPT-013A-06: Given another user's export identifier, then status and download are refused.
- [ ] AC-RPT-013A-07: Cells beginning with `=`, `+`, `-` or `@` from source text are escaped in ODS and Excel.
- [ ] AC-RPT-013A-08: Three locales produce complete documents in all four formats, with CJK text intact in the Excel file.

### Tests

- Extend the report and workbook suites (`tests/test_workbook.py`, `tests/test_source_report.py`) with pinned-calculation cases.
- HTTP authorization tests.

## Build plan

- Based on: `main` at `cd785aa`. ANL-012A is merged (PR #127) and `done`; ANL-012B to 012D are `done`. The latest migration is `0008_bounded_validators`; this plan adds none.
- Status: on 2026-12-20 the owner chose option (a) of every item under Decisions needed, in the orchestrator conversation. This plan implements those choices as decided rules: in-memory jobs and pins with no migration (items 1 and 2), one file per calculation (item 3), PNG charts in ODS and PDF only (item 4), exact decimal cell values (item 5), the limits of item 6 and U+FFFD replacement (item 7). A question the plan does not answer returns the ticket to the planner.
- Shape:
  - Pinning: the analysis service remembers, in memory, the reference snapshot behind every `calculation_id` it served. An export request names that identifier. The service re-reads the accepted facts, requires the same generations, incarnation and restore epoch, recalculates with the remembered snapshot and checks that the identifier is identical. Newer prices cannot reach the file, because the live snapshot is never consulted (AC-02).
  - Jobs: an in-process registry and one render thread in the API process. No table, migration, grant or worker process is added. A restart drops every job and pin; the client asks again.
  - Content: one shared table model (the "book") is built from the three pinned scope documents. All four writers read only the book, so the formats cannot drift.
  - Nothing is rendered unless `POST /api/v2/exports` is called (AC-01).
- One pull request. Build order: Part A (pins), Part B (book), Part C (writers), Part D (service and routes), Part E (OpenAPI, types, docs).

### Files

- `src/kurafolio/web_v2/analysis.py`: `Pin`, pin recording in `_read`, `pin()` and `pinned_documents()` (Part A). The analysis responses do not change.
- `src/kurafolio/analysis_export/__init__.py` (new): package docstring only.
- `src/kurafolio/analysis_export/book.py` (new): the table model, `cell_text` and `build_book` (Part B).
- `src/kurafolio/analysis_export/charts.py` (new): the two chart PNGs (Part C).
- `src/kurafolio/analysis_export/ods.py` (new): `write_ods` and `verify_export_ods` (Part C).
- `src/kurafolio/analysis_export/xlsx.py` (new): `write_xlsx` and `verify_xlsx` (Part C).
- `src/kurafolio/analysis_export/document.py` (new): `write_markdown`, `write_pdf` (Part C).
- `src/kurafolio/analysis_export/render.py` (new): `render_export(documents, fmt, locale, directory) -> RenderedFile` (Part C).
- `src/kurafolio/web_v2/exports.py` (new): `ExportService` and `install_export_routes` (Part D).
- `src/kurafolio/web_v2/schemas.py`: export models and three error codes (Part D).
- `src/kurafolio/web_v2/api.py`: export route tables, the Boundary lookup, `invalid_response`, `create_app` wiring and shutdown (Part D).
- `src/kurafolio/locales/en-CA.json`, `zh-TW.json`, `zh-CN.json`: one block of `v2_export.*` keys (Part B).
- `scripts/export_web_v2_analysis_schema.py`: a `--contract {analysis,exports}` option, default `analysis` (Part E).
- `tests/fixtures/web_v2/exports-openapi.json` (new, generated), `frontend/src/v2/exports-schema.d.ts` (new, generated), `frontend/package.json` (a prettier exclusion only) (Part E).
- Tests: `tests/test_workbook.py` and `tests/test_source_report.py` (new pinned-calculation classes), `tests/test_web_v2_exports.py` (new), `tests/test_web_v2_exports_postgres.py` (new, opt-in).
- Docs: `docs/web-v2-exports.md` (new); `docs/web-v2-analysis.md` (one paragraph linking it); `docs/capability-status.md` (the V2 exports row); `docs/web-frontend.md` (the export type generation command).
- Follow-up ticket: file `RPT-104` (or the next free `RPT-1xx` ID) "Add native charts to the V2 Excel export", P2, `backlog`, depending on this ticket, as the Requirements ask when native Excel charts are left out. That new ticket file is the only other file under `tickets/` the build adds.

### Part A: pins (`web_v2/analysis.py`)

```python
@dataclass(frozen=True, slots=True)
class Pin:
    calculation_id: str
    currency: str
    snapshot: ReferenceSnapshot
    accepted_generation: int
    mapping_generation: int
    incarnation: str
    restore_epoch: int

class AnalysisService:
    def __init__(self, database_of, references, *, cache_entries=64, pin_entries=256): ...
    def pin(self, principal, calculation_id: str) -> Pin | None: ...
    def pinned_documents(self, principal, pin: Pin) -> dict[str, dict]: ...
```

- Owner key: `(principal.user_id, principal.context.tenant_id, principal.context.portfolio_id)`. Every pin and export lookup uses it; nothing is looked up by identifier alone.
- `_read` records `Pin(identifier, currency, snapshot, state.accepted_generation, state.mapping_generation, incarnation, restore_epoch)` under `(owner key, identifier)`:
  - on a cache hit, and on a miss only after the document validated;
  - in its own lock-guarded LRU of `pin_entries`, separate from the response cache.
  - The returned document is unchanged, and so is `tests/fixtures/web_v2/analysis-openapi.json`.
- `pin()` returns the entry for `(owner key, calculation_id)` or `None`, and refreshes its LRU position.
- `pinned_documents(principal, pin)`:
  1. Opens `RequestDatabase(self._database_of(), principal).transaction(principal.context, readonly=True)` and calls `read_accepted_state` and `read_current_entities`, as `_read` does.
  2. Raises `RequestError('export_calculation_expired', 409)` when `(state.accepted_generation, state.mapping_generation, unit.incarnation, unit.epoch)` differs from the pin.
  3. Sets `inputs = pin.snapshot.inputs(pin.currency)`. If `calculation_id(state, inputs) != pin.calculation_id`, raises the same 409.
  4. Calls `calculate` once and `counted_activities` once, then `build_document` for each of `SCOPES`, validating each with `ROUTE_MODELS[scope]` and returning `{scope: model_dump()}`.
  5. Maps `ProjectionUnavailable`, `PersistenceError` and `ValidationError` exactly as `read` does (`analysis.py:343-352`).
  - It never calls `self._references`, so a newer live snapshot cannot reach an export.

### Part B: the book (`analysis_export/book.py`)

```python
@dataclass(frozen=True, slots=True)
class Sum:                    # same-sheet SUM over one column
    column: int; first_row: int; last_row: int

@dataclass(frozen=True, slots=True)
class BookCell:
    kind: Literal['text', 'number']
    value: str                # text after cell_text(), or a canonical decimal string
    style: Literal['title', 'note', 'section', 'header', 'text', 'warning', 'money',
                   'quantity', 'btc_quantity', 'rate', 'percent', 'integer', 'subtotal']
    formula: Sum | None = None

@dataclass(frozen=True, slots=True)
class BookTable:
    key: str; title: str; headers: tuple[str, ...]
    rows: tuple[tuple[BookCell | None, ...], ...]
    first_row: int            # 1-based sheet row of the header row

@dataclass(frozen=True, slots=True)
class BookSheet:
    key: str; title: str; notes: tuple[str, ...]; tables: tuple[BookTable, ...]
    def cells(self) -> dict[tuple[int, int], BookCell]: ...   # 1-based (row, column)

@dataclass(frozen=True, slots=True)
class Book:
    title: str; calculation_id: str; valuation_time: str; currency: str; locale: str
    sheets: tuple[BookSheet, ...]
    charts: tuple[ChartData, ...]

def cell_text(value: str) -> str: ...
def build_book(documents: dict[str, dict]) -> Book: ...   # run inside presentation_context(locale)
```

Layout rules, identical for every writer:

- Row 1, column 1: the sheet title (`title`). Row 2: the first note (`note`); further notes follow, one per row. Tables start two rows after the last note.
- A table is a section row with its title, a header row, then its data rows. One empty row separates tables. Columns start at column 1.
- `BookSheet.cells()` is the single source of cell positions. The ODS and Excel writers and the AC-03 test all read it.

Values:

- A known amount, quantity, rate or count is a `number` cell whose `value` is the document's decimal string unchanged, or `str(int)` for a count. Nothing is rounded or quantized in the book or in a spreadsheet file (Decisions needed, item 5). Rounding happens only in display strings for PDF and Markdown, through `formatting.money` (2 places, or 4 for the `rate` style), `formatting.quantity` and `formatting.percent` (Build question Q2, owner 2026-12-21).
- Styles of prices and rates (Q2, owner 2026-12-21): the BTC reference price in `notes/references` and the purchase rate in `crypto_detail` are amounts per BTC, so they are `money` cells (2 places in every format; spreadsheet number format `#,##0.00`). Only each FX rate per USD in `notes/references` is a `rate` cell. Cell values stay the unrounded decimal strings.
- A null amount is a `warning` text cell with `v2_export.unavailable`. A cost or gain of a row with `cost_status` `not_applicable` is a text cell with `v2_export.not_applicable`. An unknown is never written as `0` or left blank.
- Identifiers, tickers, MICs, symbols, networks, account labels, categories, source time tokens (`value_as_of`, `observed_at`, `occurred_at`) and reference sources are `text` cells, never numbers or dates.
- A weight is a `percent` number cell holding the exact fraction `value_converted / document value.known_subtotal` under `localcontext(ARITHMETIC)`. It is null (a `warning` "Unavailable" cell) when either side is null or the denominator is zero. This is the page's `share()` rule (`analysis-format.ts:36`) without the × 100. The denominator is the `value.known_subtotal` of the document the table comes from.
- Codes (reasons, gaps, assumptions, excluded codes, statuses, asset classes, cost statuses, value bases) are shown through catalog keys, joined with `; ` in code order. The wording copies the frontend's `anl012b.reason*` text in each locale.
- Valuation time is shown as `YYYY-MM-DD HH:MM UTC` from `valuation_time`. No other time zone is applied, because the request carries none.

`cell_text(value)`, applied to every `text` cell, including catalog text:

1. Replace every code point that XML 1.0 does not allow (U+0000 to U+0008, U+000B, U+000C, U+000E to U+001F, U+FFFE, U+FFFF and unpaired surrogates) with U+FFFD (Decisions needed, item 7).
2. If the result, after leading spaces are stripped, starts with `=`, `+`, `-`, `@`, a tab, CR or LF, prefix `'` to the whole text. This follows `csv_cell` (`web/exports.py:24-32`), without its numeric exception: numbers are `number` cells and never reach this function.

Sheets, in this order (keys are stable; titles come from `v2_export.sheet.<key>`):

| Key | Source document | Content |
|---|---|---|
| `overview` | `total` | Notes: the pinned-calculation sentence and the valuation time. Tables: `metadata` (calculation ID, valuation time, report currency, language, accepted and mapping generation, contract version); `figures` (value, cost and unrealized gain: status, known subtotal, complete total, counted, positions, reasons); `lines` (asset class, status, known subtotal, complete total, weight of the known subtotal, native known amounts as text such as `CAD 800; USD 1000`, reasons). |
| `securities` | `securities` | `figures` as above; `holdings` (see below). |
| `crypto` | `crypto` | `figures`; `crypto_detail` (state, BTC-equivalent quantity, purchased quantity, purchases counted, sales counted and their count, spending figure, purchase rate with its currency, rate reasons); `holdings`; `activities` (economic group, kind, account label, instrument, quantity, cost and currency, source time, crypto fee); `excluded` (code, count, every code including zeros). |
| `charts` | `total` | `value_by_class` (asset class, value in the report currency, from `lines` with a known subtotal); `value_by_account` (account label, sum of the known `value_converted` of its rows in the total document). These are the chart data; the ODS and PDF writers also place the PNGs here. |
| `notes` | `total` | `references` (BTC price as a `money` cell, its time and source or "Unavailable"; each FX rate per USD as a `rate` cell, its date and source); `assumptions`; `gaps` (code, account label, instrument); `observations` (account label, source time, coverage, position count). |

The `holdings` table has these columns: asset class, account, instrument (ticker, then symbol, then "Unavailable"), quantity, native value, native currency, value in the report currency, native cost, cost currency, cost in the report currency, unrealized gain in the report currency, weight, value basis, value as of, notes (codes and gaps). Rows are grouped by asset class in the order of the document's `lines`, keeping the document order within a class; `unsupported` rows come last. After each class with a line (not `unsupported`) comes a subtotal row:

- The label is `v2_export.known_subtotal` and the class name.
- If the line's `value.known_subtotal` is not null, the value cell is a `subtotal` number cell with `formula=Sum(<report-currency value column>, <first row of the class>, <last row of the class>)` and `value` equal to the line's `known_subtotal` string. That stored value is the cached result.
- If it is null, the cell is a `warning` text cell with no formula, so a spreadsheet never shows a computed 0 for an unknown subtotal.
- These subtotal rows are the only formulas in the book.

`ChartData`: `(key, title, labels: tuple[str, ...], values: tuple[str, ...])` for `value_by_class` and `value_by_account`, built from the same rows as the two `charts` tables. A chart with no known value is omitted, and its table then holds one `warning` row with `v2_export.no_chart_data`.

Catalog keys: one block of keys named `v2_export.*` in all three catalogs: document title, the pinned-calculation sentence (`v2_export.pinned`, exact text below), sheet and table titles, column headers, statuses, asset classes, cost statuses, value bases, every reason, gap, assumption and excluded code, "Unavailable", "Not applicable", "Known subtotal" and "No chart data". Every sheet title must be at most 31 characters and must not contain `[ ] : * ? / \`, in every locale, because Excel refuses longer or such names and both spreadsheets must carry the same names.

`v2_export.pinned` text (Build question Q3, owner 2026-12-21). The zh texts are written as JSON string literals with `\u` escapes, because ticket prose must pass `check_language.py`; the decoded catalog values must equal them exactly:

- en-CA: `"These figures match the analysis shown for calculation {calculation_id}."`
- zh-TW: `"\u9019\u4e9b\u6578\u5b57\u8207\u8a08\u7b97 {calculation_id} \u6240\u986f\u793a\u7684\u5206\u6790\u4e00\u81f4\u3002"`
- zh-CN: `"\u8fd9\u4e9b\u6570\u5b57\u4e0e\u8ba1\u7b97 {calculation_id} \u6240\u663e\u793a\u7684\u5206\u6790\u4e00\u81f4\u3002"`

### Part C: writers and rendering (`analysis_export/`)

`render.py`:

```python
FORMATS = {'pdf': ('application/pdf', 'pdf'),
           'xlsx': ('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', 'xlsx'),
           'ods': ('application/vnd.oasis.opendocument.spreadsheet', 'ods'),
           'markdown': ('text/markdown; charset=utf-8', 'md')}

@dataclass(frozen=True, slots=True)
class RenderedFile:
    data: bytes; media_type: str; name: str; sha256: str

def render_export(documents, fmt, locale, directory: Path) -> RenderedFile: ...
```

- It runs `build_book` and the writer inside `presentation_context(locale)`, writes into `directory`, reads the file back and returns it. The caller owns `directory`.
- The file name is `kurafolio-analysis-<YYYYMMDD>T<HHMMSS>Z-<currency>-<locale>.<ext>` from `valuation_time`. It never contains a label, account or identifier.
- It opens no network connection, reads no database and starts no process.

`charts.py`: `render_charts(book, directory, font_path) -> dict[str, Path]`. One horizontal bar chart per `ChartData`, in Matplotlib, decorated with `reporting._with_render_cache` so it shares the existing render lock and private Matplotlib cache. Use the locale font from `reporting._font_path()`, a fixed size and DPI, and the localized title. Values are converted to `float` for plotting only.

`ods.py`:

- `write_ods(book, charts, path)` writes `mimetype` first and stored, then `content.xml`, `styles.xml`, `settings.xml`, `meta.xml`, `META-INF/manifest.xml`, the embedded locale font and `Fonts/OFL.txt`, and `Pictures/<key>.png` for each chart. Reuse the `workbook.py` helpers named in Context; do not call `write_package` or `verify_workbook`.
- Style mapping, all existing `common_styles` names: `text` → `body`, `warning` → `warning`, `title`, `note`, `section` and `header` → themselves, `money` → `money`, `quantity` → `quantity`, `btc_quantity` → `btc_quantity`, `rate` → `rate`, `percent` → `calc_exposure_percent` (two decimals), `integer` → `integer`, `subtotal` → `total_money`.
- A number cell: `office:value-type="float"`, `office:value=<value>` and the value as the paragraph text. A text cell: `office:value-type="string"`, `office:string-value` and the paragraph text. A formula: `table:formula="of:=SUM([.G7:.G9])"`, with the cached value as above.
- The chart PNGs sit on the `charts` sheet in `draw:frame` elements anchored below its tables, as `source_workbook.py` does.
- `verify_export_ods(path, book)`: mimetype first and stored; every XML part parses; the table names equal the book's sheet titles in order; every style used is declared; every formula starts with `of:=SUM(` and has a cached float; each image is referenced once, listed in the manifest as `image/png` and is a valid PNG; the font and license are embedded. `write_ods` calls it before returning.

`xlsx.py`, written with `zipfile` and `xml.etree.ElementTree` only, no new dependency:

- Parts: `[Content_Types].xml`, `_rels/.rels`, `docProps/core.xml` (creator `Kurafolio`, no user name), `docProps/app.xml`, `xl/workbook.xml`, `xl/_rels/workbook.xml.rels`, `xl/styles.xml`, `xl/sharedStrings.xml` and `xl/worksheets/sheet<N>.xml`.
- Every text cell is a shared string (`t="s"`), with `xml:space="preserve"` on text that has leading or trailing spaces. Every number cell is `<c><v>value</v></c>`, with the decimal string unchanged. A formula cell is `<c><f>SUM(G7:G9)</f><v>cached</v></c>`.
- Styles: one `cellXfs` entry per book style. Fonts: Calibri, plus bold for `header`, `section`, `title` and `subtotal`. Number formats: `money` and `subtotal` `#,##0.00`; `quantity` `#,##0.0000`; `btc_quantity` `#,##0.00000000`; `rate` `#,##0.0000`; `percent` `0.00%`; `integer` `0`.
- Column widths are written, both spreadsheets get the same widths, and no images or drawings are written (Decisions needed, item 4).
- `verify_xlsx(path)`, the AC-04 structural check: every part parses as XML; `[Content_Types].xml` covers every part by `Default` or `Override` and names no missing part; every relationship target exists; the shared string `count` and `uniqueCount` match and every `t="s"` index is in range; every `s=` style index is in range; sheet names are unique, at most 31 characters and free of `[ ] : * ? / \`; every `<f>` has a `<v>`; cell references increase within each row. `write_xlsx` calls it before returning.

`document.py`:

- `write_markdown(book, path)`: `# <title>`, the calculation ID, valuation time, currency and language lines, then `## <sheet title>` per sheet, its notes, and a pipe table per book table. Cells use the PDF display strings. Escape `|` and newlines as `reporting._markdown` does. No image links: the chart data are tables.
- `write_pdf(book, charts, path, font_path)`: build one `ReportSection` per sheet (title, notes, a `ReportTable` per book table with display strings, and the sheet's chart PNGs as `("chart", path)` blocks on the `charts` section), then call `reporting._pdf(sections, {}, path, font_path)` unchanged.
- Display strings: `formatting.money(value)` for amounts (`money` and `subtotal` cells, including the BTC price and the purchase rate), `formatting.money(value, 4)` for `rate` cells (the FX rates per USD; V1 precedent `reporting.py:740`), `formatting.quantity(value)` for quantities (BTC keeps every stored digit), `formatting.percent(fraction)` for weights, and the plain integer for counts.

### Part D: service, routes and schemas

`web_v2/schemas.py` (append after the analysis models):

```python
ExportFormat = Literal['pdf', 'xlsx', 'ods', 'markdown']
ExportLocale = Literal['en-CA', 'zh-TW', 'zh-CN']

class ExportRequest(Closed):
    calculation_id: Hex; format: ExportFormat; currency: ReportCurrency; locale: ExportLocale

class ExportFile(Closed):
    name: Annotated[str, Field(pattern=r'^kurafolio-analysis-\d{8}T\d{6}Z-(CAD|USD|TWD)-(en-CA|zh-TW|zh-CN)\.(pdf|xlsx|ods|md)$')]
    media_type: Literal[<the four media types of render.FORMATS>]
    bytes: Annotated[int, Field(ge=1)]; sha256: Hex

class ExportJob(Closed):
    id: UUID; status: Literal['queued', 'running', 'succeeded', 'failed']
    calculation_id: Hex; format: ExportFormat; currency: ReportCurrency; locale: ExportLocale
    valuation_time: Timestamp; created_at: Timestamp
    finished_at: Timestamp | None; expires_at: Timestamp | None
    attempt: Annotated[int, Field(ge=1, le=3)]
    error_code: Literal['export_render_failed'] | None
    file: ExportFile | None
```

Append `export_busy`, `export_calculation_expired` and `export_not_ready` to `ERROR_CODES`, after every code on `main` at build time. Model names must not collide with import component names (the ANL-012A disjointness test covers them once they are in the live OpenAPI).

Error components (Build question Q1, owner 2026-12-21, option (b)):

- `ERROR_CODES` is the one runtime tuple, including the three export codes; `api.py` `error_response` keeps checking it. Remove the `CONTRACT_ERROR_CODES` / runtime split: keep the codes on `main` before this ticket as one named tuple, for example `ANALYSIS_ERROR_CODES`, and define `ERROR_CODES = ANALYSIS_ERROR_CODES + ('export_busy', 'export_calculation_expired', 'export_not_ready')`.
- `ErrorDetail` and `Error` keep exactly the enum on `main` before this ticket, so `tests/fixtures/web_v2/analysis-openapi.json` and `frontend/src/v2/analysis-schema.d.ts` stay byte-identical.
- Add `ExportErrorDetail` (same fields as `ErrorDetail`, `code: Literal[ERROR_CODES]`) and `ExportError` (`error: ExportErrorDetail`). Only the export routes (their error `responses` in `install_export_routes`) and `scripts/export_web_v2_analysis_schema.py --contract exports` use them. Their names must stay disjoint from the import and analysis component names.
- Regenerate only `tests/fixtures/web_v2/exports-openapi.json` and `frontend/src/v2/exports-schema.d.ts`.
- Test (AC-01, `tests/test_web_v2_exports.py`): every code an export route or `ExportService` can raise, including the codes propagated from `pinned_documents` (for example `analysis_unavailable`) and the boundary codes the export routes reach, appears in the `ExportErrorDetail` code enum of the committed exports fixture. Collect the raised codes from the export source (for example every `RequestError('<code>'` in `web_v2/exports.py` and `web_v2/analysis.py`) so a new code cannot be added without the fixture.

`web_v2/exports.py`:

```python
class ExportService:
    def __init__(self, analysis_of, *, clock=utc_now, renderer=render_export,
                 max_pending=8, max_pending_per_owner=2, files_per_owner=4,
                 max_bytes=256 * 1024 * 1024, retention_seconds=900): ...
    def submit(self, principal, request: dict) -> dict: ...
    def status(self, principal, export_id: str) -> dict: ...
    def download(self, principal, export_id: str) -> RenderedFile: ...
    def close(self) -> None: ...

def install_export_routes(app, service_of, errors) -> None: ...
```

- `submit`:
  1. `pin = analysis_of().pin(principal, calculation_id)`. If it is `None`, raise 409 `export_calculation_expired`. If `pin.currency != currency`, raise 422 `invalid_input`.
  2. Under the registry lock, drop expired jobs. A job of the same owner key with the same `(calculation_id, format, currency, locale)` is reused: if it is `queued`, `running` or `succeeded`, return it unchanged. If it is `failed` with `attempt < 3`, requeue that same job with `attempt + 1`. If it is `failed` at attempt 3, return it unchanged. A retry therefore never makes a second job (RPT-013B AC-04). This is the same-key replay of `docs/postgres-foundation.md`, keyed by the request.
  3. Otherwise check the limits: 429 `export_busy` when the owner has `max_pending_per_owner` jobs `queued` or `running`, or the instance has `max_pending`.
  4. Release the lock and call `pinned_documents(principal, pin)`. Its errors propagate, and no job is created.
  5. Under the lock, recheck steps 2 and 3, then register `ExportJob(status='queued', attempt=1, ...)` with a new `uuid4`. Its `valuation_time` is the pin snapshot's, formatted as the analysis response formats it (`analysis.py:59`), and `created_at` comes from `clock`. Then hand `(job id, documents, format, locale)` to the executor.
- The executor is a `ThreadPoolExecutor(max_workers=1, thread_name_prefix='kurafolio-export')`, created at the first submit, never in `__init__`. The run:
  1. Sets `running`.
  2. Renders in `TemporaryDirectory(prefix='kurafolio-export-')`, which is removed afterwards.
  3. On success, keeps only `RenderedFile` (the documents are dropped), sets `succeeded`, `finished_at` and `expires_at = finished_at + retention_seconds`, then enforces `files_per_owner` and `max_bytes` by removing the oldest finished jobs.
  4. On any exception, sets `failed` with `export_render_failed` and `expires_at`, and logs only that code and the job ID.
- Expiry: a finished job (`succeeded` or `failed`) is removed at `expires_at`; a removed job answers 404. `queued` and `running` jobs never expire.
- `status` and `download` look the job up by `(owner key, id)`. A missing job, another owner's job and an expired job all raise 404 `not_found` with the same body. `download` raises 409 `export_not_ready` unless the job has `succeeded`.
- `close()` calls `shutdown(wait=False, cancel_futures=True)`.
- Nothing in the service writes outside its temporary directory or keeps a file on disk.

Routes (`install_export_routes`, sync handlers):

| Route | Response |
|---|---|
| `POST /api/v2/exports`, body `ExportRequest` | 202 `ExportJob` (also for a reused job) |
| `GET /api/v2/exports/{export_id}` | 200 `ExportJob` |
| `GET /api/v2/exports/{export_id}/file` | 200, the bytes, `Content-Type` from the file, `Content-Disposition: attachment; filename="<name>"` |

- `export_id` goes through `checked_uuid` (422 `invalid_input`).
- The file route declares the four media types in OpenAPI as binary content.
- `responses=errors` on all three.

`web_v2/api.py`:

- `EXPORT_ROUTES = {'/api/v2/exports': ('POST',)}` and `EXPORT_DYNAMIC` for `r'/api/v2/exports/[^/]+\Z'` and `r'/api/v2/exports/[^/]+/file\Z'`, both `('GET',)`.
- Look them up in the `ingestion` block after `ANALYSIS_ROUTES` and set `export_request`. Add it to the scope state and to the `invalid_response` names (`:389-391`).
- The query rule stays the existing final branch, so any query string returns 422. The POST body goes through the existing origin, CSRF, content-type, 16 KiB and duplicate-key checks. Exports do not call `auth.imports.admit`.
- In `create_app`, on `ingestion`: `app.state.exports = ExportService(lambda: app.state.analysis)` and `install_export_routes(...)`, both before `s.install_import_openapi`. `lifespan` calls `app.state.exports.close()` before `auth.close`, when present. `create_app` still reads no `auth.financial`.
- On `identity` and `sources` the routes answer 404 and are absent from OpenAPI.

### Part E: OpenAPI, types and docs

- `scripts/export_web_v2_analysis_schema.py --contract exports` installs only the export routes with a stub service and writes `tests/fixtures/web_v2/exports-openapi.json`. The default (`analysis`) output must stay byte-identical to the committed analysis fixture.
- Generate `frontend/src/v2/exports-schema.d.ts` with `openapi-typescript`, as ANL-012A does, and add `"!src/v2/exports-schema.d.ts"` to `format:check`. RPT-013B uses these types; no page changes here.
- `docs/web-v2-exports.md`: the routes, request and job fields, statuses, error codes, the pinning rule and its 409, the limits, retention and restart behaviour, the four formats and their sheets, the escaping rule, the exact-value rule for spreadsheet cells, the absence of Excel charts (with the follow-up ticket), and that import and refresh render nothing.

### Tests and expected values

Use the ANL-012A fixture (G05 with G07, `tests/test_web_v2_analysis.py`):

- S1 (pinned): BTC USD 60000; 1 USD = 1.4 CAD = 32 TWD; valuation time 2026-01-15T12:00:00Z.
- S2 (later): BTC USD 70000; the same FX; valuation time 60 seconds later.
- Holdings: DEMO-A (USD 1000 value, USD 800 cost), DEMO-B (CAD 800 value, CAD 600 cost); purchases of 0.010 BTC for CAD 700 and 0.020 BTC for CAD 1500.

Expected values, derived by hand:

| Figure (CAD) | Under S1 (expected) | Under S2 (must not appear) |
|---|---|---|
| Total value | 4720 | 5140 |
| Crypto value | 2520 (0.030 × 60000 × 1.4) | 2940 |
| Securities value | 2200 | 2200 |
| Total cost | 3920 | 3920 |
| Total gain | 800 | 1220 |
| Crypto gain | 320 | 740 |
| Weight of securities, crypto | 2200/4720, 2520/4720; displayed `46.61%`, `53.39%` | — |
| Purchase rate | CAD 73333.333333333333333333 (18-place rule of ANL-012A), displayed `73,333.33` | — |

In USD the total value is USD 3371.428571428571428571 under the ANL-012A 18-place comparison rule. The spreadsheet cell holds the response string unchanged (more than 18 places), and the test checks `Decimal(cell) == Decimal(document string)`.

| AC | File | Case | Expected |
|---|---|---|---|
| 01 | `tests/test_web_v2_exports.py` | App built on `ingestion` with `FakeAuth`; then 3 scopes × 3 currencies of analysis reads; then the references swapped to S2 and read again | The export registry has no job, no executor exists, and no `kurafolio-export-*` directory appears under a patched `tempfile.tempdir`. |
| 01 | `tests/test_web_v2_exports.py` | Static check | Only `web_v2/exports.py` (and tests) import `kurafolio.analysis_export`; no module under `ingestion/`, `projection/` or `web_v2/imports.py` does. |
| 01 | `tests/test_web_v2_exports_postgres.py` | Seed, read, then a new accepted generation through the operator connection (the ANL-012A seed) and read again | No job exists until `POST /api/v2/exports`. |
| 02 | `tests/test_source_report.py` | Pin under S1 in CAD; references switched to S2; analysis re-read (new identifier); export the S1 identifier in each of the four formats | Every file shows S1's identifier, valuation time `2026-01-15 12:00 UTC`, and the S1 values in the table above. No spreadsheet cell equals 5140, 2940, 1220 or 740, and neither string `5,140.00` nor `2,940.00` appears in the Markdown or the PDF text (pypdf). |
| 02 | `tests/test_web_v2_exports.py` | The same through `ExportService` with a recording renderer | The renderer receives documents whose `calculation_id` is the S1 identifier, and `references.btc.price.amount` is `60000`. |
| 02 | `tests/test_web_v2_exports.py` | A new generation after pinning, a changed incarnation, or a changed restore epoch | 409 `export_calculation_expired`; no job. A restarted service (new instance) gives the same 409. |
| 03 | `tests/test_workbook.py` | The S1 book in CAD and in USD, written as ODS and XLSX | Parsing both files into `{sheet: {(row, column): (kind, value)}}` gives equal grids (numbers compared as `Decimal`, text exactly); sheet names and order are equal; the formulas are equal after mapping `of:=SUM([.G7:.G9])` to `SUM(G7:G9)`; the securities subtotal cell caches `2200` with `SUM` over the two security rows (1400 and 800). |
| 04 | `tests/test_workbook.py` | `verify_xlsx` on the CAD file, plus negative copies: a part missing from the content types, a dangling relationship, a shared-string index out of range, malformed XML | The good file passes; each bad copy raises `ValueError`. |
| 04 | manual | A synthetic file per locale opened in Microsoft Excel and in LibreOffice Calc | No repair prompt. The PR records the application and version of each open. |
| 05 | `tests/test_workbook.py` | Render ODS and PDF in a subprocess whose `PATH` holds only the Python executable's directory and whose `HOME` is a temporary directory | ODS: `verify_export_ods` passes, the `charts` sheet holds two PNG frames, and the formula cells have cached values. PDF: pypdf reads at least five pages, each with the footer `Page <n>`, and page 1 holds the overview title and the calculation ID. |
| 06 | `tests/test_web_v2_exports.py` | User A creates a job; user B (another owner key) asks for its status, its file, and a POST with A's identifier; a random UUID; no session | Status and file: 404 `not_found` with a body identical to the random UUID's. B's POST: 409 `export_calculation_expired`, and no job. No session: 401. |
| 06 | `tests/test_web_v2_exports_postgres.py` | Two real users in separate tenants | As above through the real login, plus B never receives A's account labels in any response. |
| 07 | `tests/test_workbook.py` | Account labels `=HYPERLINK("http://example.invalid")`, `-1+2`, ` @SUM(1)`; ticker `+DEMO`; a label with U+0001 | ODS and XLSX text cells read back as `'=HYPERLINK("http://example.invalid")`, `'-1+2`, `' @SUM(1)`, `'+DEMO`, and the label with U+FFFD. Both files pass their verifiers. A negative gain stays a number cell. No cell other than the subtotals has a formula. |
| 08 | `tests/test_workbook.py`, `tests/test_source_report.py` | Each locale × each format | Every file renders and verifies. The XLSX shared strings and the ODS text hold the zh-TW and zh-CN sheet titles byte for byte. The PDF embeds the locale font, the Markdown is valid UTF-8, and the catalogs validate. Every sheet title is at most 31 characters with no forbidden character. |

Also in the default suite (`tests/test_web_v2_exports.py`):

- Limits: a third pending job for one owner, and a ninth for the instance, give 429 `export_busy`.
- Dedupe: repeating a POST returns the same job ID. After a failed render, a repeat requeues the same ID with `attempt` 2; after attempt 3 it returns the failed job unchanged.
- Retention: with a fake clock, the job answers 404 after 900 seconds; a fifth finished file for one owner evicts that owner's oldest; exceeding `max_bytes` evicts the oldest globally.
- The file response has the job's `Content-Type`, an attachment disposition with the job's file name, the `SECURITY_HEADERS` (`no-store`) and the exact bytes whose SHA-256 is in the job.
- A query string on any export route, an unknown body key, a duplicate key, a currency that differs from the pin, a `format` outside the four formats and a locale outside the three give 422 `invalid_input`. A missing CSRF token gives 403.
- On `identity` and `sources` the three routes give 404 and are absent from OpenAPI. On `ingestion` the live OpenAPI equals the committed exports fixture for those paths and for `ExportError` and `ExportErrorDetail`. The analysis fixture is unchanged byte for byte. Every export error code is in the exports fixture enum (Part D, Q1).
- `create_app` with the existing `FakeAuth` still passes `tests/test_web_v2_imports.py` and `tests/test_web_v2_api.py` unchanged.
- A failing renderer gives `failed` / `export_render_failed`, and the captured logs contain no label or amount.

Every test names its acceptance ID. The pinned-calculation classes in `tests/test_workbook.py` and `tests/test_source_report.py` skip without `fastapi` and `pydantic`; CI with the web test lock runs them. A skipped test is not acceptance.

### Negative cases and failure handling

- No pin, or facts that moved: 409 and no file. The service never falls back to the latest calculation.
- A render failure: a `failed` job with a fixed code; a retry reuses the job.
- An unknown value: an "Unavailable" text cell, never 0 or blank. Currencies are never added together; native amounts stay per currency.
- Another owner's job: 404, the same as a job that does not exist.
- A file is never written outside a temporary directory and is held only in memory for at most 15 minutes.

### Rollback

Code only: no migration, grant, table or stored data. Reverting the pull request removes the routes, the pins and the writers. A restart clears every job and pin. The analysis responses and their OpenAPI fixture do not change, so the pages keep working. RPT-013B has not started.

### Do not touch

- `workbook.py`, `reporting.py`, `source_workbook.py`, `source_report.py`, `source_presentation.py`, `formatting.py` and the V1 `web/` application. They are imported, never changed.
- The analysis response contract, `tests/fixtures/web_v2/analysis-openapi.json`, `frontend/src/v2/analysis-schema.d.ts`, `calculate`, `read_accepted_state` and `read_current_entities`.
- Migrations, SQL, grants, the foundation `Job` model and `/api/v2/jobs`, the import worker, and the requirement and lock files.
- Frontend pages (RPT-013B).

### Stop and ask if

- A spreadsheet library, LibreOffice or any new dependency seems necessary.
- Excel or LibreOffice shows a repair prompt, or refuses a long decimal string in a number cell (Decisions needed, item 5).
- A sheet title in any locale cannot fit 31 characters.
- `pinned_documents` returns a document that differs from the analysis response served for the same identifier, or the identifier check of Part A, step 3 fails in a test that did not change the facts.
- `reporting._pdf` or the chart cache needs a change to `reporting.py`.
- The page shows a figure that the book does not carry, and a reviewer or the owner requires it (for example the monthly Bitcoin table; Decisions needed, item 3).
- An existing test in `tests/test_web_v2_analysis.py`, `tests/test_web_v2_imports.py`, `tests/test_web_v2_api.py`, `tests/test_workbook.py` or `tests/test_source_report.py` has to change.
- A reviewer requires durable jobs across restarts or a second API process (Decisions needed, item 1).

### Verify

```bash
PYTHONPATH=src:tests .venv/bin/python -m unittest tests.test_workbook tests.test_source_report tests.test_web_v2_exports tests.test_web_v2_analysis tests.test_web_v2_imports tests.test_web_v2_api -v
KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src:tests .venv/bin/python -m unittest tests.test_web_v2_exports_postgres tests.test_web_v2_analysis_postgres -v
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v
.venv/bin/python scripts/export_web_v2_analysis_schema.py --output work/analysis-openapi.json && cmp work/analysis-openapi.json tests/fixtures/web_v2/analysis-openapi.json
.venv/bin/python scripts/export_web_v2_analysis_schema.py --contract exports --output work/exports-openapi.json && cmp work/exports-openapi.json tests/fixtures/web_v2/exports-openapi.json
npm --prefix frontend run format:check && npm --prefix frontend run build && npm --prefix frontend test
.venv/bin/python scripts/check_language.py
python3 scripts/tickets.py spec RPT-013A --base origin/main
```

## Plan

- [x] Owner Gate A.
- [x] Owner answers Decisions needed items 1 to 7 (2026-12-20, option (a) of each).
- [x] Part A: pins in the analysis service.
- [x] Part B: the book, escaping and catalog keys.
- [x] Part C: ODS, Excel, Markdown and PDF writers and charts.
- [x] Part D: export service, routes and schemas.
- [x] Part E: OpenAPI fixture, generated types, docs and the follow-up ticket for Excel charts.
- [x] Manual open in Microsoft Excel and LibreOffice Calc, recorded in the PR (AC-04).
- [x] Independent QA.

## Decisions needed

Planning on 2026-12-20 found these choices, which neither the ticket nor the merged documents settle. All seven are decided: on 2026-12-20, in the orchestrator conversation, the owner chose option (a) of each, the recommended option. The Build plan implements them as decided rules.

1. **Decided (owner, 2026-12-20): (a).** **Where export jobs run and live.** The Requirements point to the job and lease patterns of `docs/postgres-foundation.md`, but no export job kind, table or worker exists.
   - (a) In memory in the API process: a bounded registry and one render thread, with request-key replay borrowed from the foundation pattern. No migration or new process. A restart drops queued jobs and finished files, and the user asks again. This works because V2 runs one API process.
   - (b) An export kind on the PostgreSQL queue with leases and fencing, a render worker process and file storage on a private volume. Jobs survive a restart, but it needs a migration after `0008`, grants, a worker in `compose.ingestion.yaml` (OPS-021) and backup and retention rules for the files. It roughly doubles the ticket and would split it.
   - Recommendation: (a) for go-live. Exports are short and repeatable, and the pin they need is in memory anyway (item 2).
   - Owner decision: (a), accepting the departure from the PostgreSQL job and lease pointer in the Requirements' implementation notes.
2. **Decided (owner, 2026-12-20): (a).** **How an export finds its pinned calculation.** The live references change every minute and nothing stores them.
   - (a) The analysis service remembers the reference snapshot of each identifier it served, in memory, per user. An export re-reads the facts, requires the same generations, incarnation and restore epoch, and checks that the recalculated identifier matches. After a new import or a restart it answers 409 `export_calculation_expired`, and the page reloads.
   - (b) Store each served snapshot in PostgreSQL: pins survive a restart, but every analysis read writes, and it needs a migration.
   - (c) Also keep the accepted facts in memory, so an export still works after a new import. It holds more financial data in memory for longer.
   - Recommendation: (a). An export never shows figures other than the ones on screen, and it fails openly rather than show newer ones.
3. **Decided (owner, 2026-12-20): (a).** **What one file contains.** The request has no scope field (gated text), and the pages derive some views in the browser's time zone.
   - (a) One file per calculation, covering Overview (Total), Securities, Crypto, chart data and Notes (references, assumptions, gaps, observations). It carries every contract figure plus weights computed with the page's rule. Times are in UTC. The browser-derived monthly and cumulative Bitcoin tables and the allocation-by-currency view are left out of go-live.
   - (b) Add those views too. It needs a time-zone input that the approved request does not have, so a new Gate A.
   - Recommendation: (a), with a P2 follow-up if the owner wants the monthly table in files.
4. **Decided (owner, 2026-12-20): (a).** **Charts.** Native Excel charts are optional for go-live (Requirements).
   - (a) Two PNG charts (value by asset class, value by account) in ODS and PDF. Excel and Markdown carry the same data as tables on the `charts` sheet. A follow-up ticket for native Excel charts is filed.
   - (b) Also embed the PNGs in Excel through drawing parts. That adds three more part types to the hand-written package, with more repair risk.
   - Recommendation: (a).
5. **Decided (owner, 2026-12-20): (a).** **Precision of spreadsheet numbers.** The API never rounds; a converted amount can have up to about 120 digits.
   - (a) Write the exact decimal string as the cell value in ODS and Excel, and round only through number formats. Both applications read the value as a double on open, but the file keeps the exact string. This is how the V1 workbook writes values.
   - (b) Round cell values to 15 significant digits so that the file equals what the application holds.
   - Recommendation: (a). If the manual open shows a repair prompt, the builder stops and asks.
6. **Decided (owner, 2026-12-20): (a).** **Limits and retention for the in-memory jobs** (only with item 1 (a)): two pending jobs per user and eight per instance (429 `export_busy`), finished files kept for 15 minutes, at most four per user and 256 MiB in total, then the oldest go first. An ODS file is 7 to 11 MB because it embeds the font.
   - (a) These values. (b) Other values chosen by the owner.
   - Recommendation: (a).
7. **Decided (owner, 2026-12-20): (a).** **Characters that XML cannot hold.** A label or ticker can contain control characters that would make a spreadsheet file malformed.
   - (a) Replace them with U+FFFD (�) in the export only. The stored facts and the API keep the original text.
   - (b) Refuse the export with an error.
   - Recommendation: (a). The file stays readable, and the original stays in the ledger.

Owner's answers, 2026-12-20: (1) the in-memory job list in the API process, one render thread, no migration, accepting the departure from the PostgreSQL job and lease pointer; (2) the analysis service remembers in memory the prices behind each served `calculation_id`, with 409 `export_calculation_expired` after a new import or a restart; (3) one file with Overview, Securities, Crypto, chart data and Notes, all API figures plus weights, in UTC, without the browser-only monthly and cumulative Bitcoin tables; (4) two PNG charts in ODS and PDF, tables in Excel and Markdown, and the builder files the follow-up for native Excel charts; (5) exact decimal strings, rounding only through number formats, and the builder stops on any repair prompt; (6) two pending jobs per user and eight per instance, 429 `export_busy`, 15-minute retention, at most four files per user and 256 MiB in total; (7) characters XML cannot hold become U+FFFD in the exported file only.

### Build questions (repair round 1)

Answered by the owner on 2026-12-21 in the orchestrator session (plan amendment
round 1); the Build plan (Parts B to D and the tests) now states each answer as a rule.

- Q1 answer: (b). A separate `ExportErrorDetail` / `ExportError` used only by the
  export routes and the export schema script; regenerate only `exports-openapi.json`
  and `exports-schema.d.ts`; the analysis fixture and types stay byte-identical;
  the full `ERROR_CODES` stays the runtime tuple; remove the `CONTRACT_ERROR_CODES`
  split ambiguity; a test requires every code an export route can raise to appear
  in the exports fixture enum.
- Q2 answer: FX rates per USD show 4 places in PDF/Markdown
  (`formatting.money(value, 4)`); the BTC price and the purchase rate move to the
  `money` style, 2 places in every format (spreadsheet number format `#,##0.00`);
  spreadsheet cell values stay unrounded.
- Q3 answer: (b). en-CA "These figures match the analysis shown for calculation
  {calculation_id}."; the owner's zh-TW and zh-CN texts are recorded as JSON
  escapes in Part B under `v2_export.pinned`.

The questions as the builder asked them:

Q1. The Build plan appends `export_busy`, `export_calculation_expired` and
`export_not_ready` to `ERROR_CODES` (which feeds `ErrorDetail`) and also requires
`tests/fixtures/web_v2/analysis-openapi.json` to stay byte-identical. The current
split (`CONTRACT_ERROR_CODES` vs runtime `ERROR_CODES`) leaves the three export
codes out of `exports-openapi.json` and `frontend/src/v2/exports-schema.d.ts`.
Which should be used: (a) extend the shared `ErrorDetail` to all codes and
regenerate both fixtures and types, or (b) add a separate export error component
(`ExportErrorDetail` / `ExportError`) used only by export routes, keeping the
analysis fixture unchanged?

Q2. Reference FX rates (and BTC reference rates) display with 2 decimals in
PDF/Markdown through `formatting.money`, while spreadsheets show 4. The Build
plan fixes only the purchase rate at 2 places. What precision should reference
rates use in PDF/Markdown?

Q3. The `v2_export.pinned` wording is currently "Rendered from pinned calculation
{calculation_id}." The reviewer suggests "These figures match the analysis shown
for calculation {calculation_id}." in all three locales. Keep the current wording
or change it?


## Handoff
- State: Done at PR #224 (https://github.com/gh-slee/kurafolio/pull/224), branch pushed to origin. Owner approved the publication scope on 2026-12-21; PR opened with canonical body; final handoff commit sets `status: done` and `pr:`. Owner AC-04 manual open completed on 2026-12-21 in Microsoft Excel 16.118 and LibreOffice Calc 26.8.0.3 on macOS with "all good" (no repair prompt, CJK text intact, sheets and subtotal formulas present). Independent QA+PM and Architect reviews and closure retest at `4b9e08f` closed all findings with no open findings; the orchestrator posts the independent review comment.
- Next step: Owner reviews and merges PR #224. Do not push further commits to this branch after merge; run `tickets.py cleanup`/release when merged and nothing remains outstanding.
- Verify: `PYTHONPATH=src:tests .venv/bin/python -m unittest tests.test_workbook tests.test_source_report tests.test_web_v2_exports tests.test_web_v2_analysis tests.test_web_v2_imports tests.test_web_v2_api -v`; `python scripts/check_language.py`; `python scripts/check_publication.py --staged`; `python scripts/check_publication.py --worktree`; `python3 scripts/tickets.py check`; `python3 scripts/tickets.py spec RPT-013A --base origin/main`; `python scripts/check_pr_image.py`; `python scripts/check_pr_description.py --body-file work/pr-body.md`.
- Gotchas: Use the primary checkout `.venv/bin/python` from the worktree (the worktree has no `.venv`). Analysis fixture/types remain byte-identical; only exports fixture/types changed with the export error component. Raw chart labels still trigger Matplotlib's missing-glyph warning for the synthetic control-character label; mathtext is disabled. AC-04 owner open is recorded; no open questions or findings.
- Open questions: None.

## Log

- 2026-11-10 planner: created from the UI/UX feature inventory (tickets/UX_FEATURE_INVENTORY.md).
- 2026-11-12 planner: owner approved Gate A on 2026-11-12 and released the ticket (status ready). Owner chose PDF, Excel, ODS and Markdown for go-live; Excel added, CSV, JSON, PNG and ZIP moved to RPT-101.
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved "Expected behaviour", "Scope" and "Implementation notes" from Context into Requirements and numbered the acceptance criteria AC-RPT-013A-01 to 08. Spec hash sha256:97e3e0e50ece6a0568b4b743ef67e5ba9b710522928dc9dfa51ba057b5c49aac, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:97e3e0e50ece6a0568b4b743ef67e5ba9b710522928dc9dfa51ba057b5c49aac.
- 2026-12-20 opencode/opus-5.5: wrote the Build plan from `main` at `cd785aa`, after ANL-012A merged (PR #127). Gated sections and `spec_approved` are unchanged. Decisions needed items 1 to 7 wait for the owner; the plan implements option (a) of each. Plan pull request: branch `plan/rpt-013a`, number recorded when the pull request opens.
- 2026-12-20 opencode/opus-5.5: recorded the owner's answers to Decisions needed items 1 to 7, given on 2026-12-20 in the orchestrator conversation: option (a) of each, the recommended option. The owner chose "in-memory job list in the API process, one render thread, no migration, accepting the departure from the PostgreSQL job/lease pointer"; "analysis service remembers in memory the prices behind each served calculation_id, 409 export_calculation_expired after a new import or restart"; "one file with Overview, Securities, Crypto, chart data and Notes, all API figures plus weights, UTC, no browser-only monthly/cumulative BTC tables"; "two PNG charts in ODS and PDF, tables in Excel/Markdown, builder files follow-up for native Excel charts"; "exact decimal strings, rounding only via number formats, builder stops on any repair prompt"; "2 pending per user, 8 per instance, 429 export_busy, 15-minute retention, max 4 per user, 256 MiB total"; and "replace non-XML characters with U+FFFD in the exported file only". The Build plan states them as decided. Gated sections and `spec_approved` are unchanged.
- 2026-12-21 opencode/opus-5.5: the plan pull request is #219 (https://github.com/gh-slee/kurafolio/pull/219), from branch `plan/rpt-013a`.
- 2026-12-21 opencode/deepseek-flash: claimed ticket; building Parts A to E per the merged Build plan.
- 2026-12-21 opencode/deepseek-flash: checkpoint; Parts A to E, tests, docs, fixture, generated types and RPT-104 written; focused suites and checks pass; full suite, PostgreSQL opt-in, frontend checks, image gate and manual AC-04 open pending.
- 2026-12-21 opencode/deepseek-flash: final implementation commit ready-to-push; focused/full Python, PostgreSQL opt-in, frontend, language, publication and ticket checks pass; manual GUI AC-04 open NOT RUN (LibreOffice headless import of xlsx succeeded); independent review NOT RUN.
- 2026-12-21 opencode/deepseek-flash: merged origin/main c95e544 into the ticket branch; resolved the scripts/check_publication.py allowlist conflict by keeping both web-v2-exports.md and web-v2-deploy.md; focused tests, OPS-021-related tests, language and publication checks pass.
- 2026-12-21 opencode/deepseek-flash: repair round 1 Part A applied in `0a8ad31` (ODS width conversion, localized Markdown labels, negative chart limits, raw chart labels, requeue/closed checks, explicit XLSX namespaces, test retagging, account-label chart doc); ticket set blocked on Q1-Q3 recorded in Handoff and Decisions needed; claim kept; not pushed.
- 2026-12-21 opencode/opus-5.5: Plan amendment (round 1). Questions: Q1 export error codes versus the frozen analysis fixture, Q2 PDF/Markdown precision of reference rates, Q3 `v2_export.pinned` wording. Basis: owner answers given on 2026-12-21 in the orchestrator session: "Q1: (b) separate export error component ExportErrorDetail/ExportError used only by export routes and the export schema script; regenerate only exports-openapi.json and exports-schema.d.ts; analysis fixture and types stay byte-identical; full ERROR_CODES remains the runtime tuple"; "Q2: FX per-USD reference rates show 4 places in PDF/Markdown (formatting.money(value, 4)); BTC price and purchase rate move to the money style, 2 places in every format (spreadsheet number format #,##0.00); spreadsheet cell values stay unrounded"; "Q3: (b)" with the three locale texts recorded in Part B. Updated Build plan Parts B to D, tests, Decisions needed and Handoff; status back to `in_progress`. Gated sections and `spec_approved` are unchanged.
- 2026-12-21 opencode/deepseek-flash: implemented plan amendment (round 1): separate `ExportError`/`ExportErrorDetail` with exports fixture/types regenerated, `money` BTC/purchase-rate cells and 4-place FX rate display, updated `v2_export.pinned` wording in all locales; docs and tests updated.
- 2026-12-21 opencode/deepseek-flash: verified plan amendment (round 1) on the merged branch: 124 focused tests OK (19 skipped), 1982 full-suite tests OK (417 skipped), both schema fixture comparisons and exports-schema.d.ts regenerated, frontend format/test/build/check:source pass, language 668 files pass, publication worktree/staged pass, tickets check 173/0, spec matches; synthetic AC-04 xlsx prepared under ignored `work/ac04/`; PR body refreshed; ready-to-push.
- 2026-12-21 opencode/deepseek-flash: repair round 2 from independent Architect re-review at `8c608d1`: disabled Matplotlib mathtext in chart text and added `Bad $\frac$ acct` ODS/PDF label test; aligned ODS chart frame end cell/end-x with cumulative cm widths and added width-agreement test; focused 124 tests OK (19 skipped), both fixtures byte-identical, language 668 pass, tickets 173/0, spec matches; xlsx output unchanged so work/ac04 files unchanged.
- 2026-12-21 opencode/deepseek-flash: recorded owner AC-04 manual open on 2026-12-21 of the three synthetic work/ac04/*.xlsx files (en-CA, zh-TW, zh-CN; generated from 8c608d1 output; XLSX writer unchanged since) in Microsoft Excel 16.118 and LibreOffice Calc 26.8.0.3 on macOS; owner reported "all good": no repair prompt, CJK text intact, sheets and subtotal formulas present. Manual open and independent QA Plan items ticked; status remains in_progress pending PR URL.
- 2026-12-21 opencode/opus-5.5: independent QA+PM review of RPT-013A at 0270388; AC-01,02,03,05,06,07,08 pass, AC-04 incomplete (manual open); findings: export codes missing from ErrorDetail contract (plan gap), English Markdown header in zh locales, FX display precision, negative chart values, 3 nits. Full suite after merge 1980 OK (417 skipped).
- 2026-12-21 opencode/opus-5.5: Architect review of RPT-013A at 0270388: 1 contract defect (export codes missing from exports fixture and TS types), AC-04 manual open missing, 3 minor (ODS widths, Markdown labels, rate precision), 4 nits.
- 2026-12-21 opencode/opus-5.5: independent re-review (QA+PM wording) of repair round 1 at 8c608d1: all round-1 findings closed; AC-01..08 pass (AC-04 GUI open pending owner); no blocking findings.
- 2026-12-21 opencode/opus-5.5: Architect re-review after repair round 1 at 8c608d1: round-1 findings closed except N3 partial; Medium mathtext on raw chart labels (charts.py), Minor ODS chart end cell vs 28 cm frame (ods.py); changes requested.
- 2026-12-21 opencode/opus-5.5: Architect closure retest of repair round 2 (8c608d1..4b9e08f): both findings closed, no new findings; focused tests 69 OK.
- 2026-12-21 opencode/deepseek-flash: done at PR https://github.com/gh-slee/kurafolio/pull/224; implementing model DeepSeek V4.1 Flash (`deepseek-v4.1-flash`) via opencode/deepseek-flash, reviewing models Claude Opus 5.5 via kurafolio/reviewer (QA+PM and Architect re-reviews), 2 independent review repair rounds plus plan amendment round 1 (`9af8755`), owner AC-04 manual open "all good" in Microsoft Excel 16.118 and LibreOffice Calc 26.8.0.3; Build plan gaps found in repair round 1: ErrorDetail/ERROR_CODES conflict (Q1), reference FX rate PDF/Markdown precision (Q2), pinned wording (Q3), all answered by owner in plan amendment round 1; nothing unresolved.
