---
id: ANL-012B
title: Build the V2 Stock/Bond page and the shared analysis toolbar
priority: P0
status: done
type: feature
parent: ANL-012
depends_on: [ANL-012A, APP-011A]
resources: [frontend-analysis, frontend-i18n, frontend-shell]
risk: medium
size: M
agent_tier: standard
gate: owner
gate_approval: "owner 2026-11-10, V2 MVP scope as written in this ticket"
review: independent
branch: ticket/anl-012b-build-the-v2-stock-bond-page-and-the-sha
pr: https://github.com/gh-slee/kurafolio/pull/152
spec:
spec_approved: sha256:2137e3a3e730ec66d9d0d535270c97df145f96206587aa559cfe02dcf56c53b4
updated: 2026-12-07
---

# ANL-012B: Build the V2 Stock/Bond page and the shared analysis toolbar

## Goal

A V2 user who imported a holdings file wants to see their securities at current value without learning about report editions. Build the Stock/Bond page and the toolbar every analysis page shares: reporting currency, refresh with freshness, and the entry point for downloads.

## Context

### Current behaviour

- No V2 page exists. The shipped UI talks only to `/api/v1` (`frontend/src/lib/api.ts`).
- Data: `GET /api/v2/analysis/securities` from ANL-012A.

### Found while planning, 2026-12-03 at `6d2b794`

- Dependencies:
  - ANL-012A (#127) is merged. The contract is in [web-v2-analysis.md](../docs/web-v2-analysis.md), and the generated types are in `frontend/src/v2/analysis-schema.d.ts` (`SecuritiesAnalysis` at `:356`, `AnalysisRow` at `:104`, `Figure` at `:276`, `Observation` at `:320`).
  - APP-011A (#48) and APP-011E (#134) are merged.
  - MKT-009B is `ready` and not built, so no `/api/v2/market/refresh` or `/api/v2/market/status` route exists.
  - RPT-013B depends on this ticket, so the download panel cannot exist yet.
  - APP-011H (`asset_classes` in the catalog and the source-aware "Enable a source" rule) is `ready` and not built.
- The securities route:
  - It takes exactly one query key, `currency`, with the value `CAD`, `USD` or `TWD`. Any other value is 422 `invalid_input`.
  - `rows` holds `securities`, `cash` and `unsupported` rows. The top-level `value` Figure covers securities only. The cash total is the `value` Figure of the `lines` item whose `asset_class` is `cash`. The cost and gain Figures leave cash out.
  - Each row has a native `value` and `cost` (`{amount, currency}`, in any currency) and the converted `value_converted`, `cost_converted` and `unrealized_gain_converted` (decimal strings in `report_currency`). The row also carries `value_basis`, `value_as_of`, `codes` and `gaps`. No price field exists.
  - `valuation_time` is the server's reference snapshot time. The server refreshes Bitcoin and FX after 60 seconds and caches each response in memory.
  - The response also carries `references.btc`, which this page does not use.
- Account IDs in the document (found 2026-12-04 at `664b6b1`):
  - A row names its account as `account.id` (`AnalysisAccount`); an observation names it as the flat `account_id` (`Observation` in `analysis-schema.d.ts`). Both come from the same holdings-head account ID: `ObservationResult(head.account.id, ...)` at `projection/positions.py:145`, and the row's `account` is the entity `_shown_entity(item.account_id, ...)` returns (`web_v2/analysis.py:112`).
  - `observations` is not filtered by scope. The route calls `calculate(state, inputs)` for the whole portfolio (`analysis.py:362`), and `build_document` copies every observation (`:301`). `calculate` skips only `funding` heads (`positions.py:143`). So a holdings head on a crypto-role account also appears in the securities document. An observation carries no role, so the page cannot tell it apart.
- No value series exists. ANL-012A Decisions needed, item 2, was resolved as (a) on 2026-11-22 ("Accept all recommended"). The daily series is MKT-009D's, and the "chart plots import dates" line of this ticket waits for it. `observations` gives each account's `observed_at`, coverage and position count, but no value.
- Source time tokens (`observed_at`, `value_as_of`) are the stored token unchanged. A token is one of three kinds: a date only (`YYYY-MM-DD`), an instant with an offset, or a legacy free-text token of up to 64 characters (`ingestion/contracts.py:45,61,67`).
- Preferences (APP-011E):
  - `GET /api/v2/me/preferences` returns `{locale, time_zone, reporting_currency, revision}`. A user who never saved gets `en-CA`, `UTC`, `CAD` and revision 0.
  - `PUT` takes exactly `{locale, time_zone, reporting_currency, expected_revision}`. A stale revision is 409 `revision_conflict`.
  - `reporting_currency` accepts 12 codes (`market/currencies.py:3`), and the analysis routes accept 3 of them. Both routes exist only on the `ingestion` profile.
  - No frontend module reads preferences yet.
- Frontend facts:
  - `frontend/src/v2/api.ts` exports `read` and `mutate(path, body, "PUT")`, and `V2Error(status, code)`.
  - The shell (`frontend/src/v2/shell.tsx:194`) renders a placeholder that offers "Enable a source" on `/app/investments`. It mounts pages in the route table at `:284-300`, and the page's own `h1 tabIndex={-1}` receives focus after navigation. Logout calls `client.clear()`.
  - `lib/format.ts`:
    - `amount()` prints `CA$` for every code other than USD and TWD, so it cannot format a native EUR or GBP amount.
    - `date()` parses with `new Date()` and formats in `America/Toronto`, so a date-only token such as `2026-11-01` would show as Oct 31.
    - `Currency` in `lib/api.ts:4` is `"CAD" | "USD" | "TWD"`.
  - `DataTable` always renders an sr-only `<caption>` (`data-table.tsx:43`).
  - The line mode of `chart-view.tsx` uses a time axis (`:107`). That is the axis that repeats labels with one point (ANL-111).
  - Vitest runs `tests/*.test.ts` in Node with no DOM.
- Tests and captures that this page changes:
  - `frontend/tests/browser/v2-shell.spec.ts:76-86` expects `/app/investments` to show "Enable a source" without any analysis mock.
  - `frontend/scripts/capture-readme.mjs:196-200` captures `/app/investments` as `web-v2-shell.png`.
  - `scripts/check_publication.py:98-99` holds the image allowlist.
  - `docs/web-frontend.md` ("V2 shell development") and the "V2 positions calculation" row of `docs/capability-status.md` name this page as future work.

## Requirements

- Nearest shipped page: Holdings (`frontend/src/components/analysis.tsx:178-290`). Defects seen there on 2026-11-10 that this page must not repeat: cash listed as securities with an average cost, native and display currency mixed in one row without labels, a date rail filling the top half of the screen, an edition selector.

### Expected behaviour

- Route `/app/investments`. Three to five KPIs: known value in the reporting currency, book cost and unrealized difference only where cost scope matches, number of accounts, last source date.
- Sections: allocation by account and type, holdings table with search, sort and account or currency filters, cash by account as its own table, value history from actual observations.
- Toolbar: currency selector (persisted through preferences), Refresh button showing "as of" and "last checked" times, a Download button that opens the panel from RPT-013B when present.
- Estimate, partial or stale status sits next to the value it qualifies, with detail on demand. No warning wall.
- Loading keeps the page structure and never shows 0 before a response. Empty, partial, stale and error states each state what is missing and offer one next action.

### Scope

- In scope: the page, the shared toolbar component, locale keys, tests.
- Out of scope: contract changes (return them to ANL-012A), exports (RPT-013B), drill-downs (ANL-107), performance or contribution figures (ANL-102).

### Implementation notes

- Reuse `frontend/src/components/data-table.tsx`, `chart.tsx`, `ui/button.tsx`, `lib/format.ts`, `lib/i18n.tsx`, `lib/theme.tsx` and the tokens in `frontend/src/styles.css`. Read [DESIGN.md](../DESIGN.md), [PRODUCT.md](../PRODUCT.md) and [web-frontend.md](../docs/web-frontend.md).
- Browser tests intercept `/api/v2` with Playwright `page.route`, as `frontend/tests/browser/onboarding.spec.ts` does for `/api/v1`, until a synthetic V2 fixture exists.
- Add locale keys to all three catalogs in one block named for this ticket; rebase before the PR.
- Each money column header states its currency once. Decimal strings are formatted with `lib/format.ts`; never parse to float for arithmetic.
- The currency follows the user preference from APP-011E; fall back to CAD until it loads.
- Refresh calls the market refresh route from MKT-009 and never imports data.

### Visual direction

- Owner-confirmed direction (2026-11-10): a consumer-clear top with analyst depth below. The owner finds a minimal tracker layout too simple and prefers the clarity of a retail brokerage portfolio page.
- Order on Stock/Bond, Crypto and Total, same skeleton on all three: (1) one large value with its change in amount and percent; (2) a full-width value chart with range buttons (1 week, 1 month, 3 months, 1 year, all); (3) a row of key figures (cost, unrealized gain, cash, last updated); (4) allocation by account, asset class and currency; (5) holdings table with quantity, price, market value, cost, gain and weight, sortable and searchable; (6) deeper analysis below.
- Until MKT-009 delivers daily prices, the headline shows value and unrealized gain, and the chart plots import dates; "change today" and the daily line appear when daily prices exist. Never show a fabricated change.
- Layout patterns only. Do not copy another product's colours, icons, assets or wording; keep the tokens in [DESIGN.md](../DESIGN.md).

## Acceptance criteria

- [x] AC-ANL-012B-01: Given only a Wealthsimple import, when the page loads, then the known securities value and holdings match the mocked contract and no Bitcoin or edition wording appears.
- [x] AC-ANL-012B-02: Given cash in two accounts, then cash is listed separately without cost or profit columns.
- [x] AC-ANL-012B-03: Given the user selects USD, then every amount, chart axis and table header follows it and the choice survives a reload.
- [x] AC-ANL-012B-04: Given a partial response (`complete_total` null), then the known subtotal is shown with a "partial" marker and a reason; no total is fabricated.
- [x] AC-ANL-012B-05: Given a refresh in progress, then previous values stay visible with "updating"; on failure they stay with an error and retry.
- [x] AC-ANL-012B-06: Given no securities source is enabled, then the page offers "Enable a source" instead of zero values.
- [x] AC-ANL-012B-07: Given a value history with one, two or many points, then each axis label appears once and in order (the shipped chart repeats labels with one point; see ANL-111).
- [x] AC-ANL-012B-08: No internal identifier or error code is shown as the only explanation of a status, and no heading is immediately repeated as a table caption (see APP-107, RPT-103).
- [x] AC-ANL-012B-09: Keyboard reachable with visible focus, one `h1`, labelled controls, chart data available as a table, no colour-only meaning; en-CA, zh-TW, zh-CN; light and dark; 375 px and 1024 px.

### Tests

- Browser spec `frontend/tests/browser/v2-investments.spec.ts` covering each criterion against mocked responses.
- Unit tests for toolbar state.

## Build plan

- Based on: `main` at `6d2b794`. ANL-012A, APP-011A and APP-011E are merged; MKT-009B, RPT-013B and APP-011H are not.
- Rechecked against `main` at `664b6b1` on 2026-12-04: nothing under `frontend/`, `src/` or the analysis docs changed since `6d2b794`. The only plan change is the account count in Part A (Decisions needed, item 5).
- Status: on 2026-12-03 the owner chose the recommended option (a) of each of Decisions needed items 1 to 4, so this plan implements those options as decided rules. `frontend-shell` is in `resources`, with the owner's confirmation in the Log. The ticket can be claimed once this plan is on `main`.
- Shape: one new page at `/app/investments` and one shared toolbar, built only from the merged `/api/v2/analysis/securities` and `/api/v2/me/preferences` routes. Pure modules hold every derivation, so the unit suite can test them without a DOM. No backend, contract or generated type changes.
- Build order: Part A (pure modules and their unit tests), Part B (toolbar and page states), Part C (figures and tables), Part D (allocation and history), Part E (browser specs, captures and docs). One pull request.

### Files

- `frontend/src/v2/analysis-format.ts` (new): decimal-string and source-time formatting shared by the V2 analysis pages (Part A).
- `frontend/src/v2/preferences.ts` (new): the preference types, the query key, the read and save calls and the currency rule (Part A). APP-011F reuses it later.
- `frontend/src/v2/analysis-toolbar-model.ts` (new): the pure toolbar state (Part A).
- `frontend/src/v2/investments-model.ts` (new): the pure page derivations, which are the page state, figures, holdings, cash, allocation, reasons and history axis (Part A).
- `frontend/src/v2/analysis-toolbar.tsx` (new): the shared toolbar component (Part B).
- `frontend/src/v2/investments.tsx` (new): the page (Parts B to D).
- `frontend/src/v2/analysis.css` (new): page and toolbar layout, using only the existing tokens in `styles.css`.
- `frontend/src/v2/shell.tsx`: the `/app/investments` route renders `<InvestmentsPage me={me} />`. Exposures, Crypto and Total keep their placeholders. Decisions needed, item 3, covers the `frontend-shell` resource.
- `frontend/src/components/data-table.tsx`: an optional `labelledBy?: string` prop. When it is set, the table gets `aria-labelledby` and renders no `<caption>`. When it is absent, the output is unchanged.
- `frontend/src/components/chart-view.tsx` and `chart.tsx`: an optional `categoryAxis?: boolean` for line charts. It uses a category x axis with the given labels and `axisLabel.interval: 0`. When it is absent, the output is unchanged.
- `frontend/src/locales/en-CA.json`, `zh-TW.json`, `zh-CN.json`: one contiguous block of `anl012b.*` keys in each catalog, with the same keys in all three.
- Tests:
  - `frontend/tests/v2-investments.test.ts` (new, Vitest).
  - `frontend/tests/browser/v2-investments.spec.ts` (new, Playwright).
  - `frontend/tests/browser/v2-shell.spec.ts`: mock the empty analysis and the preferences for `/app/investments`.
- Captures:
  - `frontend/scripts/capture-readme.mjs`: mock analysis and preferences in `captureV2Shell`, and add one capture of the page with synthetic holdings.
  - `assets/readme/web-v2-shell.png` (refreshed) and `assets/readme/web-v2-investments.png` (new).
  - `assets/readme/README.md` rows, the `README.md` image and alt text, and the allowlist in `scripts/check_publication.py`.
- Docs:
  - `docs/web-frontend.md`: replace the "Stock/Bond ... offer Enable a source until ANL-008" sentence, and add a short "V2 Stock/Bond page" paragraph covering the toolbar, the currency rule, refresh and the browser mocks.
  - `docs/capability-status.md`: the "V2 positions calculation" row names the shipped page.

### Part A: pure modules

`analysis-format.ts`. No function here converts to `Number` for arithmetic. `chartNumber` from `lib/format.ts` stays the only float conversion, and it is used for plotting only.

```ts
export type AnalysisCurrency = "CAD" | "USD" | "TWD";
export const ANALYSIS_CURRENCIES: readonly AnalysisCurrency[] = ["CAD", "USD", "TWD"];
/** Grouped digits with two places and a U+2212 minus sign; no symbol. Null or invalid input gives "—". */
export function plainAmount(value: string | null | undefined, locale: Locale): string;
/** plainAmount plus the ISO code, e.g. "2,500.00 USD". Used wherever the column cannot name one currency. */
export function nativeAmount(money: { amount: string; currency: string } | null, locale: Locale): string;
/** part / whole as a percentage with two places, using Decimal. Null when either is null or whole is 0. */
export function share(part: string | null, whole: string | null): string | null;
export type SourceTime =
  | { kind: "date"; token: string; sortKey: number }
  | { kind: "instant"; token: string; sortKey: number }
  | { kind: "other"; token: string };
export function sourceTime(token: string): SourceTime;
/** date: Intl dateStyle "medium" with timeZone "UTC", so a date never moves to the previous day.
 *  instant: dateStyle "medium" plus timeStyle "short" and timeZoneName "short", in `zone`.
 *  other: the token unchanged. */
export function formatSourceTime(token: string, locale: Locale, zone: string): string;
/** The newest date or instant token. A date sorts as 00:00 UTC of that day. "other" tokens are ignored, and null means nothing comparable. */
export function newestSourceTime(tokens: string[]): string | null;
```

- `plainAmount` is `amount()`'s digit logic without the symbol: `Decimal.toFixed(2)`, then `BigInt(whole).toLocaleString(locale)`. Headline figures in the report currency may use `amount()` from `lib/format.ts`, because that currency is always CAD, USD or TWD.
- `zone` is the preference `time_zone`, or `"UTC"` until preferences load. Choices for the owner, item 5.

`preferences.ts`:

```ts
export type Preferences = { locale: Locale; time_zone: string; reporting_currency: string; revision: number };
export const preferencesKey = (userId: string) => ["v2", userId, "preferences"] as const;
export function readPreferences(signal?: AbortSignal): Promise<Preferences>; // read("/me/preferences")
/** The currency the analysis page requests, plus a note when the stored code is not one the analysis API accepts. */
export function analysisCurrency(p: Preferences | undefined, failed: boolean):
  { currency: AnalysisCurrency; note: "unsupported" | "unavailable" | null };
/** PUT with the stored locale and time_zone unchanged. On 409 revision_conflict, read once and retry once with the new revision;
 *  if the re-read already holds `currency`, return it without a second PUT. Any other error, or a second 409, is thrown. */
export function saveReportingCurrency(current: Preferences, currency: AnalysisCurrency,
  io?: { read: typeof readPreferences; put: (body: unknown) => Promise<Preferences> }): Promise<Preferences>;
```

- `analysisCurrency` rules:
  - While preferences load, the page shows CAD in the selector, disabled, and sends no analysis request.
  - A loaded code in `ANALYSIS_CURRENCIES` is used.
  - Any other loaded code (EUR and the rest) gives CAD with note `unsupported`, and the stored value is not changed.
  - A failed read gives CAD with note `unavailable`.
- The PUT body is exactly `{locale, time_zone, reporting_currency, expected_revision}`. `locale` and `time_zone` come from the preferences response, never from the interface language in `v2/locale.ts`.

`analysis-toolbar-model.ts`:

```ts
export type ToolbarInput = { hasData: boolean; fetching: boolean; failed: boolean; valuationTime: string | null; sourceTimes: string[] };
export type ToolbarState =
  | { kind: "loading" }                                              // no data yet: no times shown
  | { kind: "ready"; asOf: string | null; lastChecked: string }
  | { kind: "updating"; asOf: string | null; lastChecked: string }   // refetch running, previous values kept
  | { kind: "stale"; asOf: string | null; lastChecked: string };     // last refetch failed, previous values kept
export function toolbarState(input: ToolbarInput): ToolbarState;
```

- `asOf` is `newestSourceTime(sourceTimes)`. The page passes every `observations[].observed_at`.
- `lastChecked` is `valuationTime`, the time the server last checked prices and rates.
- "Stale" means only a failed refresh while the last good response is still shown. Do not invent an age threshold.

`investments-model.ts`. All of it takes a `SecuritiesAnalysis` (imported from `./analysis-schema`) and returns plain data:

- `pageState(doc)`:
  - `empty` when `rows` has no `securities`, `cash` or `unsupported` row and `observations` is empty.
  - `noHoldings` when observations exist but rows are empty.
  - Otherwise `content`.
- `headline(doc)`:
  - From `doc.value`: `available` gives `complete_total`; `partial` gives `known_subtotal` with `partial: true` and its `reasons`; `unavailable` gives null with its `reasons`.
  - The gain line comes from `doc.unrealized_gain` by the same rule.
  - The gain percent is `share(gain.complete_total, cost.complete_total)` only when both Figures are `available`; otherwise it is null.
- `keyFigures(doc)`:
  - Book cost and unrealized gain, each by the same Figure rule. A partial figure carries "{counted} of {position} holdings".
  - Number of accounts: the size of the distinct union of `row.account.id` over the page rows and `observation.account_id` over `observations`. An account that has only an observation still counts. Both fields carry the same account ID (Decisions needed, item 5).
  - Last source date: `newestSourceTime` over `observations`.
  - The headline value plus these four are the five KPIs. Choices for the owner, item 3.
- `holdingRows(doc)`:
  - Rows with `asset_class` `securities` or `unsupported`, each with:
    - holding: `ticker ?? symbol ?? instrument.id`
    - account label
    - quantity
    - native value: `nativeAmount(row.value)`
    - `value_converted`, `cost_converted` and `unrealized_gain_converted`
    - weight: `share(row.value_converted, doc.value.known_subtotal)`
    - status: basis, `value_as_of`, `codes` and `gaps`
  - No price column. Choices for the owner, item 4.
- `cashRows(doc)`: `cash` rows with account label, native amount, `value_converted` and `value_as_of`, and no cost or gain field.
- `allocation(doc, by: "account" | "class" | "currency")`:
  - Decimal sums of `value_converted` over `securities` and `cash` rows. The class key is `asset_class`, and the currency key is `row.value.currency`.
  - Groups are sorted by amount descending, then label. Each group carries `share` of the grand total.
  - Rows with a null `value_converted` are left out and counted in `unvalued`.
- `filterHoldings(rows, {query, accountId, currency})`:
  - Case-insensitive substring match on the holding, ticker, symbol and account label.
  - Exact match on account ID and native currency.
- `reasonMessage(code)`: an exhaustive `switch` over the union of `Figure["reasons"]`, `AnalysisRow["gaps"]` and `AnalysisRow["codes"]`, returning a `Message` key. A missing case must fail `tsc` (`never` check).
- `historyAxis(points: { date: string }[], locale)`: the distinct dates, sorted ascending, formatted with `formatSourceTime`. Each date appears once.

### Part B: toolbar, data and page states

- `AnalysisToolbar` props:

```tsx
{ currency: AnalysisCurrency; onCurrency: (c: AnalysisCurrency) => void; currencyDisabled: boolean;
  currencyNote: ReactNode | null; saveError: ReactNode | null;
  state: ToolbarState; onRefresh: () => void; download?: ReactNode }
```

  - A labelled native `<select>` lists the three currencies. Its label names what it changes ("Reporting currency").
  - A Refresh button is disabled while `updating`.
  - The freshness line shows "Values as of {asOf}" and "Prices and rates checked {lastChecked}". It is `role="status"` while updating and says "Updating…".
  - When `stale`, an inline `role="alert"` shows the failure and a Retry button that calls `onRefresh`.
  - `download` renders only when given. The page passes nothing, so there is no Download button until RPT-013B fills the slot.
- Data in `investments.tsx`:
  - Preferences: `useQuery({ queryKey: preferencesKey(userId), queryFn, retry: false })`.
  - Analysis:

```ts
useQuery({
  queryKey: ["v2", me.user.id, me.portfolio.id, "analysis", "securities", currency],
  queryFn: ({ signal }) => read<SecuritiesAnalysis>(`/analysis/securities?currency=${currency}`, signal),
  enabled: preferencesSettled, placeholderData: keepPreviousData,
  staleTime: 60_000, refetchOnWindowFocus: false, retry: false,
})
```

- A currency choice:
  - Choosing a currency sets the page state at once and calls `saveReportingCurrency` through `useMutation`. On success it writes the result to the preferences cache.
  - On failure the page keeps the chosen currency for this visit and shows "Couldn't save {code} as your default" with Try again.
- Every money label comes from `doc.report_currency`, never from the selector. While a currency switch is loading, the previous values stay labelled in their own currency next to "Updating…".
- Refresh calls `analysis.refetch()` and nothing else. It never calls an import route. Decisions needed, item 1.
- Page states:
  - Loading, with no data: the `h1`, the toolbar (disabled) and each section heading render with an `aria-busy` placeholder block. No number renders, and in particular no `0`.
  - `empty`: `PageEmpty` with "No holdings have been imported yet" and one action, the "Enable a source" link to `/app/sources`. No toolbar figures render (Decisions needed, item 4).
  - `noHoldings`: `PageEmpty` with "Your latest import has no holdings" and one action, an "Import a file" link to `/app/import`.
  - Error, with no data: `PageError` with a message for the code (`instance_not_ready`, `analysis_unavailable`, otherwise generic) and Retry.
  - Error, with data: the toolbar's `stale` state.
  - 401 is already handled by the transport.

### Part C: figures and tables

- Order on the page:
  1. `h1` "Stock/Bond"
  2. toolbar
  3. headline
  4. value history
  5. key figures
  6. allocation
  7. holdings
  8. cash

  Sections 4 to 8 each have an `h2`.
- Headline:
  - The large value is `amount(value, report_currency, locale)`.
  - The gain line below it gives the amount and the percent when known.
  - There is no "change today" and no change amount (Requirements, Visual direction).
- Status next to a value: one `FigureStatus` component, a native `<details>` whose `<summary>` reads "Partial", "Not available" or "From the source file" in words and whose body lists `reasonMessage` texts. An internal code is never shown.
- Holdings table: `DataTable` with `labelledBy` set to the section `h2` ID.
  - Above it: a search field, an account `<select>` ("All accounts" first) and a currency `<select>` ("All currencies" first), each with a visible label.
  - Columns: Holding, Account, Quantity, Native value, `Value ({report_currency})`, `Book cost ({report_currency})`, `Unrealized gain ({report_currency})`, Weight, Status.
  - Amounts in the report currency use `plainAmount`, because the header names the currency once. A null value shows "—" with its status, never 0.
- Cash table: `DataTable` with `labelledBy`. Columns: Account, Amount (native, with code), `Value ({report_currency})`, Source date. No cost, gain or weight column.

### Part D: allocation and value history

- Allocation:
  - Three groups with tabs or headings in one section: by account, by asset class and by currency.
  - Each group is a horizontal bar `Chart` whose title names the currency, for example "Value by account (USD)". Next to it is a `DataTable` with `labelledBy` and the columns Group, `Value ({report_currency})` and Share.
  - When `unvalued > 0`, a line says "{n} holdings have no value and are not included".
- Value history:
  - The section renders its `h2` and an empty state: "A value history appears when daily prices are available".
  - It has no range buttons, no line and no points, so nothing is fabricated.
  - `ValueHistory` takes `points: { date: string; value: string | null }[]` and renders the chart with `categoryAxis` and `historyAxis` labels when points exist. The page passes `[]` until MKT-009D adds a series. Decisions needed, item 2.
- Never render `references.btc` or any Bitcoin, crypto or edition text on this page.

### Part E: tests, captures and docs

- Browser fixtures:
  - Each mock document is typed `SecuritiesAnalysis`, so drift from the contract fails `tsc`.
  - The preferences mock is stateful. PUT checks `expected_revision`, raises the revision and stores the value, and GET returns the stored value.
  - Intercept `**/api/v2/analysis/securities?*` and `**/api/v2/me/preferences` with `page.route`, as `v2-sources.spec.ts` does.
  - Assert that no `/api/v1` request and no `/api/v2/import` request is sent.
- Fixture G (synthetic; the rate is 1.25 CAD per USD):
  - Two accounts: A1 "Example TFSA" and A2 "Example RRSP".
  - XEQT (XTSE) in A1: quantity 100, value CAD 3200.00, cost CAD 2800.00, gain CAD 400.00, `value_as_of` `2026-11-28`.
  - VTI (ARCX) in A2: quantity 10, value USD 2500.00, cost USD 2000.00, gain USD 500.00, `value_as_of` `2026-11-27T21:00:00Z`.
  - Cash: USD 100.00 in A1 and CAD 150.00 in A2.
  - Observations: A1 `2026-11-28` and A2 `2026-11-27T21:00:00Z`, both `complete`.
  - `valuation_time` is `2026-12-01T15:00:00Z`.
  - Converted values:

    | Field | CAD document | USD document |
    |---|---|---|
    | XEQT value, cost, gain | 3200.00, 2800.00, 400.00 | 2560.00, 2240.00, 320.00 |
    | VTI value, cost, gain | 3125.00, 2500.00, 625.00 | 2500.00, 2000.00, 500.00 |
    | Cash A1 (USD 100), A2 (CAD 150) | 125.00, 150.00 | 100.00, 120.00 |
    | `value`, `cost`, `unrealized_gain` (all `available`) | 6325.00, 5300.00, 1025.00 | 5060.00, 4240.00, 820.00 |
    | Cash line | 275.00 | 220.00 |

- Fixture P (partial): G (CAD) plus XYZ in A2.
  - XYZ is SECURITY USD, quantity 5. `value`, `value_converted`, `unrealized_gain` and `unrealized_gain_converted` are null. Its cost is USD 300.00, `cost_converted` is 375.00, `cost_status` is `known` and `gaps` is `["value_unavailable"]`.
  - `value` is `partial`: `known_subtotal` 6325.00, `complete_total` null, counts 2 of 3, `reasons: ["value_unavailable"]`.
  - `cost` is `available`: 5675.00 for both totals, counts 3 of 3.
  - `unrealized_gain` is `partial`: `known_subtotal` 1025.00, `complete_total` null, counts 2 of 3, `reasons: ["value_unavailable"]`.
  - The gain percent is therefore not shown.
- Fixture E (empty): `rows: []`, `observations: []`. The `securities` and `cash` lines and the `value`, `cost` and `unrealized_gain` Figures are all `unavailable` with `no_positions`, as `_empty_figure` builds them (`src/kurafolio/web_v2/analysis.py:162-177`). `test_ac_01_no_accepted_root` (`tests/test_web_v2_analysis.py:149`) asserts the `value` Figure of that document.
- Browser cases (`v2-investments.spec.ts`, each test name starts with its AC ID):

| AC | Case | Expected |
|---|---|---|
| 01 | G with the CAD preference | Headline `CA$6,325.00`. The holdings table has XEQT and VTI, with values 3,200.00 and 3,125.00 and weights 50.59% and 49.41%. The gain is `CA$1,025.00` and 19.34%. `main` text matches neither `/bitcoin\|btc\|edition/i`. |
| 02 | G | The cash table lists A1 `100.00 USD` → 125.00 and A2 `150.00 CAD` → 150.00. Its headers include no Book cost, Unrealized gain or Weight. XEQT and VTI are not in it, and no cash row is in the holdings table. |
| 03 | G, then choose USD | The PUT body is `{locale:"en-CA", time_zone:"UTC", reporting_currency:"USD", expected_revision:0}`. The next request has `currency=USD`. The headline is `US$5,060.00` and the headers say `(USD)`. The allocation titles say USD, and the account table shows 2,660.00 (50.38%) and 2,620.00 (49.62%). After a reload the first analysis request has `currency=USD`, and no `currency=CAD` request is sent. |
| 03 | The preference is EUR | The request has `currency=CAD`, the "not available on this page" note is shown, and no PUT is sent. |
| 04 | P | The headline is `CA$6,325.00` beside "Partial". Opening it shows the en-CA text for `value_unavailable`. The XYZ value cell is "—". No `complete_total` figure or "Total" label appears for the value. The gain shows 1,025.00 with "Partial" and no percent; book cost shows 5,675.00. |
| 05 | G, then Refresh with the response held | The old headline stays and "Updating…" shows. Release with 503 `instance_not_ready`: the values stay, an alert and Retry appear, and "Prices and rates checked" still shows the old time. Retry answers 200 with a new `valuation_time`, which is shown, and the alert disappears. |
| 06 | E | An "Enable a source" link goes to `/app/sources`. `main` has no `0.00`, `CA$0` or `$0`. |
| 07 | G | The value history section shows its empty-state text and no range buttons. The axis rule itself is a unit case. |
| 08 | G and P | `main` text contains no snake_case code from the schema enums (`/\b[a-z]+_[a-z_]+\b/` finds none). No `<caption>` text equals the text of the nearest preceding heading. |
| 09 | G | Exactly one `h1`. Tab reaches the currency select, Refresh, the search field, both filters and each sort button, with a visible focus outline. Axe finds no violations in light and dark. At 375 and 1024 px, `scrollWidth <= innerWidth`. In zh-TW and zh-CN (switched with the language select), the `h1` and section headings come from the catalog. |

- Unit cases (`v2-investments.test.ts`, names start with the AC ID or "toolbar"):

| Case | Expected |
|---|---|
| toolbar: no data | `loading` |
| toolbar: data, fetching | `updating`, with the previous `lastChecked` |
| toolbar: data, failed | `stale`, with the previous `lastChecked` |
| toolbar: asOf | `2026-11-28` from G's observations |
| AC-03 `analysisCurrency` | USD gives USD and no note. EUR gives CAD and `unsupported`. Failure gives CAD and `unavailable`. |
| AC-03 `saveReportingCurrency` 409 | One re-read, then one PUT with the new revision. If the re-read already holds USD, no second PUT. A second 409 throws. |
| AC-01 `allocation` on G (CAD) | By account: 3325.00 (50.38%) and 3275.00 (49.62%). By class: securities 6325.00 (95.83%) and cash 275.00 (4.17%). By currency: CAD 3350.00 (50.76%) and USD 3250.00 (49.24%). |
| AC-01 `keyFigures` accounts on G | 2: A1 and A2 appear in both rows and observations and are not counted twice. |
| AC-01 `keyFigures` accounts on G plus an observation for A3 with no rows | 3. |
| AC-04 `headline` on P | `{ amount: "6325.00", partial: true, reasons: ["value_unavailable"] }` |
| AC-07 `historyAxis` | One point gives one label. Two points out of order give two labels in date order. Five points with a repeated date give four distinct labels in order. |
| AC-08 `reasonMessage` | Every code of the three unions maps to a key present in all three catalogs, and no message contains `_`. |
| format | `formatSourceTime("2026-11-01", "en-CA", "America/Toronto")` contains "1" and "Nov", not "Oct 31". `nativeAmount({amount:"-1234.5",currency:"EUR"},"en-CA")` is `−1,234.50 EUR`. `share("1","3")` is `33.33`. |

- `v2-shell.spec.ts`: the `/app/investments` loop mocks preferences and fixture E, so "Enable a source" still leads to `/app/sources`. Exposures and Crypto stay as they are.
- Captures:
  - `captureV2Shell` mocks fixture E and the default preferences, so `web-v2-shell.png` keeps showing the offer. It also captures `web-v2-investments.png`: G at 1440 px in light mode, with a caption.
  - Review both images at full size before committing.
- Verification:
  - `npm --prefix frontend run format:check`, `run check:source`, `test` and `run build`.
  - `npm --prefix frontend run test:e2e -- v2-investments.spec.ts v2-shell.spec.ts`.
  - `python scripts/check_publication.py --worktree` and `python scripts/check_pr_image.py`.
  - The browser suite and the capture need local port binding and Chromium. If the sandbox has neither (ENG-102), record that in Handoff, leave AC-05, AC-06 and AC-09 unchecked, and ask the owner to run them.

### Do not touch

- Any file under `src/`, `tests/*.py`, `frontend/src/v2/analysis-schema.d.ts`, `tests/fixtures/web_v2/analysis-openapi.json`, the V1 components and pages, and the behaviour of `lib/format.ts`.
- The Exposures, Crypto, Total, Home, Import, Sources, Settings and Profile routes.
- The other preference fields. This page writes `reporting_currency` only.
- Do not call a market, import or report route, and do not add one.

### Stop and ask if

- The served document differs from `analysis-schema.d.ts`, or a field this plan names is missing. Return the contract question to ANL-012A; do not adapt the page.
- An answer under Decisions needed is missing from `main`, or differs from the option this plan is written for.
- Showing a figure would need arithmetic beyond Decimal sums and shares of converted strings, for example a price, a change or a cross-currency total.
- APP-011H, MKT-009B or RPT-013B merges first and changes the shell route, the toolbar contract or the "Enable a source" rule.
- A test passes only by asserting a number the fixture does not state.

## Plan

- [x] Owner answers Decisions needed items 1 to 4 (2026-12-03, option (a) of each).
- [x] Part A account count names `observation.account_id` (Decisions needed, item 5, 2026-12-04).
- [x] Part A: format, preference, toolbar and page models with unit tests.
- [x] Part B: toolbar, data hooks and page states; mount the route in the shell.
- [x] Part C: headline, key figures, holdings and cash tables.
- [x] Part D: allocation and the value history empty state.
- [x] Part E: browser spec, shell spec, captures, screenshots and docs.

## Decisions needed

1. **Refresh before MKT-009B.** The Requirements say "Refresh calls the market refresh route from MKT-009". That route is not built (MKT-009B is `ready`), and its DTO does not exist. MKT-009B's scope leaves out "any page change beyond what ANL-012B already expects".
   - (a) Refresh calls the analysis GET again. Freshness shows the newest source date ("as of") and `valuation_time` ("checked"). MKT-009B then wires its `POST /api/v2/market/refresh` and `GET /api/v2/market/status` into the toolbar's `onRefresh` and `ToolbarState`, as part of the page change ANL-012B "already expects". The MKT-009B planner adds that to its Build plan.
   - (b) Add MKT-009B to `depends_on` and wait. This page then ships after a frontier ticket with a migration and a new process.
   - (c) Hide Refresh until MKT-009B. AC-05 cannot be met.
   - Recommendation: (a). It never imports data, shows only contract fields and keeps the V2 order. The owner confirms that (a) meets the Refresh line for now.
   - Resolved 2026-12-03: (a). The owner answered "ANL-012B Refresh: the market refresh route (MKT-009B) isn't built yet. What should the toolbar's Refresh button do for now?" with "Refetch analysis (Recommended)" (relayed by the coordinating session).
2. **Value history and AC-07 without a series.** On 2026-11-22 the owner chose ANL-012A item 2 (a), which adds no series until MKT-009D. The "chart plots import dates" line therefore waits.
   - (a) The section shows its empty state with no range buttons. AC-07 is verified by unit cases on the axis rule (`historyAxis`) and the `ValueHistory` chart with `categoryAxis`, which the page uses once MKT-009D supplies points. The page-level check of AC-07 moves to MKT-009D.
   - (b) Return a series contract to ANL-012A first. That reopens a merged frontier contract.
   - Recommendation: (a). The owner confirms this reading of AC-07 and of "value history from actual observations".
   - Resolved 2026-12-03: (a). The owner answered "ANL-012B acceptance check AC-07 (value history axis labels): there's no value history data yet (MKT-009D). How should it be handled?" with "Empty state now (Recommended)" (relayed by the coordinating session).
3. **The `frontend-shell` resource.** Mounting the page edits `frontend/src/v2/shell.tsx`. APP-011H holds `frontend-shell` and plans to edit the same file. This ticket lists only `frontend-analysis` and `frontend-i18n`.
   - (a) Add `frontend-shell` to `resources`, so `claim` serializes this ticket with APP-011H.
   - (b) Leave `resources` unchanged and accept a possible merge conflict.
   - Recommendation: (a). Changing `resources` of an approved ticket needs the owner's confirmation in the Log.
   - Resolved 2026-12-03: (a). The owner answered "ANL-012B edits shell.tsx, which APP-011H also edits. Add the `frontend-shell` resource to ANL-012B so two builders can't change that file at the same time?" with "Add frontend-shell (Recommended)" (relayed by the coordinating session).
4. **AC-06 before APP-011H.** "Given no securities source is enabled" needs the catalog's `asset_classes`, which APP-011H adds.
   - (a) Until APP-011H, offer "Enable a source" when the response has no page rows and no observations. APP-011H then adds the source check, so an enabled source with no import leads to Import instead.
   - (b) Wait for APP-011H.
   - Recommendation: (a). The AC-06 test mocks "no source and no data", which both rules answer the same way.
   - Resolved 2026-12-03: (a). The owner answered "ANL-012B acceptance check AC-06 ("Enable a source"): the information about which sources are enabled comes from APP-011H, which isn't built yet. What should the page do for now?" with "No-data rule now (Recommended)" (relayed by the coordinating session).
5. **Account-count field in observations.** Part A named `account.id` for the account count over rows and observations, but observations carry only the flat `account_id`. A builder blocked on this on 2026-12-04.
   - Resolved 2026-12-04: count the distinct union of `row.account.id` and `observation.account_id`, using the existing API. Both fields hold the same account ID (Context, "Account IDs in the document"), so this corrects the field name in the plan and changes no rule. The builder's Log on its unmerged branch reports that the owner confirmed this rule on 2026-12-04; merging this plan change records it on `main`.

### Choices for the owner (planner judgement; no answer needed unless you disagree)

1. Currency list: the selector offers CAD, USD and TWD, the only codes the analysis API accepts. A stored EUR or other preference shows CAD with a note and is not overwritten unless the user picks a currency here.
2. First load: the analysis request waits for the preferences read, so there is no CAD flash before USD. The selector shows CAD, disabled, until the preference loads.
3. KPIs: the five are value, book cost, unrealized gain, accounts and last source date, following Expected behaviour. Cash is its own section with its total, not a sixth KPI, although Visual direction lists cash among the key figures.
4. No price column: the contract has no price, and value ÷ quantity would look like a quote. Prices arrive with MKT-009B.
5. Instants show in the preference `time_zone` with the zone name. Date-only tokens show as written.
6. Unscoped observations: `observations` on the securities route also lists crypto-role holdings heads (Context, "Account IDs in the document"). Until the contract scopes it, such an account adds to the account count and can set "as of" and the last source date. With only such a head and no rows, `pageState` gives `noHoldings` ("Import a file") instead of "Enable a source". The page cannot filter these, because an observation carries no role. The AC-06 test (no rows and no observations) is unaffected. Scoping `observations` by route is a contract question for ANL-012A, or for APP-011H with the source-aware rule. It does not block this build.

## Handoff

- State: Repair round 1 passed the independent re-check. Draft PR #152 includes the repair and developer verification through `20b2656`. This handoff records the owner's decisions without changing the application.
- Next step: Await owner approval to push this ticket-only update. [Push CI run 47753827852](https://github.com/gh-slee/kurafolio/actions/runs/47753827852) passed on `20b2656`; [PR run 47753832542](https://github.com/gh-slee/kurafolio/actions/runs/47753832542) was in progress at the re-check.
- Verify: Locked frontend install, production build, format check, source check (61 files, no violations), and Vitest (61 tests) passed. Chromium passed all 19 tests in `v2-investments.spec.ts` and `v2-shell.spec.ts` (no skips), including the new zh-TW and zh-CN checks at 375 px. The initial fixture start refused a temp directory inside the checkout; rerunning with an isolated temp directory outside the checkout succeeded. The synthetic capture reported no browser errors or external requests. Both planned desktop images were visually checked and matched the committed files byte for byte. The out-of-scope phone image was left unchanged.
- Gotchas: Observations are not scoped by the securities route. Follow Decisions needed item 5 and planner note 6. AC-07 exercises the ordered, distinct labels in a unit test and the empty history in the browser. A populated panel waits for MKT-009D.
- Owner decision: The existing toolbar Refresh serves as the partial state's next action (finding 3, re-check B). No code change. A regression test for retaining the last good analysis document when a currency switch fails (re-check C) is follow-up work, outside this PR.
- Independent review: [Original review](https://github.com/gh-slee/kurafolio/pull/152#issuecomment-7470739330) on `065f39a`, [repair responses](https://github.com/gh-slee/kurafolio/pull/152#issuecomment-7471285809), and [fresh-context re-check](https://github.com/gh-slee/kurafolio/pull/152#issuecomment-7485913440) through `20b2656`. QA passed the repair and found no regression by inspection. Execution permission was denied; the local tests above are developer evidence.

## Log

- 2026-11-10 planner: created from the UI/UX feature inventory (tickets/UX_FEATURE_INVENTORY.md).
- 2026-11-10 planner: added history-axis, internal-code and repeated-heading criteria carried from superseded ANL-111, APP-107 and RPT-103.
- 2026-11-10 planner: added the owner-confirmed visual direction for the investment pages.
- 2026-11-10 planner: owner approved Gate A for the V2 MVP scope of this ticket on 2026-11-10 and released it (status ready).
- 2026-11-13 planner: removed the answered gate question and the stale handoff wording.
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved the "Nearest shipped page" bullet of Current behaviour, "Expected behaviour", "Scope", "Implementation notes" and "Visual direction" from Context into Requirements and numbered the acceptance criteria AC-ANL-012B-01 to 09. Spec hash sha256:2137e3a3e730ec66d9d0d535270c97df145f96206587aa559cfe02dcf56c53b4, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:2137e3a3e730ec66d9d0d535270c97df145f96206587aa559cfe02dcf56c53b4.
- 2026-12-03 claude-code/opus-5.5: wrote the Build plan from `main` at `6d2b794` in plan pull request #141 (https://github.com/gh-slee/kurafolio/pull/141). It adds Context findings, replaces the Plan steps and opens Decisions needed items 1 to 4 (Refresh before MKT-009B, AC-07 without a value series, the `frontend-shell` resource, AC-06 before APP-011H). Gated sections and front matter are unchanged; the spec hash still matches. A build waits for the owner's answers.
- 2026-12-03 claude-code/opus-5.5: recorded the owner's answers to Decisions needed items 1 to 4, given on 2026-12-03 in the coordinating conversation and relayed by it: "Refetch analysis (Recommended)", "Empty state now (Recommended)", "Add frontend-shell (Recommended)" and "No-data rule now (Recommended)". Option (a) of each is now a decided rule. With the owner's answer "Add frontend-shell (Recommended)" to "Add the `frontend-shell` resource to ANL-012B so two builders can't change that file at the same time?", `resources` now includes `frontend-shell`. Gated sections are unchanged; the spec hash still matches.
- 2026-12-04 codex/gpt-6.2-sol: claimed ANL-012B and verified the approved spec against the merged plan. Blocked before implementation because observations have `account_id` and Part A names `account.id`. Recorded the contract question in Decisions needed item 5.
- 2026-12-04 codex/gpt-6.2-sol: the owner confirmed item 5. Count the distinct union of `row.account.id` and `observation.account_id` using the existing API. Implementation is blocked until the planner amendment merges to `main`.
- 2026-12-04 claude-code/opus-5.5: amended the Build plan in plan pull request #149 (https://github.com/gh-slee/kurafolio/pull/149) after a builder blocked on the account-count field. Part A now counts the distinct union of `row.account.id` and `observation.account_id`, recorded as Decisions needed item 5, with two unit cases. Added the Context finding that `observations` on the securities route is not scoped (planner note 6, non-blocking). Rechecked against `main` at `664b6b1`. Gated sections and front matter are unchanged; the spec hash still matches.
- 2026-12-04 codex/gpt-6.2-sol: resumed implementation on the merged plan amendment.
- 2026-12-04 codex/gpt-6.2-sol: implemented the investments model, toolbar, page, tables, allocation and history placeholder. Focused unit tests and the production frontend build passed. Browser verification is pending.
- 2026-12-04 codex/gpt-6.2-sol: verified the browser acceptance cases, including currency persistence and retry, partial figures, keyboard access, all three locales and both themes. Added reviewed synthetic desktop captures and updated the Stock/Bond documentation.
- 2026-12-04 codex/gpt-6.2-sol: tightened source-time detection so invalid timestamps retained as legacy text stay unchanged. Added a formatting regression test.
- 2026-12-07 claude-code/sonnet-5.5: took over the stale claim after the independent review (the owner said "continue") to repair PR #152.
- 2026-12-07 claude-code/opus-5.5: independent review of head 065f39a: code passes; CI `python-312-linux` cancelled on timeout and re-run by the owner; non-blocking findings 2 to 10 posted on PR #152 (https://github.com/gh-slee/kurafolio/pull/152#issuecomment-7470739330).
- 2026-12-07 claude-code/sonnet-5.5: repaired the review findings: kept the last good analysis when a currency switch fails, kept `role="status"` on the freshness line, used one date comparator in `historyAxis`, added a zh-TW and zh-CN 375 px overflow check, refreshed the stale capture documentation. Answered the UTC axis (the plan's `historyAxis` has no zone argument) and the partial-figure next action (plan silent; left as a planner question).
- 2026-12-07 claude-code/sonnet-5.5: outcome: implemented by codex/gpt-6.2-sol, reviewed by claude-code/opus-5.5, 1 review repair round, spec silent on the next action of a partial figure.
- 2026-12-07 opencode/gpt-6.2-sol: took over after the owner confirmed the Claude Code session had stopped. Fast-forwarded the ticket worktree to `fb29ce9`; the approved spec matches `origin/main`.
- 2026-12-07 opencode/gpt-6.2-sol: outcome: implemented by codex/gpt-6.2-sol, reviewed by claude-code/opus-5.5, 1 repair round by claude-code/sonnet-5.5 and locally verified by opencode/gpt-6.2-sol. The Build plan does not specify a next action for a partial figure.
- 2026-12-07 opencode/gpt-6.2-sol: fresh-context QA re-checked the repair and ticket changes through `20b2656`: code passed, no regression found, findings 2, 4, 7, 8, 9 and 10 fixed, and finding 6 justified. QA ran no tests because execution permission was denied. Findings A–D and the responses are recorded in [PR #152](https://github.com/gh-slee/kurafolio/pull/152#issuecomment-7485913440).
- 2026-12-07 opencode/gpt-6.2-sol: the owner said "go with rec" on B(a) and C. The existing toolbar Refresh is the next action for a partial figure, which the Build plan had not specified. The failed-currency-switch regression test is deferred to follow-up work. Neither decision changes the code in this PR.
