# Capability status

This is a source baseline, not a deployment receipt or permission to implement the
roadmap. The current integration ancestry includes merge
[`0b62a8a` (PR #13)](https://github.com/gh-slee/kurafolio/pull/13), which contains
the three UX-P0 slices. Domain contracts and development governance also include
[PR #16](https://github.com/gh-slee/kurafolio/pull/16). Later unmerged work is not treated as shipped. Tests linked
below describe executable coverage; this page does not claim they were all rerun
for a documentation change. See [TODO](../TODO.md) for remaining work and
[spec development](spec-development.md) for approval/ownership gates.

| Area | Current source and evidence | Planned / explicit limit |
|---|---|---|
| Storage and ownership | SQLite, host-initialized single owner and multiple independent portfolios: [storage](../src/kurafolio/web/storage.py), [auth](../src/kurafolio/web/auth.py), [Web tests](../tests/test_web.py). | PostgreSQL, browser registration, multi-user/household roles and tenant architecture changes require separate approved implementation/migration. |
| Shared parser pipeline | Current Wealthsimple holdings/Bull Bitcoin order formats, registry/SDK, explicit-context previews and regular CLI/browser preparation, mappings, exact approval and frozen reports: [built-ins](../src/kurafolio/source_builtin.py), [pipeline](../src/kurafolio/source_pipeline.py), [pipeline tests](../tests/test_source_pipeline.py), [publication tests](../tests/test_source_publication.py), [SDK](parser-sdk.md). | Parser protocol v2 is implemented; full product V2 is not. V1/v2 previews remain nonbooking. No universal CSV, extra real institution/provider, broker authentication, automatic installation or API synchronization is implied. |
| Developer domain contract | Opt-in frozen domain-v1 vocabulary, strict decimal/time codec and explicit one-way parser-v2 archive bridge: [contract](canonical-domain.md), [domain tests](../tests/test_domain_v1.py), [bridge tests](../tests/test_domain_bridge_v1.py). | Development-only shape/evidence contract, always nonbooking. No current route or SQLite binding adopts it; scoped UUID checks do not establish tenant auth, balances, valuation, persistence or full product V2. |
| Finance and history | Decimal/BTC precision, explicit observations/revisions, source-neutral reports and unknown/coverage boundaries: [source report](../src/kurafolio/source_report.py), [projection tests](../tests/test_source_projection.py), [wallet declaration tests](../tests/test_source_wallet_declarations.py). | Complete combined returns, broader income/corporate-action and tax models need evidence and separate contracts; missing data stays unknown. |
| Native/legacy support | Explicit native paths retain canonical-data omission guards; existing IDs, source evidence and frozen reports remain supported: [source projections](source-projections.md), [legacy compatibility tests](../tests/test_source_legacy_projection.py), [legacy Web adoption tests](../tests/test_web_legacy_adoption.py). | No silent rewrite/revaluation, dual writes or automatic private migration. Pre-checksum adoption is explicit and preserves original bytes with separate migration evidence. |
| Browser and reports | React analysis, full saved-report reader, grouped history, system/light/dark, three locales, ODS/Markdown/PDF and scoped exports: [frontend](web-frontend.md), [report reading](web-analysis-reports.md), [reader tests](../tests/test_web_report_document.py). | Full visual/analytics overhaul and the remaining UX-P1/P2 tracks are planned. Local pilots do not establish merged or deployed behavior. |
| UX-P0 | First-use guidance, evidence status/actions and staged import/recovery merged through PR #13: [onboarding tests](../frontend/tests/browser/onboarding.spec.ts), [status tests](../frontend/tests/browser/evidence-status.spec.ts), [import tests](../frontend/tests/browser/import-review.spec.ts), [ticket index](product-ux-review.md). | These bounded slices do not complete the whole UX redesign, numeric BTC-gap/coverage models or every future source-capability view. Deployment is a separate operator action. |
| Operations/distribution | Source-built Docker context, isolated jobs, full backup/empty-target restore and trusted-host adoption: [context helper](../scripts/docker_context.py), [backup tests](../tests/test_web_backups.py), [operations acceptance](web-release-acceptance.md). | Public prebuilt multi-architecture images/pull-only distribution (WEB-008) remain planned. A source build or local smoke check is not a public registry release or real-instance upgrade. |
| Optional PG foundation | Explicit candidate repositories, SQL precision/RLS/FKs, atomic receipt/outbox, leases/fencing and operator migrations: [contract](postgres-foundation.md), [repositories](../src/kurafolio/persistence/repositories.py), [tests](../tests/test_postgres_migrations.py). | Opt-in development infrastructure. Current Web/CLI remain SQLite; no authenticated registration, financial booking/valuation, provider cursor, full app recovery or personal migration is activated. Real-PG tests require explicit isolated configuration; skipped tests are not acceptance. |
| Optional V2 identity | Protected setup/invitation/authentication backend and own-scope candidate/job reads, merged through [PR #19](https://github.com/gh-slee/kurafolio/pull/19): [operator/API contract](web-v2-identity.md), [SQL tests](../tests/test_identity_transactions.py), [HTTP tests](../tests/test_web_v2_api.py). | Opt-in backend; the existing Web/CLI remain on SQLite. Browser setup, registration, sign-in and invitation pages: APP-011B. Since `0005_invite_status`, the `ingestion` profile distinguishes expired, revoked or used invitations from usable ones and reports a taken username on its field (APP-011I, [contract](web-v2-identity.md#invitation-status)); `identity` and `sources` instances keep the combined message. The profile, now at [`0012_market_fx`](web-v2-imports.md#explicit-0012-market-fx), stores each user's locale, time zone and reporting currency on the server (APP-011E, [contract](web-v2-identity.md#user-preferences)); `identity` and `sources` instances have no preferences routes. No financial import/export service or existing-data migration is activated. |
| V2 positions calculation | Pure accepted-position calculations, pinned-mapping PostgreSQL reads and literal oracles: [calculator](../src/kurafolio/projection/positions.py), [reader](../src/kurafolio/projection/accepted.py), [calculation tests](../tests/test_projection_positions.py), [PostgreSQL tests](../tests/test_projection_accepted_postgres.py). | [Read-only analysis routes](web-v2-analysis.md) on the ingestion profile use source-reported security values, stored or live public Bitcoin quotes and daily Bank of Canada, ECB and Taiwan central bank FX rates for all twelve display currencies. The [Stock/Bond page](web-frontend.md#v2-stockbond-page) shows securities, allocation and cash with a persistent reporting-currency preference. The [Crypto page](web-frontend.md#v2-crypto-page) shows tracked BTC-equivalent purchases, estimated value, monthly acquisitions and a source and network breakdown with the same preference. [Home and Total](web-frontend.md#v2-home-and-total-pages) show tracked value, with combined allocation and source coverage on Total. Stored account closures exclude closed holdings heads from the calculation and appear on `Calculation.closed_accounts`. No schema change or financial writes. |
| Market quotes | Quote adapter contract, deterministic fake provider, per-instance cache and rate limit, stale/unavailable fallback, operator configuration (off by default), the optional unofficial Yahoo chart adapter for Toronto and US listings, the PostgreSQL `wl_market` price and daily FX store, the separate schedule/on-demand refresh process, the two market routes and `GET /api/v2/currencies`: [operator guide](market-data.md), [contract](../src/kurafolio/market/contract.py), [tests](../tests/test_market_quotes.py). | The unofficial adapter can break without notice and its terms of use are the operator's responsibility. Prices and daily FX refresh only while the refresh process runs, with request-time fallback unless disabled; an official keyed provider is MKT-009E and history is MKT-009D. |
| V2 analysis exports | On-demand PDF, Excel, ODS and Markdown files from a pinned calculation on the ingestion profile, with owner-only in-memory jobs, escaping and exact spreadsheet values: [exports guide](web-v2-exports.md), [routes](../src/kurafolio/web_v2/exports.py), [renderers](../src/kurafolio/analysis_export/render.py), [HTTP tests](../tests/test_web_v2_exports.py), [workbook tests](../tests/test_workbook.py). | In-memory jobs and pins drop on restart; no migration, worker or durable files. Excel carries chart tables without native charts (RPT-104); CSV, JSON, PNG and ZIP are RPT-101, the panel is RPT-013B and legacy editions are RPT-020. |
| Development roles | Four repository role skills and human-operated [SDD workflow](spec-development.md); [discovery/privacy guide](agent-development.md). | Skills are optional development guidance, never runtime dependencies. Adoption/discovery does not dispatch agents, approve another spec, or prove independent QA. |

Current supported data includes normalized cash-flow CSVs and optional dated BTC
quantities as well as the two built-in source formats. Native securities remain
CAD/USD with twelve display currencies; en-CA/zh-TW/zh-CN contracts and frozen
historical language are preserved. The generic defaults remain English and
`actual_only`; proxy cost estimates require opt-in and cannot establish actual
acquisition costs. See [the manual](user-manual.md) for supported daily operations.


## Local V2 deployment

The [V2 MVP deployment](web-v2-deploy.md) builds from source and uses a separate
Compose project with PostgreSQL, the V2 browser API, the import worker and the
market price-refresh service (`refresh-market`). It starts with an empty
database, publishes only a loopback port and keeps restores quarantined. It
does not replace or migrate the SQLite app.

## Optional V2 source lifecycle

PLG-006, merged through [PR #22](https://github.com/gh-slee/kurafolio/pull/22),
adds the explicit `0003` sources backend profile:
[operator/API guide](web-v2-sources.md), [contract](../src/kurafolio/data_sources/contract_v1.py),
[lifecycle SQL](../src/kurafolio/persistence/source_schema.py),
[SQL tests](../tests/test_source_lifecycle.py), [HTTP tests](../tests/test_web_v2_sources.py)
and [native test-only harness](../tests/test_source_harness.py). Independent
implementation review is accepted; all seven
[merged-main CI jobs](https://github.com/gh-slee/kurafolio/actions/runs/40914248281)
passed on `4867f02`. This source baseline does not establish deployment or a data migration. Inert catalogs, user-version
confirmation and reusable connections do not import financial facts. Default
SQLite and the optional `0002` identity profile remain separate. The browser Parser Plugin Store
(`/app/sources`, APP-011C) manages enablement and connections on this profile and
imports nothing. The trial [V2 Import Data page](web-frontend.md#v2-import-data-page)
(APP-011J) uploads, reviews, confirms and lists imports that only add new data.
It refuses changes to saved data, files with two accounts of the same type and
later Bull Bitcoin order exports with a new order until APP-011D and IMP-143.
Full V2 upload/financial acceptance, the remaining frontend pages, reporting
parity and existing-ledger migration remain later stages. The fake offline API
is not an available live provider.

## V2 CSV acceptance under implementation

The operator migration installs the ingestion database functions and grants under
`0004_ingestion`. The explicit [ingestion API profile](web-v2-imports.md) serves
eight authenticated JSON routes for import sets, previews and receipts, including
signed pagination and confirmation, and one authenticated binary upload route
with optional mTLS handoff. The dedicated import worker and trusted
launcher are implemented with unit, opt-in PostgreSQL and Docker Desktop
containment tests in [the worker guide](web-v2-import-worker.md); the worker runs
parser2 members only and refuses native discovery with
`import_evidence_unsupported`. The [activation command](web-v2-import-worker.md#activate-an-instance)
verifies the served schema and launcher receipt before enabling imports. It does
not finalize restores, rotate credentials or deactivate an instance. Native
discovery in the child (IMP-007Z) remains unfinished; the worker's prepare step
builds the preview of a normalized set. The trial [V2 Import Data page](web-frontend.md#v2-import-data-page)
(APP-011J) now provides the browser upload, review, confirmation and history
workflow for CSV files that only add new data. It refuses any change to saved
data, older files, two accounts of the same type and later Bull Bitcoin order
exports with new orders for the reasons recorded in that page's limits; the
existing application remains the main record until IMP-109 and ANL-112. No new
financial booking rule or workspace migration is activated.
