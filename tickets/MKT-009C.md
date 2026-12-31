---
id: MKT-009C
title: Add the display currency list and daily FX rates for it
priority: P0
status: done
type: feature
parent: MKT-009
depends_on: [MKT-009B, OPS-107, IMP-007X]
resources: [currency-policy, market-contract, migration-order, postgres-schema, ingestion-schema-sql, calculation-contract, projection-policy, identity-api, frontend-analysis, container-distribution, ingestion-operator]
risk: high
size: L
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-11-11, post-MVP scope as written in this ticket; owner 2026-12-28, the changed spec text at the hash in spec_approved"
review: independent
branch: ticket/mkt-009c-add-the-display-currency-list-and-daily
pr: https://github.com/gh-slee/kurafolio/pull/260
spec:
spec_approved: sha256:dde223e781428a342c40bd834d511bca2feb47ba0d511328a0e88290daa0c697
updated: 2026-12-31
---

# MKT-009C: Add the display currency list and daily FX rates for it

## Goal

The owner wants to switch the whole app to other popular currencies at the latest exchange rate, not only CAD, USD and TWD. Today the rates come from two fixed sources for two pairs. Add a currency list the pages can read, and daily rates for every currency on it.

## Context

### Spec material

- Golden cases G07 and G09, cited in Acceptance criteria: [docs/golden-cases.md](../docs/golden-cases.md) (sha256:f7adca063ff68fe0502066608fc6fad6b1f818244679190b3e7cdcf3020e5594).

### Current behaviour

- USD/CAD comes from the Bank of Canada Valet API and TWD from a page of the Central Bank of the Republic of China (`src/kurafolio/fx.py:12-13`, `resolve_rates` at line 71). Both are saved as files in a project directory, which V2 does not have.
- The MVP analysis contract accepts `currency` and supports CAD, USD and TWD (ANL-012A).
- The user's chosen currency is stored by the preferences API (APP-011E).

### Planning check of 2026-12-27 (`origin/main` at `9c0490c`)

- MKT-009B is done (#223). Its store `wl_market` holds prices only. No FX rate is stored in PostgreSQL. `LiveReferences` (`src/kurafolio/projection/references.py`) fetches USD/CAD and USD/TWD at request time with a one-hour cache; `serve --no-reference-fetch` uses `NoReferences`.
- `src/kurafolio/market/currencies.py` `DISPLAY_CURRENCIES` already holds the twelve approved codes for the preferences API, to be reused here (`tickets/APP-011E.md` line 189). The analysis contract is narrower: `ReportCurrency`, `FxReference.currency` and the export file name pattern in `web_v2/schemas.py`, and `CURRENCIES` in `web_v2/analysis.py`, allow only two or three codes.
- `projection/positions.py` `convert_money` converts with exact `Decimal` arithmetic and divides for an inverse pair. `calculation_id` (`projection/model.py`) hashes every injected input.
- ANL-012B is merged. `frontend/src/v2/analysis-format.ts` `ANALYSIS_CURRENCIES` still has three codes and `plainAmount` always prints two decimals. No component reads `references.fx`. ANL-116, filed with this plan, connects the selector to the new route (Decisions needed item 3).
- `scripts/v2_mvp.py` stops at `0007_account_closures`. [OPS-107](OPS-107.md) repairs that up to `0010_import_scale`. It does not make the script follow later migrations; see the next section.

### Deployment check of 2026-12-28 (`origin/main` at `b0445e3`)

This section corrects the plan merged in #242, which left the one-command deployment out of scope.

- This ticket adds a migration, and the `ingestion` profile serves one revision only (`src/kurafolio/persistence/context.py`). A deployment script that stops at the previous revision therefore cannot bring a project to a working state.
- OPS-107 keeps an explicit list of migration steps and a fixed target. Its approved Requirement 11 and AC-OPS-107-12 make an offline test fail when a migration is added without the script. Its Decisions needed item 7 (a) says the ticket that adds the migration updates the script and holds `container-distribution`.
- OPS-107 is being built and is not on `main`. On its branch at `6c5b0c1` the list is `INGESTION_CHAIN` and the target is `REVISION` (`scripts/v2_mvp.py`); the revisions whose backup needs the market role are `MARKET_REVISIONS` (`scripts/v2_bootstrap.py`). These names can still change before it merges.
- The refresh service it adds already has the market login, the two networks and the read-only configuration file that the FX step needs. No Compose change was found necessary.
- The owner's build order is OPS-107, IMP-007X, MKT-009C, IMP-143, IMP-144, APP-011D. IMP-007X also adds a revision, `0011_competing_streams` on its unmerged branch, so this ticket's revision is expected to be `0012_market_fx`.

### Rate sources (checked 2026-12-27)

- [Frankfurter](https://frankfurter.dev/): keyless. `GET https://api.frankfurter.dev/v2/rates?base=EUR&quotes=USD,GBP,JPY,AUD,CHF,HKD,SGD,CNY,KRW&providers=ECB&from=<date>&to=<date>` returns a list of `{date, base, quote, rate}`. Version 1 is deprecated. Without `providers=ECB` the service blends several providers and sometimes returns a future date.
- [European Central Bank](https://www.ecb.europa.eu/stats/policy_and_exchange_rates/euro_reference_exchange_rates/html/index.en.html): published around 16:00 CET on working days. The list has no TWD.
- [Bank of Canada Valet](https://www.bankofcanada.ca/valet/docs): `https://www.bankofcanada.ca/valet/observations/group/FX_RATES_DAILY/json?start_date=<date>&end_date=<date>` has `FX<CODE>CAD` for all eleven other currencies, published by 16:30 Eastern Time. JPY and KRW have four significant digits.
- [Central Bank of the Republic of China (Taiwan)](https://www.cbc.gov.tw/tw/mp-1.html): the page in `fx.py` is reachable, and `fx.parse_cbc_html` parsed 50 USD/TWD rows from it.

## Requirements

- Owner decision 2026-11-10: Bank of Canada daily rates stay the source for CAD pairs; Frankfurter, a keyless service that republishes European Central Bank daily reference rates, covers the other currencies (for TWD, see Expected behaviour). No keyless intraday source was found, so FX is daily.

### Expected behaviour

- `GET /api/v2/currencies` returns the supported display currencies with code, localized name, minor-unit digits and the date of the latest rate. The currency selector in the toolbar (ANL-012B) will read this list in ANL-116.
- List approved by the owner on 2026-11-11: CAD, USD, TWD, EUR, GBP, JPY, AUD, CHF, HKD, SGD, CNY, KRW. A currency is listed only if a source in the instance provides its rate; a currency with no rate today is listed as unavailable with a reason, not hidden.
- Daily rates are stored in the market reference store from MKT-009B and fetched by the same refresh process once per day after each source publishes, with an hourly retry after a failed fetch and, when only the new date is missing, hourly for up to four hours after the scheduled check. When no stored rate is usable, the rate is fetched at request time, unless the operator turned request-time fetching off.
- Conversion is directed and uses one stated path per pair: the Bank of Canada rate when the pair includes CAD; for a pair with TWD and without CAD, the USD/TWD rate of the Central Bank of the Republic of China (Taiwan), joined at USD with European Central Bank rates for any other currency; otherwise the European Central Bank rates through EUR. The response names the source and date of every rate it used.
- Every analysis endpoint accepts any listed currency. Native amounts never change; a converted amount is always native amount times the stated rate, or divided by it when the source quotes the pair the other way.
- A missing rate makes the converted `complete_total` null for that currency only; values in other currencies and native amounts stay available.
- TWD: keep the existing central bank source. If it is unreachable and no stored rate is recent enough, pairs with TWD and without CAD are unavailable.

### Scope

- In scope: the currency registry, the FX adapters behind the MKT-009A interface, storage and daily refresh, the route, conversion in the analysis service, tests, documentation.
- Out of scope: historical rates for the value curve (MKT-009D), intraday FX, the selector component and the zero-decimal display of JPY and KRW on pages and in exports (ANL-116), saving the choice (APP-011E).

### Implementation notes

- Port, do not rewrite, the validation in `fx.py:49-62`; keep its evidence fields (source URL, fetch time, hash).
- Rates are `Decimal`; store the published precision and round only at display.
- A weekend or holiday uses the latest earlier published rate and shows that rate's date. Never look up a future rate.
- Currencies are alternative views of one total. Amounts in two display currencies are never added.
- Minor-unit digits differ (JPY and KRW have none); take them from a fixed table in code, not from the provider.
- Tests never call the network; record small synthetic responses.

## Acceptance criteria

- [ ] AC-MKT-009C-01: Given the fixed-rate oracle, then securities CAD 2,200 with Bitcoin gives combined CAD 4,720.00, USD 3,371.43 and TWD 107,885.71 on every analysis endpoint (golden case G07).
- [ ] AC-MKT-009C-02: Given each additional listed currency and a fixed synthetic rate, then the converted total equals native total converted at that rate to the currency's minor unit.
- [ ] AC-MKT-009C-03: Given a missing USD to TWD path, then the TWD `complete_total` is null with a reason and the CAD and USD values are unchanged (golden case G09).
- [ ] AC-MKT-009C-04: Given a Saturday, then Friday's rate is used and its date is shown.
- [ ] AC-MKT-009C-05: Given a currency code not on the list, then the API answers with a typed validation error, not a default currency.
- [ ] AC-MKT-009C-06: `GET /api/v2/currencies` lists every approved currency with name in en-CA, zh-TW and zh-CN, digits and latest rate date.
- [ ] AC-MKT-009C-07: No test opens a network connection.

### Tests

- Unit tests for path selection, rounding and holiday fallback.
- Opt-in PostgreSQL and HTTP contract tests with fixed oracles.

## Build plan

- Based on: `origin/main` at `9c0490c`; from there to `b0445e3` only files under `tickets/` changed. The deployment part (H) builds on OPS-107, which is not merged. Line numbers move; find code by name.
- Tier: `frontier`, `risk: high`, `review: independent`. Fresh-context QA and Architect reviews are required before the owner's review.
- Status: the owner answered Decisions needed items 1 to 7 on 2026-12-27 and this plan follows the answers. The gated text changed with them; the owner approved the new text on 2026-12-28 and `spec_approved` records its hash. The owner answered items 8 and 9 on 2026-12-28; they change no gated text.
- Shape: one pull request. A registry and paths; B source adapters; C storage, migration and store; D daily refresh; E conversion; F route; G documentation, contracts and CI; H one-command deployment.

### Before you claim

1. `git fetch origin`, then `python3 scripts/tickets.py spec MKT-009C --base origin/main`. It must report `MATCHES` and no gated change.
2. OPS-107 and IMP-007X are merged. Otherwise do not claim. Recheck Part H against the merged OPS-107 and "Stored documents" in Part C against the merged IMP-007X migration: both were written from unmerged branches, and IMP-007X was `blocked` on its own item 12 on 2026-12-28.
3. `git log 9c0490c..origin/main -- src/kurafolio/persistence src/kurafolio/projection src/kurafolio/market src/kurafolio/web_v2 frontend/src/v2 scripts compose.v2.yaml tests docs`. Read what moved, first of all the merged OPS-107 script and tests and the merged IMP-007X migration.
4. Fix the revision number and the predecessor: the next free number after the Alembic head on `origin/main`, with that head as `down_revision`. Expect `0012_market_fx` after `0011_competing_streams`. This plan writes `00NN_market_fx` and "the predecessor".

### Conversion paths

One path per pair and no second attempt. If a leg has no usable rate, the amount is not converted and the gap is `fx_unavailable`. `S` is the native currency, `T` the target.

| Pair | Source | Calculation |
|---|---|---|
| `S = T` | none | unchanged |
| `T = CAD` | Bank of Canada `S/CAD` | multiply |
| `S = CAD` | Bank of Canada `T/CAD` | divide |
| `USD` to `TWD` | Taiwan central bank `USD/TWD` | multiply |
| `TWD` to `USD` | Taiwan central bank `USD/TWD` | divide |
| other to `TWD` | ECB `S` to `USD`, then `USD/TWD` | ECB row below, then multiply |
| `TWD` to other | `USD/TWD`, then ECB `USD` to `T` | divide, then ECB row below |
| `EUR` to `T` | ECB `EUR/T` | multiply |
| `S` to `EUR` | ECB `EUR/S` | divide |
| other to other | ECB `EUR/S`, `EUR/T` | divide, then multiply |

- An inverse is an exact division under `ARITHMETIC`, as `convert_money` does today, never a rounded inverse rate.
- `fx.validate_rates` rules are ported: a rate more than 10 days older than the valuation date, or dated after it, is not used. The newest usable date per source and pair wins.
- A native currency outside the list gives `fx_unavailable`.

### Part A: registry and paths

- `src/kurafolio/market/currencies.py`: add `MINOR_DIGITS` (JPY and KRW 0, the others 2), `CURRENCY_NAMES` (code to en-CA, zh-TW and zh-CN names) and `round_minor(amount, code)` with `ROUND_HALF_UP`. `round_minor` is for display and tests; the service returns unrounded amounts as today. Do not change the order of `DISPLAY_CURRENCIES`.
- `CURRENCY_NAMES` in Chinese, in `DISPLAY_CURRENCIES` order (Decisions needed item 12 (a)). The English names stay as built. The AC-06 test compares all 36 names with literals, not with `CURRENCY_NAMES`.
  - zh-TW: `\u52a0\u5e63`, `\u7f8e\u5143`, `\u65b0\u53f0\u5e63`, `\u6b50\u5143`, `\u82f1\u938a`, `\u65e5\u5713`, `\u6fb3\u5e63`, `\u745e\u58eb\u6cd5\u90ce`, `\u6e2f\u5e63`, `\u65b0\u52a0\u5761\u5e63`, `\u4eba\u6c11\u5e63`, `\u97d3\u5143`
  - zh-CN: `\u52a0\u5143`, `\u7f8e\u5143`, `\u65b0\u53f0\u5e01`, `\u6b27\u5143`, `\u82f1\u9551`, `\u65e5\u5143`, `\u6fb3\u5143`, `\u745e\u58eb\u6cd5\u90ce`, `\u6e2f\u5143`, `\u65b0\u52a0\u5761\u5143`, `\u4eba\u6c11\u5e01`, `\u97e9\u5143`
- `src/kurafolio/market/contract.py`: frozen dataclasses `FxRate(base, quote, rate: Decimal, effective_date: date, source)` and `FxBatch(source, rates, source_url, fetched_at, evidence_sha256)`, and protocol `FxSource` with `name` and `fetch(day: date) -> FxBatch | NoData`, raising `ProviderError`. `rate` must be finite and positive.
- `src/kurafolio/market/fx_paths.py` (new): `path(source, target)` returns the ordered legs `(fx_source, base, quote, "multiply" | "divide")` of the table; `quotes_for(target)` returns every `(fx_source, base, quote)` that a conversion from any listed currency to `target` can use.

### Part B: source adapters

`src/kurafolio/market/fx_sources.py` (new): `BankOfCanadaFx`, `EcbFx` (through Frankfurter with `providers=ECB`) and `CbcFx`, using the URLs in Context.

- `fetch` and `clock` are injected. Timeout 4 seconds, response limit 4 MiB, no redirects, SHA-256 over the raw bytes, `parse_float=Decimal`. Keep the published digits.
- Each request covers the 10 days up to `day`. Drop rows after `day`.
- Two different values for one pair and date, or an unexpected shape, raise `ProviderError("unexpected_shape")`. No rows give `NoData`. A code missing from an otherwise valid response is left out, not an error.
- `CbcFx` calls the existing `fx.parse_cbc_html`. V1 `fx.py` does not change.
- Requests carry no user, portfolio or contact data.

### Part C: storage and migration

New `src/kurafolio/persistence/fx_schema.py`, `fx_migration.py` and `migrations/versions/00NN_market_fx.py`. Follow the `0009` module for the `wl_market` objects and the predecessor's modules for the guards, the inventory and the frozen profile.

- `wl_market.fx_rates`: primary key `(source, base, quote, effective_date)`; `rate numeric`, `rate_token text` (published digits), `source_url`, `fetched_at`, `evidence_sha256`, `recorded_at`. A CHECK allows only `boc` with `<code>/CAD`, `ecb` with `EUR/<code>` and `cbc` with `USD/TWD`, and `rate > 0`.
- `wl_market.fx_checks`: primary key `source`; `status` (`fresh`, `failed`), `reason`, `last_checked_at`, `last_success_at`.
- Neither table holds a user identifier. Row-level security is forced, with the `market_read` and `operator_scope` policies of `market_schema.policies_ddl`. The runtime and market roles get SELECT only.
- `wl_market.record_fx_v1(p_holder uuid, p_token bigint, p_results jsonb)`: SECURITY DEFINER, EXECUTE for the market role only. It checks the live lease and token and never reads or changes `running_round`. Input: 1 to 3 items, at most 262144 bytes, 1 to 200 rates per successful item, exact keys. Rates use `ON CONFLICT DO NOTHING`, so the first stored value for a date stays. A failed item updates only `fx_checks`.
- Re-render the inherited revision guards. The guarded function count rises by one, from 38 to 39 if IMP-007X merges as on its branch. This ticket does not change `FUNCTIONS` (71) and the ingestion structure digests do not move; only the `wl_market` digests get new frozen values, taken from a synthetic PostgreSQL 18 installation.
- **Stored documents** (Decisions needed item 9 (a)). IMP-117's approved rule trusts a stored document only when the serving revision validated it. The migration therefore validates once, with the unchanged validators, everything the new revision will read:
  - every accepted input and every stage of a set that is not in a final state, with `_validate_minimal_v1`;
  - every stored Plan that can still be confirmed (set `READY`, current preview revision, equal generations, not expired), with `_validate_plan_v1`. An expired Plan, or one refused with `import_stale`, is counted and left as it is, because confirmation refuses it anyway. Any other refusal of a Plan is a refusal of the upgrade.
  - Call the step that IMP-007X merges; do not copy its SQL. On its unmerged branch at `815a1df` that is `validation_ddl()` in `persistence/streams_schema.py`, run as the last phase, after the functions carry the new revision name, with `_counts` in `streams_migration.py` reading the result. Do not use the preview step of `0010` (`stale_ddl`).
  - It runs inside the migration's one transaction, under advisory lock `1950174004` and the source operator lock. It writes no row and moves no generation counter, so documents, previews and digests keep their bytes and an open READY preview can still be confirmed.
  - A refusal raises `migration_target_invalid`. The whole transaction rolls back, including the FX tables and the revision guards, and the database stays at the predecessor. The operator prints the code and the counts `refused_stages`, `refused_accepted_inputs`, `stale_plans`, `expired_plans` and `validated_plans`, never document content. When a Plan is refused, both refused counts can be zero.
  - On success the command returns the same five counts with the revision, the function count and `ready`. A second run only verifies the inventory.
- Served revision and inventory, the same places as commit `9c0490c` and the merged IMP-007X commit: `persistence/context.py`, `ingestion_activation.py`, `ingestion_restore.py` (new profile, `fx_rates` and `fx_checks` row evidence, older profiles still restore), `projection/accepted.py` `SUPPORTED_REVISIONS`, `web_v2/auth.py`, `web_v2/operator.py`, `web_v2/__main__.py` (`operator migrate-market-fx --market-role`, `verify_market_runtime`), `tests/fixtures/ingestion/oracle.json` and the revision pins in the tests of those commits.
- `market/store.py`: `MarketStore.record_fx(holder, token, results)` and `fx_checks()`; `MarketReader.fx(connection, day) -> StoredFx(rates, checks)`, which returns the newest row per source and pair with `day - 10 <= effective_date <= day`.

**Migration and rollback.** Stop the services, run `operator backup-ingestion`, then `migrate-market-fx` in one transaction under advisory lock `1950174004`. An instance that is already active stays active, because the migration does not change `wl_ingestion.instance_state.ready`; only one that was never activated needs `activate-ingestion` next. A project of the one-command deployment runs `backup` and `export-key` with its old checkout, then `upgrade` with the new one (Part H). A failure, including a refused stored document, rolls the whole transaction back and leaves the database at the predecessor. The validation makes the upgrade longer on a large database. `downgrade()` raises, as in earlier revisions. To go back after the commit, restore the backup into an empty target and run the previous image. In the one-command deployment that is a new project, which stays quarantined until IMP-109. Stored rates written since the backup are lost; the next refresh fetches the last ten days again.

### Part D: daily refresh

- `market/refresh_config.py`: `RefreshSettings.fx: bool = True`.
- `market/fx_schedule.py` (new): `fx_due(source, check, newest_date, now) -> bool`. Weekday slots: Bank of Canada 17:00 `America/Toronto`, ECB 17:00 `Europe/Berlin`, Taiwan central bank 18:00 `Asia/Taipei`.
- A source is due when it was never checked, or its last check is before the latest slot. It is also due one hour after a failed check. When a check succeeded but the slot's date is missing, it is due one hour after that check, up to and including four hours after the slot; a holiday then waits for the next slot.
- `NoData` is stored as `failed` with reason `no_data` and does not move `last_success_at`. The source did answer, so the schedule treats it as a check without the slot's date, and `GET /api/v2/currencies` reports `rate_expired`. Every other failed reason is retried one hour later and reported as `provider_error`.
- `RefreshRunner.tick()` calls `_refresh_fx(now)` after the lease is acquired and before `manual_pending()`. It fetches each due source, records it and renews the lease after each source. A lost lease stops the step without a write.
- An FX failure is logged with a fixed code and never stops the price round. A manual refresh does not fetch FX. FX also runs on an idle instance: that is at most a few requests a day.
- When the runner can store neither a source's result nor its failed check, and the lease is still held, it remembers the source in memory and does not fetch it again for one hour. A later stored result clears the entry; clearing the other caches does not. Nothing else is stored, so a restart forgets it.

### Part E: conversion

- `projection/model.py`: `FxTable(rates)` holds the usable `FxRate` values by source and pair. `projection/positions.py`: `convert_money` keeps its signature and follows `fx_paths.path`. New `used_rates(currencies, target, fx)` returns the distinct rates that conversions used.
- `ReferenceSnapshot.inputs(currency)` puts only the rates in `quotes_for(currency)` into `fx`. All usable rates go into the optional `ValuationInputs.native_fx`, which is used only to convert a crypto position's value to its cost currency for the native gain. That gain must not depend on the report currency.
- `crypto_gain_pairs(state, quotes)` is the only rule for which value-to-cost pairs a gain needs, and it must select exactly the positions for which `calculate` converts a value to a different cost currency. The required rates and `calculation_id` both use it. `calculation_id` hashes `fx` and, from `native_fx`, only the legs of those pairs. A rate that neither uses, for example a new ECB `EUR/KRW`, does not change a CAD `calculation_id`, also when a KRW security is held. A new Bank of Canada `KRW/CAD` can change it, because `quotes_for("CAD")` contains it.
- `AnalysisService._read`: read stored rates in the existing read-only transaction. After it closes, list the rates that converting the held currencies to the report currency needs and that have no usable stored row, and call the new `References.rates(sources, now)` once for each source of such a rate. "Needs" means an amount that `calculate` or `build_document` converts: held positions and their costs, the costs of the purchases in `counted_activities(state)`, and the quote currency only when a held or counted crypto position has a quote. A voided, mirrored or otherwise excluded activity needs no rate, and neither does the BTC quote for a portfolio that holds only ETH. The list also contains the legs of every `crypto_gain_pairs` pair, whatever the report currency. `references.fx` names such a rate when a row in the response uses it. Only the missing rates are filled; a usable stored rate is never replaced, and a fetched rate is not written to the store. No HTTP request happens inside the transaction. Then `replace(snapshot, fx=...)`, so the response, the pinned calculation and the export use the same rates.
- `LiveReferences.rates` uses the Part B adapters with the existing cache windows: one hour after a success, 60 seconds after a failure; `NoReferences.rates` returns none; `FixedReferences` returns the injected ones. Both windows count from the end of the attempt: the clock is read again when the fetch returns or fails.
- One reader fetches a source and other readers wait for it, but only until 4 seconds after that fetch started (the `timeout` of `LiveReferences`, measured with a monotonic clock). A reader that arrives later than that does not wait.
  - A reader that gives up treats the source as failed for its own request: its rates are missing (`fx_unavailable`), never zero, and `GET /api/v2/currencies` gives `provider_error`. It does not write the cache, does not end the running fetch and does not start a second one. When the fetch ends, its result is cached as usual and later requests use it.
  - Sources are read one after another, so a request waits at most 4 seconds for each source another reader is fetching, 12 seconds for all three.
  - The outcome belongs to the same call as the rates. `LiveReferences.rates_with_outcomes(sources, now)` returns `(rates, outcomes)` and replaces `rate_outcomes`; `rates` returns its first part. `resolve_rates` uses it when the reference object has it.
  - Known limitation: the fetching reader itself has no total limit. The 4 seconds apply to each socket operation, as on `main`, so a source that sends bytes very slowly can hold that one request. At most three requests, one for each source, can be held this way, out of the eight the API serves at once. `docs/web-v2-analysis.md` says so.
- `web_v2/schemas.py`: `ReportCurrency = Literal[...]` of the twelve codes; `references.fx` becomes a list of `{base, quote, rate, effective_date, source}` with only the rates used, and `fx_pivot` is removed; the export file name pattern accepts the twelve codes. `web_v2/analysis.py`: replace `CURRENCIES` with `DISPLAY_CURRENCIES`.
- `references.fx[].source` is the provider's display name: `Bank of Canada`, `European Central Bank` or `Central Bank of the Republic of China (Taiwan)`. The first and the last are the names on `main`; the second is new. One fixed table in `src/kurafolio/market/` maps `boc`, `ecb` and `cbc` to these names, and `web_v2/analysis.py` applies it when it builds the response. The export prints the same value. The names are not translated. The codes stay in `FxRate`, the paths, the store, the checks, the logs and the `calculation_id` input. Tests compare the three names as literals in the API and in an export.
- `Calculation.fx_source` (`projection/positions.py`) keeps the codes. It is internal: no response and no export reads it.
- `analysis_export/book.py` `_references_table`: one row per used rate, `<base> / <quote>`, with the published digits as text, the date and the source.

### Part F: `GET /api/v2/currencies`

- `src/kurafolio/web_v2/currencies.py` (new), registered in `MARKET_ROUTES` (`web_v2/api.py`): ingestion profile, signed-in session, no query parameters.
- The answer always has twelve items in `DISPLAY_CURRENCIES` order: `{code, names: {"en-CA", "zh-TW", "zh-CN"}, digits, status: "available" | "unavailable", rate_date, reason}`.
- Availability is decided on the path from USD to the code; for USD itself, from CAD to USD. `rate_date` is the oldest date of the legs, or null when unavailable. The built-in sources cover all twelve codes, so every code is listed.
- `reason` is null when available. Otherwise it describes the first leg without a usable rate: `provider_error` when its last attempt failed, whether stored check or request-time fetch; `not_checked` when nothing has tried its source; `rate_expired` when the source answered but gave no rate inside the 10-day window.
- It uses the same stored rates and live fallback as the analysis service, so both follow the same rule.

### Part G: documentation, contracts and CI

- Docs: `market-data.md` (sources, paths, schedule, `fx` setting), `web-v2-analysis.md`, `web-v2-exports.md`, `web-v2-imports.md`, `web-v2-import-worker.md` (operator sequence), `capability-status.md`, `development.md`.
- Regenerate the affected OpenAPI fixtures under `tests/fixtures/web_v2/` and their `frontend/src/v2/*-schema.d.ts`; add the new route to `scripts/export_web_v2_market_schema.py`.
- Update the typed `fx_pivot` samples in `frontend/tests/` and `frontend/scripts/capture-readme.mjs`. No component changes.
- New PostgreSQL tests go into the modules the `postgres-market` CI job already runs. Keep its `--expect-skipped 0`.

### Part H: one-command deployment

Use the names that OPS-107 merged. The names below are those of its branch.

- `scripts/v2_mvp.py`: append `("00NN_market_fx", "migrate-market-fx", True)` to `INGESTION_CHAIN` and make `00NN_market_fx` the `REVISION`. `True` passes `--market-role`. The new command must therefore accept exactly the flags the script gives every later step: the role, key and catalog flags and `--market-role`.
- `scripts/v2_bootstrap.py`: append `00NN_market_fx` to `MARKET_REVISIONS`, so that `backup` and `restore` pass the market role.
- Add nothing else to the script: no new login, secret, mount, network, service or option. `start` already refuses images built for another target and names `upgrade`; `upgrade` already runs the remaining steps and leaves an active project active.
- `RefreshSettings.fx` is true by default and the deployment stores `{}` as its refresh configuration. After `upgrade`, a project whose refresh service is on therefore contacts the three FX sources. `--refresh-config` with `{"fx": false}` stops the daily fetch only. `--no-reference-fetch` stops the refresh service and the request-time fetch. Before this ticket the API already contacts the Bank of Canada and the Taiwan central bank at request time; Frankfurter is new.
- `docs/web-v2-deploy.md`: the new target revision; FX in the list of outbound requests, with the two ways to turn it off and what each one stops; the backup to take before `upgrade`; and the refused upgrade. For the last one, the existing entry `migration_target_invalid (refused_stages=N, refused_accepted_inputs=M)` must also name `migrate-market-fx` and say that the database stays at the predecessor, that nothing was changed, that the project stays stopped, and that two zero counts mean a stored preview was refused. Keep its advice to seek assistance and not to edit the database. Also say that the upgrade checks stored imports first and can take longer with many of them, and that open previews can still be confirmed afterwards.
- The script needs no change for the refusal: on the OPS-107 branch it already prints the code with the two counts for any migration step. It does not print the Plan counts.

### Test oracle

Synthetic rates, all dated Friday 2026-01-09. Do not derive expected values from the code under test.

- Bank of Canada `X/CAD`: USD 1.40, TWD 0.04375, EUR 1.50, GBP 1.80, JPY 0.0090, AUD 0.90, CHF 1.60, HKD 0.18, SGD 1.05, CNY 0.20, KRW 0.0010.
- ECB `EUR/X`: USD 1.08, GBP 0.84, JPY 170, AUD 1.65, CHF 0.93, HKD 8.4, SGD 1.4, CNY 7.6, KRW 1500.
- Taiwan central bank `USD/TWD`: 32.

G07 holds securities of USD 1,000 and CAD 800, and Bitcoin worth USD 1,800:

| Target | Securities | Bitcoin | Total | USD 2,800 alone |
|---|---|---|---|---|
| CAD | 2200.00 | 2520.00 | 4720.00 | 3920.00 |
| USD | 1571.43 | 1800.00 | 3371.43 | 2800.00 |
| TWD | 50285.71 | 57600.00 | 107885.71 | 89600.00 |
| EUR | 1459.26 | 1666.67 | 3125.93 | 2592.59 |
| GBP | 1222.22 | 1400.00 | 2622.22 | 2177.78 |
| JPY | 246296 | 283333 | 529630 | 440741 |
| AUD | 2416.67 | 2750.00 | 5166.67 | 4277.78 |
| CHF | 1361.11 | 1550.00 | 2911.11 | 2411.11 |
| HKD | 12222.22 | 14000.00 | 26222.22 | 21777.78 |
| SGD | 2058.20 | 2333.33 | 4391.53 | 3629.63 |
| CNY | 11037.04 | 12666.67 | 23703.70 | 19703.70 |
| KRW | 2188889 | 2500000 | 4688889 | 3888889 |

Apply `round_minor` to each unrounded response value before comparing. Rounded parts need not add up to the rounded total (JPY and CNY above).

### Tests by acceptance ID

| ID | Module | Case and expected value |
|---|---|---|
| AC-01 | `test_web_v2_analysis.py`, `test_web_v2_market_postgres.py` | G07 with the stored oracle: the CAD, USD and TWD rows on every analysis endpoint that reports the amount |
| AC-02 | `test_web_v2_analysis.py`, `test_fx_paths.py` (new) | The nine other rows. Paths: EUR 100 to TWD 3456.00; TWD 3,200 to USD 100.00 and to EUR 92.59; JPY 100 to GBP 0.49; CAD 800 to JPY 88889 |
| AC-03 | `test_web_v2_analysis.py` | Without `USD/TWD`: TWD `complete_total` null, gap `fx_unavailable`, `known_subtotal` 18285.71 (the CAD 800); CAD 4720.00 and USD 3371.43 unchanged, although the Bank of Canada USD and TWD rates are present. Without the Bank of Canada `JPY/CAD`: JPY `complete_total` null, `known_subtotal` 440741 (the USD 2,800), although the ECB has a JPY rate. G09: known CAD 3920.00 with one unknown |
| AC-04 | `test_fx_paths.py`, `test_market_postgres.py` | On Saturday 2026-01-10 the 2026-01-09 rate and date are used, also when a row dated 2026-01-12 is stored. Age 10 days is used; 11 days is not |
| AC-05 | `test_web_v2_analysis.py` | `SEK`, `cad`, `XXX`, an empty value and a repeated parameter each give 422 `invalid_input` |
| AC-06 | `test_web_v2_currencies.py` (new), `test_web_v2_market_postgres.py` | Twelve codes in order, three names each, digits 0 for JPY and KRW and 2 otherwise, `rate_date` 2026-01-09. Without `USD/TWD`: TWD is listed, `unavailable`, with a reason |
| AC-07 | every new module | Sockets and DNS blocked as in `tests/test_market_refresh.py`; adapters read small synthetic responses |

Negative and failure cases:

- Adapters (`test_fx_sources.py`, new): oversized body, invalid JSON, zero, negative or non-finite rate, conflicting duplicate, future row dropped, empty response gives `NoData`, one missing code, digits preserved.
- Schedule (`test_market_refresh.py`): a Bank of Canada check on Friday 2026-01-09 at 21:59Z is due again at 22:00Z; a successful check then is not due until Monday 2026-01-12 at 22:00Z. A failure is retried after 60 minutes, not 59, and keeps retrying hourly. A successful check on Friday at 22:00Z whose newest date is 2026-01-08 is due at 23:00Z, and again hourly up to 2026-01-10 02:00Z; after a check at 02:00Z it is not due at 03:00Z but on Monday at 22:00Z. A case on each side of the March 2026 Toronto clock change.
- Runner: one source fails and the others and the price round still finish; a lost lease writes nothing; two runners fetch once; `fx: false` makes no request. When both writes for a source fail without a lost lease, the next tick does not fetch it, nor does a tick 59 minutes later; at 60 minutes it is fetched again, and the other sources are not affected.
- Store (`test_market_postgres.py`): direct INSERT, UPDATE and DELETE refused for the runtime and market roles; the runtime role cannot execute `record_fx_v1`; stale token, disallowed pair, extra key and oversized payload refused; a second value for a stored date is ignored; a failure keeps earlier rates.
- Stored documents (PostgreSQL, in the module that holds the migration tests; use IMP-007X's merged upgrade test as the model):
  - Success: a predecessor database with accepted history, an open stage, an open READY preview, an expired one and a stale one upgrades. Refused counts are 0, `validated_plans`, `expired_plans` and `stale_plans` are 1 each. Every ingestion row, digest and generation counter is identical before and after. The open READY preview is then confirmed through the product path and books its facts once. A second run changes nothing.
  - Refusal, one case each for an altered accepted input, open stage and confirmable Plan: `migration_target_invalid` with `refused_accepted_inputs` 1, `refused_stages` 1, or both 0 for the Plan. The revision is still the predecessor, its inventory verifies, neither FX table nor `record_fx_v1` exists, and every row is unchanged. After the document is restored, the same command succeeds.
  - The output of a refusal contains the code and counts only, checked with a marker placed in the altered document.
- Migration: a fault at each phase, including after the validation and before the commit, leaves the predecessor intact; backup and restore keep both tables; a predecessor backup still restores.
- Request-time rates: with an empty store and injected live rates, G07 gives the oracle totals and `fx_rates` stays empty; with only `USD/TWD` missing from the store, only the Taiwan central bank source is called; with `NoReferences`, nothing is called and the pair is unavailable; a second read within 60 seconds of a failure makes no new request, also when the failed attempt itself took 10 seconds (count from its end).
- Waiting readers (`test_projection_references.py`, with a short injected `timeout` and a fetch blocked on an event):
  - A second reader returns while the fetch is still blocked, with no rate and outcome `failed`; the source was called once. A third reader that starts after the limit returns without waiting.
  - After the fetch is released, the first reader has the rate, and the next read has it from the cache without a new call.
  - With two blocked sources, one request gives up on both and still returns the rate of a third source.
  - In the analysis service, the request that gave up has a null `complete_total` with `fx_unavailable` and unchanged native amounts.
- Needed rates only: a portfolio with only ETH, and one whose only foreign amount is a voided BTC purchase, call no source for a CAD report. A counted purchase still requests its legs.
- Currencies route: one case for each `reason`, with `rate_date` null.
- Deployment, offline (`test_v2_mvp_script.py`, for OPS-107 Requirement 11):
  - The merged drift and parser tests pass with the new step, and still fail for a synthetic later migration. Give that synthetic migration a number after this ticket's, because OPS-107's `0011_synthetic` will clash with a real one.
  - Resume from the predecessor runs `migrate-market-fx` only, with `--market-role`. On an active project it does not run `activate-ingestion`. A failed step leaves `schema_step` at the predecessor, and the next `start` runs it again.
  - A refusal by `migrate-market-fx` prints `migration_target_invalid` with the two counts, also when both are zero, and nothing else from the operator. `schema_step` stays at the predecessor and no later service starts.
  - A project whose `schema_target` is the predecessor is refused by `start` before any change.
  - Backup and restore arguments contain the market role at the new revision.
  - `market-config` accepts `{"fx": false}` and refuses `{"fx": "no"}` with `invalid_config`, keeping the stored file.
  - Change the other revision pins to the new revision without weakening an assertion.
- Deployment, opt-in Docker (`test_web_v2_deploy_docker.py`):
  - The merged journey passes at the new revision: fresh install, upgrade from the `0007` shape, backup and restore.
  - New case: an active project at the predecessor with one import runs `upgrade`. It ends at the new revision and healthy; the receipt, the native amounts and the child image ID are unchanged, and `kf_market` can read `fx_checks`. Build the predecessor project from its commit with the journey's old-checkout helper.
  - AC-07 applies here too. Every refresh configuration in the journey sets both `"btc": false` and `"fx": false`, and no analysis or currencies route is read while `--reference-fetch` is on.
- Analysis: a stored rate wins over a live one; a pinned export keeps its rates after newer ones arrive; native amounts are equal in all twelve currencies. With a KRW security and BTC bought in CAD, a changed `ecb EUR/KRW` leaves the CAD `calculation_id` unchanged, and a changed `boc USD/CAD` changes the TWD one. With an empty store, a purchase of symbol `BTC` on another network requests the same legs that `calculate` uses.

### Verify

- `PYTHONPATH=src .venv/bin/python -m unittest tests.test_fx tests.test_fx_paths tests.test_fx_sources tests.test_web_v2_currencies tests.test_web_v2_analysis tests.test_market_refresh tests.test_v2_mvp_script -v`, then the full suite.
- The `postgres-market` commands from `.github/workflows/ci.yml` against a disposable database under the claim's `isolation_id` and `port_base`.
- The opt-in Docker journey of `tests/test_web_v2_deploy_docker.py`, with the command in the merged OPS-107 documentation, only on disposable synthetic projects under the claim's `isolation_id` and `port_base`. Record its counts and duration in the pull request; CI does not run it.
- `npm --prefix frontend run build`, `npm --prefix frontend test`, `npm --prefix frontend run check:source`.
- `scripts/check_language.py`, `scripts/check_publication.py --worktree`, `--staged` and `--all-history`, then `scripts/check_pr_image.py`.

### Do not touch

V1 `src/kurafolio/fx.py`; the order of `DISPLAY_CURRENCIES`; the preferences API; the logic of `finish_round_v1`; the `quotes`, `checks` and `split_flags` tables; `GET /api/v2/market/status`; native amounts; frontend components and the decimal places of money in exports (ANL-116); `compose.v2.yaml`; anything in `scripts/v2_mvp.py` and `scripts/v2_bootstrap.py` beyond Part H; historical rates (MKT-009D).

### Stop and ask

Set the ticket to `blocked` with the question when:

- the spec does not report `MATCHES`;
- OPS-107 or IMP-007X is not merged;
- IMP-007X's merged validation step cannot be called from this migration without changing it, or differs from "Stored documents" in Part C: other documents, a moved counter, previews made stale, or another refusal result;
- a validator differs between the predecessor and this revision in more than the revision name;
- a migration other than IMP-007X's merged after `0010_import_scale`, or one merges after your claim (a new number alone, taken before the claim, is not a reason to stop);
- the merged OPS-107 no longer has one list of steps, one target and one list of market revisions, or this ticket seems to need a change in `compose.v2.yaml`;
- a source has changed its URL, response shape, key requirement or currency coverage;
- this ticket's own change would move an ingestion structure digest or the `FUNCTIONS` count;
- a value in the oracle table does not match;
- an existing oracle must change for a reason other than the `references.fx` shape, the served revision or an inventory count;
- the plan is silent on behaviour, data or an interface.

## Plan

- [x] Owner Gate A, including the currency list.
- [x] Owner answers Decisions needed items 1 to 7 (2026-12-27).
- [x] Owner approves the changed gated text; `spec_approved` records its hash (2026-12-28).
- [x] Owner answers Decisions needed items 8 and 9 (2026-12-28).
- [x] OPS-107 and IMP-007X are merged.
- [x] A: registry and conversion paths.
- [x] B: source adapters.
- [x] C: storage, migration and store.
- [x] D: daily refresh.
- [x] E: conversion in the analysis service and exports.
- [x] F: `GET /api/v2/currencies`.
- [x] G: documentation, contracts and CI.
- [x] H: one-command deployment, its guide, offline tests and Docker journey.
- [x] Decisions needed items 10 to 12 answered (plan amendment round 1, 2026-12-30).
- [x] Repair: the changes of items 10 to 12, and the lease renewal after a `record_fx` error, with their tests.
- [x] Full verification on `c9b53eb`.
- [x] Independent QA and Architect re-reviews at `320aae6`: passed, with non-blocking findings B1 to B5.
- [x] Repair B1 to B4 as plan amendment round 2 says, with their tests.
- [x] Verification on the new final commit.
- [x] Independent review of the round 2 repair.

## Decisions needed

Items 1 to 9 were answered by the owner (items 1 to 7 on 2026-12-27, items 8 and 9 on 2026-12-28 with "go rec"; the owner approved the changed gated text and its hash on 2026-12-28). Items 10 to 12, opened by the builder's repair round, were answered on 2026-12-30 in plan amendment round 1: 10 and 11 as `precedent`, accepted by the orchestrator, and 12 by the owner. Item 13 was answered the same day in round 2. Nothing is open.

1. **Pairs with TWD and without CAD (gated text).** The Requirements send these through ECB rates, but the ECB publishes no TWD rate, and Frankfurter's TWD rate is a blend from other providers.
   - (a) Recommended: the Taiwan central bank's USD/TWD rate, joined at USD with ECB rates. Keeps official rates and gives the G07 value; three sources can carry different dates.
   - (b) Through CAD with two Bank of Canada rates. One source and one date, but it departs from the "existing central bank source" bullet.
   - (c) Unavailable. No new rule, but AC-MKT-009C-01 cannot pass for TWD.
   - Answer: (a). The proposed wording is now in the conversion and TWD bullets of Requirements; the owner approved it on 2026-12-28.
2. **Rates when the store has none.**
   - (a) Recommended: a stored rate wins; a source without a usable one is fetched at request time. Instances without a refresh process keep working; a page can wait up to 4 seconds per missing source.
   - (b) Stored rates only. Simplest and fastest, but conversion stops on an instance without the refresh process.
   - (c) Live fallback only for today's two pairs.
   - `--no-reference-fetch` stops every request-time fetch in all options.
   - Answer: (a). The refresh bullet of Requirements now says so.
3. **Currency selector and zero-digit display.**
   - (a) Recommended: backend only, plus a follow-up frontend ticket. Until then the selector offers three currencies, and JPY and KRW exports show two decimals.
   - (b) Include both here. Needs a gated scope change and overlaps RPT-013B.
   - Answer: (a). The follow-up is ANL-116.
4. **Shape of `references.fx`.**
   - (a) Recommended: replace it with a list of used rates and keep `contract_version` 1. No component reads the field today.
   - (b) Keep the old fields and add a list. Two descriptions of the same rates.
   - (c) Replace it and raise `contract_version` to 2. Clearest for outside clients, but every consumer changes.
   - Answer: (a).
5. **Retry after a failed or late publication.**
   - (a) Recommended: hourly after a failure, and hourly for up to four hours when the new date is missing.
   - (b) Strictly once a day. Matches "once per day" literally; one failure leaves the rate a day older.
   - Answer: (a). The refresh bullet of Requirements now says so.
6. **CAD pair without a Bank of Canada rate.**
   - (a) Recommended: unavailable. One path per pair, as the Requirements say.
   - (b) Fall back to the ECB through EUR. More available, but the same pair can change source between days, and it needs gated wording.
   - Answer: (a).
7. **Metadata.** Answer: (a), applied to the front matter.
   - (a) Recommended: `size: L` and `resources: [currency-policy, market-contract, migration-order, postgres-schema, ingestion-schema-sql, calculation-contract, projection-policy, identity-api, frontend-analysis]`. This keeps the ticket from running beside IMP-007X, RPT-013B, ETF-010B and MKT-009D.
   - (b) The same without `frontend-analysis`. More parallel work, with a risk of conflicts in the generated schema files.
   - `depends_on`, `risk`, `review` and `agent_tier` stay as they are. Item 8 changes `depends_on` later.
8. **Metadata for the deployment part.** `depends_on` now also lists OPS-107 and IMP-007X, and `resources` also lists `container-distribution`; both take effect if the owner merges this change. OPS-107 is needed because Part H edits its code. IMP-007X follows the owner's build order and fixes the predecessor revision. The resource follows OPS-107 Decisions needed item 7 (a). One choice is left: should `resources` also list `ingestion-operator`?
   - (a) Recommended: yes. This ticket adds an operator command and changes backup and restore, as IMP-007X, IMP-143 and IMP-144 do, and they hold it. It then cannot run beside any other ticket that holds it, for example IMP-109.
   - (b) No, as MKT-009B did. More parallel work, with a risk of conflicts in the operator and restore code.
   - Answer: (a), applied to the front matter. The answer covers `ingestion-operator` only; the owner has not separately confirmed the other entries, which take effect as stated above.
9. **Documents stored before the upgrade.** IMP-117's approved rule trusts a stored import document only when the revision that serves it validated it. This migration changes no import validator, but it changes the served revision, and the merged plan did not say what happens to accepted inputs, open stages and open previews.
   - (a) Recommended: validate them once during the upgrade with the unchanged validators, reusing the step that IMP-007X merges, and abort on a refusal. This is the answer the owner gave for IMP-007X (its item 11). Open previews can still be confirmed. The upgrade takes longer on a large database, and one bad document blocks it.
   - (b) Trust them without validating again, because the validators are the same. Faster, and no document can block a currency upgrade, but it is an exception to the approved rule and needs the owner's explicit words.
   - (c) Validate accepted inputs and open stages, and make open previews stale, as `0010` did. It meets the rule, but users must prepare open imports again for a change that has nothing to do with imports.
   - Answer: (a). Part C, Part H and the tests now say so.
10. **A8: `ValuationInputs.native_fx` and `calculation_id` (Build plan silence).** The Build plan does not mention adding `native_fx` to `ValuationInputs` (`src/kurafolio/projection/model.py:160`), and its stop rule covers silence on data or interfaces. Facts: `ReferenceSnapshot.inputs(currency)` (`src/kurafolio/projection/references.py`) filters `inputs.fx` to `quotes_for(currency)` and stores every usable rate for the day (newest per source and pair within the 10-day window) in optional `native_fx`. `positions.py:284-290` uses `native_fx` only for a counted crypto gain's value-to-cost conversion when value and cost currencies differ. `calculation_id` (`model.py:260-292`) hashes the target-filtered `inputs.fx` plus `_native_rate_inputs(state, inputs)`, where `_native_rate_inputs` pairs the crypto quote currency with the cost currency of every holding and activity, securities included, not only with the pairs a gain needs. The A1 fix adds the legs of `crypto_gain_pairs` to the service's `required` rate set, but not every leg a gain needs: `crypto_gain_pairs` skips instruments that are not BTC-equivalent, while `calculate` prices symbol `BTC` on another network and computes a gain for it. A new ECB EUR/KRW rate changes a CAD `calculation_id` when a KRW security is held beside BTC bought in CAD, although no result changes; changing a held crypto gain pair's rate can change the ID even for CAD/USD because the native gain changes. Options: (a) keep `native_fx` and the state-filtered hash; (b) keep `native_fx` but hash every usable rate in it, which makes unrelated rates change CAD IDs; (c) remove `native_fx` from `ValuationInputs` and extend `inputs.fx`/`required` with the gain legs for the requested currency, hashing them as part of target inputs (changes the A1 fix shape).
   - Answer: (a), with the hash and the required rates limited to the legs of actual gain pairs from one shared rule. `precedent`, accepted by the orchestrator. Sources: this ticket's Requirements (one stated path per pair; native amounts never change) and its merged Build plan (a KRW rate does not change a CAD `calculation_id`), and on `origin/main` `calculate` in `projection/positions.py` and `calculation_id` in `projection/model.py`. Part E and the Analysis tests now say so.
11. **F6: Source labels in the API and export.** `FxRate.source` (`src/kurafolio/market/contract.py`) and the adapters use codes `boc`, `ecb`, `cbc`; `src/kurafolio/web_v2/analysis.py` exposes them in `references.fx[].source`, and `src/kurafolio/analysis_export/book.py:481` writes the same value in the export Notes source cell. Before this ticket main showed readable source names such as `Bank of Canada` and `Central Bank of the Republic of China (Taiwan)` (`LiveReferences` in `src/kurafolio/projection/references.py`); no display-name mapping exists yet for all three new sources. Options: (a) use readable display names in both API and export while keeping the codes internal in storage/checks (exact names and locale handling need confirmation, e.g. `Bank of Canada`, `European Central Bank`, `Central Bank of the Republic of China (Taiwan)`); (b) keep `boc`, `ecb`, `cbc` in both API and export; (c) use codes in the API and readable names in exports.
   - Answer: (a), with the three names of the example, not translated. `precedent`, accepted by the orchestrator. Sources on `origin/main`: `LiveReferences` in `projection/references.py` and the `FxRate.source` comment in `tickets/ANL-012A.md` give `Bank of Canada` and `Central Bank of the Republic of China (Taiwan)`; "European Central Bank" is the wording of Requirements. `docs/market-data.md` there says only that a quote's `source` is the provider's display name; it lists none of the three names (corrected in round 2). `Calculation.fx_source` was checked: only tests read it, so it keeps the codes. Part E now says so.
12. **F7: Currency names in zh-TW and zh-CN.** (CJK names below are written as HTML numeric entities; they render as the locale text.) `src/kurafolio/market/currencies.py:9` currently gives both Chinese locales the same CAD name `&#21152;&#25343;&#22823;&#20803;`, while the UI catalogs use `&#21152;&#24163;` in `frontend/src/locales/zh-TW.json:721-722` and `&#21152;&#20803;` in `frontend/src/locales/zh-CN.json:721-722` for CAD. Current twelve names in `CURRENCY_NAMES` (en-CA / zh-TW / zh-CN), with existing UI terms where found: CAD `Canadian dollar` / `&#21152;&#25343;&#22823;&#20803;` (UI: `&#21152;&#24163;`) / `&#21152;&#25343;&#22823;&#20803;` (UI: `&#21152;&#20803;`); USD `US dollar` / `&#32654;&#20803;` / `&#32654;&#20803;`; TWD `New Taiwan dollar` / `&#26032;&#33274;&#24163;` / `&#26032;&#21488;&#24065;`; EUR `Euro` / `&#27472;&#20803;` / `&#27431;&#20803;`; GBP `British pound` / `&#33521;&#37770;` / `&#33521;&#38225;`; JPY `Japanese yen` / `&#26085;&#22291;` / `&#26085;&#20803;`; AUD `Australian dollar` / `&#28595;&#24163;` / `&#28595;&#20803;`; CHF `Swiss franc` / `&#29790;&#22763;&#27861;&#37070;` / `&#29790;&#22763;&#27861;&#37070;`; HKD `Hong Kong dollar` / `&#28207;&#24163;` / `&#28207;&#24065;`; SGD `Singapore dollar` / `&#26032;&#21152;&#22369;&#20803;` / `&#26032;&#21152;&#22369;&#20803;`; CNY `Chinese yuan` / `&#20154;&#27665;&#24163;` / `&#20154;&#27665;&#24065;`; KRW `South Korean won` / `&#38867;&#20803;` / `&#38889;&#20803;`. No other Chinese currency-name terms were found in the two UI catalogs. Options: (a) align the API names with the existing UI terms (`&#21152;&#24163;` zh-TW, `&#21152;&#20803;` zh-CN for CAD) and keep the other ten as listed; (b) keep `&#21152;&#25343;&#22823;&#20803;` in both API locales and change the zh-TW/zh-CN UI wording later in ANL-116; (c) review all twelve names with a locale owner before choosing the API and UI terms.
   - Answer: (a), by the `owner`, as the full list now in Part A. The list goes further than the option text above, which changes CAD only: it changes five of the names as built, zh-TW CAD, TWD and SGD, and zh-CN CAD and HKD. The other names stay. This is not a Gate A.
13. **Findings of the re-review at `320aae6`.** All answers are `precedent`, accepted by the orchestrator under the conditions of its round 2 request. Sources are on `origin/main`.
   - B1, a reader that waits without a limit for another reader's fetch. Answer: it waits until 4 seconds after the fetch started, then treats the source as failed for its own request (Part E). Sources: item 2 (a) of this ticket ("a page can wait up to 4 seconds per missing source"), and `tickets/ANL-012A.md`, reference caching and failures: waiting callers must not hold the API's eight slots, and a timeout leaves only that rate out. The fetching reader keeps the limit of `main`, which applies to each socket operation; Part E records this as a known limitation.
   - B2, the 60-second pause counts from the start of the attempt. Answer: it counts from the end, and so does the one-hour window. Source: the "Request-time rates" test of this ticket, "a second read within 60 seconds of a failure makes no new request".
   - B3, a few fetches that nothing needs. Answer: the plan already excluded them, so the builder fixes it. Source: the `AnalysisService._read` rule of this ticket, which fetches only the rates that converting the held currencies needs. Part E now defines "needs".
   - B4, a fetch on every tick when the failed check cannot be stored either. Answer: not accepted as it is, because it contradicts the plan. With a poll every 2 seconds it can reach about 43,000 requests a day for each source. Sources: Requirements ("an hourly retry after a failed fetch") and Part D ("at most a few requests a day"). Part D now adds a one-hour pause in memory.
   - B5, a wrong source in item 11. Answer: item 11 and Part E are corrected, and the Log has a correction.

## Handoff

- State: Claimed 2026-12-30 by opencode/deepseek-flash; worktree `work/worktrees/mkt-009c`, branch `ticket/mkt-009c-add-the-display-currency-list-and-daily`, isolation `wl-mkt-009c-0524`, port base 41800. PR #260 is open at https://github.com/gh-slee/kurafolio/pull/260 with prior head `44853ea`; QA recheck at `2016a7a` PASSED and Architect passed at `87a03f4`. CI at `44853ea` had two failures/cancellations: `postgres-competing-streams` failed `test_ac_imp_007x_09_history_previews_and_refused_upgrade` with 503 `instance_not_ready` because the app now serves `0012_market_fx`; `postgres-market` was cancelled at the old 15-minute limit after `test_market_postgres.py` passed 33 tests in 727.767s while `test_web_v2_market_postgres.py` was still passing. This CI repair changes `.github/workflows/ci.yml`, `docs/development.md`, `tests/test_ci_changes.py`, `tests/test_competing_streams_postgres.py` and this ticket only; no `src/` file changed. Ticket status is `done`; `pr:` remains PR #260; no push was performed.
- Next step: owner/orchestrator pushes this CI repair commit to PR #260 and reruns CI; merge after green and release the claim. No builder code work remains.
- Verify: CI repair verification: whole `test_competing_streams_postgres.py` under claim isolation with `--expect-skipped 0` (port base 41870) 32 tests OK, 0 skipped, 575.030s; whole `test_import_scale_upgrade_postgres.py` (port base 41871) 2 tests OK, 0 skipped, 342.882s; Python tests checking `ci.yml` (`tests.test_ci_changes`, `tests.test_pr_image`, `tests.test_validator_schema`) 48 tests OK, 15.790s; language check 743 files/0 violations; publication guards `--worktree`, `--staged` and `--all-history` OK; `tickets.py check` 201 tickets/0 errors; `spec MKT-009C --base origin/main` matches with gated sections unchanged. Product verification from `2016a7a` remains valid because no `src/` file changes. Pre-PR image gate runs on the final clean CI-repair commit.
- AC coverage: AC-01/02/03/04 in `test_web_v2_analysis.py`, `test_fx_paths.py`, `test_market_refresh.py`, `test_market_postgres.py`, `test_web_v2_market_postgres.py`; AC-05 in `test_web_v2_analysis.py`; AC-06 in `test_web_v2_currencies.py`, `test_web_v2_market_postgres.py`; AC-07 in offline network-guard modules and deployment tests.
- Gotchas: `test_ac_imp_007x_09_history_previews_and_refused_upgrade` keeps the `0011` inventory, second run, snapshot equality and prepare conflict checks; its `0011` backup/restore now runs while the database is at `0011` before `fx_migration.migrate_market_fx`, so counts captured for restore reflect the pre-confirmation state (2 plans/2 inputs rather than 3/3 after the old 0011 confirmation). The prepare step remains at `0011` between upgrade and `0012` confirmation and asserts the same refused-set conflict review. `postgres-market` alone has a 30-minute timeout; no live claim held `ci-pipeline` (ENG-122 is stale on `ci-python-312-linux`). No `src/` file changed after `920f724`; the two follow-ups MKT-102 and MKT-103 are filed and unplanned.
- Follow-ups filed: MKT-102 (a total time limit for reference fetches, including the first snapshot wait) and MKT-103 (an FX fetch that outlasts the refresh lease, which skips the price round and is fetched again on every tick). Both are unplanned backlog tickets with open Decisions needed.
- Open questions: none.

## Log

- 2026-11-11 planner: split out of MKT-009. The owner's answer of 2026-11-10 (more currencies at the latest rate, Bank of Canada plus Frankfurter) is recorded here; the exact list is proposed for Gate A.
- 2026-11-11 planner: owner approved Gate A for this ticket on 2026-11-11 and released it (status ready). The owner also approved the proposed list of twelve currencies.
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved the "Owner decision 2026-11-10" bullet of Current behaviour, "Expected behaviour", "Scope" and "Implementation notes" from Context into Requirements and numbered the acceptance criteria AC-MKT-009C-01 to 07. Spec hash sha256:2dc1a259f993cec292fb8cf63ead552d0051c0801f722a3dde1121d7570ff55f, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:2dc1a259f993cec292fb8cf63ead552d0051c0801f722a3dde1121d7570ff55f.
- 2026-12-27 opencode/opus-5.6: wrote a draft Build plan from `origin/main` at `9c0490c` after checking the four rate sources. Seven owner decisions are open; item 1 reports a gap in the gated conversion text (the ECB publishes no TWD rate) with proposed wording. No gated section, approval or metadata other than `updated` changed.
- 2026-12-27 opencode/opus-5.6: the owner answered Decisions needed items 1 to 7 in the orchestrator conversation by selecting option (a) for each in a question form (translated from Traditional Chinese). Applied the item 7 metadata, changed the gated text where the answers required it (Goal, Owner decision, currencies, refresh, conversion, TWD, native amounts, scope and AC-MKT-009C-02), updated the Build plan and filed ANL-116. The new text has hash sha256:dde223e781428a342c40bd834d511bca2feb47ba0d511328a0e88290daa0c697, awaiting the owner's approval; `gate_approval` and `spec_approved` are unchanged.
- 2026-12-28 opencode/opus-5.6: the owner approved Gate A for the changed spec text in the orchestrator conversation. Asked "Do you approve the new MKT-009C spec (including all 9 changes in the table above), hash sha256:dde223e781428a342c40bd834d511bca2feb47ba0d511328a0e88290daa0c697?" the owner selected "Approve this hash" (both translated from Traditional Chinese), described as covering the full spec text including changes 6 (division wording) and 9 (AC-MKT-009C-02). Recorded in `gate_approval` and `spec_approved`, replacing sha256:2dc1a259f993cec292fb8cf63ead552d0051c0801f722a3dde1121d7570ff55f. No gated section changed in this commit.
- 2026-12-28 opencode/opus-5.6: the plan pull request, https://github.com/gh-slee/kurafolio/pull/242, is merged.
- 2026-12-28 opencode/opus-5.6: corrected the merged plan, which excluded `scripts/v2_mvp.py` although this ticket adds a migration. The owner asked for the correction with "go rec" to the orchestrator's recommendation. Checked against OPS-107 as merged (Requirement 11, Decisions needed item 7 (a)) and its unmerged branch at `6c5b0c1`. Added Part H with tests and documentation, the claim preconditions, `depends_on` OPS-107 and IMP-007X and the resource `container-distribution`; reworded the revision and stop rules. Opened Decisions needed items 8 and 9. No gated section, approval or status changed.
- 2026-12-28 opencode/opus-5.6: the owner answered Decisions needed items 8 and 9 in the orchestrator session with "go rec", after the orchestrator presented both with their options, consequences and recommendations. Item 8 (a): added `ingestion-operator` to `resources`. Item 9 (a): the upgrade validates stored documents once with the unchanged validators, reusing the step IMP-007X merges, and aborts on a refusal; open previews can still be confirmed. Wrote this into Part C, Part H, the tests and the stop rules. The answer is not a Gate A, and it does not separately confirm `depends_on` or `container-distribution`. No gated section, approval or status changed.
- 2026-12-28 opencode/opus-5.6: the plan-correction pull request is https://github.com/gh-slee/kurafolio/pull/246; the owner approved its publication with "approve".
- 2026-12-30 opencode/deepseek-flash: claimed for a build (isolation `wl-mkt-009c-0524`, port base 41800). Pre-claim rechecks against `origin/main` at `9567577` passed: spec matches approved hash, gated sections unchanged, Build plan present, OPS-107 (#249) and IMP-007X (#248) merged and `done`. Ticket status set to `in_progress`.
- 2026-12-30 opencode/deepseek-flash: built Parts A-H on branch `ticket/mkt-009c-add-the-display-currency-list-and-daily` (migration `0012_market_fx`, markets/FX adapters and store, refresh runner, analysis/export conversion, currencies route, docs/schemas/frontend typed fixtures and one-command deployment). Verification: full Python suite 2342 tests OK (603 skipped, 938.147s); gated PostgreSQL `test_market_postgres.py` 31 tests OK and `test_web_v2_market_postgres.py` 13 tests OK (0 skipped); opt-in Docker journey 4 tests OK (1281.698s, isolation `wl-mkt-009c-0524`, port base 41800); frontend build/test (99 tests)/check:source/format check passed; language and publication checks passed. Independent QA and Architect reviews are NOT RUN; ready for orchestrator review and PR/push approval.
- 2026-12-30 opencode/deepseek-flash: repair round 1 for review findings A1/F1, A2, A3/F4, A4/F2, A5/F3, A6, A7, A9/F5, F8; opened decisions A8, F6, F7. Verified each finding against `f84a4aa` with failing tests, then fixed A1/A2/A7 (crypto gain required legs, only crypto quote when held, scope-used references), A3/F4 (per-source in-flight fetch and actual-attempt cache windows), A4/F2 (no-data stored reason maps to `rate_expired` and missing-date retry schedule), A5/F3 (failed-check fallback with fixed code after store rejection), A6 (row lock in `record_fx_v1`, market digest verified unchanged, two-connection test), A9/F5 (`Kurafolio/0.1` client name). F8 fixture now throws for unsupported synthetic currencies. Focused suite 226 OK (15.289s); affected gated PostgreSQL modules `test_market_postgres.py` 32 OK (337.431s), `test_web_v2_market_postgres.py` 13 OK (111.620s) and `test_web_v2_analysis_postgres.py` 2 OK (16.462s), all 0 skipped; frontend 100 tests OK/build/check:source OK. Full suite, Docker journey and image gate deferred pending Decisions needed items 10 to 12. Ticket set `blocked`; claim kept; no push/PR.
- 2026-12-30 opencode/opus-5.6: Plan amendment (round 1). Questions: Decisions needed items 10 (`native_fx` and `calculation_id`), 11 (source names) and 12 (Chinese currency names), and how `NoData` is stored and scheduled.
  - Item 10 (a), basis `precedent: this ticket's Requirements and merged Build plan, projection/positions.py and projection/model.py on origin/main, accepted by the orchestrator`. Two facts in the item were wrong and are corrected: which costs `_native_rate_inputs` pairs, and which legs the A1 fix requests.
  - Item 11 (a), basis `precedent: docs/market-data.md, tickets/ANL-012A.md and projection/references.py on origin/main, accepted by the orchestrator`.
  - `NoData` wording in Part D, basis `precedent: the refresh rule in this ticket's Requirements and the reasons in Part F, accepted by the orchestrator`.
  - Item 12 (a), basis `owner: "Use the recommended list (Recommended)"` (translated from Traditional Chinese), selected when asked "Which list of Chinese names should MKT-009C use for the 12 currencies? (full list in the table above)" with the full recommended table shown, described as changing five names: zh-TW CAD, TWD and SGD, and zh-CN CAD and HKD. It is not a Gate A.
  - Status is `in_progress` again; the builder's claim stays. No gated section and no code changed.
- 2026-12-30 opencode/deepseek-flash: implemented plan amendment round 1 items 10 to 12 and the `_refresh_fx` correction in `c9b53eb`. Item 10 adds shared `crypto_gain_pairs(state, quotes)`; required rate legs and `calculation_id` native FX input now use it, including symbol `BTC` on another network, and unrelated `ecb EUR/KRW` leaves a CAD ID unchanged. Item 11 maps `boc`/`ecb`/`cbc` to `Bank of Canada`, `European Central Bank` and `Central Bank of the Republic of China (Taiwan)` in API references and exports while keeping codes internal. Item 12 applies the owner's full 36-name list. `_refresh_fx` now stores/logs the sanitized real fixed error code after a non-lease `record_fx` error, records the failed check and renews the lease. Each change has a test observed failing on `0bab811` before passing at `c9b53eb`; inventory question answered with a PostgreSQL test showing `record_fx_v1` and sibling body changes raise `migration_target_invalid` via `_verify_market_functions` (structure digest excludes functions). Full Verify passed on `c9b53eb`: focused 169 OK (1.546s); full suite 2359 OK, 605 skipped (832.922s); PostgreSQL `test_market_postgres.py` 33 OK (382.384s), `test_web_v2_market_postgres.py` 13 OK (123.465s), `test_web_v2_analysis_postgres.py` 2 OK (16.858s); Docker journey 4 OK (1189.072s); frontend build/test 100 OK/check:source 82 files 0 violations/format OK; language 743 files 0 violations; publication worktree/staged/all-history 440 commits OK. Ticket `in_progress`; no push/PR; pre-PR image gate runs after this handoff commit.
- 2026-12-30 opencode/opus-5.6: Plan amendment (round 2). Questions: findings B1 to B5 of the independent re-review at `320aae6`, recorded in Decisions needed item 13.
  - B1 (limit for waiting readers), basis `precedent: tickets/MKT-009C.md Decisions needed item 2 (a) and tickets/ANL-012A.md reference caching and failures on origin/main, accepted by the orchestrator`.
  - B2 (start of the cache windows), basis `precedent: tickets/MKT-009C.md "Request-time rates" test on origin/main, accepted by the orchestrator`.
  - B3 (fetches that nothing needs), basis `precedent: tickets/MKT-009C.md Part E, AnalysisService._read, on origin/main, accepted by the orchestrator`.
  - B4 (fetch on every tick), basis `precedent: tickets/MKT-009C.md Requirements and Part D on origin/main, accepted by the orchestrator`. The review had accepted the behaviour; it contradicts both texts, so the builder fixes it.
  - B5, correction of the round 1 Log line for item 11: `docs/market-data.md` on `origin/main` is not a source for the provider names. It says only that `source` is the provider's display name. The sources are `projection/references.py` and `tickets/ANL-012A.md` for two names, and Requirements for "European Central Bank". The answer does not change.
  - The orchestrator asked for this commit when every answer is `precedent`; it still checks the cited sources before it resumes the builder. No gated section and no code changed.
- 2026-12-30 opencode/deepseek-flash: repair round 2 for re-review findings B1 to B4 in `920f724` (B5 was the planner's correction in `310a271`). Verified failures on `310a271` first: B1 waiting reader returned `'blocked' != ()` and new API tests failed for missing `rates_with_outcomes`/injectable `monotonic`; B2 slow-attempt failure and success windows failed `2 != 1`; B3 ETH-only and voided foreign-cost purchase both fetched `[('boc',)] != []`; B4 repeated failed FX writes fetched again at 59 minutes `(2, 1) != (1, 1)`. Implemented B1-timeout/outcome handling in `LiveReferences` and `resolve_rates` with updated test doubles; B2 end-of-attempt cache expiry; B3 exact needed-rate narrowing in `web_v2/analysis.py`; B4 one-hour in-memory pause in `RefreshRunner`. Updated `docs/web-v2-analysis.md` and `docs/market-data.md`. Full Verify on `920f724`: focused 174 OK (1.595s); `test_projection_references` 19 OK (0.690s); repeated concurrency tests 5/5 OK; full suite 2370 OK, 605 skipped (838.979s); PostgreSQL `test_market_postgres.py` 33 OK (379.629s), `test_web_v2_market_postgres.py` 13 OK (134.153s), `test_web_v2_analysis_postgres.py` 2 OK (17.743s), all 0 skipped; Docker journey 4 OK (1193.536s); frontend build/test 100 OK/check:source 82 files 0 violations/format OK; language 743 files 0 violations; publication worktree/staged/all-history OK. Ticket `in_progress`, no push/PR; round 2 independent review NOT RUN; image gate follows the ticket-only handoff commit.

- 2026-12-30 opencode/deepseek-flash: correction to the round 2 Log entry's B3 evidence (the old line is kept unchanged). The earlier B3 failure observation was made before the B1 test-double rewrite in the same working tree; the rewritten `LiveOracleReferences` then had only `rates_with_outcomes`, so those two tests passed on `320aae6`. The double now implements both `rates` and `rates_with_outcomes`, recording calls in each. On a scratch copy of `320aae6` with the current test file, `test_ac_mkt_009c_04_eth_only_calls_no_fx_source_for_cad` and `test_ac_mkt_009c_04_voided_foreign_btc_purchase_calls_no_fx_source` both fail with `AssertionError: Lists differ: [('boc',)] != []`; both pass on the current product code.
- 2026-12-30 opencode/deepseek-flash: independent QA and Architect reviews at `87a03f4`: both PASS, no blocking findings. Findings and handling: N1/B (missing tests for the five `_held_currencies` amount kinds, plus a required-rate property test) — added five offline tests and a fixed-seed `20261230` property test in `tests/test_web_v2_analysis.py` covering all 12 report currencies and 3 scopes; sensitivity disabled each of the five lines temporarily and each targeted and property test failed; N2 (exception for recorded sales exceeding purchases) — added to `docs/web-v2-analysis.md`; N3 (`rates_with_outcomes`-only test double) — added `rates` method recording calls and confirmed both tests fail on a scratch copy of `320aae6`; A (waiting/FX/Bitcoin/first-snapshot limit wording) — updated `docs/web-v2-analysis.md` against `projection/references.py`. Tests/docs only; no `src/` changes. Verification: focused 180 OK (1.855s); `test_projection_references` 19 OK (0.687s); full suite 2376 OK, 605 skipped (785.924s); PostgreSQL 33/13/2 OK (0 skipped) and Docker 4 OK and frontend build/test 100 OK/check:source/format carried over from `920f724`/`87a03f4`; language and publication guards OK. Tests-and-docs round independent review NOT RUN; follow-ups listed in Handoff; no push/PR.
- 2026-12-30 opencode/deepseek-flash: Outcome: implemented by opencode/deepseek-flash; reviewed by opencode/opus-5.6 (independent QA and Architect; first review FAIL at `f84a4aa`, re-review PASS at `320aae6`, round 2 review PASS at `87a03f4`, QA recheck PASS at `2016a7a`); 3 review repair rounds (round 1, round 2 and the tests-and-docs round); Decisions needed items 10 to 13 and Build plan amendments rounds 1 to 2 recorded the spec and Build plan gaps found, with no unresolved gaps remaining; known limits were filed as MKT-102 and MKT-103. Final commit sets status done and pr: to https://github.com/gh-slee/kurafolio/pull/260.
- 2026-12-31 opencode/deepseek-flash: CI repair for PR #260 at `44853ea` (no `src/` change). `postgres-competing-streams` failed 32 run/1 failed: `test_ac_imp_007x_09_history_previews_and_refused_upgrade` got 503 `instance_not_ready` confirming the open preview after the 0011 upgrade because the app serves `0012_market_fx`; adapted the test to keep the 0011 inventory, second run, snapshot equality, prepare conflict checks and 0011 backup/restore while at 0011, then run `fx_migration.migrate_market_fx` (1 expired plan, 1 validated plan) and confirm the preview at 0012. The 0011 backup/restore counts are now captured before that confirmation, so they are 2 accepted plans/2 accepted inputs instead of the old post-confirmation 3/3; the restore still asserts the exact counts and 0011 inventory. `postgres-market` was cancelled at 15 minutes after `test_market_postgres.py` passed 33 tests in 727.767s while `test_web_v2_market_postgres.py` was still passing; raised only that job's timeout in `.github/workflows/ci.yml` to 30 minutes (no live claim held `ci-pipeline`; ENG-122 is stale on `ci-python-312-linux`), updated `docs/development.md` and `tests/test_ci_changes.py`. Verified whole `test_competing_streams_postgres.py` 32 OK, 0 skipped (575.030s); whole `test_import_scale_upgrade_postgres.py` 2 OK, 0 skipped (342.882s); ci.yml tests 48 OK (15.790s). No push; independent review of this CI repair is NOT RUN.
- 2026-12-31 opencode/deepseek-flash: correction to the outcome line above: its repair-round count is 4 (first review repair round, second review repair round, tests-and-docs round and CI repair round), not 3; no other outcome statement changes.
