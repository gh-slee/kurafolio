---
id: ANL-012C
title: Build the V2 Crypto page
priority: P0
status: done
type: feature
parent: ANL-012
depends_on: [ANL-012B, ANL-115]
resources: [frontend-analysis, frontend-i18n, frontend-shell]
risk: medium
size: M
agent_tier: standard
gate: owner
gate_approval: "owner 2026-11-10, V2 MVP scope as written in this ticket"
review: independent
branch: ticket/anl-012c-build-the-v2-crypto-page
pr: https://github.com/gh-slee/kurafolio/pull/191
spec:
spec_approved: sha256:55d2377916623369929ca3799242d0b00b39db2b573d474a9c02cec11e11984f
updated: 2026-12-13
---

# ANL-012C: Build the V2 Crypto page

## Goal

A V2 user who imported Bitcoin purchase records wants to see how much they acquired and what it is worth, under the approved assumption that acquired coins are still held. The shipped Bitcoin page mixes this with funding, cash flows and source-specific wording.

## Context

### Current behaviour

- No V2 page exists. The shipped UI talks only to `/api/v1` (`frontend/src/lib/api.ts`).
- Nearest shipped page: Bitcoin & flows (`frontend/src/components/analysis.tsx:480-590`). Observed 2026-11-10: it shows "Bull purchases (BTC equivalent)", a monthly "Funding, unclassified" column and a "Recorded cash flows" section; labels name one provider.
- Data: `GET /api/v2/analysis/crypto` from ANL-012A; positions from ANL-008.

### Found while planning, 2026-12-08 at `f226563`

- Dependencies:
  - ANL-012B (#152) is merged. It shipped the shared toolbar (`frontend/src/v2/analysis-toolbar.tsx`, `analysis-toolbar-model.ts`), the formatting helpers (`analysis-format.ts`), the preference calls (`preferences.ts`), the Stock/Bond page (`investments.tsx`, `investments-model.ts`) and the `analysis.css` layout.
  - APP-011H (the source-aware "Enable a source" rule) is `ready` and not built. It holds `frontend-shell`. This ticket's edit to `shell.tsx` now holds it too, so the two are claimed one at a time (Decisions needed, items 1 and 2, resolved 2026-12-08).
  - MKT-009B and MKT-009D are not built, so there is no daily value series and no market refresh route. ANL-012B Decisions needed items 1 and 2 settled how the shared toolbar and the value history behave until then.
  - ANL-113 (`frontend-analysis`) is `ready`. It changes only Stock/Bond tests, but it shares the resource, so the two cannot be claimed at the same time.
- The crypto route (`src/kurafolio/web_v2/analysis.py`, `projection/positions.py`):
  - The query is exactly `currency=CAD|USD|TWD`, as on the securities route.
  - `rows` holds only `crypto` rows. Each one is a group of counted purchases and sales for one (account, instrument) pair. Crypto balances observed in a crypto-role account are never rows; they are counted in `crypto.excluded.balance_observation` (`positions.py:150-153`). A crypto holding observed in a non-crypto-role account is a crypto row with no activities.
  - Row fields: `instrument.symbol` and `instrument.network` (`BTC`/`bitcoin` or `LBTC`/`liquid` are BTC-equivalent, `positions.py:21-23`), `btc_equivalent`, `quantity` (purchased minus counted sales), `value` in the quote currency (USD) with `value_converted`, and `value_as_of`, which is the quote time. `cost` is the sum of the purchase costs only when every cost is known and in one currency. Otherwise it is null with gap `cost_unavailable` or `cost_currency_mixed`. `unrealized_gain` is null when the cost is null or a sale was counted (`codes` has `sales_counted`). An LBTC row has code `valued_as_btc_equivalent`.
  - `crypto` (`CryptoDetail`, `analysis-schema.d.ts:224`):
    - `btc_equivalent_quantity` sums the BTC-equivalent rows. It is null when there are no rows, when an observed BTC holding cannot be valued, or when sales exceed purchases.
    - `activities` lists every counted BUY and SELL as one item per (activity, account, instrument), with `economic_group_id`, `kind`, `account_id`, `instrument_id`, `quantity` (sale quantities are negative), `cost` (BUY only, native currency, null when unknown), `occurred_at` (stored time token) and `has_crypto_fee`. Transfers, deposits, pending, cancelled and voided records are not activities. They are counted by code in `excluded`, along with `balance_observation`.
    - `spending` is a Figure in the report currency over the BUY items. Its `counted_count` and `position_count` count purchases, not holdings.
    - `purchase_rate` is `available` only when every BTC-equivalent BUY has a known cost, the costs share one currency and no `economic_group_id` repeats. Its `rate` stays in that cost currency, whatever the report currency (`analysis.py:201-222`).
    - `state` is `no_eligible_acquisitions` when there are no rows. Then every Figure is `unavailable` with reason `no_eligible_acquisitions`, not `no_positions` (`analysis.py:157-159`).
  - The `excluded` counts are not limited to crypto. `not_acquisition` counts every non-BUY/SELL activity and `non_crypto_purchase` counts security purchases (`positions.py:39-55`). Only `balance_observation` is crypto-specific.
  - `observations` is unscoped, as on the securities route (ANL-012B Context). On this route it lists securities and crypto-role holdings heads alike, so this page cannot use it.
  - `references.btc.source` and `references.fx[].source` hold provider names ("Coinbase Exchange", "Bank of Canada"). AC-05 forbids showing them.
  - No field names a source or provider for a row. The nearest is the account `label`, which comes from the user's mapping (Decisions needed, item 3). The contract has no monthly aggregate (Decisions needed, item 4).
  - A BUY with acquisition legs in two positions gives two activity items that both carry the full purchase cost. `_crypto_detail` then adds that cost twice to `spending`, and each row's `cost` includes it in full (`analysis.py:225-234`, `positions.py:214-222`). Validation does not forbid such a BUY (`domain/validation_v1.py:543-546`). Decisions needed, item 5; the contract fix is filed as ANL-114 and is not a dependency of this ticket.
- Frontend facts:
  - `lib/format.ts` `quantity()` trims trailing zeros, so `"0.030"` prints `0.03`. AC-01 expects `0.03000000`.
  - The chart tooltip always formats the value as money (`chart-view.tsx:104`), which would print a BTC quantity as `CA$0.03`.
  - `FigureStatus` and `MoneyFigure` in `investments.tsx:239,267` are module-private. `ValueHistory` (`:610`), `figureValue` and `reasonMessage` (`investments-model.ts`) are exported. `reasonMessage` already covers every crypto reason and code.
  - The shell renders `/app/crypto` through `placeholder(...)` with "Enable a source" (`shell.tsx:195-212`, route table `:284-307`). `v2-shell.spec.ts:122-133` clicks that link on `/app/crypto` without an analysis mock.
  - `docs/web-frontend.md:53` says "Exposures and Crypto still offer 'Enable a source'".

### Found while re-planning the quantity figure, 2026-12-08 at `fd4261f`

- The owner chose "direction 1" for the quantity key figure: the contract gains a purchases-only BTC-equivalent total (counted BUY quantities, sales not subtracted), and the page shows it instead of `btc_equivalent_quantity` (owner request relayed by the coordinating session: "plan ANL-012C (direction 1: ANL-012A adds a purchases-only total quantity)"). Contract changes are out of this ticket's scope, so the field is filed as ANL-115 (`backlog`, awaiting the owner's Gate A). This plan names it `btc_equivalent_purchased_quantity`, ANL-115's recommended name.
- Why `btc_equivalent_quantity` does not fit that figure (`src/kurafolio/projection/positions.py:229-264`):
  - It subtracts counted sales.
  - It adds BTC holdings observed in non-crypto-role accounts, which are crypto rows with no activities.
  - It is null when such a holding cannot be valued or when any BTC-equivalent row has more sales than purchases.
- The estimated value, cost and gain still come from the rows, so they stay net of counted sales. With a counted sale, the purchased quantity times the BTC price no longer equals the value. [PRODUCT_CONTEXT.md](PRODUCT_CONTEXT.md) "Sales in an exchange file" records that the tracked quantity is purchases minus sales, with a one-line notice when sales were counted (Decisions needed, item 6).
- The cumulative chart in the plan merged in #168 nets sales, so its last point would differ from the new figure whenever a sale was counted (Decisions needed, item 7).
- Adding ANL-115 to `depends_on` of this approved ticket needs the owner's confirmation in the Log (Decisions needed, item 8).

## Requirements

### Expected behaviour

- Route `/app/crypto`. Label: "Tracked BTC acquisitions, assumed held".
- KPIs: tracked BTC-equivalent quantity, estimated value, known acquisition spending with cost coverage, weighted purchase rate.
- Sections: cumulative acquisitions chart, monthly table of quantity, spend and rate, breakdown by source and network.
- No opening balance, wallet verification, funding, cash-flow or period-return wording. Quote time and source time are shown separately.
- Loading keeps the page structure and never shows 0 before a response. Empty, partial, stale and error states each state what is missing and offer one next action.

### Scope

- In scope: the page, locale keys, tests.
- Out of scope: contract changes (return them to ANL-012A), exports (RPT-013B), drill-downs (ANL-107), performance or contribution figures (ANL-102).

### Implementation notes

- Reuse `frontend/src/components/data-table.tsx`, `chart.tsx`, `ui/button.tsx`, `lib/format.ts`, `lib/i18n.tsx`, `lib/theme.tsx` and the tokens in `frontend/src/styles.css`. Read [DESIGN.md](../DESIGN.md), [PRODUCT.md](../PRODUCT.md) and [web-frontend.md](../docs/web-frontend.md).
- Browser tests intercept `/api/v2` with Playwright `page.route`, as `frontend/tests/browser/onboarding.spec.ts` does for `/api/v1`, until a synthetic V2 fixture exists.
- Add locale keys to all three catalogs in one block named for this ticket; rebase before the PR.
- Use the shared toolbar from ANL-012B unchanged.
- Quantities use eight decimals (`lib/format.ts` `quantity`). LBTC is presented as BTC-equivalent with its network shown in the breakdown.
- No generic label may contain a provider name; provider names appear only as data in the source breakdown.

### Visual direction

- Owner-confirmed direction (2026-11-10): a consumer-clear top with analyst depth below. The owner finds a minimal tracker layout too simple and prefers the clarity of a retail brokerage portfolio page.
- Order on Stock/Bond, Crypto and Total, same skeleton on all three: (1) one large value with its change in amount and percent; (2) a full-width value chart with range buttons (1 week, 1 month, 3 months, 1 year, all); (3) a row of key figures (cost, unrealized gain, cash, last updated); (4) allocation by account, asset class and currency; (5) holdings table with quantity, price, market value, cost, gain and weight, sortable and searchable; (6) deeper analysis below.
- Until MKT-009 delivers daily prices, the headline shows value and unrealized gain, and the chart plots import dates; "change today" and the daily line appear when daily prices exist. Never show a fabricated change.
- Layout patterns only. Do not copy another product's colours, icons, assets or wording; keep the tokens in [DESIGN.md](../DESIGN.md).

## Acceptance criteria

- [ ] AC-ANL-012C-01: Given purchases of 0.010 and 0.020 BTC, then the page shows 0.03000000 BTC and the oracle value from the mocked contract.
- [ ] AC-ANL-012C-02: Given transfers or balance snapshots in the data, then they add nothing to acquisitions.
- [ ] AC-ANL-012C-03: Given unknown cost for some purchases, then spending shows the known part with its coverage and no unrealized difference is computed for the unknown part.
- [ ] AC-ANL-012C-04: Given no crypto source is enabled and no data, then the page offers "Enable a source"; given a disabled source with data, the data stays visible.
- [ ] AC-ANL-012C-05: No element contains the words "opening", "self-custodied" or a provider name outside the source breakdown, in any locale.
- [ ] AC-ANL-012C-06: Keyboard reachable with visible focus, one `h1`, labelled controls, chart data available as a table, no colour-only meaning; en-CA, zh-TW, zh-CN; light and dark; 375 px and 1024 px.

### Tests

- Browser spec `frontend/tests/browser/v2-crypto.spec.ts`.

## Build plan

- Based on: `main` at `f226563`, amended at `fd4261f` for the purchased quantity. ANL-012A and ANL-012B are merged; ANL-115, APP-011H, MKT-009B, MKT-009D and RPT-013B are not.
- Quantity amendment (2026-12-08, direction 1): the quantity key figure, the cumulative chart and the fixtures below are written for ANL-115's `btc_equivalent_purchased_quantity` and option (a) of Decisions needed items 6 to 8, which the owner chose on 2026-12-08. The ticket cannot be claimed until ANL-115 is merged.
- Status: on 2026-12-08 the owner chose the recommended option (a) of each of Decisions needed items 1 to 5, so this plan implements those options as decided rules. `frontend-shell` is in `resources`, with the owner's confirmation in the Log. The ticket can be claimed once this plan is on `main` and no live claim holds `frontend-analysis`, `frontend-i18n` or `frontend-shell`. ANL-114 (the split-purchase cost) is not a dependency; the page shows the server's `spending` as returned.
- Shape: one new page at `/app/crypto`, built only from the merged `/api/v2/analysis/crypto` and `/api/v2/me/preferences` routes and the ANL-012B toolbar. A pure model module holds every derivation so Vitest can test it without a DOM. No backend, contract or generated-type change.
- Build order: Part A (pure model and unit tests), Part B (data, toolbar and page states), Part C (headline and key figures), Part D (breakdown, cumulative chart and monthly table), Part E (browser spec, shell spec, capture and docs). One pull request.

### Files

- `frontend/src/v2/crypto-model.ts` (new): the page derivations (Part A).
- `frontend/src/v2/analysis-format.ts`: add `btcQuantity` (Part A). No existing export changes.
- `frontend/src/v2/analysis-page.tsx` (new): `useAnalysisDocument`, the preference, currency, query and toolbar wiring of `InvestmentsPage` (`investments.tsx:61-175`) as a hook parameterised by scope (Part B). `investments.tsx` keeps its own copy; do not refactor it here.
- `frontend/src/v2/crypto.tsx` (new): the page (Parts B to D).
- `frontend/src/v2/investments.tsx`: add `export` to `FigureStatus` and `MoneyFigure`. No other change.
- `frontend/src/components/chart-view.tsx`: an optional `formatValue?: (value: string | null | undefined) => string` prop. The tooltip uses it in place of `amount(...)` when set; when absent the output is unchanged. `chart.tsx` passes it through already (`ComponentProps`).
- `frontend/src/v2/analysis.css`: crypto-specific layout only if the existing classes are not enough, using existing tokens.
- `frontend/src/v2/shell.tsx`: the `/app/crypto` route renders `<CryptoPage me={me} />` keyed by user and portfolio ID as `InvestmentsPage` is (`shell.tsx:300-304`), beside the `/app/investments` branch. Exposures keeps its placeholder (Decisions needed, item 1).
- `frontend/src/locales/en-CA.json`, `zh-TW.json`, `zh-CN.json`: one contiguous block of `anl012c.*` keys, the same keys in all three. Reuse the `anl012b.*` toolbar, status and reason keys as they are.
- Tests:
  - `frontend/tests/v2-crypto.test.ts` (new, Vitest).
  - `frontend/tests/browser/v2-crypto.spec.ts` (new, Playwright).
  - `frontend/tests/browser/v2-shell.spec.ts`: mock fixture E of this plan and the preferences for `/app/crypto`, so its "Enable a source" click still reaches `/app/sources`.
- Captures: `frontend/scripts/capture-readme.mjs` adds one capture of fixture C at 1440 px in light mode as `assets/readme/web-v2-crypto.png`. Add its row to `assets/readme/README.md`, the image and alt text to `README.md` beside the Stock/Bond image, and the path to the allowlist in `scripts/check_publication.py:98-99`. Review the image at full size before committing.
- Docs:
  - `docs/web-frontend.md`: line 53 says only Exposures still offers "Enable a source". Add a short "V2 Crypto page" paragraph after "V2 Stock/Bond page": the tracking basis, what is not counted, the monthly rules and the browser mocks.
  - `docs/capability-status.md`: the "V2 positions calculation" row names the Crypto page next to the Stock/Bond page.

### Part A: pure modules

`analysis-format.ts`:

```ts
/** Exactly eight decimal places, no trimming, U+2212 for a negative; null or invalid gives "—". "0.030" gives "0.03000000". */
export function btcQuantity(value: string | null | undefined): string;
```

`lib/format.ts` `quantity()` trims zeros and is used by V1 pages, so it stays unchanged.

`crypto-model.ts`. Everything takes a `CryptoAnalysis` (`components["schemas"]["CryptoAnalysis"]` from `./analysis-schema`). Every sum, difference and ratio uses `AnalysisDecimal`; `chartNumber` is used only for plotting.

```ts
export type CryptoAnalysis = Schema["CryptoAnalysis"];
type Activity = CryptoAnalysis["crypto"]["activities"][number];
type Money = { amount: string; currency: string };
export type ExcludedCode = "pending" | "cancelled" | "unsupported" | "void" | "mirror"
  | "not_acquisition" | "non_crypto_purchase" | "balance_observation";

export function cryptoPageState(doc): "content" | "empty" | "snapshotsOnly";
export function cryptoFigures(doc): {
  value: FigureValue; gain: FigureValue; gainPercent: string | null;
  purchased: string | null;                      // crypto.btc_equivalent_purchased_quantity (ANL-115)
  net: string | null;                            // crypto.btc_equivalent_quantity, only when crypto.sales_counted
  spending: FigureValue & { counted: number; total: number };
  rate: Money | null; rateReasons: Reason[];
  quote: { price: Money | null; asOf: string | null };
  lastPurchase: string | null;
};
export function monthKey(token: string, zone: string): string | null;   // "YYYY-MM"
export function dayKey(token: string, zone: string): string | null;     // "YYYY-MM-DD"
export type MonthRow = { month: string | null; bought: string; sold: string | null;
  spend: Money[]; costKnown: number; purchases: number; rate: Money | null; rateReasons: Reason[] };
export function monthlyAcquisitions(doc, zone: string): MonthRow[];
export function cumulativeQuantity(doc, zone: string): { points: { day: string; total: string }[]; undated: number };
export type CryptoHolding = { key: string; source: string; network: string | null; symbol: string;
  btcEquivalent: boolean; quantity: string | null; value: string | null; cost: string | null;
  gain: string | null; weight: string | null; asOf: string | null; reasons: Reason[]; hasGaps: boolean };
export function cryptoHoldings(doc): CryptoHolding[];
export function filterCryptoHoldings(rows: CryptoHolding[], query: string): CryptoHolding[];
export function breakdownBy(doc, by: "source" | "network"): {
  groups: { key: string; label: string; amount: string; share: string | null }[]; unvalued: number };
export function excludedCounts(doc): { code: ExcludedCode; count: number }[];
```

`FigureValue` is the return type of `figureValue` from `investments-model.ts`; `Reason` is the type exported there. Import both; do not copy them.

- `cryptoPageState`:
  - `content` when `rows` is not empty.
  - `snapshotsOnly` when `rows` is empty and `crypto.excluded.balance_observation > 0`.
  - `empty` otherwise. `observations` and the other `excluded` counts are ignored, because they are not limited to crypto (Context).
- `cryptoFigures`:
  - `value`, `gain` and the gain percent follow ANL-012B `headline`: the percent is `share(gain.complete_total, cost.complete_total)` only when both Figures are `available`.
  - `spending` is `figureValue(crypto.spending)` with `counted = counted_count` and `total = position_count`, always, so the coverage shows even when complete.
  - `rate` is `purchase_rate.rate` when `status` is `available`, else null with `purchase_rate.reasons`.
  - `quote` is `references.btc.price` and `references.btc.as_of` when `status` is `available`, else both null. `references.btc.source` and `references.fx` are never read.
  - `lastPurchase` is `newestSourceTime` over the `occurred_at` of BUY activities.
  - `purchased` is `crypto.btc_equivalent_purchased_quantity` as returned. The page never sums activities to replace a null.
  - `net` is `crypto.btc_equivalent_quantity` when `crypto.sales_counted` is true, else null (Decisions needed, item 6).
- `monthKey` and `dayKey`:
  - A date-only token gives its own year, month and day.
  - An instant gives the calendar date in `zone`, through `Intl.DateTimeFormat("en-CA", { timeZone: zone, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts`. A `RangeError` for an unknown zone falls back to `"UTC"`, as `formatSourceTime` does.
  - An `other` token gives null.
- Which activities count on the monthly table and chart: an activity is BTC-equivalent when a row has the same `account.id` and `instrument.id` and `btc_equivalent: true`. Other activities (for example a non-BTC coin) appear only in the breakdown rows. This matches the server's rate rule (`analysis.py:202-205`).
- `monthlyAcquisitions` (Decisions needed, item 4), over BTC-equivalent activities grouped by `monthKey`:
  - `bought` is the Decimal sum of BUY quantities, as `btcQuantity` input (a plain decimal string).
  - `sold` is the absolute Decimal sum of SELL quantities in the month, or null when `crypto.sales_counted` is false.
  - `purchases` is the number of distinct `economic_group_id` values among the month's BUYs. `costKnown` is how many of those have a non-null `cost`.
  - `spend` holds one entry per currency: the Decimal sum of known costs, counting each `economic_group_id` once. Currencies are never added together. Entries are sorted by currency code.
  - `rate` is `sum(spend) / bought` in the one cost currency, only when every BUY in the month has a cost, all costs share one currency, no `economic_group_id` repeats among the month's BUY items and `bought > 0`. Otherwise it is null and `rateReasons` lists, sorted, `cost_unavailable`, `cost_currency_mixed` and/or `cost_allocation_unresolved`, the same codes as `_purchase_rate`.
  - Rows are sorted by month ascending. Activities with a null month form one last row with `month: null`.
  - A month with only SELLs still gets a row, with `bought` `"0"`, `purchases` 0 and `rate` null with no reason.
- `cumulativeQuantity` (Decisions needed, item 7): BTC-equivalent BUY activities with a non-null `dayKey`, sorted by `sourceTime` sort key. SELL activities are left out. One point per distinct day, whose `total` is the running Decimal sum of BUY quantities up to the end of that day. `undated` counts BUY activities with a null `dayKey`. When every BUY is dated, the last `total` equals `crypto.btc_equivalent_purchased_quantity`, with or without sales.
- `cryptoHoldings`: one item per row. `source` is `account.label` (Decisions needed, item 3). `key` is `account.id + ":" + instrument.id`. `symbol` is `instrument.symbol ?? instrument.id`. `weight` is `share(value_converted, doc.value.known_subtotal)`. `reasons` is the unique union of `codes` and `gaps`. `hasGaps` is `gaps.length > 0`.
- `filterCryptoHoldings`: case-insensitive substring match on source, symbol and network.
- `breakdownBy`: Decimal sums of `value_converted` by `account.id` (label `account.label`) or by `instrument.network` (label is the raw network token; the page localizes it). A null network groups under key `""`. Rows with a null `value_converted` are left out and counted in `unvalued`. Sort and share follow ANL-012B `allocation`.
- `excludedCounts`: the codes with a count above 0, in the `ExcludedCode` order above.

### Part B: data, toolbar and page states

- `useAnalysisDocument<T extends CryptoAnalysis>(me, scope: "crypto", sourceTimes: (doc: T) => string[])` returns `{ doc, analysis, toolbar, date, errorCode, refresh, timeZone }`.
  - It carries over, unchanged in behaviour, the preference query, `analysisCurrency`, the selection state, the `saveReportingCurrency` mutation, the last-good-document ref, `toolbarState`, the display times and the `AnalysisToolbar` element with its notes and save error (`investments.tsx:61-175`).
  - The query key is `["v2", me.user.id, me.portfolio.id, "analysis", scope, currency]` and the path is `` `/analysis/${scope}?currency=${currency}` ``, with the same `enabled`, `placeholderData`, `staleTime`, `refetchOnWindowFocus` and `retry` settings.
  - Type the `scope` parameter as `"crypto"` only. ANL-012D may widen it.
- Toolbar on this page: `sourceTimes` is the non-null `value_as_of` of the rows, which is the quote time. The toolbar therefore reads "Values as of {quote time}" and "Prices and rates checked {valuation_time}". The newest purchase time is shown separately as a key figure. That meets "Quote time and source time are shown separately" without changing the toolbar.
- Refresh calls `analysis.refetch()` only. No download slot is passed.
- Page states:
  - Loading, no data: `h1`, the scope line, the toolbar (disabled) and each section `h2` with an `aria-busy` placeholder. No number renders, and in particular no `0`.
  - `empty`: `PageEmpty` with `anl012c.noData` ("No crypto purchases have been imported yet.") and one action, the `wlP0011a.enableSource` link to `/app/sources`. No figures render.
  - `snapshotsOnly`: `PageEmpty` with `anl012c.snapshotsOnly` ("Your imports contain balances but no purchases. Balances are not counted as purchases.") and one action, the `anl012b.importFile` link to `/app/import`.
  - Error, no data: `PageError` with `anl012b.instanceNotReady`, `anl012b.analysisUnavailable` or `anl012c.analysisFailed` ("Couldn't load the Crypto analysis."), and Retry.
  - Error with data: the toolbar's `stale` state, values kept.
  - The page never reads the source catalog. Data in the document is always shown, whatever any source's state (AC-04, Decisions needed item 2).

### Part C: headline and key figures

- Order on the page:
  1. `h1` `wlP0011a.crypto` ("Crypto"), then a `<p>` with `anl012c.scope` ("Tracked BTC acquisitions, assumed held").
  2. toolbar
  3. headline
  4. value history (`ValueHistory` from `investments.tsx` with `points={[]}`, as ANL-012B Decisions needed item 2 settled)
  5. key figures
  6. breakdown by source and network
  7. cumulative acquisitions
  8. purchases by month

  Sections 4 to 8 each have an `h2`. The `h1` is the navigation label with `tabIndex={-1}` in every state, as on Stock/Bond, so the shell can focus it after navigation.
- Headline: `anl012c.estimatedValue` ("Estimated value") above `MoneyFigure` of `value`, then the `anl012b.gain` line with `MoneyFigure` of `gain` and the percent when known. No change amount.
- Key figures (`h2` `anl012b.keyFigures`), a `<dl>`:
  - `anl012c.purchased` ("BTC-equivalent purchased"): `btcQuantity(purchased)` followed by " BTC". When null: "—" with `anl012c.noBtcPurchases` ("No BTC-equivalent purchases counted"). Do not show the reasons of `doc.value` here; they describe the value, not this quantity.
    - When `net` is not null, a second line `anl012c.afterSales` ("After counted sales: {quantity} BTC") with `btcQuantity(net)`, and the one-line notice `anl012c.salesCounted` ("Sales reported in your imports are subtracted from the estimated value.").
    - When `crypto.sales_counted` is true and `net` is null (sales exceed purchases, or a BTC holding could not be valued), the second line reads `anl012c.afterSales` with "—" and `FigureStatus` "Not available" with the reasons of `doc.value`.
  - `anl012c.spending` ("Known purchase spending"): `MoneyFigure` of `spending`, then always `anl012c.costCoverage` ("{counted} of {total} purchases have a known cost").
  - `anl012c.rate` ("Weighted purchase rate"): `anl012c.perBtc` ("{amount} per BTC") with `nativeAmount(rate)`, because the rate stays in its cost currency. When null: "—" with `FigureStatus` "Not available" and `rateReasons`.
  - `anl012c.quote` ("BTC price used"): `amount(price.amount, "USD", locale)` when `price.currency` is `USD`, else `nativeAmount(price)`. Below it, `anl012c.quoteTime` ("Quote as of {time}"). When null: "—" with "Not available".
  - `anl012c.lastPurchase` ("Last purchase"): `date(lastPurchase)`.
  - When `excludedCounts` is not empty, a `<details>` with summary `anl012c.notCounted` ("Not counted as purchases") lists one line per code: `anl012c.excluded.<code>` with `{n}`, for example "2 transfers or other activities that are not purchases" and "1 balance snapshot". Use one key per code; plural forms may use a `One`/`Many` key pair as ANL-012B did for `unvalued`.
- Never render `references.btc.source`, `references.fx`, `crypto.basis`, `crypto.state` or any `economic_group_id`.

### Part D: breakdown, cumulative chart and monthly table

- Breakdown (`h2` `anl012c.breakdown`, "By source and network"). This is the only section that shows account labels (AC-05). It holds:
  - two groups, each a horizontal bar `Chart` titled `anl012c.bySource` ("Value by source ({code})") and `anl012c.byNetwork` ("Value by network ({code})"), next to a `DataTable` with `labelledBy` and the columns Group, `Value ({report_currency})` and Share. Network labels: `bitcoin` gives `anl012c.networkBitcoin` ("Bitcoin"), `liquid` gives `anl012c.networkLiquid` ("Liquid"), any other token shows as written, and `""` gives "—". When `unvalued > 0`, reuse `anl012b.oneUnvalued` and `anl012b.unvalued`.
  - the holdings table (`h3` `anl012c.holdings`, "Holdings"), a `DataTable` with `labelledBy`, a labelled search field (`anl012c.search`, "Search by source, asset or network") using `filterCryptoHoldings`, and the columns Source, Network, Asset, Quantity, `Value ({report_currency})`, `Book cost ({report_currency})`, `Unrealized gain ({report_currency})`, Weight and Status.
    - Asset is the symbol. A BTC-equivalent row whose symbol is not `BTC` adds `anl012c.btcEquivalent` ("BTC-equivalent"), for example "LBTC · BTC-equivalent".
    - Quantity is `btcQuantity(quantity)` plus the symbol.
    - Amounts use `plainAmount`. A null shows "—" with its status, never 0.
    - Status follows the ANL-012B holdings column: `FigureStatus` with "From a market quote" for `basis` `quote`, "Partial" when `hasGaps`, "Not available" when the value is null, with `asOf` as the timestamp.
    - No price column; the quote is a key figure.
- Cumulative acquisitions (`h2` `anl012c.cumulative`, "Cumulative acquisitions"):
  - When `points` is empty: `anl012c.noPurchasesDated` ("No dated purchases to plot.").
  - Otherwise a line `Chart` with `categoryAxis`, labels `formatSourceTime(day, locale, "UTC")` (a date-only key never shifts), values the `total` strings, and a `formatValue` that returns `btcQuantity(v)` followed by " BTC". Its title names the unit, "BTC-equivalent purchased over time". When `crypto.sales_counted` is true, a note under the chart reads `anl012c.cumulativeNoSales` ("Purchases only; sales are not subtracted.").
  - Below it a `DataTable` with `labelledBy` and the columns Date and `Quantity (BTC)` with `btcQuantity`. This is the chart's data as a table (AC-06).
  - When `undated > 0`: `anl012c.undated` ("{n} purchases without a usable date are not plotted.").
- Purchases by month (`h2` `anl012c.monthly`, "Purchases by month"), a `DataTable` with `labelledBy`:
  - Columns: Month, `Bought (BTC)`, `Sold (BTC)` only when `crypto.sales_counted` is true, Spend, Purchases with known cost, Rate.
  - Month: `Intl.DateTimeFormat(locale, { year: "numeric", month: "short", timeZone: "UTC" })` of the first day of the month, or `anl012c.undatedMonth` ("No usable date") for `month: null`.
  - Spend: each `spend` entry as `nativeAmount`, joined with " + ". An empty list shows "—".
  - Purchases with known cost: "{costKnown} of {purchases}".
  - Rate: `anl012c.perBtc` with `nativeAmount(rate)`, or "—" with `FigureStatus` "Not available" and `rateReasons` (no status when there is no reason).
- Never render "opening", "self-custodied", "wallet", "funding", "cash flow", "return" or a provider name in any `anl012c.*` string, in any locale. Source names appear only as data in the breakdown.

### Part E: tests, captures and docs

- Browser fixtures (`v2-crypto.spec.ts`):
  - Each mock is typed `CryptoAnalysis`, so drift from the contract fails `tsc`.
  - Preferences mock as in `v2-investments.spec.ts` (stateful, revision checked).
  - Intercept `**/api/v2/analysis/crypto?*` and `**/api/v2/me/preferences`. Assert that no `/api/v1`, `/api/v2/import` or `/api/v2/sources` request is sent.
- Fixture C (synthetic; BTC quote USD 100000.00 as of `2026-12-01T14:59:00+00:00`, rate 1.25 CAD per USD, `valuation_time` `2026-12-01T15:00:00.000000Z`):
  - `references`: `btc` `available`, price `{amount:"100000.00",currency:"USD"}`, `source` "Coinbase Exchange"; `fx` `[{currency:"CAD", per_pivot:"1.25", effective_date:"2026-11-30", source:"Bank of Canada"}]`.
  - Account X1 "Example Exchange" and account X2 "Example Broker", both `role: "crypto"`, category `synthetic`.
  - Activity G1: BUY, X1, instrument I-BTC (`BTC`, `bitcoin`), quantity `0.010`, cost CAD 1000.00, `occurred_at` `2026-09-15`.
  - Activity G2: BUY, X2, instrument I-LBTC (`LBTC`, `liquid`), quantity `0.020`, cost CAD 2600.00, `occurred_at` `2026-10-20T16:30:00Z`.
  - `crypto`: `state` `tracked`, `btc_equivalent_quantity` `0.030`, `btc_equivalent_purchased_quantity` `0.030`, `purchases_counted` 2, no sales, every `excluded` count 0, `spending` available 3600.00 (2 of 2), `purchase_rate` available `{amount:"120000.00",currency:"CAD"}`.
  - `observations` `[]`, `assumptions` `["acquisitions_assumed_held"]`, `gaps` `[]`, one `crypto` line with `native_known` `[{amount:"3000.00",currency:"USD"}]`.
  - Rows and figures:

    | Field | CAD document | USD document |
    |---|---|---|
    | X1 BTC: value (native USD), converted value, cost, gain | 1000.00 USD; 1250.00, 1000.00, 250.00 | 1000.00 USD; 1000.00, 800.00, 200.00 |
    | X2 LBTC (code `valued_as_btc_equivalent`) | 2000.00 USD; 2500.00, 2600.00, −100.00 | 2000.00 USD; 2000.00, 2080.00, −80.00 |
    | `value`, `cost`, `unrealized_gain` (all `available`, 2 of 2) | 3750.00, 3600.00, 150.00 | 3000.00, 2880.00, 120.00 |
    | `crypto.spending` (2 of 2) | 3600.00 | 2880.00 |
    | `crypto.purchase_rate.rate` | 120000.00 CAD | 120000.00 CAD |

    Native `cost` and `unrealized_gain` stay CAD in both documents (1000.00 and 250.00 for X1; 2600.00 and −100.00 for X2).
- Fixture T (AC-02): C (CAD) with `excluded.not_acquisition` 2, `excluded.balance_observation` 1 and `observations` `[{account_id:"X1", observed_at:"2026-11-30", coverage_status:"complete", position_count:1}]`. Nothing else changes, as the server would return.
- Fixture U (AC-03): C (CAD) with G2's cost null. Then X2 has `cost`, `cost_converted`, `unrealized_gain` and `unrealized_gain_converted` null, `cost_status` `unavailable` and `gaps` `["cost_unavailable"]`. `cost` is `partial` 1000.00 (1 of 2). `unrealized_gain` is `partial` 250.00 (1 of 2). `spending` is `partial` 1000.00 (1 of 2). All three carry reasons `["cost_unavailable"]`. `purchase_rate` is `unavailable` with `["cost_unavailable"]`. `value` stays `available` 3750.00. `gaps` is `[{code:"cost_unavailable", account_id:"X2", instrument_id:"I-LBTC"}]`.
- Fixture N (AC-01, a counted sale): C (CAD) with one more activity G3: SELL, X1, I-BTC, quantity `-0.005`, cost null, `occurred_at` `2026-11-01`, `has_crypto_fee` false. As the server would return it:
  - `crypto`: `sales_counted` true, `sales_counted_count` 1, `btc_equivalent_quantity` `0.025`, `btc_equivalent_purchased_quantity` `0.030`. `purchases_counted`, `spending` and `purchase_rate` are as in C. `assumptions` is `["acquisitions_assumed_held", "sales_counted"]`.
  - X1 row: `quantity` `0.005`, `value` 500.00 USD, `value_converted` 625.00, `cost` 1000.00 CAD, `cost_converted` 1000.00, `unrealized_gain` and `unrealized_gain_converted` null, `codes` `["sales_counted"]`, `gaps` `[]`. X2 is as in C.
  - `value` `available` 3125.00 (2 of 2). `cost` `available` 3600.00 (2 of 2). `unrealized_gain` `partial` −100.00 (1 of 2) with reasons `["sales_counted"]`. The `crypto` line has `native_known` `[{amount:"2500.00",currency:"USD"}]`.
- Fixture E (AC-04): `rows` `[]`, `observations` `[]`, `assumptions` `[]`. The `crypto` line and the `value`, `cost`, `unrealized_gain` and `spending` Figures are `unavailable` with `["no_eligible_acquisitions"]`, as `_empty_figure("crypto")` builds them. `crypto.state` is `no_eligible_acquisitions`, `btc_equivalent_quantity` null, `btc_equivalent_purchased_quantity` null, `activities` `[]`, every `excluded` count 0, and `purchase_rate` is `{status:"unavailable", rate:null, reasons:["no_eligible_acquisitions"]}`.
- Fixture S: E with `excluded.balance_observation` 1.
- Browser cases (each test name starts with its AC ID):

| AC | Case | Expected |
|---|---|---|
| 01 | C, CAD preference | The purchased figure reads `0.03000000 BTC`, with no "After counted sales" line and no sales notice. The headline is `CA$3,750.00` and the gain `CA$150.00` (4.17%). Spending is `CA$3,600.00` with "2 of 2 purchases have a known cost". The rate is `120,000.00 CAD per BTC` and the BTC price `US$100,000.00`. The monthly table has Sep 2026 `0.01000000`, `1,000.00 CAD`, `1 of 1`, `100,000.00 CAD per BTC` and Oct 2026 `0.02000000`, `2,600.00 CAD`, `1 of 1`, `130,000.00 CAD per BTC`. The cumulative table has `0.01000000` and then `0.03000000`. |
| 01 | C, then choose USD | The next request has `currency=USD`. The headline is `US$3,000.00`, the spending `US$2,880.00`, and the headers say `(USD)`. The rate still reads `120,000.00 CAD per BTC`. |
| 01 | N | The purchased figure reads `0.03000000 BTC` and the next line `After counted sales: 0.02500000 BTC`, with the sales notice. The headline is `CA$3,125.00`. The monthly table has a Sold column and a Nov 2026 row with Bought `0.00000000` and Sold `0.00500000`. The cumulative table still has two rows, ending at `0.03000000`, and the purchases-only note shows. |
| 01 | C, breakdown | By source: Example Broker 2,500.00 (66.67%), then Example Exchange 1,250.00 (33.33%). By network: Liquid 2,500.00 (66.67%), then Bitcoin 1,250.00 (33.33%). The holdings table shows `LBTC · BTC-equivalent`, `0.02000000 LBTC` and the gain `−100.00`. |
| 02 | T | The purchased figure is still `0.03000000 BTC` and the headline `CA$3,750.00`. The monthly table still has two rows and the cumulative table ends at `0.03000000`. "Not counted as purchases" lists the en-CA texts for 2 transfers or other activities and 1 balance snapshot. |
| 03 | U | Spending reads `CA$1,000.00` with "Partial" and "1 of 2 purchases have a known cost". The gain reads `CA$250.00` with "Partial" and no percent. The rate is "—" with "Not available", and opening it shows the en-CA `cost_unavailable` text. The Oct 2026 row shows Spend "—", `0 of 1` and Rate "—". The X2 holdings row shows "—" for cost and gain. `main` does not contain `2,750.00` (value minus known spending). |
| 04 | E | An "Enable a source" link goes to `/app/sources`. `main` has no `0.00`, `0.00000000`, `CA$0` or `$0`. |
| 04 | S | The snapshots-only text and an "Import a file" link to `/app/import`. No "Enable a source" link. |
| 04 | C, no source mock | The figures and breakdown render, and no `/api/v2/sources` request is sent. Data never waits for a source's status. |
| 05 | C, in en-CA, zh-TW and zh-CN | Outside the breakdown section, `main` text matches none of `/opening\|self-custod\|example exchange\|example broker\|coinbase\|bank of canada\|wealthsimple\|bull bitcoin/i` or `/\u671f\u521d\|\u81ea\u8a17\u7ba1\|\u81ea\u6258\u7ba1\|\u81ea\u884c\u4fdd\u7ba1/` (zh-TW and zh-CN for "opening" and "self-custodied"; the `\uXXXX` escapes go into the test source as written). Inside it, "Example Exchange" and "Example Broker" appear. "Coinbase Exchange" and "Bank of Canada" appear nowhere on the page. |
| 06 | C | Exactly one `h1`. Tab reaches the currency select, Refresh, the search field and each sort button, with a visible focus outline. Axe finds no violations in light and dark. At 375 and 1024 px, `scrollWidth <= innerWidth`. In zh-TW and zh-CN the `h1` and section headings come from the catalog. Each chart has a table with the same values. The negative gain carries a U+2212 sign and every status is in words. |

- Unit cases (`v2-crypto.test.ts`, names start with the AC ID). Compare model decimal strings by value (`new AnalysisDecimal(a).eq(b)`), because a Decimal sum of `"0.010"` prints `0.01`:

| Case | Expected |
|---|---|
| AC-01 `btcQuantity` | `"0.030"` gives `0.03000000`, `"1"` gives `1.00000000`, `"-0.005"` gives `−0.00500000`, null gives "—". |
| AC-01 `cryptoFigures` on C | purchased `0.030`, net null, value `3750.00`, spending `3600.00` with 2 of 2, rate `120000.00` CAD, gain percent `4.17`, `lastPurchase` `2026-10-20T16:30:00Z`. |
| AC-01 `monthlyAcquisitions` on C, zone UTC | Two rows: `2026-09` with bought `0.010`, spend `[1000.00 CAD]`, 1 of 1, rate `100000.00` CAD; `2026-10` with `0.020`, `[2600.00 CAD]`, 1 of 1, rate `130000.00` CAD. |
| AC-01 month boundary | An activity at `2026-10-01T02:00:00Z` falls in `2026-09` for `America/Toronto` and in `2026-10` for `UTC`. An unknown zone behaves as UTC. |
| AC-01 mixed currencies | Two BUYs in one month, CAD 100.00 and USD 50.00: spend `[100.00 CAD, 50.00 USD]`, rate null, reasons `["cost_currency_mixed"]`. |
| AC-01 split purchase | Two activity items with one `economic_group_id`, cost CAD 500.00 each: spend `[500.00 CAD]`, purchases 1, rate null, reasons `["cost_allocation_unresolved"]`. |
| AC-01 non-BTC activity | An activity whose row has `btc_equivalent: false` adds nothing to the monthly rows or the cumulative points. |
| AC-01 `cryptoFigures` on N | purchased `0.030`, net `0.025`, value `3125.00`. On N with `btc_equivalent_quantity` null: purchased `0.030`, net null. On C with `btc_equivalent_purchased_quantity` null: purchased null (never a sum of `activities`). |
| AC-01 `cumulativeQuantity` | C gives `2026-09-15` `0.010` and `2026-10-20` `0.030`. N gives the same two points: the SELL on `2026-11-01` adds no point and subtracts nothing. A BUY with a legacy token gives `undated` 1 and no point; an undated SELL is not counted in `undated`. |
| AC-01 `monthlyAcquisitions` on N | Three rows; `2026-11` has bought `0`, sold `0.005`, purchases 0, rate null with no reason. |
| AC-01 `breakdownBy` on C | Source: X2 `2500.00` (66.67), X1 `1250.00` (33.33). Network: `liquid` `2500.00`, `bitcoin` `1250.00`. |
| AC-02 `excludedCounts` on T | `[{code:"not_acquisition",count:2},{code:"balance_observation",count:1}]`. |
| AC-03 on U | `cryptoFigures`: spending partial `1000.00` 1 of 2, rate null with `["cost_unavailable"]`. `monthlyAcquisitions` `2026-10`: spend `[]`, 0 of 1, rate null with `["cost_unavailable"]`. |
| AC-04 `cryptoPageState` | E gives `empty`, S gives `snapshotsOnly`, C gives `content`. E with a securities observation still gives `empty`. |
| AC-05 catalogs | Every `anl012c.*` key exists in all three catalogs. No value matches `/opening\|self-custod\|wallet\|funding\|cash[ -]?flow\|return\|coinbase\|bank of canada\|wealthsimple\|bull bitcoin/i` or `/\u671f\u521d\|\u81ea\u8a17\u7ba1\|\u81ea\u6258\u7ba1\|\u81ea\u884c\u4fdd\u7ba1\|\u9322\u5305\|\u94b1\u5305\|\u5165\u91d1\|\u73fe\u91d1\u6d41\|\u73b0\u91d1\u6d41\|\u5831\u916c\|\u56de\u62a5/` (zh-TW and zh-CN for "opening", "self-custodied", "wallet", "funding", "cash flow" and "return"; the `\uXXXX` escapes go into the test source as written). |

- `v2-shell.spec.ts`: in `mockV2`, beside the existing `**/api/v2/analysis/securities?*` mock, route `**/api/v2/analysis/crypto?*` to fixture E. The preferences mock is already there. The navigation loop then still finds a focused `h1` "Crypto", and the "Enable a source" loop still reaches `/app/sources`.
- Verification:
  - `npm --prefix frontend run format:check`, `run check:source`, `test` and `run build`.
  - `npm --prefix frontend run test:e2e -- v2-crypto.spec.ts v2-shell.spec.ts v2-investments.spec.ts`.
  - `python scripts/check_publication.py --worktree` and `python scripts/check_pr_image.py`.
  - The browser suite and the capture need local port binding and Chromium. If the sandbox has neither (ENG-102), record that in Handoff, leave AC-04, AC-05 and AC-06 unchecked and ask the owner to run them.

### Do not touch

- Any file under `src/`, `tests/*.py`, `frontend/src/v2/analysis-schema.d.ts` and `tests/fixtures/web_v2/analysis-openapi.json`. ANL-115 adds the purchased field to the last two; this ticket uses them as merged.
- `analysis-toolbar.tsx`, `analysis-toolbar-model.ts` and `preferences.ts` (the toolbar is used unchanged), the behaviour of `investments.tsx` and `investments-model.ts`, and the behaviour of `lib/format.ts`.
- The V1 Bitcoin page (`components/analysis.tsx`) and the Exposures, Total, Home, Import, Sources, Settings and Profile routes.
- Do not call a market, import, source or report route, and do not add one.

### Stop and ask if

- The served document differs from `analysis-schema.d.ts`, or a field this plan names is missing. Return the contract question to ANL-012A; do not adapt the page.
- ANL-115 merged with a field name, null rule or precision other than this plan assumes (`btc_equivalent_purchased_quantity`, null when there is no BTC-equivalent BUY, exact Decimal string), or ANL-115 is not merged.
- An answer under Decisions needed is missing from `main`, or differs from the option this plan is written for.
- A figure would need arithmetic beyond the Decimal sums, shares and the monthly spend ÷ quantity defined above, for example converting an activity cost with `references.fx`, or a change over time.
- APP-011H, MKT-009B or RPT-013B merges first and changes the shell route, the toolbar contract or the "Enable a source" rule.
- Making `v2-investments.spec.ts` pass needs a change to `investments.tsx` beyond the two `export` keywords.
- A test passes only by asserting a number the fixture does not state.

## Plan

- [x] Owner answers Decisions needed items 1 to 5, and the answers merge to `main` (2026-12-08, option (a) of each).
- [x] Owner answers Decisions needed items 6 to 8, and the answers merge to `main` (2026-12-08, option (a) of each).
- [x] ANL-115 (the purchased quantity in the contract) is merged.
- [x] Part A: `btcQuantity` and `crypto-model.ts` with unit tests.
- [x] Part B: `useAnalysisDocument`, page states and the shell route.
- [x] Part C: headline and key figures.
- [x] Part D: breakdown, cumulative acquisitions and purchases by month.
- [x] Part E: browser spec, shell spec, capture, screenshot and docs.

## Decisions needed

The owner recorded Gate A on this ticket on 2026-11-10. These items come from planning against the merged contract. Items 1 to 5 were resolved on 2026-12-08 with the recommended option, and the Build plan implements each as a decided rule. Items 6 to 8 come from the owner's direction 1 for the quantity figure and were resolved on 2026-12-08 with option (a); the Build plan implements each as a decided rule.

1. **The `frontend-shell` resource.** Mounting the page edits `frontend/src/v2/shell.tsx`. APP-011H holds `frontend-shell` and edits the same file. This ticket lists only `frontend-analysis` and `frontend-i18n`.
   - (a) Add `frontend-shell` to `resources`, so `claim` serializes this ticket with APP-011H, as ANL-012B Decisions needed item 3 did.
   - (b) Leave `resources` unchanged and accept a possible merge conflict.
   - Recommendation: (a). Changing `resources` of an approved ticket needs the owner's confirmation in the Log.
   - Resolved 2026-12-08: (a). The owner chose the recommended option and confirmed adding `frontend-shell` to `resources` (relayed by the coordinating session; Log, 2026-12-08).
2. **AC-04 before APP-011H.** "Given no crypto source is enabled" needs the source-aware rule that APP-011H adds.
   - (a) Until APP-011H, offer "Enable a source" when the document has no rows and no crypto balance snapshots, and "Import a file" when it has balance snapshots but no purchases. The page never reads source state, so data in the document always stays visible, which is the second half of AC-04. APP-011H later adds the source check. This is ANL-012B Decisions needed item 4 applied to Crypto.
   - (b) Add APP-011H to `depends_on` and wait.
   - Recommendation: (a).
   - Resolved 2026-12-08: (a). Until APP-011H, the page chooses between "Enable a source" and "Import a file" from the document's contents only (relayed by the coordinating session).
3. **What "source" means in the breakdown.** The contract has no source or provider field on a row. The nearest is the account `label`, from the user's mapping, which may name a provider.
   - (a) Use the account label as the source, shown only in the breakdown section. An account that holds two networks appears under both.
   - (b) Return to ANL-012A for a source (connection or plugin) field on each row.
   - Recommendation: (a). It needs no contract change, and the label is user data shown in the only place AC-05 allows.
   - Resolved 2026-12-08: (a). The account `label` is the source, shown only in the breakdown section (relayed by the coordinating session).
4. **Monthly spend and rate computed in the page.** The contract gives only overall `spending` and `purchase_rate`, but Expected behaviour asks for a monthly table of quantity, spend and rate.
   - (a) Derive the monthly rows in the page from `crypto.activities`, as Part A defines. Spend stays in each cost currency, with currencies never added together. The rate is spend ÷ quantity under the server's own eligibility rules (`cost_unavailable`, `cost_currency_mixed`, `cost_allocation_unresolved`). Monthly spend is not converted to the report currency, because that would need FX conversion in the browser.
   - (b) Return to ANL-012A for a server-side monthly aggregate in the report currency.
   - Recommendation: (a). It uses only contract fields and Decimal arithmetic, and it matches how `purchase_rate` stays in its cost currency.
   - Resolved 2026-12-08: (a). The page derives the monthly rows from `crypto.activities`, per cost currency, with no FX conversion in the browser (relayed by the coordinating session).
5. **Spending may count a split purchase twice (contract finding).** A BUY whose acquisition legs land in two positions gives two activity items that each carry the full cost. `crypto.spending` and each row's `cost` then include the cost twice (Context). This plan's monthly table counts each `economic_group_id` once, so in that case the monthly spend would be lower than the spending figure.
   - (a) Build as planned and file a follow-up bug ticket against the ANL-012A contract, to count a split purchase's cost once or mark it `cost_allocation_unresolved`. The page shows the server figure as returned.
   - (b) Wait for that fix before building this page.
   - Recommendation: (a). The page adds no arithmetic of its own to the server figure, and the follow-up fixes the figure for every page that shows it. This planning did not check whether a supported source produces such a purchase today.
   - Resolved 2026-12-08: (a). Build as planned. The contract fix is filed as ANL-114 (`backlog`, awaiting the owner's Gate A): count a split purchase's cost once, or mark it `cost_allocation_unresolved` (relayed by the coordinating session).
6. **Purchased quantity next to a value that is net of sales.** The key figure shows the purchased total (direction 1), but the estimated value, cost and gain stay net of counted sales, and [PRODUCT_CONTEXT.md](PRODUCT_CONTEXT.md) "Sales in an exchange file" records the tracked quantity as purchases minus sales, with a notice when sales were counted.
   - (a) Label the figure "BTC-equivalent purchased". When `crypto.sales_counted` is true, add a second line "After counted sales: {quantity} BTC" from `btc_equivalent_quantity` and the one-line sales notice. With no counted sale the page shows one quantity, as today.
   - (b) Show only the purchased total, with no net quantity. The value then cannot be traced to a quantity when a sale was counted. The PRODUCT_CONTEXT row and the Requirements line "KPIs: tracked BTC-equivalent quantity" would then need the owner's rewording (a gated change and a new Gate A).
   - (c) Show both quantities as two equal key figures at all times.
   - Recommendation: (a). It follows direction 1, keeps the recorded sales rule visible only when it matters, and needs no gated change: the Requirements ask for a "tracked BTC-equivalent quantity" and both lines are tracked quantities from the contract.
   - Resolved 2026-12-08: (a). The purchased figure, with an "After counted sales" line and notice when a sale was counted.
7. **What the cumulative chart plots.** The chart planned in #168 nets sales, so with a counted sale its last point would differ from the purchased figure.
   - (a) Plot BUY quantities only, so the last point equals the purchased figure when every purchase is dated. Sales stay visible in the monthly table's Sold column, and a note under the chart says sales are not subtracted.
   - (b) Keep the net running total; its last point then matches the "After counted sales" line instead.
   - Recommendation: (a). The section is titled "Cumulative acquisitions", and (a) makes the chart and the key figure agree.
   - Resolved 2026-12-08: (a). The chart plots purchases only.
8. **`depends_on` gains ANL-115.** The page reads `btc_equivalent_purchased_quantity`, which only ANL-115 adds. Changing `depends_on` of an approved ticket needs the owner's confirmation in the Log.
   - (a) Confirm `depends_on: [ANL-012B, ANL-115]`, as this branch sets it. `next` then lists ANL-012C only after ANL-115 is done.
   - (b) Build ANL-012C now on `btc_equivalent_quantity` and switch to the purchased total in a follow-up ticket after ANL-115.
   - Recommendation: (a). ANL-115 is small, and (b) would ship a figure the owner has already decided against.
   - Resolved 2026-12-08: (a). The owner confirmed `depends_on: [ANL-012B, ANL-115]` (Log, 2026-12-08).

### Choices for the owner (planner judgement; no answer needed unless you disagree)

1. Eight decimals: AC-01 expects `0.03000000`, but `lib/format.ts` `quantity()` trims zeros and V1 pages use it. The page adds `btcQuantity` in `analysis-format.ts` and leaves `quantity()` unchanged.
2. Skeleton: the value history section stays as ANL-012B's empty state, so all three pages share one skeleton. The cumulative acquisitions chart plots purchase dates and quantities, not value, so it is not offered as the value history.
3. Times: the toolbar's "Values as of" shows the quote time, the BTC price figure repeats it, and "Last purchase" is the source time. The quote provider is never named.
4. Sales: when `crypto.sales_counted` is true, the monthly table adds a Sold column and the key figures add the "After counted sales" line and notice. The cumulative chart plots purchases only (Decisions needed, items 6 and 7).
5. "Not counted as purchases" lists the `excluded` counts so the user can see why transfers or balances add nothing (AC-02). The counts other than balance snapshots are not limited to crypto, so a security purchase can appear there.
6. A shared `useAnalysisDocument` hook is added for this page; `investments.tsx` keeps its own copy until ANL-012D or a later ticket consolidates them, so this ticket does not change Stock/Bond behaviour.

## Handoff

- State: PR #191 is open on `ticket/anl-012c-build-the-v2-crypto-page`. `opencode/gpt-6.2-sol` took over to publish the ticket closeout after the previous builder's provider failure. Keep the claim through owner review and merge. Isolation `wl-anl-012c-054a`, port base 54300.
- Review: independent review 1 at `9f55e25` requested M1 to M3 and L1 to L5; repair round 1 fixed the actionable items at `66407da`, and independent review 2 approved all six acceptance criteria. N1 (excluded-line sentence style) was fixed after approval as a string-only change and was not re-reviewed.
- Verify: the prior builder ran the frontend checks, build and three browser specs after N1 at `386d0d7`. The closeout changes only this ticket. Run the spec, board, PR ticket and candidate image checks before publication; the PR body records the final head and image ID.
- Captures: `assets/readme/web-v2-crypto.png` is unchanged in content by the N1 wording fix.
- Gotchas: `crypto.spending` may count a split purchase twice until ANL-114; the page shows the server figure as returned and the monthly table counts each purchase group once.
- Open questions: None.

## Log

- 2026-11-10 planner: created from the UI/UX feature inventory (tickets/UX_FEATURE_INVENTORY.md).
- 2026-11-10 planner: added the owner-confirmed visual direction for the investment pages.
- 2026-11-10 planner: owner approved Gate A for the V2 MVP scope of this ticket on 2026-11-10 and released it (status ready).
- 2026-11-13 planner: removed the answered gate question and the stale handoff wording.
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved "Expected behaviour", "Scope", "Implementation notes" and "Visual direction" from Context into Requirements and numbered the acceptance criteria AC-ANL-012C-01 to 06. Spec hash sha256:55d2377916623369929ca3799242d0b00b39db2b573d474a9c02cec11e11984f, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:55d2377916623369929ca3799242d0b00b39db2b573d474a9c02cec11e11984f.
- 2026-12-08 opencode/opus-5.5: wrote the Build plan from `main` at `f226563` in the plan pull request from branch `plan/anl-012c`. It adds Context findings, replaces the Plan steps and opens Decisions needed items 1 to 5 (the `frontend-shell` resource, AC-04 before APP-011H, the account label as the source, monthly figures derived in the page, and a possible double count of a split purchase in `spending`). Gated sections and front matter are unchanged; the spec hash still matches. A build waits for the owner's answers.
- 2026-12-08 opencode/opus-5.5: recorded the owner's answers to Decisions needed items 1 to 5 of plan pull request #168 (https://github.com/gh-slee/kurafolio/pull/168), given on 2026-12-08 in the coordinating conversation and relayed by it: the owner chose the recommended option (a) of every item. Option (a) of each is now a decided rule. The owner confirmed the `resources` change, so `resources` now includes `frontend-shell`. Item 5 filed the contract follow-up ANL-114 as `backlog` without Gate A. Gated sections are unchanged; the spec hash still matches. Recorded in the planning branch `plan/anl-012c-decisions`.
- 2026-12-08 opencode/opus-5.5: amended the Build plan for the owner's direction 1 for the quantity figure ("plan ANL-012C (direction 1: ANL-012A adds a purchases-only total quantity)", relayed by the coordinating session). Filed the contract field as ANL-115 (`backlog`, awaiting Gate A), set `depends_on` to `[ANL-012B, ANL-115]` pending the owner's confirmation (Decisions needed item 8), and opened Decisions needed items 6 to 8. Gated sections are unchanged; the spec hash still matches. Plan pull request from branch `plan/anl-012c-acquired-total`.
- 2026-12-08 opencode/opus-5.5: recorded the owner's answers to Decisions needed items 6 to 8 of plan pull request #173 (https://github.com/gh-slee/kurafolio/pull/173), "yes go rec" on 2026-12-08 in the coordinating conversation, relayed by it: option (a) of each is now a decided rule. The owner confirmed the `depends_on` change to `[ANL-012B, ANL-115]` and kept the Handoff edit. Gated sections are unchanged; the spec hash still matches. Recorded in the planning branch `plan/anl-012c-acquired-total`.
- 2026-12-09 opencode/gpt-6.2-sol: claimed the build and its three frontend resources from `8ab3295`.
- 2026-12-09 opencode/gpt-6.2-sol: blocked the build on the verified investment-account BTC snapshot mismatch with AC-ANL-012C-02; requested a contract or spec decision before implementation.
- 2026-12-09 opencode/gpt-6.2-sol: the owner chose an ANL-012A contract follow-up to supply acquisition-only totals, directed that ANL-012C wait for it, and authorized releasing the claim without pushing. Planning remains a separate session.
- 2026-12-09 opencode/opus-5.5: rewrote the zh-TW and zh-CN regex literals in the AC-05 rows of the Build plan test tables as `\uXXXX` escapes of the same characters, with the English meaning beside them, so the ticket passes `scripts/check_language.py`. The test meaning is unchanged. Gated sections are unchanged; the spec hash still matches. Recorded in the planning branch `plan/anl-012c-acquired-total`.
- 2026-12-12 opencode/deepseek-flash: claimed the build from `origin/main` at `395af3f`; merged `origin/main` into the ticket branch, taking its ticket file for the stale planning copy. Starting Part A.
- 2026-12-12 opencode/deepseek-flash: Part A done: `btcQuantity`, `crypto-model.ts`, the en-CA/zh-TW/zh-CN `anl012c.*` catalog block, and `tests/v2-crypto.test.ts` (15 passing).
- 2026-12-12 opencode/deepseek-flash: Parts B to E done: `analysis-page.tsx`, `crypto.tsx`, the shell route, `formatValue` on the chart tooltip, the browser spec, the shell fixture E mock, the README capture and docs. Focused browser run: 11 crypto cases + shell + Stock/Bond all passed; the screenshot was regenerated only as `assets/readme/web-v2-crypto.png`.
- 2026-12-12 opencode/deepseek-flash: full frontend, browser, Python, language and publication checks passed; Handoff is ready-to-push. Independent review is NOT RUN because this builder session cannot start the reviewer.
- 2026-12-12 opencode/deepseek-flash: review repair round 1: M1-M3, L2, L4, L5 fixed. M1 added `anl012c.costKnownOf` in all three catalogs and the AC-06 zh assertion; M2 sums dated points by local day then instant and adds the day-boundary unit case; M3 adds failed-load, delayed-load and stale-refresh browser cases; L2 guards `/api/v2/sources` in an afterEach; L4 restores the three 2026-12-09 gpt-6.2-sol Log lines verbatim; L5 makes every excluded line a full sentence in all catalogs. L1 not added (existing light/dark 375/1024 loop already covers both); L3 unchanged by instruction.
- 2026-12-13 opencode/gpt-6.2-sol: took over from opencode/deepseek-flash after a provider failure. Owner request (translated): “Take over with sol-builder” (GPT-6.2 Sol, medium effort).
- 2026-12-13 opencode/gpt-6.2-sol: outcome: implemented by opencode/deepseek-flash and reviewed by opencode/opus-5.5, with one repair round plus the N1 wording fix. Nothing missing from the spec or Build plan. Publication completed by opencode/gpt-6.2-sol after the opencode/deepseek-flash provider failure.
