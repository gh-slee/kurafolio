# V2 analysis exports

The V2 ingestion profile renders PDF, Excel (`.xlsx`), ODS and Markdown analysis
files only when the user asks, from exactly the figures of one pinned calculation.
Import publication and reference refreshes create no export job or file.

## Routes

All three routes require an authenticated session, belong to the `ingestion`
profile only, and reject any query string with 422 `invalid_input`.

| Route | Response |
| --- | --- |
| `POST /api/v2/exports` | 202 `ExportJob`. The body is `ExportRequest` with `calculation_id`, `format`, `currency` and `locale`. |
| `GET /api/v2/exports/{export_id}` | 200 `ExportJob`. `export_id` must be a canonical UUID. |
| `GET /api/v2/exports/{export_id}/file` | 200 with the rendered bytes, the file's `Content-Type` and `Content-Disposition: attachment; filename="<name>"`. |

`format` is `pdf`, `xlsx`, `ods` or `markdown`; `currency` is the report
currency of the pinned calculation, one of the twelve display currencies (CAD,
USD, TWD, EUR, GBP, JPY, AUD, CHF, HKD, SGD, CNY or KRW); `locale` is `en-CA`,
`zh-TW` or `zh-CN`. The request body is closed: unknown keys, duplicate keys,
another format, another currency or a mismatched currency give 422
`invalid_input`. The routes keep the normal boundary checks: host, origin, CSRF
token, JSON content type, 16 KiB body limit and the shared request admission
bound. They do not call the import admission budget.

The job response has `id`, `status` (`queued`, `running`, `succeeded` or
`failed`), `calculation_id`, `format`, `currency`, `locale`, `valuation_time`,
`created_at`, `finished_at`, `expires_at`, `attempt`, `error_code` and `file`.
`file` is null until the job succeeds; then it contains the file `name`,
`media_type`, `bytes` and `sha256`. A failed job reports
`error_code: "export_render_failed"` and no file.

## Pinning and expiry

Each analysis response carries a `calculation_id` that identifies its accepted
facts, mapping generation, reference inputs and reporting currency. The analysis
service remembers the reference snapshot behind every identifier it served, in
memory, per user, tenant and portfolio.

`POST /api/v2/exports` names that identifier. The service re-reads the accepted
facts, requires the same accepted and mapping generations, instance incarnation
and restore epoch, recalculates with the remembered snapshot, and checks that the
identifier is identical. It never consults the live reference snapshot, so newer
prices cannot reach the file. If the pin is unknown, the facts moved to a new
accepted generation, the instance was restored or replaced, or the service
restarted, the request answers 409 `export_calculation_expired` and creates no
job. The client reloads the analysis and asks again.

## Limits, retention and restart

Jobs live in memory in the API process and render one at a time on a single
background thread. There is no job table, migration or separate worker process.

- At most two pending jobs (`queued` or `running`) per user and eight per
  instance; another request answers 429 `export_busy`.
- Repeating a request with the same user, calculation, format, currency and
  locale returns the existing job. A failed job whose attempt is below three is
  requeued with the same identifier and the next attempt. After attempt three
  the failed job is returned unchanged.
- A finished file is kept for 15 minutes and then answers 404 `not_found`.
  Queued and running jobs do not expire.
- At most four finished files are kept per user and 256 MiB in total. The oldest
  finished files are removed first.
- A restart drops every pin and job; the client asks for a new analysis and a
  new export.
- Files are written only inside a temporary directory and held in memory only
  while the finished job is retained.

`GET /api/v2/exports/{export_id}` and its file route look up a job by the
signed-in owner key and identifier. A missing job, another owner's job and an
expired job all answer 404 `not_found` with the same body. The file route answers
409 `export_not_ready` until the job has succeeded.

## Formats and content

One file covers the whole pinned calculation: Overview (Total), Securities,
Crypto, chart data and Notes. All figures are read from one shared table book,
so the four writers cannot drift.

| Sheet | Content |
| --- | --- |
| Overview | Pinned-calculation note, valuation time, metadata, value/cost/gain figures and asset-class lines with weights. |
| Securities | Figures and holdings grouped by asset class with known-subtotal rows. |
| Crypto | Figures, crypto detail, BTC-equivalent holdings, counted activities and excluded record counts. |
| Charts | Value by asset class and value by account as tables. ODS and PDF also embed the two PNG charts. |
| Notes | BTC and FX references, assumptions, gaps and observations. |

The `value_by_account` chart and table group the total document's known
`value_converted` rows by account label.

Values and times:

- Spreadsheet cells hold the exact decimal string from the API, unrounded.
  Number styles display amounts to two places, quantities to four places, BTC
  quantities to eight places, rates to four places and weights as percentages.
  Rounding happens only in the PDF and Markdown display strings: money and
  subtotal cells use two places (including the BTC reference price and purchase
  rate), while the Notes table shows each used FX rate with its published digits
  as text, its `base / quote` pair, effective date and provider display name
  (`Bank of Canada`, `European Central Bank` or `Central Bank of the Republic of
  China (Taiwan)`). The zero-decimal display of JPY and KRW in exports is ANL-116.
- A weight is the exact fraction `value_converted / value.known_subtotal` for its
  document, matching the page's share rule.
- A null amount is an "Unavailable" warning cell and never zero or blank. Costs
  and gains of a row with `cost_status: "not_applicable"` are "Not applicable".
  Identifiers, tickers, symbols, account labels, source times and reference
  sources are text cells, never numbers or dates.
- Valuation time is shown as `YYYY-MM-DD HH:MM UTC`. No browser time zone is
  applied.
- The only formulas are the same-sheet `SUM` cells for known subtotals, with
  cached values. An unknown subtotal has no formula.
- Text cells replace characters that XML 1.0 cannot hold with U+FFFD. Text that
  starts with `=`, `+`, `-`, `@`, a tab, carriage return or line feed after
  leading spaces gets a leading apostrophe so spreadsheets do not evaluate it.
  The stored facts and analysis API keep the original text.
- Excel and Markdown carry the chart data as tables only. Native Excel charts
  are left out of go-live; the follow-up ticket RPT-104 adds them.
- ODS embeds the locale's bundled font and its license; PDF embeds the same
  locale font. Neither uses LibreOffice.

Every sheet title is at most 31 characters and avoids `[ ] : * ? / \` in all
three locales, because Excel requires it and both spreadsheets carry the same
names. The Excel package has no drawings or images; `verify_xlsx` checks content
types, relationships, shared strings, styles, formulas with caches and XML
well-formedness before writing completes. `verify_export_ods` checks the same
ODS package rules, sheet order, styles, formulas, PNG charts, font and license.

## Errors

| Status and code | Meaning |
| --- | --- |
| 401 `authentication_required` | The request lacks an authenticated session. |
| 403 `csrf_rejected`, `origin_rejected` | The POST boundary check failed. |
| 404 `not_found` | The route is unavailable outside ingestion, or the job is missing, owned by another user or expired. |
| 409 `export_calculation_expired` | The pin is unknown or the accepted facts, incarnation or restore epoch moved. |
| 409 `export_not_ready` | The job has not succeeded yet. |
| 422 `invalid_input` | The body, identifier, format, currency, locale or query is invalid. |
| 429 `export_busy` | The user or instance reached its pending job limit. |
| 503 `instance_not_ready`, `analysis_unavailable` | Storage or consistent accepted facts are unavailable. |
| 500 `internal_error` | The request could not produce a valid response. A render failure is reported on the job as `export_render_failed`. |

Export routes document their errors with `ExportError` and `ExportErrorDetail`,
whose code enum includes the full runtime code set including the three export
codes; the analysis contract keeps its previous error enum. See the
[generated OpenAPI contract](../tests/fixtures/web_v2/exports-openapi.json) and
the generated TypeScript types in `frontend/src/v2/exports-schema.d.ts`. The
analysis contract remains in [web-v2-analysis.md](web-v2-analysis.md).
