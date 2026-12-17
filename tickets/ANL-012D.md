---
id: ANL-012D
title: Build the V2 Total page and Home
priority: P0
status: done
type: feature
parent: ANL-012
depends_on: [ANL-012C]
resources: [frontend-analysis, frontend-i18n, frontend-shell]
risk: medium
size: M
agent_tier: standard
gate: owner
gate_approval: "owner 2026-11-10, V2 MVP scope as written in this ticket"
review: independent
branch: ticket/anl-012d-build-the-v2-total-page-and-home
pr: https://github.com/gh-slee/kurafolio/pull/197
spec:
spec_approved: sha256:9ec8c0bf66ad2592e749a91dc7b86a4d526ba0a2d8dc537c8561ec29f9c517fc
updated: 2026-12-16
---

# ANL-012D: Build the V2 Total page and Home

## Goal

A V2 user lands on Home to see what they track and what to do next, and opens Total for the combined picture. The shipped Overview is the screen the approved direction calls overwhelming; Home replaces it with the value, the split and one next action.

## Context

### Current behaviour

- No V2 page exists. The shipped UI talks only to `/api/v1` (`frontend/src/lib/api.ts`).
- Nearest shipped page: Overview (`frontend/src/components/analysis.tsx:60-176`). Observed 2026-11-10: the value is followed by "Evidence for this saved edition", "Next steps (4)" and "Saved evidence and checks"; a "Report edition" selector sits in the header. APP-011 bans these concepts from Home.
- Data: `GET /api/v2/analysis/total` from ANL-012A.

### Found while planning, 2026-12-11 at `8c1d185`

- Dependencies:
  - ANL-012A (#127) and ANL-012B (#152) are merged. ANL-012B shipped the shared toolbar (`frontend/src/v2/analysis-toolbar.tsx`, `analysis-toolbar-model.ts`), `analysis-format.ts`, `preferences.ts`, the Stock/Bond page (`investments.tsx`, `investments-model.ts`) and `analysis.css`.
  - ANL-012C (`depends_on`) is `ready` and not built. It waits for ANL-115, which a builder holds. Its merged Build plan adds pieces this plan reuses: `useAnalysisDocument` in `frontend/src/v2/analysis-page.tsx` (typed for `"crypto"` only, "ANL-012D may widen it"), `export` on `FigureStatus` and `MoneyFigure` in `investments.tsx`, `btcQuantity` in `analysis-format.ts`, an optional `formatValue` prop on `chart-view.tsx`, the `/app/crypto` mount in `shell.tsx` and a crypto mock in `v2-shell.spec.ts`. None of these exist on `main` today.
  - APP-011H (the source-aware "Enable a source" rule) is `ready`. Its scope covers Stock/Bond, Exposures and Crypto only, not Home or Total. It holds `frontend-shell`.
  - MKT-009B (stored prices, market refresh route) and MKT-009D (daily value series) are not built. ANL-012B Decisions needed items 1 and 2 settled what the toolbar's Refresh and the value history do until then.
  - RPT-013B (download panel) depends on the toolbar's `download` slot and is not built.
- The total route (`src/kurafolio/web_v2/analysis.py`, `projection/positions.py`):
  - The query is exactly `currency=CAD|USD|TWD`. The document is `TotalAnalysis` (`frontend/src/v2/analysis-schema.d.ts:393`), the same shape as `SecuritiesAnalysis` with `scope: "total"` and no `crypto` detail.
  - `rows` holds `securities`, `cash`, `crypto` and `unsupported` rows. `lines` holds `securities`, `cash` and `crypto` in that order, plus `unsupported` when such rows exist (`analysis.py:271-282`).
  - The top-level `value` Figure is the server's sum over every row, cash included (`positions.py:285`). `cost` and `unrealized_gain` leave cash out. The page never needs to add lines or rows to get the total.
  - Bitcoin is counted once by construction. A crypto balance observed in a crypto-role account is never a row (`positions.py:151-153`); only purchase groups and crypto holdings in other accounts are rows. A Bitcoin ETF is a `securities` row.
  - A class with no rows still has its line. Its Figure is `unavailable` with reason `no_positions` for securities and cash, and `no_eligible_acquisitions` for crypto (`analysis.py:157-159,276`). An empty document has `value`, `cost` and `unrealized_gain` `unavailable` with `no_positions`.
  - `assumptions` on the total route is the whole calculation's list (`analysis.py:284`): `acquisitions_assumed_held` when a crypto row exists, `missing_from_newer_snapshot_is_sold` when a snapshot's coverage is not complete, and `sales_counted` and `crypto_fees_not_deducted` when they apply.
  - `observations` lists every holdings snapshot except funding accounts, including crypto-role balance snapshots that add no row. An observation has only `account_id`; an account that appears only in observations has no label in the document.
  - The document has no purchase or sale times. A crypto row's `value_as_of` is the quote time. The newest purchase time is only in `crypto.activities[].occurred_at` on the crypto route (Decisions needed, item 5).
  - A crypto row's native `value` is in the quote currency (USD). A crypto instrument has a `symbol` and `network`; its `currency` may be null (`domain/validation_v1.py:436-438`). Grouping by `row.value.currency` would list Bitcoin as USD (Decisions needed, item 3).
- Frontend facts:
  - The shell renders `/app` and `/app/total` through `placeholder(...)` with "This page is under development." and no "Enable a source" (`shell.tsx:195-213`, route table `:278-311`).
  - `v2-shell.spec.ts:134-139` asserts that `/app` and `/app/total` show no "Enable a source" link, and `:141-160` asserts Home shows none of the APP-011 banned terms, including `/portfolio/i` and `/edition/i`. It mocks only the securities route.
  - `investments-model.ts` `allocation()` sums only `securities` and `cash` rows, and `headline()`, `cashRows()` and `keyFigures()` are typed for `SecuritiesAnalysis`. `figureValue`, `reasonMessage` and `historyAxis` are exported. `reasonMessage` covers every assumption, gap and reason code.
  - The seven banned Home terms of AC-04 are V1 catalog strings: `evidenceStatusTitle`, `incomplete`, `status.carried_forward`, `status.provided`, `evidenceNextActions`, `evidenceDetails` and `edition`. All three catalogs have these keys.
  - `frontend/scripts/capture-readme.mjs:400-404` captures the phone menu over `/app` as `web-v2-shell-phone.png`, so Home content may show behind the menu.

## Requirements

### Expected behaviour

- Home (`/app`): tracked value in the reporting currency, securities and crypto split, last source and price update, one primary next action (enable a source, import, or refresh), and one line for estimate or partial status with detail on demand.
- Total (`/app/total`): known-valued subtotal, complete total only when determinable, allocation by asset class, account and currency, source coverage, value history with observation and revaluation distinguished.
- First use: Home shows no fabricated zero; it leads to enabling a source.
- Loading keeps the page structure and never shows 0 before a response. Empty, partial, stale and error states each state what is missing and offer one next action.

### Scope

- In scope: the two pages, locale keys, tests.
- Out of scope: contract changes (return them to ANL-012A), exports (RPT-013B), drill-downs (ANL-107), performance or contribution figures (ANL-102).

### Implementation notes

- Reuse `frontend/src/components/data-table.tsx`, `chart.tsx`, `ui/button.tsx`, `lib/format.ts`, `lib/i18n.tsx`, `lib/theme.tsx` and the tokens in `frontend/src/styles.css`. Read [DESIGN.md](../DESIGN.md), [PRODUCT.md](../PRODUCT.md) and [web-frontend.md](../docs/web-frontend.md).
- Browser tests intercept `/api/v2` with Playwright `page.route`, as `frontend/tests/browser/onboarding.spec.ts` does for `/api/v1`, until a synthetic V2 fixture exists.
- Add locale keys to all three catalogs in one block named for this ticket; rebase before the PR.
- Use the shared toolbar from ANL-012B on Total. Home has no toolbar.
- Currencies are alternative equivalents; never add CAD, USD and TWD figures.
- Value growth is not a return; the history caption says so, as the shipped History page does.

### Visual direction

- Owner-confirmed direction (2026-11-10): a consumer-clear top with analyst depth below. The owner finds a minimal tracker layout too simple and prefers the clarity of a retail brokerage portfolio page.
- Order on Stock/Bond, Crypto and Total, same skeleton on all three: (1) one large value with its change in amount and percent; (2) a full-width value chart with range buttons (1 week, 1 month, 3 months, 1 year, all); (3) a row of key figures (cost, unrealized gain, cash, last updated); (4) allocation by account, asset class and currency; (5) holdings table with quantity, price, market value, cost, gain and weight, sortable and searchable; (6) deeper analysis below.
- Until MKT-009 delivers daily prices, the headline shows value and unrealized gain, and the chart plots import dates; "change today" and the daily line appear when daily prices exist. Never show a fabricated change.
- Layout patterns only. Do not copy another product's colours, icons, assets or wording; keep the tokens in [DESIGN.md](../DESIGN.md).

## Acceptance criteria

- [ ] AC-ANL-012D-01: Given a new user with no source enabled, then Home shows no amount and one action leading to Sources.
- [ ] AC-ANL-012D-02: Given securities only, then Home and Total show the securities value and Crypto as "not tracked yet".
- [ ] AC-ANL-012D-03: Given both, then Total counts Bitcoin once and equals the mocked oracle in each currency.
- [ ] AC-ANL-012D-04: Home contains none of: "Evidence for this saved edition", "Partial source scope", "Carried forward", "Provided", "Next steps", "Saved evidence and checks", "Report edition", in any locale.
- [ ] AC-ANL-012D-05: Given a partial total, then the known subtotal and a single partial marker are shown; detail opens on demand.
- [ ] AC-ANL-012D-06: Keyboard reachable with visible focus, one `h1`, labelled controls, chart data available as a table, no colour-only meaning; en-CA, zh-TW, zh-CN; light and dark; 375 px and 1024 px.

### Tests

- Browser specs `frontend/tests/browser/v2-home.spec.ts` and `v2-total.spec.ts`, including the banned-text assertion per locale.

## Build plan

- Based on: `main` at `8c1d185`. ANL-012A and ANL-012B are merged. ANL-012C, ANL-115, APP-011H, MKT-009B, MKT-009D and RPT-013B are not.
- Status: on 2026-12-11 the owner chose option (a) of each of Decisions needed items 1 to 5, so this plan implements those options as decided rules. `frontend-shell` is in `resources`, with the owner's confirmation in the Log. The ticket can be claimed once this plan (PR #187) is merged to `main` and ANL-012C is merged with the pieces listed under "Wait for ANL-012C".
- Wait for ANL-012C: `depends_on` holds this ticket until ANL-012C is `done`. Before Part A, check on `origin/main` that ANL-012C shipped what this plan reuses (Context, "Dependencies"): `useAnalysisDocument` in `analysis-page.tsx`, exported `FigureStatus` and `MoneyFigure`, `btcQuantity`, and the `/app/crypto` mount and crypto mock in `v2-shell.spec.ts`. If a name or signature differs, follow "Stop and ask if".
- Shape: two pages, Home at `/app` and Total at `/app/total`, built only from the merged `/api/v2/analysis/total`, `/api/v2/analysis/crypto` (times only, Decisions needed item 5) and `/api/v2/me/preferences` routes, the ANL-012B toolbar and the ANL-012C hook. A pure model module holds every derivation so Vitest can test it without a DOM. No backend, contract or generated-type change.
- Build order: Part A (pure model and unit tests), Part B (data and page states), Part C (Home), Part D (Total), Part E (browser specs, shell spec, captures and docs). One pull request.

### Files

- `frontend/src/v2/total-model.ts` (new): the derivations of both pages (Part A).
- `frontend/src/v2/investments-model.ts`: type-only change. Add `export type PositionsDocument = SecuritiesAnalysis | TotalAnalysis` and `export type TotalAnalysis = Schema["TotalAnalysis"]`, and widen the parameter type of `figureValue`'s callers `headline` and `cashRows` to `PositionsDocument`. Plan amendment, round 2: also widen `keyFigures` to `PositionsDocument`; Total reads only its `cost` and `gain` (with `counts`), never its `accounts` or `lastSourceDate`, which count Stock/Bond rows only (`investments-model.ts:56-73`). No behaviour changes; `v2-investments.test.ts` must pass unchanged.
- `frontend/src/v2/analysis-page.tsx` (from ANL-012C): widen `useAnalysisDocument`'s `scope` to `"crypto" | "total"` and its document type parameter to `CryptoAnalysis | TotalAnalysis`. Plan amendment, round 2: make it generic over the scope, `useAnalysisDocument<S extends "crypto" | "total">(me, scope: S, sourceTimes: (doc: AnalysisDocuments[S]) => string[], options?)` with `type AnalysisDocuments = { crypto: CryptoAnalysis; total: TotalAnalysis }`, so `doc` is typed `AnalysisDocuments[S] | undefined` and neither page narrows a union. Return the selected `currency` (the value already used in the analysis query key, `analysis-page.tsx:40,52`) next to the existing fields (Q5). Add an optional fourth parameter `options?: { alsoRefetch?: () => void }` (Part B, "Refresh and Retry"). The crypto behaviour stays as ANL-012C built it: `crypto.tsx` keeps its three-argument call.
- `frontend/src/v2/home.tsx` (new): the Home page (Parts B and C).
- `frontend/src/v2/total.tsx` (new): the Total page (Parts B and D).
- `frontend/src/v2/analysis.css`: Home layout (value card, split list, status line, action) and any Total layout the existing classes do not cover, using existing tokens only.
- `frontend/src/v2/shell.tsx`: `/app` renders `<HomePage me={me} />` and `/app/total` renders `<TotalPage me={me} />`, each keyed by user and portfolio ID as `InvestmentsPage` and `CryptoPage` are (`shell.tsx:302-310` at `3e08c81`). The other routes do not change. Decisions needed, item 1, covers the `frontend-shell` resource.
- `frontend/src/locales/en-CA.json`, `zh-TW.json`, `zh-CN.json`: one contiguous block of `anl012d.*` keys, the same keys in all three. Reuse the `anl012b.*` toolbar, status, reason and column keys, the `wlP0011a.*` navigation and "Enable a source" keys and the `anl012c.*` network keys as they are.
- Tests:
  - `frontend/tests/v2-total.test.ts` (new, Vitest).
  - `frontend/tests/browser/v2-home.spec.ts` and `v2-total.spec.ts` (new, Playwright).
  - `frontend/tests/browser/v2-shell.spec.ts`: mock the total route (Part E).
- Captures: `frontend/scripts/capture-readme.mjs` mocks the total route in `captureV2Shell` and adds two captures at 1440 px in light mode from fixture B, `assets/readme/web-v2-home.png` and `assets/readme/web-v2-total.png` (full page). Recapture `web-v2-shell-phone.png`, because Home now shows behind the menu; commit it only if it changed. Add the rows to `assets/readme/README.md`, the images and alt text to `README.md` after the Stock/Bond image, and the two paths to the allowlist in `scripts/check_publication.py:98-99`. Review each image at full size before committing.
- Docs:
  - `docs/web-frontend.md`: after "V2 Stock/Bond page" (and ANL-012C's "V2 Crypto page"), add "V2 Home and Total pages": what each shows, the next-action rule, the currency rule for crypto, source coverage, the times read from the crypto route and the browser mocks. Update the sentence that lists which pages still offer "Enable a source".
  - `docs/capability-status.md`: the "V2 positions calculation" row names Home and Total next to the other pages.

### Part A: pure model

`total-model.ts`. Every sum and ratio uses `AnalysisDecimal` and `share` from `analysis-format.ts`; `chartNumber` is for plotting only. Import `figureValue`, `reasonMessage`, `Reason`, `TotalAnalysis` and `PositionsDocument` from `investments-model.ts`; do not copy them.

```ts
type AssetClass = "securities" | "cash" | "crypto" | "unsupported";
type FigureValue = ReturnType<typeof figureValue>;
type Activity = { account_id: string; occurred_at: string };   // from CryptoAnalysis["crypto"]["activities"]

export function totalPageState(doc: TotalAnalysis): "content" | "noHoldings" | "empty";
export function classLines(doc: TotalAnalysis): {
  assetClass: AssetClass; tracked: boolean; figure: FigureValue;
  counted: number; positions: number; share: string | null }[];
export function totalHeadline(doc: TotalAnalysis): {
  label: "total" | "known" | "none"; value: FigureValue; gain: FigureValue; gainPercent: string | null };
export function homeSummary(doc: TotalAnalysis, activities: Activity[] | null): {
  value: FigureValue; split: ReturnType<typeof classLines>;
  sourceTime: string | null; checked: string;
  status: { kind: "partial" | "estimate"; reasons: Reason[] } | null;
  action: "enableSource" | "importFile" | "refresh" };
export type TotalAllocationBy = "account" | "class" | "currency";
export function totalAllocation(doc: TotalAnalysis, by: TotalAllocationBy): {
  groups: { key: string; label: string; crypto: boolean; amount: string; share: string | null }[]; unvalued: number };
export type TotalHolding = { key: string; assetClass: AssetClass; holding: string;
  ticker: string | null; symbol: string | null; accountId: string;
  account: string; quantity: string | null; btcEquivalent: boolean; native: { amount: string; currency: string } | null;
  value: string | null; cost: string | null; gain: string | null; weight: string | null;
  basis: string | null; asOf: string | null; reasons: Reason[]; hasGaps: boolean };
export function totalHoldings(doc: TotalAnalysis): TotalHolding[];
export function filterTotalHoldings(rows: TotalHolding[], f: { query: string; accountId: string; assetClass: string }): TotalHolding[];
export function sourceCoverage(doc: TotalAnalysis, activities: Activity[] | null): {
  accounts: { accountId: string; label: string; classes: AssetClass[];
    snapshot: { observedAt: string; status: "complete" | "partial" | "unknown" } | null;
    latestTransaction: string | null; valued: number; holdings: number }[];
  snapshotOnly: number };
export function hasCryptoRows(doc: TotalAnalysis): boolean;   // any row with asset_class "crypto"
```

- `totalPageState`: `content` when `rows` is not empty; `noHoldings` when `rows` is empty and `observations` is not; `empty` otherwise. This is ANL-012B `pageState` applied to every class (ANL-012B Decisions needed item 4).
- `classLines`: one item per `doc.lines` entry, in the server's order.
  - `tracked` is true when at least one row has that `asset_class`. A line with `tracked` false is shown as "Not tracked yet", whatever its reasons (AC-02).
  - `figure` is `figureValue(line.value)`. `counted` and `positions` are `line.value.counted_count` and `line.value.position_count` (round 2: `ClassLine` has only `asset_class`, `native_known` and `value`, `analysis-schema.d.ts:154-164`).
  - `share` is `share(figure.amount, doc.value.known_subtotal)` when `figure.amount` is not null, else null.
  - The page never adds the lines; the total is always `doc.value`.
- `totalHeadline`: `label` is `total` when `doc.value.status` is `available`, `known` when `partial` and `none` when `unavailable`. `value`, `gain` and `gainPercent` follow ANL-012B `headline` (call it; it accepts `PositionsDocument`).
- `homeSummary`:
  - `split` is `classLines(doc)`.
  - `sourceTime` is `newestSourceTime` over every `observations[].observed_at` and, when `activities` is not null, every `activities[].occurred_at` (Decisions needed, item 5).
  - `checked` is `doc.valuation_time`.
  - `status`: when `doc.value.status` is `partial` or `unavailable` and the page state is `content`, `{ kind: "partial", reasons: [...value.reasons, ...assumptions] }` without repeats. Otherwise, when `assumptions` is not empty, `{ kind: "estimate", reasons: assumptions }`. Otherwise null. There is at most one status line (AC-05).
  - `action`: `enableSource` for `empty`, `importFile` for `noHoldings`, `refresh` for `content`.
- `totalAllocation`, over `securities`, `cash` and `crypto` rows (`unsupported` rows have no value and count in `unvalued`, as do rows with a null `value_converted`):
  - `account`: key `account.id`, label `account.label`.
  - `class`: key `asset_class`; the page localizes it.
  - `currency` (Decisions needed, item 3): a `crypto` row with `btc_equivalent` true groups under key `BTC`; another `crypto` row groups under `instrument.symbol ?? instrument.id`; every other row groups under `row.value.currency`. The page labels crypto groups `anl012d.cryptoAsset` ("{symbol} (crypto)").
  - Round 2: every group carries `crypto`, true only for a currency-view group built from `crypto` rows (false in the account and class views). A crypto group's `key` is `"crypto:" + symbol` and its `label` is the symbol (`BTC`, or `instrument.symbol ?? instrument.id`), so a coin symbol never merges with a fiat currency code. A fiat group's `key` and `label` are the currency code. The page uses `crypto` to choose `anl012d.cryptoAsset`.
  - Sort and share follow ANL-012B `allocation`: amount descending, then label; share of the sum of the grouped amounts.
- `totalHoldings`: one item per `securities`, `crypto` or `unsupported` row. Cash rows go to the cash table through ANL-012B `cashRows`.
  - `holding` is `ticker ?? symbol ?? instrument.id`. `key` is `account.id + ":" + instrument.id`.
  - `ticker` and `symbol` are `instrument.ticker` and `instrument.symbol`, kept nullable, as ANL-012B `holdingRows` keeps them (`investments-model.ts:83-86`; round 2, Q3). `filterTotalHoldings` matches them, and Part D's quantity cell and BTC-equivalent badge read `symbol`.
  - `weight` is `share(value_converted, doc.value.known_subtotal)`.
  - `reasons`, `hasGaps`, `basis` and `asOf` follow ANL-012B `holdingRows`.
- `filterTotalHoldings`: case-insensitive substring match on holding, ticker, symbol and account label; exact match on account ID and asset class; an empty filter matches all.
- `sourceCoverage` (Decisions needed, item 4):
  - One item per distinct `row.account.id`, label `row.account.label`, sorted by label.
  - `classes`: the distinct asset classes of that account's rows, in the order securities, cash, crypto, unsupported.
  - `snapshot`: the observation for that `account_id` with the newest `sourceTime` sort key, with its `coverage_status`; null when there is none. An `other` token sorts last among that account's observations.
  - `latestTransaction`: `newestSourceTime` of that account's `activities[].occurred_at`, or null when `activities` is null or has none.
  - `valued`: that account's rows with a non-null `value_converted`. `holdings`: that account's rows.
  - `snapshotOnly`: the number of distinct `observations[].account_id` with no row. These accounts have no label in the document, so they are counted, not listed.

### Part B: data and page states

- Both pages call `useAnalysisDocument(me, "total", sourceTimes)` with `sourceTimes = (doc) => doc.observations.map((o) => o.observed_at)`, as Stock/Bond passes. They share one query key, `["v2", me.user.id, me.portfolio.id, "analysis", "total", currency]`, so moving between Home and Total reuses the cached document.
- Purchase times (Decisions needed, item 5): when `hasCryptoRows(doc)` is true, each page also runs `useQuery` with the Crypto page's key `["v2", me.user.id, me.portfolio.id, "analysis", "crypto", currency]`, `read<CryptoAnalysis>("/analysis/crypto?currency=" + currency)`, the same `staleTime`, `refetchOnWindowFocus` and `retry` settings as the hook, and `enabled` only then. `currency` here is the hook's returned `currency` (round 2, Q5), never `doc.report_currency`, which can still be the previous currency while a switch is pending or after it failed (`analysis-page.tsx:56,62-70`). The pages read only `crypto.activities[].account_id` and `occurred_at` from it, passed as `activities`. While it loads or after it fails, `activities` is null: the times show "—" and no error, loading marker or retry appears for it. No amount, count or status from that document is shown or used. Round 2, Q4: `activities` is `crypto.isError ? null : crypto.data?.crypto.activities ?? null`, so a failed refetch after an earlier success also gives null and "—", as Decisions needed item 5(a) says ("a failed read shows "—"").
- Home has no toolbar and no currency selector. It uses the saved reporting currency through the hook (`analysisCurrency`). Total renders the hook's `toolbar` element unchanged.
- Refresh on both pages calls the hook's `refresh` (the analysis refetch, ANL-012B Decisions needed item 1) and, when enabled, refetches the crypto query too. No import, market or source route is called.
- Refresh and Retry (plan amendment, round 1, Q2):
  - The hook's `refresh` becomes `() => { void analysis.refetch(); options?.alsoRefetch?.(); }`. The hook passes this one callback to the toolbar's `onRefresh` and returns it as `refresh`, so the toolbar's Refresh, the toolbar's stale-state Retry (`analysis-toolbar.tsx:50,75`), Home's Refresh and Retry and both pages' `PageError` Retry all run it. Without `options` it equals today's callback, so the Crypto page does not change.
  - Home and Total pass `alsoRefetch: () => void client.refetchQueries({ queryKey: cryptoKey, type: "active" })`, where `client` is `useQueryClient()` and `cryptoKey` is the crypto query key of the purchase-times bullet. `type: "active"` skips the query while `enabled` is false, so no crypto request is sent when the document has no crypto row. The callback reads the key, not the `useQuery` result, so it can be built before that `useQuery` call.
  - The toolbar's `fetching`, `failed` and stale states keep following the analysis query only. A crypto refetch shows no marker and its failure shows no error; after a failure `activities` is null and the times show "—", as the purchase-times bullet says (round 2 corrects the round 1 wording here).
  - Do not change `analysis-toolbar.tsx` or its props.
- Page states on both pages:
  - Loading, no data: the `h1`, then `aria-busy` placeholders (on Total the disabled toolbar and each section `h2`; on Home the value card and the split). No number renders, and in particular no `0`.
  - `empty`: `PageEmpty` with `anl012d.noData` ("Nothing is tracked yet. Enable a source, then import a file.") and one action, the `wlP0011a.enableSource` link to `/app/sources`. No amount, toolbar figure or split renders.
  - `noHoldings`: `PageEmpty` with `anl012d.noHoldings` ("Your imports have snapshots but nothing that can be counted yet.") and one action, the `anl012b.importFile` link to `/app/import`.
  - Error, no data: `PageError` with `anl012b.instanceNotReady`, `anl012b.analysisUnavailable` or `anl012d.analysisFailed` ("Couldn't load your tracked value."), and Retry.
  - Error with data: on Total the toolbar's `stale` state; on Home the status area shows `anl012b.refreshFailed` as `role="alert"` and the primary action reads `anl012b.retryRefresh`. Values stay.
  - Precedence (round 2, Q6): the page state of the shown document decides first. With a document, `empty` and `noHoldings` render their `PageEmpty` and one action even when the last refetch failed, with no toolbar, alert or Retry; "Error with data" applies only to `content`. This is the order Stock/Bond and Crypto use (`investments.tsx:179-201`, `crypto.tsx:66-91`): document first, then `PageEmpty` for a non-content state, then `PageError`, then loading.
- The pages never read the source catalog. Data in the document is always shown (APP-011H is not needed here).

### Part C: Home

- Order: `h1` `wlP0011a.home` ("Home", `tabIndex={-1}`), then the value card, the split, the times, the status line and the primary action.
- Value card: `anl012d.trackedValue` ("Tracked value") above `amount(value.amount, doc.report_currency, locale)`, or "—" when null. Use `amount()`, not `MoneyFigure`, because the status line below is the page's only partial marker (AC-05). No change amount, gain or percent.
- Split: a `<dl>` with one item per `split` entry. Labels: `anl012b.securities`, `anl012b.cashClass`, `anl012d.crypto` ("Crypto") and `anl012d.unsupported` ("Other holdings"). The value is `amount(figure.amount, report_currency, locale)`; a line with `tracked` false reads `anl012d.notTracked` ("Not tracked yet") with no amount; a tracked line with a null amount reads "—". A split line carries no status marker of its own, so the page has one partial marker at most.
- Times: `anl012d.sourceUpdated` ("Holdings updated {time}") with `date(sourceTime)`, or "—", and `anl012b.lastChecked` ("Prices and rates checked {time}") with `date(checked)`.
- Status line, only when `status` is not null: a native `<details>`. Its `<summary>` reads `anl012b.partial` ("Partial") for `partial` or `anl012d.estimate` ("Includes estimates") for `estimate`. Its body lists `reasonMessage` texts. No code is shown.
- Primary action, exactly one per state: the `Button` of Part B, or for `content` a `Button` `anl012b.refresh` ("Refresh") that calls `refresh` and is disabled while fetching. Home renders no other link or button inside `main`.
- Home text must contain none of the AC-04 terms in any locale, and none of `portfolio` or `edition` (the APP-011A check in `v2-shell.spec.ts`). Check each `anl012d.*` value used on Home against the V1 values of the seven keys named in Context.

### Part D: Total

- Order:
  1. `h1` `wlP0011a.total` ("Total", `tabIndex={-1}`)
  2. toolbar
  3. headline
  4. value history
  5. key figures
  6. allocation
  7. holdings
  8. cash
  9. source coverage

  Sections 4 to 9 each have an `h2`.
- Headline: for `label` `total`, `anl012d.totalValue` ("Total value") above `MoneyFigure` of `value`. For `known`, `anl012d.knownValue` ("Known value") above `MoneyFigure` of `value`, which shows the one `FigureStatus` "Partial" with the value reasons. For `none`, `anl012d.knownValue` with "—" and "Not available". The word "Total" never labels a known subtotal. Then the `anl012b.gain` line with `MoneyFigure` of `gain` and the percent when known. No change amount.
- Value history: `ValueHistory` from `investments.tsx` with `points={[]}` (Decisions needed, item 2). When MKT-009D supplies points, its ticket adds the caption `anl012d.notReturn` ("Value changes include new purchases and imports. They are not investment returns.") under the chart; add the key now so that ticket reuses it, but do not render it with an empty history.
- Key figures (`h2` `anl012b.keyFigures`), a `<dl>`:
  - `anl012b.cost` and `anl012b.gain`, each `MoneyFigure` with `anl012b.counts` when partial, as on Stock/Bond.
  - `anl012d.cash` ("Cash"): `MoneyFigure` of the `cash` line's Figure, or `anl012d.notTracked` when the line is not tracked.
  - `anl012d.sourceUpdated` with `date(homeSummary(doc, activities).sourceTime)`.
- Allocation (`h2` `anl012b.allocation`): three groups as on Stock/Bond, each a horizontal bar `Chart` titled with the currency next to a `DataTable` with `labelledBy` and the columns Group, `Value ({report_currency})` and Share.
  - By asset class uses `classLines`, not row sums, so the class amounts are the server's line Figures. Columns Group, `Value ({report_currency})`, Share and Status. A line with `tracked` false shows `anl012d.notTracked` in the Value cell and no bar; a partial line shows its known amount with `FigureStatus` "Partial".
  - By account and by currency use `totalAllocation`. Currency groups for crypto read, for example, "BTC (crypto)".
  - When `unvalued > 0`, reuse `anl012b.oneUnvalued` and `anl012b.unvalued`.
- Holdings (`h2` `anl012b.holdings`): a `DataTable` with `labelledBy`, a labelled search field (`anl012b.search`), an account `<select>` (`anl012b.allAccounts` first) and an asset class `<select>` (`anl012d.allClasses` first).
  - Columns: Holding, `anl012d.assetClass` ("Asset class"), Account, Quantity, Native value, `Value ({report_currency})`, `Book cost ({report_currency})`, `Unrealized gain ({report_currency})`, Weight, Status.
  - Quantity: `btcQuantity(quantity)` plus the symbol for a `crypto` row; `quantity()` from `lib/format.ts` otherwise. A BTC-equivalent row whose symbol is not `BTC` adds `anl012c.btcEquivalent`.
  - Amounts use `plainAmount`. A null shows "—" with its status, never 0. Status follows the ANL-012B holdings column.
  - No price column (ANL-012B choices, item 4).
- Cash (`h2` `anl012b.cash`): the ANL-012B cash table from `cashRows(doc)` with the `cash` line subtotal. When there is no cash row, the section shows `anl012d.notTracked`.
- Source coverage (`h2` `anl012d.coverage`, "Source coverage"):
  - First, one line per tracked `classLines` item: `anl012d.classValued` ("{class}: {counted} of {positions} holdings valued").
  - Then a `DataTable` with `labelledBy` and the columns Account, `anl012d.holds` ("Holds", the classes in words joined with ", "), `anl012d.snapshot` ("Holdings snapshot": `date(observedAt)` and the coverage in words, `anl012d.coverageComplete` "complete", `anl012d.coveragePartial` "partial" or `anl012d.coverageUnknown` "coverage unknown"; "—" when null), `anl012d.latestTransaction` ("Latest transaction": `date(...)` or "—") and `anl012d.valued` ("Valued": "{valued} of {holdings}").
  - When `snapshotOnly > 0`: `anl012d.snapshotOnly` ("{n} more accounts have a snapshot with nothing counted."), with a `One` form for 1.
- Never render `references.btc.source`, `references.fx`, `calculation_id`, `fact_generation` or any internal code.

### Part E: tests, captures and docs

- Browser fixtures (shared by `v2-home.spec.ts` and `v2-total.spec.ts`; put them in one helper module under `frontend/tests/browser/` if both specs need them):
  - Each total mock is typed `TotalAnalysis` and each crypto mock `CryptoAnalysis`, so drift from the contract fails `tsc`.
  - Preferences mock as in `v2-investments.spec.ts` (stateful, revision checked).
  - Intercept `**/api/v2/analysis/total?*`, `**/api/v2/analysis/crypto?*` and `**/api/v2/me/preferences`. Assert that no `/api/v1`, `/api/v2/import`, `/api/v2/sources` or `/api/v2/analysis/securities` request is sent.
- Fixture B (synthetic; rates 1.25 CAD and 32.00 TWD per USD; `valuation_time` `2026-12-01T15:00:00.000000Z`; BTC quote USD 100000.00 as of `2026-12-01T14:59:00+00:00`):
  - Account A1 "Example TFSA" (role `investment`) and account X1 "Example Exchange" (role `crypto`). Plan amendment, round 1, Q1: `AnalysisAccount.role` is `"investment" | "crypto" | "funding"` (`analysis-schema.d.ts:81`), and the Stock/Bond fixtures use `investment` for securities accounts (`v2-investments.spec.ts:13,19`, `v2-investments.test.ts:54`). A1's holding rows keep `asset_class` `securities` and `cash`.
  - XEQT (XTSE) in A1: quantity 100, native value CAD 3200.00, `value_basis` `source_reported`, codes `["source_reported_value"]`, cost CAD 2800.00, gain CAD 400.00, `value_as_of` `2026-11-28`.
  - Cash in A1: CAD 300.00, `value_basis` `par`, `cost_status` `not_applicable`, `value_as_of` `2026-11-28`.
  - BTC (`bitcoin`) in X1, `btc_equivalent` true: quantity `0.010`, native value USD 1000.00, `value_basis` `quote`, cost CAD 1000.00, gain CAD 250.00, `value_as_of` `2026-12-01T14:59:00+00:00`.
  - `observations`: A1 `2026-11-28` (complete, 2) and X1 `2026-11-30` (complete, 1). X1's is a crypto balance snapshot and adds no row.
  - `assumptions` `["acquisitions_assumed_held"]`, `gaps` `[]`. All Figures `available`.
  - Figure fields in every fixture (round 2): an `available` Figure has `known_subtotal` equal to `complete_total`, `counted_count` equal to `position_count` and `reasons` `[]`; a `partial` one has `complete_total` null; an `unavailable` one has both null and `counted_count` 0. This is how the server builds them (`src/kurafolio/web_v2/analysis.py:148-154`) and how `v2-investments.test.ts:35` writes them; share and weight read `known_subtotal`.
  - Converted values:

    | Field | CAD document | USD document | TWD document |
    |---|---|---|---|
    | XEQT value, cost, gain | 3200.00, 2800.00, 400.00 | 2560.00, 2240.00, 320.00 | 81920.00, 71680.00, 10240.00 |
    | Cash A1 | 300.00 | 240.00 | 7680.00 |
    | BTC value, cost, gain | 1250.00, 1000.00, 250.00 | 1000.00, 800.00, 200.00 | 32000.00, 25600.00, 6400.00 |
    | Lines securities, cash, crypto | 3200.00, 300.00, 1250.00 | 2560.00, 240.00, 1000.00 | 81920.00, 7680.00, 32000.00 |
    | `value` (3 of 3), `cost` (2 of 2), `unrealized_gain` (2 of 2) | 4750.00, 3800.00, 650.00 | 3800.00, 3040.00, 520.00 | 121600.00, 97280.00, 16640.00 |

  - Crypto mock for B (times only): a `CryptoAnalysis` whose `value`, `cost`, `unrealized_gain` and `spending` are all `available` 9999.00 and whose `activities` hold one BUY in X1, I-BTC, quantity `0.010`, cost CAD 1000.00, `occurred_at` `2026-09-15`. The deliberate 9999.00 proves the pages never use its amounts.
- Fixture P (partial): B (CAD) plus XYZ (XNAS, SECURITY, USD) in A1, quantity 5, value and gain null, cost USD 300.00, `cost_converted` 375.00, `gaps` `["value_unavailable"]`. Then `value` is `partial` 4750.00 (3 of 4) with reasons `["value_unavailable"]`; the securities line is `partial` 3200.00 (1 of 2); `cost` is `available` 4175.00 (3 of 3); `unrealized_gain` is `partial` 650.00 (2 of 3) with `["value_unavailable"]`; `gaps` has `value_unavailable` for A1 and XYZ.
- Fixture S (securities only): B (CAD) without the BTC row and the X1 observation. `assumptions` `[]`. `value` 3500.00 (2 of 2), `cost` 2800.00, `unrealized_gain` 400.00. The crypto line is `unavailable` with `["no_eligible_acquisitions"]`, as the server builds it.
- Fixture E (empty): `rows` `[]`, `observations` `[]`, `assumptions` `[]`. The securities and cash lines and `value`, `cost` and `unrealized_gain` are `unavailable` with `["no_positions"]`; the crypto line with `["no_eligible_acquisitions"]`.
- Fixture O: E plus the X1 observation of B.
- Browser cases (each test name starts with its AC ID):

| Spec | AC | Case | Expected |
|---|---|---|---|
| home | 01 | E | `main` has the `h1`, the no-data text and exactly one link or button, "Enable a source", which goes to `/app/sources`. `main` has no `CA$`, `0.00` or `$0`. No crypto request is sent. |
| home | 01 | O | One action, "Import a file", to `/app/import`. No amount. |
| home | 01 | E, total response held | Before release, `main` contains no digit `0`, and the `h1` and busy placeholders render. |
| home | 02 | S | Tracked value `CA$3,500.00`. Securities `CA$3,200.00`, Cash `CA$300.00`, Crypto "Not tracked yet". No crypto request is sent. |
| home | 03 | B, CAD | Tracked value `CA$4,750.00`; Crypto `CA$1,250.00`. "Holdings updated" shows `formatSourceTime("2026-11-30", "en-CA", "UTC")`. `main` does not contain `9,999`. One "Refresh" button and no other action. "Includes estimates" opens to the en-CA `acquisitions_assumed_held` text. |
| home | 04 | B and P, in en-CA, zh-TW and zh-CN | For each locale, `main` text contains none of the values of the seven V1 keys (Context) read from that locale's catalog, and none of `/portfolio\|edition/i`. |
| home | 05 | P | Tracked value `CA$4,750.00` and exactly one element with the text "Partial". Opening it shows the en-CA `value_unavailable` text. No "Includes estimates" line. |
| home | 05 | B, then Refresh answers 503 | Values stay, an alert shows `anl012b.refreshFailed` text and the action reads "Retry". Retry with 200 clears the alert. |
| home | 06 | B | As the Total row 06 below, for Home. Tab reaches the status summary and the Refresh button. |
| total | 01 | E | One "Enable a source" link to `/app/sources`; no toolbar figure and no amount. |
| total | 02 | S | Headline "Total value" `CA$3,500.00`. By asset class: Securities 3,200.00, Cash 300.00, Crypto "Not tracked yet". Cash key figure `CA$300.00`. |
| total | 03 | B with CAD, then USD, then TWD (chosen in the toolbar) | Headline `CA$4,750.00`, `US$3,800.00`, `NT$121,600.00`. By asset class Crypto 1,250.00 (26.32%), 1,000.00, 32,000.00, listed once. The holdings table has exactly one BTC row and no row for the X1 snapshot. By account: Example TFSA 3,500.00 (73.68%), Example Exchange 1,250.00 (26.32%) in CAD. By currency: CAD 3,500.00 and "BTC (crypto)" 1,250.00 in CAD. `main` never contains `9,999`. |
| total | 05 | P | Headline label "Known value" (no "Total value") with `CA$4,750.00`. The headline value has exactly one "Partial" marker, whose detail shows the en-CA `value_unavailable` text. The XYZ value cell is "—". No percent on the gain. Source coverage reads "Securities: 1 of 2 holdings valued". |
| total | 05 | B, then Refresh with the response held, then 503 | The toolbar's "Updating…" then the stale alert with Retry, values kept (ANL-012B behaviour). |
| total | 06 | B | Exactly one `h1`. Tab reaches the currency select, Refresh, the search field, both filters and each sort button, with a visible focus outline. Axe finds no violations in light and dark. At 375 and 1024 px, `scrollWidth <= innerWidth`. In zh-TW and zh-CN the `h1` and section headings come from the catalog. Each chart has a table with the same values. Every status is in words. |
| total | 06 | B, coverage | Coverage rows, dates as `formatSourceTime(token, "en-CA", "UTC")` prints them: Example Exchange, Holds "Crypto", snapshot `2026-11-30` complete, latest transaction `2026-09-15`, "1 of 1"; Example TFSA, "Securities, Cash", `2026-11-28` complete, "—", "2 of 2". |

- Unit cases (`v2-total.test.ts`, names start with the AC ID). Compare decimal strings by value with `new AnalysisDecimal(a).eq(b)`:

| Case | Expected |
|---|---|
| AC-01 `totalPageState` | E gives `empty`, O gives `noHoldings`, B gives `content`. |
| AC-01 `homeSummary` actions | E `enableSource`, O `importFile`, B `refresh`. |
| AC-02 `classLines` on S | securities tracked 3200.00 (91.43), cash tracked 300.00 (8.57), crypto `tracked: false`. |
| AC-03 `classLines` on B in each currency | The three amounts of the fixture table. The sum of the line amounts equals `value.complete_total` in each currency (a fixture consistency check; the page never adds them). |
| AC-03 `totalAllocation` on B (CAD) | account: A1 3500.00 (73.68), X1 1250.00 (26.32). class: securities 3200.00 (67.37), crypto 1250.00 (26.32), cash 300.00 (6.32). currency: CAD 3500.00 (key `CAD`, `crypto` false), BTC 1250.00 (key `crypto:BTC`, label `BTC`, `crypto` true). An LBTC row with `btc_equivalent` true groups under `crypto:BTC`; a crypto row with `btc_equivalent` false and symbol `ETH` groups under `crypto:ETH`. |
| AC-03 `totalHoldings` on B | Two rows, XEQT and BTC; weights 67.37 and 26.32. No cash row. |
| AC-03 `homeSummary.sourceTime` | B with the crypto mock's activities gives `2026-11-30`; with `activities` null gives `2026-11-30`; S with an activity at `2026-12-02T10:00:00Z` gives that instant. |
| AC-05 `homeSummary.status` | P gives `partial` with `["value_unavailable", "acquisitions_assumed_held"]`; B gives `estimate` with `["acquisitions_assumed_held"]`; S gives null. |
| AC-05 `totalHeadline` | B `total`, P `known` with value `4750.00`, E `none`. |
| AC-06 `sourceCoverage` on B with activities | As the Total row "B, coverage"; `snapshotOnly` 0. On O: no accounts, `snapshotOnly` 1. With two observations for one account, the newer is used. |
| AC-04 catalogs | Every `anl012d.*` key exists in all three catalogs. For each locale, no `anl012d.*` value contains the value of any of the seven V1 keys in that locale, `portfolio` or `edition` (en-CA, case-insensitive). |

- `v2-shell.spec.ts`: in `mockV2`, route `**/api/v2/analysis/total?*` to fixture E. Move `/app` and `/app/total` from the "no Enable a source" loop (`:134`) into the loop that clicks "Enable a source" and reaches `/app/sources`; keep `/app/settings` in the first loop. The navigation loop then still finds a focused `h1` "Home" and "Total", and the banned-terms check on `/app` still passes.
- Verification:
  - `npm --prefix frontend run format:check`, `run check:source`, `test` and `run build`.
  - `npm --prefix frontend run test:e2e -- v2-home.spec.ts v2-total.spec.ts v2-shell.spec.ts v2-investments.spec.ts v2-crypto.spec.ts`.
  - `python scripts/check_publication.py --worktree` and `python scripts/check_pr_image.py`.
  - The browser suite and the captures need local port binding and Chromium. If the sandbox has neither (ENG-102), record that in Handoff, leave AC-01 to AC-06 unchecked and ask the owner to run them.

### Do not touch

- Any file under `src/`, `tests/*.py`, `frontend/src/v2/analysis-schema.d.ts` and `tests/fixtures/web_v2/analysis-openapi.json`. Contract questions go to ANL-012A.
- `analysis-toolbar.tsx`, `analysis-toolbar-model.ts`, `preferences.ts`, the behaviour of `investments.tsx`, `investments-model.ts`, `crypto.tsx`, `crypto-model.ts` and `lib/format.ts`. `investments-model.ts` gets the type-only change above and nothing else.
- The V1 pages and the Stock/Bond, Exposures, Crypto, Import, Sources, Settings and Profile routes.
- Do not call a market, import, source or report route, and do not add one. No download control (RPT-013B), drill-down (ANL-107), change amount or return figure (ANL-102).

### Stop and ask if

- ANL-012C merged without one of the pieces named under "Wait for ANL-012C", or with a different name or signature.
- The served document differs from `analysis-schema.d.ts`, or a field this plan names is missing.
- An answer under Decisions needed is missing from `main`, or differs from the option this plan is written for.
- A figure would need arithmetic beyond `doc.value`, the server's line Figures, Decimal sums of `value_converted` and `share`, for example adding lines to make a total, converting a native amount, or a change over time.
- APP-011H, MKT-009B, MKT-009D or RPT-013B merges first and changes the shell route, the toolbar contract, the "Enable a source" rule or the value history.
- A test passes only by asserting a number the fixture does not state.

## Plan

- [x] Owner answers Decisions needed items 1 to 5 (2026-12-11, option (a) of each).
- [x] ANL-012C is merged, and the pieces this plan reuses are on `main`.
- [x] Part A: `total-model.ts`, the type-only widening and unit tests.
- [x] Part B: hook widening, crypto times query, page states and the shell routes.
- [x] Part C: Home.
- [x] Part D: Total.
- [x] Part E: browser specs, shell spec, captures, screenshots and docs.

## Decisions needed

The owner recorded Gate A on this ticket on 2026-11-10. These items come from planning against the merged contract on 2026-12-11. The Build plan is written for the recommended option of each. On 2026-12-11 the owner chose option (a) of every item (relayed by the coordinating session), so each is now a decided rule.

1. **The `frontend-shell` resource.** Mounting Home and Total edits `frontend/src/v2/shell.tsx`. APP-011H holds `frontend-shell` and edits the same file. This ticket lists only `frontend-analysis` and `frontend-i18n`.
   - (a) Add `frontend-shell` to `resources`, so `claim` serializes this ticket with APP-011H, as ANL-012B item 3 and ANL-012C item 1 did.
   - (b) Leave `resources` unchanged and accept a possible merge conflict.
   - Recommendation: (a). Changing `resources` of an approved ticket needs the owner's confirmation in the Log.
   - Resolved 2026-12-11: (a). The owner confirmed adding `frontend-shell` to `resources` (owner, 2026-12-11, relayed by the coordinating session).
2. **Total's value history before MKT-009D.** The Requirements ask for "value history with observation and revaluation distinguished", and the history caption. No series exists until MKT-009D.
   - (a) Apply ANL-012B Decisions needed item 2: the section shows its empty state with no range buttons, and the "not a return" caption appears with the chart. The page-level check of the history line moves to MKT-009D, which "draws whatever series the contract returns" on Total (MKT-009D Context).
   - (b) Return a series contract to ANL-012A first. That reopens a merged contract.
   - (c) Plot the snapshot dates from `observations` now. Observations carry no value, so the page would have to compute one, which the contract does not support.
   - Recommendation: (a). It keeps the three pages on one skeleton and shows nothing invented. The owner confirms that (a) meets the history line for now.
   - Resolved 2026-12-11: (a). Total's value history shows the empty state until MKT-009D, as ANL-012B item 2 settled (owner, 2026-12-11, relayed by the coordinating session).
3. **Bitcoin in "allocation by currency".** A crypto row's native value is in the quote currency, so grouping by that currency lists Bitcoin as USD.
   - (a) Group crypto by its asset: BTC-equivalent rows under "BTC (crypto)", other coins under their symbol. Securities and cash group by their native currency.
   - (b) Group every row by its native value currency, so Bitcoin counts as USD.
   - (c) Leave crypto out of the currency view, with a note that it is shown under asset class.
   - Recommendation: (a). Holding Bitcoin is not holding US dollars, (a) keeps the three views summing to the same amount, and it needs no contract change.
   - Resolved 2026-12-11: (a). BTC-equivalent holdings group as "BTC (crypto)" and other coins by their symbol (owner, 2026-12-11, relayed by the coordinating session).
4. **What "source coverage" shows.** The contract has no source or plugin field, and an account seen only in `observations` has no label.
   - (a) Per class, "{counted} of {positions} holdings valued" from `lines`. Then one row per account that has holdings: its label, the classes it holds, its newest snapshot date with coverage in words, its latest transaction time (item 5) and "{valued} of {holdings}". Accounts with only a snapshot are counted in one line, not listed.
   - (b) Return to ANL-012A for a per-source coverage field (source, last import, coverage), and wait.
   - Recommendation: (a). It uses only contract fields, shows what is missing in words and needs no new contract.
   - Resolved 2026-12-11: (a). A per-class valued count and one row per labelled account; accounts with only a snapshot are counted, not listed (owner, 2026-12-11, relayed by the coordinating session).
5. **Where purchase times come from.** Home's "last source update" and the coverage table need the newest transaction time for accounts tracked by purchase records. The total document has none; a crypto row's `value_as_of` is the quote time.
   - (a) When the total document has a crypto row, read `/api/v2/analysis/crypto` with the Crypto page's query key and use only `activities[].account_id` and `occurred_at`. Its amounts are never shown or used, and a failed read shows "—".
   - (b) Use snapshot dates only. A user who tracks only purchases sees "—" for "Holdings updated".
   - (c) File a contract ticket for ANL-012A to add the newest source time per account to the total route, and wait for it.
   - Recommendation: (a). It meets the Home line with no contract change and shares the Crypto page's cache. (c) is cleaner but blocks this MVP page on a new contract ticket.
   - Resolved 2026-12-11: (a). The pages read `/api/v2/analysis/crypto` for `activities[].account_id` and `occurred_at` only; its amounts are never shown or used (owner, 2026-12-11, relayed by the coordinating session).

### Choices for the owner (planner judgement; no answer needed unless you disagree)

1. Home's split lists Securities, Cash and Crypto, and "Other holdings" only when unsupported rows exist. Cash is its own line, as PRODUCT_CONTEXT records for Total. The three lines add up to the tracked value when all are known.
2. Home's one action: "Enable a source" when the document has no rows and no snapshots, "Import a file" when it has snapshots but no rows, and "Refresh" (refetch only, ANL-012B item 1) otherwise. A failed refresh turns it into "Retry". No age threshold decides between them.
3. Home's status line: "Partial" when the value is partial or unavailable, otherwise "Includes estimates" when `assumptions` is not empty, otherwise nothing. Its detail lists the reasons and assumptions in words.
4. Home has no currency selector; it shows the saved reporting currency. Total's toolbar changes it, and Home follows after the change is saved.
5. Total's key figures are cost, unrealized gain, cash and last source update, as Visual direction lists them. No price column (ANL-012B choice 4) and no change amount until MKT-009.
6. "Known value" labels a partial total, and "Total value" appears only when `complete_total` exists, so a known subtotal is never called a total.
7. AC-05's "single partial marker" is read as one marker on the tracked value. On Home that is the status line. On Total it is the headline value's marker; the gain, cost and class figures keep their own markers, as on Stock/Bond, because each is a different figure.

### Open build questions

- Q1: Which contract-valid account role should fixture B use for A1? The plan says `securities`; the generated type allows only `investment`, `crypto` and `funding`.
  - Resolved 2026-12-16, plan amendment round 1 (precedent): `investment`. Basis: `frontend/src/v2/analysis-schema.d.ts:81` and the Stock/Bond fixtures `frontend/tests/browser/v2-investments.spec.ts:13,19` and `frontend/tests/v2-investments.test.ts:54`. Fixture data only; rows keep `asset_class` `securities` and `cash`. See Part E, fixture B.
- Q2: Which hook interface should let Total's toolbar Refresh and Retry also refetch crypto transaction times while leaving Crypto behaviour unchanged?
  - Resolved 2026-12-16, plan amendment round 1 (precedent): an optional fourth hook parameter `options?: { alsoRefetch?: () => void }`, folded into the one `refresh` callback the hook already passes to the toolbar and returns. Home and Total pass `client.refetchQueries({ queryKey: cryptoKey, type: "active" })`. Basis: Part B already requires Refresh to refetch the crypto query (Decisions needed item 5(a)); the toolbar uses one callback for Refresh and Retry (`frontend/src/v2/analysis-toolbar.tsx:50,75`); `crypto.tsx:59` keeps its three-argument call, so Crypto is unchanged. See Files and Part B, "Refresh and Retry".
- Q3: Should `TotalHolding` carry nullable `ticker` and `symbol` fields from the instrument? Its specified shape (Part A, lines 155–160) only carries `holding`, where the ticker takes precedence over the symbol (line 188). `filterTotalHoldings` receives only `TotalHolding[]` but must match both fields (line 191). Quantity and the BTC-equivalent badge also need the actual symbol (Part D, line 255). The generated type carries both fields (`frontend/src/v2/analysis-schema.d.ts:98–101`), and Stock/Bond preserves both (`frontend/src/v2/investments-model.ts:83–86`).
  - Resolved 2026-12-16, plan amendment round 2 (precedent): yes. `TotalHolding` adds `ticker: string | null` and `symbol: string | null` from the instrument. Basis: `frontend/src/v2/investments-model.ts:83-86` (`holdingRows` keeps both) and `frontend/src/v2/analysis-schema.d.ts:98-101`. See Part A, `totalHoldings`.
- Q4: After a successful crypto read, should a failed crypto refetch clear transaction times to “—” or keep the last successful times? Part B, line 203, says “after it fails, `activities` is null”; the round 1 addition at line 209 says “`activities` keeps its last data or stays null.” Decision 5(a) also says a failed read shows “—”.
  - Resolved 2026-12-16, plan amendment round 2 (precedent): clear them. After any failed crypto read `activities` is null and the times show "—". Basis: this Build plan as merged on `origin/main`, Part B purchase-times bullet ("While it loads or after it fails, `activities` is null", `origin/main:tickets/ANL-012D.md:203`), and the owner's Decisions needed item 5(a) ("a failed read shows "—"", `:385`). The round 1 sentence that kept the last data was a drafting error and is corrected. See Part B.
- Q5: Should `useAnalysisDocument` return its selected `currency` so Home and Total can use it for the crypto query and the round 1 `alsoRefetch` key? Part B, lines 202–208, requires the currency-specific key. The hook keeps the selected currency internal (`frontend/src/v2/analysis-page.tsx:38–54,133–142`). The document's `report_currency` can be the previous currency while the selected request is pending or has failed (`analysis-page.tsx:56,62–70`).
  - Resolved 2026-12-16, plan amendment round 2 (precedent): yes. The hook returns its selected `currency`, the value it already uses in the analysis query key (`frontend/src/v2/analysis-page.tsx:40,52`); Home and Total build the crypto key from it. Type and interface only; the Crypto page ignores the new field. See Files and Part B.
- Q6: Which state takes precedence if a refetch fails with a cached `empty` or `noHoldings` document? Part B, lines 213–214, requires only Enable a source or Import a file, with no toolbar figure for `empty`. Line 216 requires a stale toolbar on Total and an alert with Retry on Home for any “Error with data.” The existing Stock/Bond page prioritizes the empty action when a cached document has no holdings (`frontend/src/v2/investments.tsx:183–213`).
  - Resolved 2026-12-16, plan amendment round 2 (precedent): the empty or no-holdings action wins; no toolbar, alert or Retry. "Error with data" applies to `content` only. Basis: the merged state order of Stock/Bond (`frontend/src/v2/investments.tsx:179-201`) and Crypto (`frontend/src/v2/crypto.tsx:66-91`), which render `PageEmpty` for any shown non-content document whatever the query error. See Part B, "Precedence".

## Handoff

- State: Parts A–E implemented on the existing claim (`wl-anl-012d-3a8f`, port base `45000`). Home and Total use the same document, and the crypto read supplies activity times only. Published as [PR #197](https://github.com/gh-slee/kurafolio/pull/197) with the owner's approval.
- Developer verification: Repair round 1 passed format, source (74 files), build, Vitest (86 tests across 11 files), the five named browser specs (59 tests on port 45000), language (637 files), and worktree publication (823 files). The full Python result carries over because the repair changes no Python code: 1,897 run, 1,492 passed, 405 opt-in acceptance skips. The spec hash still matches.
- Visual evidence: Reviewed the two new synthetic captures at native resolution (1440 × 900 and 1440 × 2590) and the recaptured dark-mode phone menu (375 × 812). The corrected phone capture is unchanged from the base. The capture receipt records zero external requests and zero browser errors.
- Review: Fresh-context review by `opencode/opus-5.5` requested changes on `5d15c85` and approved `0042418` after one repair round. All six acceptance criteria passed. F4 remains open for a possible follow-up; F6 is unchanged. The review's one unrelated Stock/Bond test failure passed on every rerun.
- Next step: The owner reviews and merges PR #197. Keep the claim until the owner merges, then release it.
- Gotcha: Daily history is intentionally empty until MKT-009D. The crypto route is read for transaction times only; never show its amounts.
- Open questions: none. Q1 and Q2 were resolved in round 1 and Q3 to Q6 in round 2; see Decisions needed, "Open build questions".

## Log

- 2026-11-10 planner: created from the UI/UX feature inventory (tickets/UX_FEATURE_INVENTORY.md).
- 2026-11-10 planner: added the owner-confirmed visual direction for the investment pages.
- 2026-11-10 planner: owner approved Gate A for the V2 MVP scope of this ticket on 2026-11-10 and released it (status ready).
- 2026-11-13 planner: removed the answered gate question and the stale handoff wording.
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved "Expected behaviour", "Scope", "Implementation notes" and "Visual direction" from Context into Requirements and numbered the acceptance criteria AC-ANL-012D-01 to 06. Spec hash sha256:9ec8c0bf66ad2592e749a91dc7b86a4d526ba0a2d8dc537c8561ec29f9c517fc, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:9ec8c0bf66ad2592e749a91dc7b86a4d526ba0a2d8dc537c8561ec29f9c517fc.
- 2026-12-11 opencode/opus-5.5: wrote the first Build plan from `main` at `8c1d185` for the owner's request "plan ANL-012D", in the plan pull request from branch `plan/anl-012d`. It adds Context findings, replaces the Plan steps and opens Decisions needed items 1 to 5 (the `frontend-shell` resource, the value history before MKT-009D, Bitcoin in the currency view, what source coverage shows, and reading transaction times from the crypto route). Gated sections and front matter are unchanged; the spec hash still matches. A build waits for the owner's answers and for ANL-012C.
- 2026-12-11 opencode/opus-5.5: the plan pull request is #187 (https://github.com/gh-slee/kurafolio/pull/187). Recorded the owner's answers to Decisions needed items 1 to 5, given on 2026-12-11 to the coordinating session and relayed by it: option (a) of every item, and no objection to planner choices 1 to 7. Option (a) of each is now a decided rule. The owner confirmed the `resources` change, so `resources` now includes `frontend-shell`. Gated sections are unchanged; the spec hash still matches.
- 2026-12-16 opencode/gpt-6.2-sol: claimed the ticket on the owner's request, “build ANL-012D with kurafolio/sol-builder (GPT-6.2 Sol, medium)” (owner choice: “sol-builder（GPT-6.2 Sol）”). Blocked before Part A on Q1 (fixture account role) and Q2 (Total refresh interface). Claim retained; no code changes.
- 2026-12-16 opencode/opus-5.5: Plan amendment (round 1). Q1 (fixture B account role for A1): `investment`; basis precedent: `frontend/src/v2/analysis-schema.d.ts:81`, `frontend/tests/browser/v2-investments.spec.ts:13,19`, `frontend/tests/v2-investments.test.ts:54`, accepted by the orchestrator. Q2 (hook interface so Total's Refresh and Retry also refetch crypto transaction times): optional `options?: { alsoRefetch?: () => void }` on `useAnalysisDocument`, folded into its one `refresh` callback, with Home and Total passing `client.refetchQueries({ queryKey: cryptoKey, type: "active" })`; basis precedent: Build plan Part B (Decisions needed item 5(a)), `frontend/src/v2/analysis-toolbar.tsx:50,75`, `frontend/src/v2/crypto.tsx:59`, accepted by the orchestrator. Changed Build plan (Files, Part B, Part E fixture B), Decisions needed, Handoff and Log; status back to `in_progress`. Gated sections unchanged.
- 2026-12-16 opencode/gpt-6.2-sol: re-read amendment `baea129` and blocked before Part A on Q3–Q6. The claim is retained and no application files changed.
- 2026-12-16 opencode/opus-5.5: Plan amendment (round 2). Q3 (`TotalHolding` ticker and symbol): keep both nullable; basis precedent: `frontend/src/v2/investments-model.ts:83-86`, `frontend/src/v2/analysis-schema.d.ts:98-101`, accepted by the orchestrator. Q4 (crypto refetch failure): `activities` null, times "—"; basis precedent: Build plan Part B on `origin/main` (`tickets/ANL-012D.md:203`) and owner Decisions needed item 5(a) (`:385`); corrects the round 1 sentence; accepted by the orchestrator. Q5 (currency for the crypto key): the hook returns its selected `currency`; basis precedent: `frontend/src/v2/analysis-page.tsx:40,52`, accepted by the orchestrator. Q6 (cached empty or no-holdings after a failed refetch): `PageEmpty` and its one action win, "Error with data" is `content` only; basis precedent: `frontend/src/v2/investments.tsx:179-201`, `frontend/src/v2/crypto.tsx:66-91`, accepted by the orchestrator. Full-plan pass, also precedent: `classLines` counts read `line.value.counted_count`/`position_count` (`analysis-schema.d.ts:154-164`); `keyFigures` widened type-only for Total's cost and gain counts (`investments-model.ts:56-73`); `useAnalysisDocument` made generic over the scope; currency allocation groups carry `crypto` with key `crypto:<symbol>` (implements Decisions needed item 3(a)); fixture Figures follow the server rule (`src/kurafolio/web_v2/analysis.py:148-154`, `frontend/tests/v2-investments.test.ts:30-39`); shell line reference updated. Changed Build plan (Files, Parts A, B and E), Decisions needed, Handoff and Log; status back to `in_progress`. Gated sections unchanged.
- 2026-12-16 opencode/gpt-6.2-sol: local build outcome: Parts A–E implemented. Independent review not run; 0 review repair rounds. The two plan amendments resolved the missing fixture, model and query details; no remaining spec question. No PR or push.
- 2026-12-16 opencode/gpt-6.2-sol: review repair round 1: F1, F2, F3, F5 fixed; F4, F6 unchanged. Home now retains its Partial marker alongside the failed-refresh alert; Total uses dedicated locale keys and has browser coverage for loading, snapshot-only and unavailable values. F4 is outside the plan's converted-only grouping rules; the review packet requested no change for F6. Independent re-review by `opencode/opus-5.5` is pending. No PR or push.
- 2026-12-16 opencode/gpt-6.2-sol: implemented by opencode/gpt-6.2-sol, reviewed by opencode/opus-5.5; two plan-amendment rounds (Q1–Q6, precedent); one review repair round; F4 left for a follow-up; owner approved publication 2026-12-16.
