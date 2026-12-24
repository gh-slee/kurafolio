---
id: MKT-009B
title: Store market prices in PostgreSQL and refresh them on a schedule and on demand
priority: P0
status: done
type: feature
parent: MKT-009
depends_on: [MKT-009A, ANL-012A, IMP-007T, ANL-012B]
resources: [market-contract, postgres-schema, migration-order, ingestion-schema-sql, calculation-contract, projection-policy, identity-api, frontend-analysis]
risk: high
size: L
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-11-11, post-MVP scope as written in this ticket"
review: independent
branch: ticket/mkt-009b-store-market-prices-in-postgresql-and-re
pr: https://github.com/gh-slee/kurafolio/pull/223
spec:
spec_approved: sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9
updated: 2026-12-24
---

# MKT-009B: Store market prices in PostgreSQL and refresh them on a schedule and on demand

## Goal

The owner wants the values on the analysis pages to follow the market: the app fetches prices at intervals and when the user presses Refresh, for any security a user holds. MKT-009A gives the adapter that fetches one quote. Nothing stores quotes, decides what to fetch, runs on a timer or lets the pages read the latest price. This ticket adds that.

## Context

### Spec material

- Golden cases G09, G10 and G19, cited in Implementation notes and Acceptance criteria: [docs/golden-cases.md](../docs/golden-cases.md) (sha256:f7adca063ff68fe0502066608fc6fad6b1f818244679190b3e7cdcf3020e5594).

### Current behaviour

- After the MVP, securities are valued from the market values inside the imported file and Bitcoin from a price fetched at request time (ANL-012A, first version). Nothing refreshes without a new import.
- The existing fetchers write JSON files under a project directory (`src/kurafolio/prices.py:78-100`, `src/kurafolio/fx.py:71`). V2 has no project directory; its data is in PostgreSQL.
- The V2 worker (IMP-007F) is dedicated to imports and started by a trusted launcher. It is not a general scheduler.
- The Stock/Bond toolbar already has a Refresh button that expects "the market refresh route" (ANL-012B).

### Planning check of 2026-12-03 (`main` at `b2482eb`)

- Dependencies: MKT-009A (`src/kurafolio/market/`) and ANL-012A (`src/kurafolio/web_v2/analysis.py`, `src/kurafolio/projection/`) are `done` and merged; ANL-008 (`projection/accepted.py`, `projection/positions.py`) is `done`. OPS-021 (`ready`) and ANL-012B (`ready`) are not built: there is no V2 compose file and no toolbar on `main`, so the Current behaviour bullet about the toolbar describes ANL-012B's plan, not merged code.
- Quote adapter (MKT-009A): `market/contract.py` gives `Listing(mic, symbol)`, `Quote` (Decimal price, currency, `as_of`, `fetched_at`, `source`, `DelayClass`, `evidence_sha256`), `NoData`, `ProviderError` and `QuoteProvider.fetch_latest`. `market/service.py` `QuoteService.latest` batches by `max_batch_size`, rate-limits upstream calls, coalesces concurrent callers and returns `QuoteResult` with `fresh`, `stale`, `unavailable` or `no_provider`. `market/config.py` `MarketSettings` and `build_quote_service` build it from the operator's JSON file (`provider: none` by default). `market/fake.py` `FakeQuoteProvider` records `latest_calls` and has the oracle listings `XTSE:VEQT` (CAD 41.27) and `ARCX:VTI` (USD 287.15). The contract has no split or corporate-action field.
- Bitcoin: no adapter in `market/`. `projection/references.py` `LiveReferences._btc` fetches the Coinbase Exchange one-minute candle at request time, inside a 60-second snapshot cache, together with the Bank of Canada and CBC FX rates.
- Calculator: `projection/model.py` `ValuationInputs` already has `security_quotes: Mapping[Listing, Quote]` (empty on `main`) and `crypto_quotes`. `projection/positions.py` looks up `Listing.of(instrument.mic, instrument.ticker)`, values a SECURITY at `quantity × price` with basis `quote`, falls back to the imported `market_value` with basis `source_reported` and the snapshot's time token, and otherwise records `value_unavailable`. `corporate_action_unresolved` is already a gap code and already removes a position's value. `calculation_id` hashes every injected quote, so a price change gives a new calculation with the same `fact_generation`.
- Analysis service: `web_v2/analysis.py` `AnalysisService._read` reads the accepted state in one read-only REPEATABLE READ transaction, builds `ValuationInputs` from the reference snapshot and caches validated documents by a key that includes `calculation_id`. Its unit tests patch `read_accepted_state` and pass `connection=object()`.
- Migrations: revisions `0004` to `0006` are merged. IMP-007T's Build plan is merged on `main` (#142, `d770c8c`) and reserves `0007_account_closures`; IMP-007T is `ready` and holds `migration-order` and `ingestion-schema-sql`. Every revision re-renders the guarded `wl_identity` and `wl_ingestion` functions, because each one compares `wl_pg.alembic_version` with its revision literal (`preferences_schema.guard_replacements`; 31 functions carry the literal at `0006`, and IMP-007T's plan keeps 31 at `0007`). A new revision therefore rewrites inherited function text, which is `ingestion-schema-sql` work, and must follow `0007`.
- Per-revision checklist that `0005` to `0007` repeat: a schema module with `REVISION` and `PREDECESSOR`; guard re-render; an Alembic revision file that needs an operator attribute; `<name>_migration.py` with `grants`, frozen `EXPECTED_STRUCTURE_SHA256_*`, `verify_inventory`, `verify_runtime_inventory` and `migrate_*` under advisory lock `1950174004`; the `operator` command and its CLI flags; `persistence/context.py` profile revision; `web_v2/auth.py` runtime inventory import; `ingestion_restore.py` profile, `_inventory` and row evidence; `projection/accepted.py` `SUPPORTED_REVISIONS`; the `sql-inventory` entry in `tests/fixtures/ingestion/oracle.json`; CI `--expect-skipped` counts; and every test that pins the latest revision.
- Namespaces and roles: `_verify_installed` compares an exact set of four namespaces, and `_structure_snapshot` hashes only `wl_pg`, `wl_identity`, `wl_sources` and `wl_ingestion`. `_checked_roles` accepts exactly three login roles (runtime, identity gateway, import worker) plus the operator. Restore loads with `--no-acl`.
- Holdings across users: positions exist only as the Python reader's walk over `snapshot_heads`, `source_revisions`, `lineage`, the JSON `mappings` inside `accepted_plans` and `wl_pg.instruments`, under tenant RLS. No table lists the instruments users currently hold. Decisions needed, item 2.
- Last sign-in: `wl_identity.sessions` has `kind`, `last_activity` and `revoked`; nothing outside the identity gateway reads it.
- `Boundary` (`web_v2/api.py`) allows 8 requests in flight, requires `application/json` with a JSON object body on every unsafe method, and keeps analysis routes ingestion-only. The error-code enum is part of `tests/fixtures/web_v2/analysis-openapi.json`, so a new error code would change that contract.

### Planning check of 2026-12-21 (`origin/main` at `cd785aa`, plan amendment round 1)

- Merged since `b2482eb`: IMP-007U (#154), ANL-012B (#152), IMP-108 (#159), IMP-007S (#176, `ingestion_activation.py`, `operator activate-ingestion`), #178, ANL-115 (#189), IMP-007T (#192, `0007_account_closures`), ANL-012C (#191), ANL-012D (#197), IMP-115 (#207, `0008_bounded_validators`), #217 and IMP-112 (#216). OPS-021 is not built; there is no V2 compose file.
- `0008_bounded_validators` is the Alembic head. It re-renders the 31 inherited guards to `'0008_bounded_validators'` from `closure_schema.guard_replacements()` alone (`validator_schema.py:17-27`); neither `closure_schema.function_ddl()` nor `validator_schema.function_ddl()` carries a revision literal. Its structure digests alias 0007's (`validator_migration.py:6-7`) because `_structure_snapshot` hashes no function text, and `verify_functions` scans only the four namespaces and returns 71.
- The served revision is pinned in `context.py:47`, `accepted.py:9-10`, `auth.py:99-103`, `ingestion_activation.py:11,17`, `ingestion_restore.py:47-72`, `operator.py:126-171` and `__main__.py:29-59`. `activate_ingestion` accepts only the served revision and checks three roles (`ingestion_activation.py:34,46,53`); `--worker-role` is required on it (`__main__.py:43-44`).
- Restore loads with `--no-acl` and verifies with `quarantined=True`, where the expected grant set is empty (`ingestion_migration.py:370-371`); nothing re-applies grants.
- `frontend/src/v2/analysis-page.tsx:87` (Crypto, Home, Total) also calls `toolbarState`.
- `scripts/postgres.py test-environment` creates only the migration, runtime and identity roles; tests create the worker role (`tests/test_postgres_import_routes.py:50`).

### Review findings at `81f286e` (plan amendment round 2)

- Independent QA, PM and Architect reviews of the build at `81f286e` requested changes. Three majors: a failed round leaves `running_round` set forever under the same leader (F1, reproduced); every 2-second tick allocates a round and runs `needed_listings_v1`, whose plan decoding is quadratic, and a database error escapes `run()` (F2); rate-limited listings starve and the lease is renewed only once per round (F3). Minor findings m1 to m3, test gaps T1 and T2 and five nits are listed with their answers in Build plan "Plan amendment (round 2)".
- The owner answered two product questions in this session (Decisions needed item 5): stored Bitcoin has an age cutoff, and the Stock/Bond toolbar times leave crypto out.

### Review findings at `550304f` (plan amendment round 4)

- An independent review of `550304f` reported findings A to F. A: each later quote on a split day adds a `split_flags` row against the same earlier close, and `MarketReader._splits` returns the latest `after_as_of`, so an import made on the split day is valued and then withheld again. B: `docs/web-v2-analysis.md` states the withholding rule the wrong way round. C: no test exports a pinned calculation that has stored prices. D: `lease_seconds` accepts 15, and one Yahoo request can take 15 seconds between renewals. E: the docs misdescribe the Stock/Bond Refresh, leave out a detection limit and lack a comma. F: wording nits and one missing test guard.
- The owner answered A and D (Decisions needed item 7). Build plan "Plan amendment (round 4)" gives every repair.

## Requirements

### Expected behaviour

- A market reference store in PostgreSQL: one row per listing (exchange plus symbol, or a crypto pair) and observation time, holding price, currency, source name, delay class, "as of" time, fetch time and a hash of the bounded evidence. Rows are shared by all users because they are public market data; they hold no user identifier.
- The set to refresh is derived from what users currently hold (ANL-008 positions). No hard-coded symbol list.
- A refresh process runs on a timer and fetches each needed listing once per interval, whatever the number of users holding it.
- `POST /api/v2/market/refresh` asks for a refresh now. Several requests while one is running join the running one. A user cannot trigger more than one upstream round per minimum interval; an earlier request answers with the time of the last check.
- `GET /api/v2/market/status` returns, for the signed-in user's holdings, the latest "as of" time, the last check time, whether a refresh is running, and the listings that have no price with a reason.
- The analysis responses (ANL-012A) use the latest stored price for each holding when one exists, and fall back to the imported market value marked with its import date when none does. A price change creates a new calculation generation; the fact generation and all quantities stay the same.
- A failed or empty fetch keeps the last valid price, marked stale with its time. Nothing becomes zero.

### Defaults approved by the owner on 2026-11-11

| Setting | Default | Reason |
|---|---|---|
| Bitcoin interval | 5 minutes | The public exchange API is real time and has a generous limit |
| Securities interval | 15 minutes, only while the listing's exchange is open; one fetch after the close | Free sources are 15 minutes delayed or end of day; fetching more often changes nothing |
| Minimum time between manual refreshes | 60 seconds per instance | Protects the provider budget when several users press Refresh |
| When no user has signed in for 24 hours | Refresh once a day | An idle instance should not spend the provider budget |

The operator can change each value in configuration. The intervals never go below the provider's licensed delay.

### Scope

- In scope: the store and its migration, the refresh process and its command, the two routes, the wiring into the analysis service, configuration, tests, operator documentation.
- Out of scope: FX rates and the currency list (MKT-009C), historical backfill and the daily curve (MKT-009D), an official keyed provider (MKT-101), ETF holdings (ETF-010A), any page change beyond what ANL-012B already expects.

### Implementation notes

- Add the tables as a new numbered migration after the last one on `main`; read [postgres-foundation.md](../docs/postgres-foundation.md) and `src/kurafolio/persistence/` for the migration and role conventions. The store is not tenant data, so decide and document its row-level-security policy: readable by the runtime role, writable only by the refresh process role.
- Planning judgement, to confirm in the PR: run refresh as its own process (`python -m kurafolio.web_v2 refresh-market`, a third service in the OPS-021 compose file) and do not extend the import worker. Coordinate a single runner with a PostgreSQL advisory lock or lease so two processes never fetch the same round.
- Use the claim's `isolation_id` and `port_base` for every database and container.
- Exchange hours: keep a small table of trading sessions for the exchanges the built-in sources produce (Toronto, New York, Nasdaq); an unknown exchange is refreshed on the interval all day.
- `Decimal` only. A listing is exchange plus symbol; a bare ticker is ambiguous (MKT-009A).
- Corporate actions: when the stored quantity predates a split and the fetched price is after it, the value would show a false loss. If the provider reports a split or the price moves by a factor consistent with one between two closes, mark the holding "needs a newer import" and exclude it from `complete_total`; never apply an adjustment the source did not confirm (golden case G19).

## Acceptance criteria

- [ ] AC-MKT-009B-01: Given the fake provider and one user holding two listings, when the refresh process runs once, then one row per listing is stored with price, currency, "as of", fetch time, source and delay class.
- [ ] AC-MKT-009B-02: Given two users holding the same listing, when a round runs, then one upstream request is made for it.
- [ ] AC-MKT-009B-03: Given no new import, when the Bitcoin price changes from USD 60,000 to 61,000 at the same FX rate, then the crypto and total values rise by the oracle amount, quantities and fact generation are unchanged and the calculation generation is new (golden case G10).
- [ ] AC-MKT-009B-04: Given a listing whose fetch fails, then its last valid price is used, the row is marked stale with its time, and `/market/status` lists it with a reason.
- [ ] AC-MKT-009B-05: Given a holding that never had a fetched price, then its value comes from the import with the import date, and if there is neither, `complete_total` is null and `known_subtotal` excludes it (golden case G09).
- [ ] AC-MKT-009B-06: Given three refresh requests within the minimum interval, then one upstream round runs and all three responses report the same check time.
- [ ] AC-MKT-009B-07: Given two refresh processes started at once, then only one fetches.
- [ ] AC-MKT-009B-08: Given a split-consistent price jump with an older quantity, then the holding is marked unresolved and is not valued at the misleading price.
- [ ] AC-MKT-009B-09: Given user A, then `/market/status` lists only listings A holds.
- [ ] AC-MKT-009B-10: The operator guide documents the command, the settings and their defaults.

### Tests

- Opt-in PostgreSQL tests for the store, the lease and the generation change, with fixed oracles.
- HTTP contract tests in the style of `tests/test_web_v2_api.py`.
- All tests use the fake provider; a test fails if a network connection is opened.

## Build plan

- Based on: `main` at `b2482eb`, amended in round 1 against `origin/main` at `cd785aa` (see "Plan amendment (round 1)"). MKT-009A, ANL-012A, ANL-008, IMP-007T, IMP-115 and ANL-012B are merged; OPS-021 (V2 compose file) is not built.
- Tier: `frontier`, `risk: high`, `review: independent`. The reviewer model's fresh-context QA review and an Architect review are required before the owner's review (tickets/README.md, "Reviews").
- Status: on 2026-12-04 the owner chose option (a) of each of Decisions needed items 1 to 3, so this plan implements those options as decided rules. `depends_on` gains IMP-007T and ANL-012B, and `resources` gains `migration-order`, `ingestion-schema-sql`, `calculation-contract`, `projection-policy`, `identity-api` and `frontend-analysis`, with the owner's confirmation in the Log. The ticket can be claimed once this plan is on `main` and IMP-007T and ANL-012B have merged.
- Shape: one pull request in seven parts. Part A adds revision `0009_market_prices` with its own schema `wl_market`, a new login role for the refresh process and the operator command. Part B changes the calculator for the split rule and adds the shared "held listings" function. Part C is the refresh process. Part D adds the two routes. Part E wires stored prices into the analysis service. Part F is documentation, CI and the compose service. Part G wires the ANL-012B toolbar to the new routes.

### Before you claim

1. `git fetch origin`, then `python3 scripts/tickets.py spec MKT-009B`. It must report `MATCHES` with sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9. If it reports `CHANGED`, do not build; tell the owner.
2. Check that `src/kurafolio/persistence/migrations/versions/0007_account_closures.py` and `src/kurafolio/persistence/closure_migration.py`, and `src/kurafolio/persistence/migrations/versions/0008_bounded_validators.py` and `src/kurafolio/persistence/validator_migration.py`, are on `origin/main` and that ANL-012B's `frontend/src/v2/analysis-toolbar-model.ts` is there (Decisions needed items 1 and 3). If either is missing, do not claim.
3. Check what moved since `b2482eb`: `git log b2482eb..origin/main -- src/kurafolio/persistence src/kurafolio/projection src/kurafolio/market src/kurafolio/web_v2 frontend/src/v2 compose*.yaml`. Line numbers below are from `b2482eb`; re-find them by name.

### Plan amendment (round 1): revision `0009_market_prices`

Where this section and older text differ, this section wins.

- Revision `0009_market_prices` follows `0008_bounded_validators` (IMP-115 Decisions needed item 8 (a), `tickets/IMP-115.md` lines 483 and 490).
- Activation (`ingestion_activation.py`): `INVENTORIES = {market_schema.REVISION: market_migration.verify_inventory}`, replacing the `0008` entry as IMP-115 replaced `0007`. `activate_ingestion(..., market_role)` passes four roles to `_checked_roles` and `market_role=` to the inventory call. `operator activate-ingestion` requires `--market-role`. An `0008` database is then unserved and refused with `schema_unsupported`.
- Part G: `ToolbarInput.marketAsOf` and `marketChecked` are optional (`?: string | null`), so `analysis-page.tsx` (Crypto, Home, Total) is unchanged and keeps its refetch-only Refresh.
- Docs: add "Explicit 0009 market prices" after "Explicit 0008 bounded validators" in `docs/web-v2-imports.md`; update the operator sequence in `docs/web-v2-import-worker.md` (`... migrate-bounded-validators`, `backup-ingestion`, `migrate-market`, then `activate-ingestion --market-role`) and the served revision in `docs/capability-status.md`.
- Test pins (from e9b2605's list): `tests/test_ingestion_activation.py` (INVENTORIES, served revision), `tests/test_invite_status_schema.py`, `tests/test_preferences_schema.py`, `tests/test_web_v2_imports.py`, `tests/test_web_v2_api.py` (startup revision case) and `tests/test_account_closures_postgres.py` (served restore profile and verifier) move to `0009`. Fixture chains in `tests/test_ingestion_image_identity.py`, `tests/test_invite_status_postgres.py`, `tests/test_postgres_import_routes.py` and `tests/test_web_v2_analysis_postgres.py` extend through `migrate_market` with a market role created like the worker role. `tests/test_postgres_ingestion_activation.py`: `REVISIONS` gains `0009_market_prices`, `STRUCTURE` uses the 0009 digest, the unserved loop covers `0008_bounded_validators`, the unknown label becomes `'0010_unknown'`, and the mislabel case uses the new last revision. `tests/test_postgres_migration.py` and `tests/fixtures/ingestion/oracle.json` `sql-inventory.revisions` add `"0009_market_prices": market_schema.inventory()` without changing 0007 or 0008. `tests/test_validator_schema.py` and `tests/test_bounded_validators_postgres.py` test `0008` itself and stay unchanged unless an assertion names the served revision; list any such change in the PR. CI `--expect-skipped` counts move by the new gated methods.

### Plan amendment (round 2): review repairs and owner decisions

Where this section and older text (including round 1) differ, this section wins. It answers the review of `81f286e` and Decisions needed item 5. `0009_market_prices` is not released, so its rendered functions, constraints and the two market structure digests may change; re-freeze `EXPECTED_MARKET_STRUCTURE_SHA256` and its restored twin from a PG18 synthetic installation. The `0004` to `0008` digests, `EXPECTED_STRUCTURE_SHA256_0009` and the function count 71 must not move; stop and ask if one does.

**O1. Stored Bitcoin age cutoff (owner, item 5).** Replaces design choice 6 and the Part E Bitcoin lines.

- `acquire_lease_v1` `p_settings` becomes exactly `{"manual_min_seconds": <int 30..3600>, "btc_interval_seconds": <int 60..86400>}`; anything else is `invalid_config`. The runner publishes its `RefreshSettings.btc_interval_seconds`, also when `btc` is off.
- `MarketReader.read` returns `StoredPrices.btc` together with its age limit: `btc_max_age = 2 × runner.settings.btc_interval_seconds`, or 2 × 300 s when `settings` is null. Compare with the database clock of the read transaction (`pg_catalog.now()`), never the Python clock. `StoredPrices` gains `btc_current: bool` (`now - as_of <= btc_max_age`).
- In `AnalysisService._read`, after the transaction, with `live = snapshot.btc` from the reference snapshot:
  1. `stored.btc` present and `btc_current`: use the stored price (`replace(snapshot, btc=stored.btc)`).
  2. Otherwise, `live` present: keep the request-time price, as when no refresh process exists.
  3. Otherwise, `stored.btc` present (older than the cutoff): use it. The Requirements keep the last valid price, never zero; `references.btc` shows its own `as_of`.
  4. Otherwise: no Bitcoin price, as today.
- With `btc` off the stored row ages past the cutoff, so rule 2 applies.
- `/market/status` is unchanged; the Bitcoin listing keeps its stored price and check state.
- Tests (`tests/test_web_v2_market_postgres.py`, with `FixedReferences` carrying an optional request-time BTC): stored BTC within the cutoff and request-time USD 59000 gives the stored price; stored BTC older than 2 × 300 s and request-time USD 59000 gives 59000 with the request-time source; stored BTC older than the cutoff and no request-time price gives the stored price with its `as_of`; a runner with `btc_interval_seconds: 600` moves the cutoff to 1200 s. Set ages with the operator connection (`as_of`, `fetched_at` and `recorded_at` moved back together). AC-03 keeps its expected values: it has no request-time price, so rules 1 and 3 both give the stored one.

**O2. Stock/Bond toolbar times exclude crypto (owner, item 5).** Replaces the Part G `asOf`/`lastChecked` inputs for `investments.tsx` only.

- `investments.tsx` passes `marketAsOf` = newest `as_of` and `marketChecked` = newest `checked_at` over the status `listings` with `kind === "security"` (non-null values only), or `null` when there is none, so the toolbar keeps its existing fallback (`newestSourceTime`, `valuationTime`).
- The `MarketStatus` DTO, its top-level `as_of` and `last_checked_at` and the market contract file do not change. No new catalog string.
- Test (`frontend/tests/v2-investments.test.ts`): a status whose BTC `as_of`/`checked_at` are newer than the security ones shows the security times; a status with only BTC falls back to the source time.

**F1. A failed round never blocks later rounds.** Answer: `begin_round_v1` with a live lease and matching token treats a set `running_round` as the same leader's dead round. Only the current holder and token can reach that branch, because a takeover already clears `running_*` (`acquire_lease_v1`).

- `begin_round_v1`: after the lease and token check, if `running_round` is set, clear `running_round` and `running_kind`, then continue as today: a pending `manual_round` runs as `manual` with the same round number; otherwise a new `next_round` is allocated (the dead scheduled number is not reused). The answer gains `"abandoned": <old round or null>`. `market_round_running` is no longer returned; the runner may keep its defensive branch.
- `RefreshRunner.tick()`: everything after `begin` runs in `try`; any exception logs `market refresh abandoned round=<n> code=<fixed code>` and re-raises, without a database call. The next `begin` closes the round, also when the database was the failure.
- A `RefreshRunner` is single-threaded per holder; two runners always use different holders (document in the class docstring).
- Tests: PostgreSQL (`tests/test_market_postgres.py`): a store whose `needed()` raises `MarketError("schema_unsupported")` once after `begin`; the same runner's next `tick()` completes a round, and `running_round` is null afterwards. Same with a pending manual round: it completes under its original round number and `/market/status` `running` becomes false. A unit case in `tests/test_market_refresh.py` with a fake store.

**F2. Bounded tick cost.** Replaces Part C `tick()` steps 1 to 4.

1. `acquire(holder, settings)` (renews the lease). Not leader: return `{"leader": false}` and clear the in-memory caches below.
2. `manual = store.manual_pending()`: one `SELECT manual_round IS NOT NULL FROM wl_market.runner WHERE id=1` (the market role already has SELECT).
3. Needed set: `needed()` and `last_activity()` are cached in memory for `NEEDED_CACHE_SECONDS = 60` (a module constant, not a setting), measured with the database `now` from `acquire`. A manual round always reloads them first.
4. Checks: `checks()` is cached in memory and reloaded after each own `finish` and after a token change.
5. Without a manual round: if `now < backoff_until` (F3), or no needed listing is `due(...)`, return `{"leader": true, "round": null}` without calling `begin`. A round number is allocated only when a manual round is pending or at least one listing is due.
6. Then `begin`, select, fetch and `finish` as in Part C steps 2 and 4 to 8, with F1 and F3 applied.

- `run()`: catch every `Exception` from `tick()`, not only `MarketError`; log the fixed code (`error.code` when it is a `MarketError`, else `operation_failed`), clear the caches and wait `poll_seconds`. `KeyboardInterrupt` and `SystemExit` still end the loop and release the lease.
- `needed()` runs with `SET LOCAL statement_timeout = '30s'` inside its own transaction; other store calls keep the engine's 5-second timeout.
- `needed_listings_v1` becomes set-based. Each accepted plan is decoded once per call: one pass builds, per `(tenant_id, portfolio_id)`, the first non-`duplicate` fact for each `accepted_revision_id` (ordered by the plan's `created_at, id`) with that plan's `member_id`, and the plan's instrument and account mappings keyed by `(member_id, entity_kind, local_id)`. Positions are then joined to those results; no per-position loop over plans. The result is the same as before (the parity test stays the oracle).
- Malformed data is skipped, never an error for the whole call (Part A text): cast to `uuid` only after `~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'`; decode each `typed_bytes`, `canonical_bytes` and `scope_bytes` value inside a `BEGIN ... EXCEPTION WHEN others THEN` block (or a helper function returning null) that skips that item.
- Cost note, in the function comment and `docs/market-data.md`: one call is linear in accepted plans, holdings heads, positions and mappings; it runs at most once a minute, plus once per accepted manual round.
- Tests: unit (`tests/test_market_refresh.py`, fake store): 30 ticks with nothing due make no `begin` and at most one `needed()` call; a manual request reloads `needed()`; `run()` survives a store raising `sqlalchemy.exc.OperationalError` and ticks again. PostgreSQL: the parity fixture gains a second import into one portfolio (two accepted plans, the second superseding a position) and one malformed `accepted_plans` row inserted with the operator connection; parity still holds and the call does not fail. A scale case: one portfolio with five accepted imports of 200 positions each; `needed()` returns within the 5-second engine timeout.

**F3. Rate limits and lease renewal.**

- `RefreshRunner(..., request_budget)`: `refresh-market` passes `MarketSettings.max_requests_per_minute`. Selected securities are ordered oldest first (never checked first, then by `last_checked_at`, then by key) and only the first `request_budget × provider.max_batch_size` are sent this round. The others get no result item and stay due.
- The runner calls `QuoteService.latest` once per batch of `provider.max_batch_size` listings and renews the lease after each batch and after the Bitcoin fetch. If renewal fails or returns another token, the round stops: no `finish`, log `market_lease_lost`; the next leader's `acquire` or this holder's next `begin` closes it (F1).
- A result with reason `rate_limited` produces no result item: nothing was sent, so `last_checked_at` does not move and the listing stays due (precedent: `QuoteService._refresh`, "nothing is cached, so the next request retries"). When a round skips listings over the budget or sees `rate_limited`, the runner sets `backoff_until = now + 60 s` for scheduled rounds (the limiter window). Manual rounds ignore the backoff but still respect the budget.
- `QuoteService` and the provider contract do not change.
- Tests (`tests/test_market_refresh.py`, fake store with a controllable `now`): `FakeQuoteProvider(max_batch_size=1)`, `QuoteService(max_requests=2, per_seconds=60)` and five never-checked listings. Round 1 sends the first two keys; the other three have no check row and no `rate_limited` reason. The next ticks within 60 s begin no round. After 61 s the next round sends the next two oldest. Over three windows every listing is checked once. The fake store records an `acquire` after every batch.

**m1. Listings without a MIC or ticker, and whitespace parity.**

- `held_listings` (and the copy of that walk in `MarketReader.status`) puts a position in `unlisted` when `mic` or `ticker` is `None` or not ASCII; only then does it call `Listing.of`. `Listing.of` is unchanged (`market/contract.py` is not touched).
- `needed_listings_v1` trims with `pg_catalog.btrim(x, E' \t\n\r\x0b\x0c\x1c\x1d\x1e\x1f')`, the ASCII characters Python's `str.strip()` removes, so both sides agree; non-ASCII values fail the `[A-Z0-9]` patterns on both sides.
- Tests: `held_listings` with `mic=None` lists `(None, "VEQT")` as unlisted and never `NONE:VEQT`; parity fixture adds a ticker with a leading tab.

**m2. `refresh-market` checks its own login role.** `verify_market_runtime(conn)` also checks that `current_user` is not the owner of `wl_market` and has the attributes `_checked_roles` requires (`ingestion_migration.py`, `_checked_roles` on `origin/main`): LOGIN, not superuser, no BYPASSRLS, CREATEDB, CREATEROLE or REPLICATION, no role membership, owns no object. Otherwise `migration_role_required` (already in the permitted CLI codes). Tests: the operator conninfo and a role with BYPASSRLS are refused.

**m3. One bad item never rejects the round.** Before `finish`, the runner validates every result item in Python with the same rules as `finish_round_v1` (key and listing patterns, price token and `> 0`, currency, source, delay class, evidence hash, timestamps and `as_of <= fetched_at + 2 minutes`). A quote item that fails becomes a `failure` item with reason `unexpected_shape` (the MKT-009A code); a flag item that fails is dropped. `finish_round_v1` keeps its whole-array validation as the last guard. Test: a provider quote with source `"bad/source"` gives one `unavailable`/`unexpected_shape` check while the other listing is stored.

**T1.** The AC-08 "newer import" case imports a newer holdings snapshot into U's own portfolio (20 `XNYS:SPLT`, date-only `2026-11-07`, through the gateway and worker path), not a holding of another user. Expected values unchanged.

**T2.** The backup and restore case also restores an `0008` manifest taken before `migrate_market` with the 0009 code: it validates with `PROFILE_0008` and restores and verifies as `0008_bounded_validators`.

**Nits.**

- `_structure_snapshot(..., market_role=None)`: with a market role, label it `MARKET` in the policies query; the default call and the four-namespace digests are unchanged. Only the market digests are re-frozen.
- `wl_market.checks`: add `CHECK(kind IN ('security','crypto'))` and the same listing-key shape check as `quotes` (security `mic||':'||symbol`; crypto `mic IS NULL` and key `'CRYPTO:'||symbol||'-USD'`).
- `market_migration.py`: `EXPECTED_STRUCTURE_SHA256_0009 = validator_migration.EXPECTED_STRUCTURE_SHA256_0008` and the restored twin likewise, as aliases (round 1 text), not literals.
- `docs/market-data.md`: one sentence that `checked_at` in a `POST /api/v2/market/refresh` answer is the time the answering manual round was accepted (for `recent`, the last manual round), and the check times of each listing are in `/market/status`.

Verify as in "Verify", plus `npm --prefix frontend test` for O2.

### Plan amendment (round 4): review repairs and owner decisions

Where this section and older text (including rounds 1 to 3) differ, this section wins. It answers the review of `550304f` and Decisions needed item 7. No DDL, SQL function, grant, migration, contract fixture or digest changes; stop and ask if one does.

**A. One jump, one instant (owner).** An import counts as holding post-split quantities once it is later than the quote that first detected the jump.

- `market/splits.py` gains `newest_jump_start(rows) -> datetime | None`, where `rows` are `(before_as_of, after_as_of)` pairs for one listing. Sort by `after_as_of`, then `before_as_of`. The first row starts a jump. A later row starts a new jump when its `before_as_of >=` the current jump's first `after_as_of`; otherwise it belongs to the current jump. Return the newest jump's first `after_as_of`, or `None` without rows.
- `MarketReader._splits` selects `listing_key, before_as_of, after_as_of` for the keys without `DISTINCT ON`, groups by key and calls `newest_jump_start`. `read` and `status` both keep using `_splits`, so the analysis and `needs_newer_import` agree. Remove the unused `split_factor` import from `market/store.py`.
- The refresh process, `finish_round_v1` and the `split_flags` key do not change: every flag row stays as evidence. `observed_before` does not change, so a date-only import dated on the split day (UTC) stays withheld and the next date is accepted.
- `docs/market-data.md` states the rule and its accepted cost: an import made after the first detected jump is taken to hold post-split quantities. If the broker's file still holds the old quantity then, the page shows a value that is too low (old quantity times new price) until a corrected import.

**B. Withholding sentence (precedent).** `docs/web-v2-analysis.md`: a row has no value and the gap `corporate_action_unresolved` when the holding's source time is before the detected jump, until a newer import arrives.

**C. Export of a pinned calculation with stored prices (precedent).** Test only, in `tests/test_web_v2_market_postgres.py`, whose suite the `postgres-market` CI job runs. No export code changes are expected; stop and ask if the test shows one is needed.

**D. `lease_seconds` minimum 30 (owner).** `refresh_config._RANGES["lease_seconds"]` becomes `(30, 300)`; the default stays 60. `acquire_lease_v1` and `MarketStore` still accept 15 to 300. A lower setting refuses startup, as any out-of-range setting does. The `lease_seconds` row in `docs/market-data.md` says 30 to 300 and gives the reason: one provider request can take up to 15 seconds.

**E. Documentation (precedent).**

- `docs/web-frontend.md`, "V2 Stock/Bond page": Refresh requests a market refresh, polls the status every 2 seconds for up to 60 seconds, then reads the analysis again. When the status read failed or `refresh_available` is false, it only repeats the analysis read. The Home and Total text stays.
- `docs/market-data.md`: split detection needs a stored quote from an earlier local trading date. Without one, no flag is recorded and a post-split price can value an old quantity with no gap shown.
- `docs/web-v2-import-worker.md`, "Activate an instance": add the comma after `operator migrate-invite-status`.

**F. Nits (precedent).**

- `persistence/market_schema.py`: the Python docstring of the `_decode_json_v1` renderer says "STABLE" instead of "immutable". It is outside the SQL text, so no function check or digest changes.
- `docs/web-v2-imports.md`, "Authenticated import control and history": startup verifies all four roles (gateway, runtime, worker and market).
- `docs/market-data.md`, "Tests": replace "these two modules" with the guarded modules `test_market_quotes`, `test_market_yahoo` and `test_market_refresh`.
- `tests/test_web_v2_market_postgres.py`: its own `importlib.util.find_spec` guard raising `unittest.SkipTest` before the optional imports, for the packages `tests/test_market_postgres.py` checks, instead of relying on that import to skip.
- The builder replaces "immutable" for this helper in the PR body when it refreshes it.

Tests for this round:

| Item | File | Case | Expected |
|---|---|---|---|
| A | `tests/test_market_refresh.py` (no DB) | `newest_jump_start` with no rows | `None` |
| A | same | before 2026-11-05T21:00Z; after 2026-11-06 at 15:00Z, 19:00Z and 21:00Z | 2026-11-06T15:00Z, in any input order |
| A | same | Late prior-day quote: (11-05T20:00Z, 11-06T15:00Z), (11-05T21:00Z, 11-06T19:00Z) | 2026-11-06T15:00Z |
| A | same | Late split-day quote: the second case plus after 2026-11-06T14:45Z | 2026-11-06T14:45Z |
| A | same | A second split, or a reversal, on the next trading day: the second case plus (11-06T21:00Z, 11-09T15:00Z) | 2026-11-09T15:00Z |
| A, AC-08 | `tests/test_web_v2_market_postgres.py` | M; U holds 10 `XNYS:SPLT`, date-only `2026-11-05`; stored USD 100 at 2026-11-05T21:00:00Z; a round stores USD 50 at 2026-11-06T15:00:00Z; U then imports 20 `XNYS:SPLT` observed at the instant 2026-11-06T17:00:00Z; later rounds store USD 50.50 at 19:00Z and USD 51 at 21:00Z | Before the import: no value, gap `corporate_action_unresolved`, `needs_newer_import` true. After the import and each later round: USD 1000, 1010 and 1020, basis `quote`, `needs_newer_import` false. Three `split_flags` rows remain. |
| C, AC-RPT-013A-02 | same | M; U holds 100 `XTSE:VEQT` (stored CAD 41.27) and 10 `XNYS:SPLT` withheld by a flag; read the securities analysis in CAD and keep its `calculation_id`; then store VEQT CAD 42.00 at a later `as_of` and a newer SPLT price that adds a new jump; export the kept `calculation_id` in all four formats | Each file shows VEQT CAD 4127, no value for SPLT and its gap, and not CAD 4200. A new analysis read gives VEQT CAD 4200 and a different `calculation_id`. |
| D | `tests/test_market_refresh.py` | `lease_seconds` 29, 30 and the default | 29 raises `ValueError`; 30 is accepted; default 60 |

Verify as in "Verify", with `tests.test_web_v2_exports` and `tests.test_web_v2_exports_postgres` added. An independent review of this round's changes, and of the earlier repairs the Handoff lists as not reviewed, follows before the owner's review.

### Design choices made in this plan

Planner choices inside the approved text. The reviewer checks them; they need no owner decision.

1. **Refresh runs as its own process.** `python -m kurafolio.web_v2 refresh-market`, not a job in the import worker. The ticket asked for this judgement in the PR. Reasons: it needs a different database role (it writes public market rows and must not hold the worker's import privileges), a different cadence (a timer, not a hand-off queue) and outbound HTTP to market providers, which the import worker should not gain. One runner at a time is enforced by a database lease, not by process count.
2. **Own schema, own role.** The store lives in a new schema `wl_market`, outside the four namespaces that `_structure_snapshot` hashes, so the `0004` to `0008` structure digests stay byte-identical. The market structure gets its own frozen digest. The refresh process logs in as a new fourth login role (the "market role"), because the Requirements say the store is "writable only by the refresh process role" and the import worker role must not gain that right.
3. **Writes only through functions.** No login role has INSERT, UPDATE or DELETE on a `wl_market` table. The market role writes through SECURITY DEFINER functions owned by the operator, as the gateway and worker functions do. The runtime role reads the tables and may call exactly one function, `request_refresh_v1`, which changes only the request fields of the runner row, never a price.
4. **Only the user's own listings reach the calculation.** The analysis service injects stored quotes only for listings the signed-in user holds. Otherwise a price change on a listing user A holds would change user B's `calculation_id`, which leaks holdings across tenants.
5. **Analysis contract unchanged.** A stored price uses the existing basis `quote` with the quote's `as_of`; the import fallback keeps `source_reported` with the import time; a split-consistent jump uses the existing gap `corporate_action_unresolved`. `contract_version` stays 1 and `tests/fixtures/web_v2/analysis-openapi.json` does not change. Staleness appears in `/market/status`, not in the analysis documents. No new error code is added, because the error enum is part of that fixture.
6. **Stored Bitcoin takes precedence; request-time Bitcoin remains the fallback.** When the store has a Bitcoin price, the analysis uses it and `references.btc` shows it. When it has none (no refresh process yet, or `btc` turned off), the existing request-time fetch in `LiveReferences` is used as today. FX stays request-time (MKT-009C).
7. **Refresh answers at once.** `POST /api/v2/market/refresh` never waits for upstream. It returns the manual round that answers the request and the time that round was accepted; the client polls `/market/status` until that round has completed. A server-side wait would hold one of `Boundary`'s 8 request slots per pressed button.
8. **`SUPPORTED_REVISIONS` gains `0009_market_prices`.** ANL-008's reader rule 1 says to stop and ask when a revision changes the financial reader's grants. This revision gives the runtime role SELECT on four `wl_market` tables of public data and EXECUTE on one function. It leaves `READ_TABLES`, `wl_pg.accounts`, `wl_pg.instruments` and every grant the reader uses for them unchanged, and the Requirements do not keep this ticket out of `src/kurafolio/projection/`. The planner rules this addition acceptable; the reviewer checks the grants.
9. **Licensed-delay floors.** Each provider `DelayClass` has a minimum timer interval: `real_time` 60 s, `delayed` 900 s, `end_of_day` 86400 s. A configured interval below the provider's floor refuses startup; a default below it is raised to it. Manual refresh is limited by `manual_min_seconds` only.
10. **Last sign-in.** "No user has signed in for 24 hours" is read as the newest `last_activity` of an authenticated, unrevoked session in `wl_identity.sessions`. No session at all counts as idle.
11. **Evidence hash.** `evidence_sha256` is the provider's own `Quote.evidence_sha256` (the Yahoo adapter hashes its bounded response). The Bitcoin fetch always stores the SHA-256 of the response bytes it parsed. The column is null only when the provider supplies no evidence bytes, as the synthetic fake does.

### Files

Persistence (Part A):

- `src/kurafolio/persistence/market_schema.py` (new): constants, DDL, function renderers, `inventory()`.
- `src/kurafolio/persistence/market_migration.py` (new): `grants`, frozen digests, `verify_inventory`, `verify_runtime_inventory`, `migrate_market`.
- `src/kurafolio/persistence/migrations/versions/0009_market_prices.py` (new).
- `src/kurafolio/persistence/ingestion_migration.py`: `_checked_roles` and `verify_grants` take an optional market role (below). Every existing call keeps its result.
- `src/kurafolio/persistence/ingestion_restore.py`: `PROFILE_0009`, `_inventory`, `relations(revision)` and the optional market role.
- `src/kurafolio/persistence/context.py`: the `ingestion` profile revision becomes `"0009_market_prices"`.
- `src/kurafolio/projection/accepted.py`: only `SUPPORTED_REVISIONS` gains `'0009_market_prices'` (design choice 8).
- `src/kurafolio/web_v2/auth.py`: import `verify_runtime_inventory` from `market_migration` (replacing `validator_migration`) and pass the market role (below).
- `src/kurafolio/web_v2/config.py`: `Settings.market_role`, same pattern as `worker_role`.
- `src/kurafolio/persistence/ingestion_activation.py`: the served inventory and the market role ("Plan amendment (round 1)").
- `src/kurafolio/web_v2/operator.py`, `src/kurafolio/web_v2/__main__.py`: operator operation `migrate-market`; `--market-role` on it, on `backup-ingestion`, `restore-ingestion` and `activate-ingestion`, and on `serve`.
- `scripts/postgres.py`: no change. `test-environment` creates only the migration, runtime and identity roles; tests create the market role the way they create the worker role (`tests/test_postgres_import_routes.py:50`).

Calculator and market (Parts B and C):

- `src/kurafolio/projection/model.py`: `ValuationInputs.split_flags`; `calculation_id` hashes it only when non-empty.
- `src/kurafolio/projection/positions.py`: the split rule; `btc_equivalent` becomes public (keep `_btc_equivalent` as an alias).
- `src/kurafolio/projection/held.py` (new): `held_listings(state)` and `observed_before(time, instant)`.
- `src/kurafolio/projection/references.py`: move the body of `LiveReferences._btc` into `btc_quote(fetch, now, timeout)`; `_btc` calls it. No behaviour change.
- `src/kurafolio/market/sessions.py` (new): exchange sessions and due times.
- `src/kurafolio/market/splits.py` (new): split detection.
- `src/kurafolio/market/refresh_config.py` (new): `RefreshSettings`.
- `src/kurafolio/market/store.py` (new): `MarketStore` (market role, writes) and `MarketReader` (runtime, reads).
- `src/kurafolio/market/refresh.py` (new): `RefreshRunner`.

Web and contract (Parts D and E):

- `src/kurafolio/web_v2/market.py` (new): `MarketService` and `install_routes`.
- `src/kurafolio/web_v2/schemas.py`: the market DTOs.
- `src/kurafolio/web_v2/analysis.py`: `AnalysisService(..., market=None)`.
- `src/kurafolio/web_v2/api.py`: `MARKET_ROUTES`, the `Boundary` branch, the services in `create_app`.
- `src/kurafolio/web_v2/__main__.py`: the `refresh-market` command.
- `scripts/export_web_v2_market_schema.py` (new) and `tests/fixtures/web_v2/market-openapi.json` (new), allowlisted in `scripts/check_publication.py` and `tests/test_publication.py` as `analysis-openapi.json` is.

Frontend (Part G): `frontend/src/v2/market-schema.d.ts` (generated), `frontend/src/v2/market.ts` (new), `frontend/src/v2/analysis-toolbar-model.ts`, `frontend/src/v2/investments.tsx`, `frontend/package.json` (`format:check` excludes the generated file), `frontend/tests/v2-investments.test.ts`, `frontend/tests/browser/v2-investments.spec.ts`.

Docs and CI (Part F): `docs/market-data.md`, `docs/web-v2-analysis.md`, `docs/postgres-foundation.md` (role and policy matrix), `docs/capability-status.md`, `docs/web-backups.md` if it lists backup relations, `docs/web-frontend.md` (schema generation command), `.github/workflows/ci.yml`, and the OPS-021 compose file only if it exists (Part F).

Tests: listed under "Tests and expected values".

### Part A: revision `0009_market_prices`

Constants in `market_schema.py`:

```python
REVISION = "0009_market_prices"
PREDECESSOR = validator_schema.REVISION        # "0008_bounded_validators"
SCHEMA = "wl_market"
TABLES = ("quotes", "checks", "split_flags", "runner")
MARKET_FUNCTIONS = ("request_refresh_v1", "acquire_lease_v1", "release_lease_v1", "begin_round_v1",
                    "finish_round_v1", "needed_listings_v1", "last_activity_v1")
RUNTIME_FUNCTIONS = ("request_refresh_v1",)
GUARDED = validator_schema.GUARDED + len(MARKET_FUNCTIONS)   # 31 + 7 = 38
```

Guard re-render (`guard_replacements()`):

- Take `validator_schema.guard_replacements()`: 31 definitions, each carrying `'0008_bounded_validators'` once. Neither `closure_schema.function_ddl()` nor `validator_schema.function_ddl()` carries a revision literal, so no other text is needed.
- Apply the same checks as `validator_schema.guard_replacements()` (`validator_schema.py:17-27`): exactly `validator_schema.GUARDED` distinct definitions, each containing the old literal exactly once, and no other occurrence in the text. Replace it with `'0009_market_prices'` and check the count again. Raise `ValueError("Inherited guard provider changed")` on any mismatch.
- Stop and ask if the count is not 31.

Tables (`table_ddl()`), all `ENABLE` and `FORCE ROW LEVEL SECURITY`, owned by the operator, `REVOKE ALL ... FROM PUBLIC`:

```sql
CREATE SCHEMA wl_market;  REVOKE ALL ON SCHEMA wl_market FROM PUBLIC;

CREATE TABLE wl_market.quotes(
 listing_key text COLLATE "C" NOT NULL,      -- 'XTSE:VEQT' or 'CRYPTO:BTC-USD'
 kind text NOT NULL CHECK(kind IN ('security','crypto')),
 mic text COLLATE "C", symbol text COLLATE "C" NOT NULL,
 price numeric NOT NULL CHECK(price>0), price_token text COLLATE "C" NOT NULL,
 currency text COLLATE "C" NOT NULL CHECK(currency ~ '^[A-Z]{3}$'),
 as_of timestamptz NOT NULL, fetched_at timestamptz NOT NULL,
 source text COLLATE "C" NOT NULL CHECK(source ~ '^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$'),
 delay_class text NOT NULL CHECK(delay_class IN ('real_time','delayed','end_of_day')),
 evidence_sha256 text COLLATE "C" CHECK(evidence_sha256 ~ '^[0-9a-f]{64}$'),
 round bigint NOT NULL CHECK(round>0), recorded_at timestamptz NOT NULL,
 PRIMARY KEY(listing_key, as_of),
 CHECK(isfinite(as_of) AND isfinite(fetched_at) AND isfinite(recorded_at)
       AND as_of <= fetched_at + interval '2 minutes'),
 CHECK(price_token ~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$' AND price_token::numeric = price),
 CHECK((kind='security' AND mic ~ '^[A-Z0-9]{4}$' AND symbol ~ '^[A-Z0-9][A-Z0-9.\-]{0,23}$'
        AND listing_key = mic||':'||symbol)
    OR (kind='crypto' AND mic IS NULL AND symbol ~ '^[A-Z0-9]{2,10}$'
        AND listing_key = 'CRYPTO:'||symbol||'-'||currency))
);
CREATE TABLE wl_market.checks(
 listing_key text COLLATE "C" PRIMARY KEY, kind text NOT NULL, mic text COLLATE "C", symbol text COLLATE "C" NOT NULL,
 status text NOT NULL CHECK(status IN ('fresh','stale','unavailable')),
 reason text COLLATE "C" CHECK(reason ~ '^[a-z][a-z0-9_]{0,47}$'),
 last_checked_at timestamptz NOT NULL, stale_since timestamptz, round bigint NOT NULL CHECK(round>0),
 CHECK((status='fresh') = (reason IS NULL)), CHECK((status='stale') = (stale_since IS NOT NULL))
);
CREATE TABLE wl_market.split_flags(
 listing_key text COLLATE "C" NOT NULL, before_as_of timestamptz NOT NULL, after_as_of timestamptz NOT NULL,
 factor_token text COLLATE "C" NOT NULL CHECK(factor_token ~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$'),
 detected_at timestamptz NOT NULL, PRIMARY KEY(listing_key, after_as_of), CHECK(before_as_of < after_as_of)
);
CREATE TABLE wl_market.runner(
 id smallint PRIMARY KEY CHECK(id=1),
 holder uuid, token bigint NOT NULL DEFAULT 0 CHECK(token>=0), lease_expires_at timestamptz,
 settings jsonb,                                   -- published by the leader: {"manual_min_seconds": 60}
 next_round bigint NOT NULL DEFAULT 1 CHECK(next_round>0),
 running_round bigint, running_kind text CHECK(running_kind IN ('scheduled','manual')),
 manual_round bigint, manual_accepted_at timestamptz, last_manual_round bigint,
 completed_round bigint NOT NULL DEFAULT 0 CHECK(completed_round>=0),
 CHECK((running_round IS NULL) = (running_kind IS NULL)),
 CHECK((manual_round IS NULL) OR (manual_accepted_at IS NOT NULL))
);
INSERT INTO wl_market.runner(id) VALUES (1);
```

- Match the CHECK style of the existing schema modules (for example `pg_catalog.` prefixes and `COLLATE "C"`); the constraints above are the required meaning, not exact text.
- No row holds a user, tenant or portfolio identifier.
- Policies: `market_read` `FOR SELECT TO <runtime>, <market> USING (true)` on each table; an operator policy in the form the other schemas use. No INSERT, UPDATE or DELETE policy for a login role.

Functions (`function_ddl()`): `LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp`, owned by the operator, `REVOKE ALL ... FROM PUBLIC`. Each starts with the same revision guard as the inherited functions (literal `'0009_market_prices'`) and refuses while `wl_pg.instance_state.ready` is not true, using the existing failure mechanism with code `restore_required`. All times come from the database clock.

| Function | Caller | Behaviour |
|---|---|---|
| `request_refresh_v1() → jsonb` | runtime | Locks the runner row. If no live lease (`holder` null, `lease_expires_at <= now` or `settings` null): `{"outcome":"unavailable"}`. If `manual_round` is set: `joined` with that round and `manual_accepted_at`. Else if `manual_accepted_at + manual_min_seconds > now`: `recent` with `last_manual_round` and `manual_accepted_at`. Else: `manual_round := next_round`, `next_round += 1`, `manual_accepted_at := now`, `queued`. Every answer also carries `running` (`running_round` or `manual_round` set). |
| `acquire_lease_v1(p_holder uuid, p_seconds int, p_settings jsonb) → jsonb` | market | Locks the runner row. `p_seconds` 15 to 300. `p_settings` must be exactly `{"manual_min_seconds": <int 30..3600>}`. If `holder = p_holder` and the lease is live, extend it. If the lease is free or expired, take it: `token += 1`, `running_round := null`, `running_kind := null` (a dead leader's round is abandoned; a pending `manual_round` stays). Otherwise `{"leader": false}`. Leader answer: `{"leader": true, "token": n, "now": t}`. |
| `release_lease_v1(p_holder uuid, p_token bigint) → jsonb` | market | Clears `holder` and `lease_expires_at` only if both match. |
| `begin_round_v1(p_holder, p_token) → jsonb` | market | Requires the live lease and token, else fails with `market_lease_lost`. Fails with `market_round_running` if `running_round` is set. If `manual_round` is set, runs it as `manual`; otherwise allocates `next_round` as `scheduled`. Returns `{"round", "kind", "now"}`. |
| `finish_round_v1(p_holder, p_token, p_round bigint, p_results jsonb) → jsonb` | market | Requires the live lease, token and `running_round = p_round`, else `market_lease_lost`. Validates `p_results` (shape below, at most 5001 results and 1 MiB). In one transaction: insert quotes with `ON CONFLICT (listing_key, as_of) DO NOTHING`; upsert `checks` (below); insert `split_flags` with `ON CONFLICT DO NOTHING`; `completed_round := greatest(completed_round, p_round)`; clear `running_*`; if `manual_round = p_round`, set `last_manual_round := p_round` and clear `manual_round`. Returns counts only. |
| `needed_listings_v1() → jsonb` | market | Decisions needed item 2 (a). Returns a sorted, distinct JSON array of `{"kind","mic","symbol"}`, at most 5000 items, with no tenant, portfolio, account, quantity or user data. |
| `last_activity_v1() → timestamptz` | market | `max(last_activity)` over `wl_identity.sessions` where `kind='authenticated' AND NOT revoked`; null when none. |

`p_results` item shapes:

```json
{"key": "XTSE:VEQT", "kind": "security", "mic": "XTSE", "symbol": "VEQT", "outcome": "quote",
 "price": "41.27", "currency": "CAD", "as_of": "...Z", "fetched_at": "...Z", "source": "Synthetic fake",
 "delay_class": "delayed", "evidence_sha256": null}
{"key": "XTSE:VEQT", "kind": "security", "mic": "XTSE", "symbol": "VEQT", "outcome": "failure", "reason": "provider_error"}
{"flag": {"key": "XNYS:SPLT", "before_as_of": "...Z", "after_as_of": "...Z", "factor": "2"}}
```

`checks` upsert, with `t` the database time inside `finish_round_v1`:

- `quote`: `status='fresh'`, `reason=null`, `stale_since=null`, `last_checked_at=t`.
- `failure` with any stored quote for the key: `status='stale'`, `reason`, `stale_since=coalesce(old stale_since, t)`, `last_checked_at=t`.
- `failure` without a stored quote: `status='unavailable'`, `reason`, `stale_since=null`, `last_checked_at=t`.
- A `quote` whose `(key, as_of)` already exists counts as `fresh`; the stored row is not changed.

`needed_listings_v1` (item 2 (a)) ports the holdings part of `read_accepted_state` (`projection/accepted.py:_read`, the `snapshot_heads` loop) to PL/pgSQL, running as the operator over every portfolio:

- For each `snapshot_heads` row with `fact_kind='holdings'`, whose account (`wl_pg.accounts` at `account_id`, `account_version`) does not have `role='funding'`: read the latest snapshot revision, each of its `position_local_ids`, the one `lineage` row per local id, the position revision, the accepted plan whose facts name that revision (first by `created_at, id`, skipping `action='duplicate'`), the plan mapping for `(member_id, 'instrument', asset_local_id)` and the `wl_pg.instruments` row it targets. Apply the same scope filter (`all`, `category`, `instruments`).
- Emit `{"kind":"security","mic":upper(trim(mic)),"symbol":upper(trim(ticker))}` for `kind='SECURITY'` positions with empty `support.reasons`, when the values match the `Listing` patterns. Skip anything else silently: a head that fails to resolve is left out, never an error for the whole call.
- Emit `{"kind":"crypto","mic":null,"symbol":"BTC"}` when any `wl_pg.instruments` row has `kind='CRYPTO'` and is Bitcoin-equivalent (`symbol='BTC' AND network='bitcoin'` or `symbol='LBTC' AND network='liquid'`). This is a superset of what the calculator needs, which is harmless for one pair.
- The parity test in "Tests" is the oracle: the security part must equal the union of `held_listings(...)` over every portfolio of the fixture.

Grants (`market_migration.grants(conn, runtime, gateway, worker, market)`): run `validator_migration.grants(conn, runtime, gateway, worker)`, then:

- runtime: `USAGE ON SCHEMA wl_market`, `SELECT` on the four tables, `EXECUTE` on `request_refresh_v1`.
- market: `USAGE ON SCHEMA wl_market`, `SELECT` on the four tables, `EXECUTE` on the other six functions. Nothing in any other schema.
- gateway and worker: nothing in `wl_market`.

Role checks:

- `ingestion_migration._checked_roles(conn, roles, *, owner=None)` currently requires `len({owner, *roles}) == 4`. Change the rule to "all roles and the owner are distinct" (`len({owner, *roles}) == len(roles) + 1`) with `len(roles)` 3 or 4. Every existing call passes three roles and keeps its result.
- `verify_grants(..., market_role=None)`: with `None`, unchanged. With a role, also expect the market grants above, and reject any privilege of the market role outside `wl_market`, and any `wl_market` privilege of the gateway or worker.

`market_migration.py`, following IMP-115's `validator_migration.py`:

- `EXPECTED_STRUCTURE_SHA256_0009 = validator_migration.EXPECTED_STRUCTURE_SHA256_0008` and `EXPECTED_RESTORED_STRUCTURE_SHA256_0009 = validator_migration.EXPECTED_RESTORED_STRUCTURE_SHA256_0008`: `wl_market` is outside the hashed namespaces and the digest has no function text (precedent `validator_migration.py:6-7`). Stop and ask if a PG18 synthetic installation gives a different value.
- `EXPECTED_MARKET_STRUCTURE_SHA256` and its restored twin: a digest of `wl_market` only, from a new helper `market_structure_digest(conn, *, restored=False)` that runs the same catalog queries as `_structure_snapshot` with the namespace list `('wl_market',)`. Add a `namespaces=` keyword to `_structure_snapshot` defaulting to today's four, so no existing digest moves.
- `_verify_installed(...)`: copy `validator_migration._verify_installed` (`validator_migration.py:43-79`) with five namespaces (the four plus `wl_market`, all owned by the operator); `verify_functions(revision='0009_market_prices', extra=<validator `_expected_extra()` with `'0008_bounded_validators'` replaced by `'0009_market_prices'`>, replaced=validator_migration._expected_replaced())` must return 71; `verify_grants(..., extra_gateway=preferences._EXTRA_GATEWAY, extra_read=(("wl_ingestion", "account_closures"),), market_role=market)`. Then the market digest, the seven market functions (body, owner, `SECURITY DEFINER`, `search_path`, ACL) compared with text rendered from `market_schema`, never from the catalog, and the `wl_market` grants (none for any login role when `quarantined`).
- `verify_inventory(conn, *, runtime_role, gateway_role, worker_role, market_role, quarantined=False)` and `verify_runtime_inventory(conn, *, runtime_role, gateway_role, worker_role, market_role)` return `{"schema_revision": "0009_market_prices", "functions": 71}`. The market functions are checked separately, because `verify_functions` scans only the four namespaces (`ingestion_migration.py:183`). `verify_runtime_inventory` calls `_runtime_owner` with three roles, then `_checked_roles` with the four login roles and that owner.
- `migrate_market(database, runtime, gateway, worker, market, key_digest, catalog, *, fault=None)`: a copy of `migrate_bounded_validators` (`validator_migration.py:121-168`) under advisory lock `1950174004` (the lock every ingestion migration and backup takes, so a backup cannot run during the migration). It accepts `[PREDECESSOR]` or `[REVISION]`; on `PREDECESSOR` it runs `validator_migration.verify_inventory`, `command.upgrade`, `grants`, then `fault("after_grants")`. `ready` is returned from the stored flag and never changed (IMP-115 round 7). Fault points: `after_schema`, `after_tables`, `after_guards`, `after_functions`, `after_policies`, `after_grants`, `before_commit`. A second run only verifies.
- `0009_market_prices.py`: `down_revision = "0008_bounded_validators"`; requires `context.config.attributes["market_operator_roles"]` (`(runtime, owner)`) and reads `market_fault`, as `0008_bounded_validators.py:12-20` does; executes `market_schema.ddl()` with `no_parameters`, calling `fault` after each phase; `downgrade()` raises `RuntimeError("Destructive market prices downgrade is not supported")`.

Wiring:

- `persistence/context.py`: the `ingestion` profile revision becomes `"0009_market_prices"`.
- `web_v2/auth.py`: the runtime inventory check calls `market_migration.verify_runtime_inventory` with the market role. `Settings` gains `market_role: str | None` (same pattern as `worker_role`), required for the `ingestion` profile once this revision ships; `serve --market-role` passes it.
- `operator migrate-market`: arguments of `migrate-bounded-validators` plus `--market-role`. `backup-ingestion` and `restore-ingestion` gain `--market-role`; it is required when the database or manifest is at `0009`, refused otherwise. `activate-ingestion` gains a required `--market-role` (it serves only `0009`).
- `ingestion_restore.py`: `PROFILE_0009 = dict(PROFILE_0008, revision="0009_market_prices", functions="71", structure_sha256=EXPECTED_STRUCTURE_SHA256_0009, market_structure_sha256=EXPECTED_MARKET_STRUCTURE_SHA256)`; `PROFILES` keeps `PROFILE_0008`; `_inventory` dispatches `0009` to `market_migration.verify_inventory`; `relations("0009_market_prices")` returns `RELATIONS + ("wl_ingestion.account_closures",)` plus the four `wl_market` tables. `0004` to `0008` manifests validate unchanged. The `roles` dict carries `market_role` only for `0009`.
- Restore grants: restore loads with `--no-acl` and verifies with `quarantined=True`, where the expected grant set is empty (`ingestion_migration.py:370-371`); nothing re-applies grants. The market check therefore expects no `wl_market` grants for any login role when quarantined. `_checked_roles(conn, tuple(roles.values()))` (`ingestion_restore.py:742`) takes four roles under the `_checked_roles` change above.

Rollback: `0009` has no downgrade. Before `migrate-market`, the operator takes `backup-ingestion`; to go back, restore that `0008` backup into a new empty database. Market rows written after the backup are lost, which is harmless (they are refetched). A failure inside `migrate_market` rolls back the single operator transaction and leaves `0008` intact (fault-point tests). Reverting the code needs that restore too.

### Part B: calculator, held listings and the split rule

`projection/held.py`:

```python
@dataclass(frozen=True, slots=True)
class HeldListings:
    securities: frozenset[Listing]               # valid listings of SECURITY positions
    unlisted: tuple[tuple[str | None, str | None], ...]   # (mic, ticker) that do not form a Listing, sorted
    btc: bool                                    # the calculator will ask for crypto_quotes['BTC']

def held_listings(state: AcceptedState) -> HeldListings: ...
def observed_before(time: dict, instant: datetime) -> bool: ...
```

- `held_listings` walks `state.holdings` exactly as `_calculate` does: skip heads of `funding` accounts, skip `CRYPTO` positions in `crypto`-role accounts, take `SECURITY` positions without `unsupported_reasons`, and call `Listing.of(instrument.mic, instrument.ticker)`. `btc` is true when any eligible holdings position or any `counted_activities(state)` item is Bitcoin-equivalent.
- `observed_before(time, instant)` says whether a holding's source time is before `instant` (UTC):
  - `instant` tag: parse the token with `datetime.fromisoformat`; it must be offset-aware. Result: `parsed < instant`.
  - `date_only` tag: the date `D` counts as after only when `D > instant.astimezone(UTC).date()`; otherwise before.
  - `legacy_datetime`, any other tag or an unparsable token: before (conservative).

`projection/model.py`: `ValuationInputs` gains `split_flags: Mapping[Listing, datetime] = field(default_factory=dict)` as its last field. In `calculation_id`, add `'split_flags': [{'key': l.key(), 'after_as_of': t.isoformat()} for l, t in sorted(...)]` to `canonical` only when the mapping is non-empty, so every existing calculation ID is unchanged.

`projection/positions.py`, SECURITY branch, after the `Listing.of` lookup and before the quote is used:

```python
flag = inputs.split_flags.get(listing) if listing is not None else None
if flag is not None and observed_before(fact.observed_at, flag):
    gap('corporate_action_unresolved', account.id, instrument.id)   # value stays None
elif quote is not None: ...            # unchanged
elif fact.market_value is not None: ... # unchanged
```

The imported market value is not used either: the quantity predates the jump, so the holding "needs a newer import". The existing `corporate_actions` check stays first.

`market/splits.py`:

```python
TOLERANCE = Decimal("0.03")
FACTORS = range(2, 11)          # 2-for-1 to 10-for-1, forward and reverse

def split_factor(previous: Decimal, new: Decimal) -> Decimal | None:
    """previous/new when it is within 3% of n or 1/n for an n in FACTORS, else None."""

def previous_close(rows, new_as_of, zone) -> tuple[Decimal, datetime] | None:
    """The newest stored quote whose as_of falls on an earlier local date (exchange zone; UTC for an unknown exchange)."""
```

- Forward: `abs(f / n - 1) <= TOLERANCE`. Reverse: `abs((1 / f) / n - 1) <= TOLERANCE`. Compute under `projection.positions.ARITHMETIC`.
- The refresh process checks each new security quote against `previous_close` and adds a flag item to `finish_round_v1` with `factor` = `f` as a plain decimal string (`format(f.normalize(), 'f')`, at most 24 fractional digits after quantizing with `ROUND_HALF_EVEN`). Later quotes of the same day may add flag rows for the same jump; they stay as evidence and the reader groups them (round 4, A).
- Crypto is never checked.

### Part C: the refresh process

`market/refresh_config.py`:

```python
@dataclass(frozen=True, slots=True)
class RefreshSettings:
    btc: bool = True
    btc_interval_seconds: int = 300           # 60..86400
    securities_interval_seconds: int = 900    # floor(provider)..86400
    manual_min_seconds: int = 60              # 30..3600
    idle_after_seconds: int = 86400           # 3600..604800
    idle_interval_seconds: int = 86400        # 3600..604800
    max_listings: int = 500                   # 1..5000
    lease_seconds: int = 60                   # 30..300 (round 4, D); SQL accepts 15..300
    poll_seconds: int = 2                     # 1..30
    @classmethod
    def from_file(cls, path, *, delay_class) -> "RefreshSettings": ...
```

- Same reading rules as `MarketSettings.from_file`: at most 4096 bytes, JSON object, unknown keys refused, `int` and `bool` exactly.
- `FLOORS = {REAL_TIME: 60, DELAYED: 900, END_OF_DAY: 86400}`. An explicit `securities_interval_seconds` below `FLOORS[delay_class]` raises `ValueError`; the default is raised to the floor. `btc_interval_seconds` is checked against `FLOORS[REAL_TIME]`.
- With `provider: none`, securities are never fetched and their checks record `no_provider`.

`market/sessions.py`:

| MIC | Zone | Session |
|---|---|---|
| `XTSE`, `XTSX` | `America/Toronto` | Mon to Fri 09:30 to 16:00 |
| `XNYS`, `XNAS`, `ARCX`, `BATS`, `XASE` | `America/New_York` | Mon to Fri 09:30 to 16:00 |

- These are the exchanges the built-in sources and the Yahoo adapter's `SUFFIXES` produce. Holidays are not modelled: on a holiday the listing is fetched on the interval and the provider returns the last close.
- `due(listing, last_checked, now, settings, idle) -> bool`:
  - Never checked: due.
  - `idle`: due when `now >= last_checked + idle_interval_seconds`, for every listing.
  - Crypto: due when `now >= last_checked + btc_interval_seconds`.
  - Unknown exchange: due when `now >= last_checked + securities_interval_seconds`, at any time.
  - Known exchange while open (`open <= local now < close` on a weekday): due when `now >= last_checked + securities_interval_seconds`.
  - Known exchange outside the session: due once after the last close, when `now >= close + securities_interval_seconds` and `last_checked < close + securities_interval_seconds`; otherwise not due until the next open.
- Compute local times with `zoneinfo`, so DST is handled by the zone.

`market/store.py`, `MarketStore` (connection as the market role; each call is its own short transaction; never an HTTP call inside one): `acquire(holder, settings)`, `release(holder, token)`, `begin(holder, token)`, `finish(holder, token, round, results)`, `needed()`, `last_activity()`, `checks()` (all rows), `recent_quotes(keys)` (for `previous_close`: per key, quotes of the last 10 days by `as_of`).

`market/refresh.py`:

```python
class RefreshRunner:
    def __init__(self, store, quotes: QuoteService, settings: RefreshSettings, *, btc_fetch, holder=None,
                 logger=LOGGER): ...
    def tick(self) -> dict: ...   # one lease check and at most one round; returns counts only
    def run(self, stop: threading.Event) -> None: ...   # tick every poll_seconds until stop; release on exit
```

`tick()`:

1. `acquire(holder, {"manual_min_seconds": ...})`. Not leader: return `{"leader": false}`.
2. `begin(...)`. If it fails with `market_round_running`, return.
3. With `now` from `begin`: `idle = last_activity() is None or now - last_activity() > idle_after_seconds`. `needed()`, sorted, capped at `max_listings`; any listing past the cap gets a `failure` with reason `listing_limit`. A crypto listing with `btc` off gets reason `btc_disabled`.
4. Manual round: every needed listing. Scheduled round: the listings `due(...)` says.
5. Fetch outside any transaction. Securities: `QuoteService.latest(listings)`. Map `fresh` to `quote` (from `result.quote`), and `stale`, `unavailable` and `no_provider` to `failure` with `result.reason`. A `stale` result's in-memory quote is never written. Bitcoin: `btc_quote(...)` from `projection/references.py` with the same `fetch` as `LiveReferences`, mapped to `kind: crypto`, `symbol: BTC`, `currency: USD`, `source: "Coinbase Exchange"`, `delay_class: real_time`, `evidence_sha256` = SHA-256 of the response bytes; any exception becomes `failure` with `provider_error`.
6. Renew the lease (`acquire` again) between provider batches, so a long round keeps it.
7. Split flags (Part B) for each security quote.
8. `finish(...)`. On `market_lease_lost`, log the fixed code and drop the results; never retry them under another token.

- Logging: fixed codes, provider name, listing key and counts only, as MKT-009A does. Never prices, users, URLs or response bodies.
- An empty needed set still completes the round (so a manual request completes).

`refresh-market` command (`web_v2/__main__.py`):

```
python -m kurafolio.web_v2 refresh-market --market-file <private conninfo> --market-config <MarketSettings JSON>
    [--refresh-config <RefreshSettings JSON>] [--once]
```

- `--market-file` is read with `PostgresConfig.from_secret_file`, the same private-file rules as `serve`; any `PG*` environment variable refuses startup, as `Settings` does.
- Startup checks `market_migration.verify_runtime_inventory`-style readiness for the market role: the revision is `0009_market_prices` and the instance is ready; otherwise exit with `schema_unsupported` or `restore_required`.
- `--once` runs one `tick()`, prints the counts as JSON and exits 0, or 3 when not leader. Without it, `run()` until SIGTERM or SIGINT, then release the lease and exit 0.
- Errors print only codes from the existing permitted set plus `market_lease_lost`.

### Part D: the routes

DTOs in `schemas.py` (closed models, as the analysis models are):

```python
MarketReason = Annotated[str, Field(pattern=r'^[a-z][a-z0-9_]{0,47}$')]

class MarketRefreshRequest(Closed):
    pass                                   # the body must be exactly {}

class MarketRefresh(Closed):
    outcome: Literal['queued', 'joined', 'recent', 'unavailable']
    round: Counter | None                  # the manual round that answers this request
    checked_at: Timestamp | None           # when that round was accepted
    running: bool

class MarketListing(Closed):
    key: Text | None                       # None when mic and symbol do not form a listing
    kind: Literal['security', 'crypto']
    mic: Text | None
    symbol: Text | None
    status: Literal['fresh', 'stale', 'unavailable', 'not_checked']
    price: Amount | None                   # the last valid stored price
    as_of: Timestamp | None
    checked_at: Timestamp | None
    reason: MarketReason | None
    needs_newer_import: bool

class MarketStatus(Closed):
    as_of: Timestamp | None                # newest as_of over the user's listings with a price
    last_checked_at: Timestamp | None      # newest checked_at over the user's listings
    running: bool
    refresh_available: bool                # a live lease with published settings
    completed_round: Counter
    listings: list[MarketListing]          # sorted by key, then mic and symbol
```

- `status` and `reason`:
  - `fresh`: `checks.status='fresh'`, `reason` null.
  - `stale`: a stored price and `checks.status` `stale`, `reason` from `checks`.
  - `unavailable`: no stored price and a check; `reason` from `checks`.
  - `not_checked`: no check row yet; `reason` is `not_checked`.
  - A holding in `held.unlisted` appears with `key` null, its own `mic` and `symbol`, `status` `unavailable` and `reason` `listing_unsupported`.
- `needs_newer_import` is true when a split flag on the key applies to one of the user's holdings of that listing (`observed_before`). The listing then also has `reason` `corporate_action_unresolved` when its status is `fresh`.
- Timestamps use `analysis._timestamp`. Prices use `Amount` with the exact stored token.

`web_v2/market.py`:

```python
class MarketService:
    def __init__(self, database_of, reader: MarketReader): ...
    def status(self, principal) -> dict: ...
    def refresh(self, principal) -> tuple[int, dict]: ...   # (202 or 200, MarketRefresh)

def install_routes(app, service_of, errors) -> None: ...
```

- `status`: one read-only REPEATABLE READ transaction through `RequestDatabase`, as `AnalysisService._read` does: `read_accepted_state`, `held_listings`, then `MarketReader.status(connection, held, state)` and the runner row. Map errors exactly as `AnalysisService.read` does.
- `refresh`: a short read-write transaction calling `SELECT wl_market.request_refresh_v1()` only. HTTP 202 for `queued` and `joined`, 200 for `recent` and `unavailable`. It does not read the user's holdings.
- `MarketReader.read(connection, held) -> StoredPrices` (used by Part E) and `MarketReader.status(...)`: `SELECT DISTINCT ON (listing_key) ... ORDER BY listing_key, as_of DESC WHERE listing_key = ANY(:keys)` for the latest stored quote; `checks` and `split_flags` (the first `after_as_of` of the newest jump per key, round 4, A) for the same keys. Build `Quote` from rows with `Decimal(price_token)`; BTC as `CryptoQuote('BTC', price, 'USD', as_of, source)`.

`web_v2/api.py`:

- `MARKET_ROUTES = {'/api/v2/market/refresh': ('POST',), '/api/v2/market/status': ('GET',)}`, looked up only when `schema_profile == 'ingestion'`, after the analysis lookup. Other profiles keep 404 without calling `Auth`.
- Both take no query parameters (422 `invalid_input`). The POST keeps the existing origin, CSRF, media-type and JSON-object checks; the route model refuses any key (422). No `admit` call, as for analysis.
- `create_app`: `app.state.market = MarketService(lambda: auth.financial, MarketReader())`, and `AnalysisService(..., market=MarketReader())`.

Contract file: `scripts/export_web_v2_market_schema.py` exports only the two market routes, the way the analysis export does, to `tests/fixtures/web_v2/market-openapi.json`. A test compares the live app's market paths with it.

### Part E: analysis wiring

`AnalysisService.__init__(self, database_of, references, *, market=None, cache_entries=64)`. With `market=None` nothing changes, so the existing unit tests keep passing without a store.

In `_read`, inside the existing transaction, after `read_accepted_state` and `read_current_entities`:

```python
held = held_listings(state)
stored = self._market.read(unit.connection, held) if self._market is not None else None
```

After the transaction:

```python
if stored is not None and stored.btc is not None:
    snapshot = replace(snapshot, btc=stored.btc)          # design choice 6
inputs = snapshot.inputs(currency)
if stored is not None:
    inputs = replace(inputs, security_quotes=stored.securities, split_flags=stored.splits)
```

- Pass the replaced `snapshot` to `build_document`, so `references.btc` shows the price used.
- `stored.securities` and `stored.splits` hold only keys in `held.securities` (design choice 4).
- The cache key already contains `calculation_id`, so a new price gives a new entry and a failed fetch (same price) reuses the old one.

### Part F: docs, CI and compose

- `docs/market-data.md`, new section "Scheduled and on-demand refresh (V2)" (AC-10):
  - The command with every flag, and that it runs as its own process with its own role.
  - Provisioning the market login role (same attributes the other roles need: LOGIN, no superuser, no BYPASSRLS, no membership) and `operator migrate-market` after a `backup-ingestion`.
  - A table of every `RefreshSettings` key with its default and bounds, the four owner-approved defaults named as such, and the licensed-delay floors.
  - Exchange sessions, the idle rule, stale behaviour, the split rule and its tolerance, the two routes, and what is out of scope (FX, history).
- `docs/web-v2-analysis.md`: stored prices take precedence; fallback to the import value with its date and to request-time Bitcoin; the split gap.
- `docs/postgres-foundation.md`: role and policy matrix rows for `wl_market` and the market role.
- `docs/capability-status.md`: the market row names the store and the refresh process.
- `docs/web-frontend.md`: the `openapi-typescript` command for `market-schema.d.ts`.
- `.github/workflows/ci.yml`: add the new default-suite modules; add the PostgreSQL modules to the ingestion job with `--expect-skipped 0`, and raise the default job's `--expect-skipped` by the number of new gated methods, as IMP-007U's plan does.
- Compose: if OPS-021's V2 compose file is on `main` at claim time, add a `market` service (same image and hardening as its worker, command `refresh-market`, the market secret file mounted read-only, no published port) and its first-run lines. If it is not, change no compose file; say in the Handoff and the PR that OPS-021, or a follow-up ticket, adds the service. Stop and ask if the file exists but a third service would change its tested contract.
  - Plan amendment (round 3), Decisions needed item 6: the "at claim time" rule stands. OPS-021's `compose.v2.yaml` and `scripts/v2_mvp.py` arrived only through the later merge of `origin/main` `6f3a3a8`, so this ticket changes no OPS-021 file (`compose.v2.yaml`, `scripts/v2_mvp.py`, `tests/test_v2_mvp_script.py`, `tests/test_web_v2_deploy_docker.py` or their docs) and adds no `market` service. A separate OPS follow-up ticket (ID to be filed on its own planning branch) moves the one-command deployment to `0008_bounded_validators` and `0009_market_prices`, provisions and passes the market role and adds the `refresh-market` service. The PR body states, under its risks or limitations, that until that follow-up merges the one-command V2 deployment cannot activate ingestion. That is already true on `origin/main`: `ingestion_activation.INVENTORIES` accepts only `0008_bounded_validators` while `scripts/v2_mvp.py` pins `REVISION = "0007_account_closures"`.

### Part G: toolbar wiring (Decisions needed item 3 (a))

- `frontend/src/v2/market.ts`:

```ts
export const marketStatusKey = (userId: string) => ["v2", userId, "market", "status"] as const;
export function readMarketStatus(signal?: AbortSignal): Promise<MarketStatus>;   // GET /market/status
export function requestMarketRefresh(): Promise<MarketRefresh>;                   // POST /market/refresh with {}
```

  Use the existing V2 transport in `frontend/src/v2/api.ts` (CSRF and 401 handling).
- `analysis-toolbar-model.ts`: `ToolbarInput` gains the optional `marketAsOf?: string | null` and `marketChecked?: string | null`, so `analysis-page.tsx` (Crypto, Home, Total) is unchanged. `asOf = marketAsOf ?? newestSourceTime(sourceTimes)`; `lastChecked = marketChecked ?? valuationTime`. The `ToolbarState` kinds do not change.
- `investments.tsx`:
  - A status query with `marketStatusKey`, `staleTime: 60_000`, `retry: false`. Its failure never blocks the page.
  - `onRefresh`: if the status query failed or `refresh_available` is false, call `analysis.refetch()` only (today's behaviour). Otherwise call `requestMarketRefresh()`:
    - `recent` or `unavailable`: refetch analysis and status.
    - `queued` or `joined`: show `updating`; poll status every 2 s for at most 60 s until `completed_round >= round`, then refetch analysis and status.
    - A failed request, a failed poll or the 60-second limit: the `stale` state with Retry, previous values kept.
  - Refresh never calls an import route.
- No new catalog keys: the toolbar's existing "Updating…", "Prices and rates checked" and failure texts cover these states. Stop and ask if a new string is needed (it would need `frontend-i18n`).
- Generate `market-schema.d.ts` from the fixture with the documented command and exclude it from `format:check`.
- If the visible toolbar changes, refresh `assets/readme/web-v2-investments.png` with synthetic data (AGENTS.md).

### Interfaces summary

```python
# persistence/market_migration.py
EXPECTED_STRUCTURE_SHA256_0009: str; EXPECTED_RESTORED_STRUCTURE_SHA256_0009: str
EXPECTED_MARKET_STRUCTURE_SHA256: str; EXPECTED_RESTORED_MARKET_STRUCTURE_SHA256: str
def grants(conn, runtime_role, gateway_role, worker_role, market_role) -> None: ...
def verify_inventory(conn, *, runtime_role, gateway_role, worker_role, market_role, quarantined=False) -> dict: ...
def verify_runtime_inventory(conn, *, runtime_role, gateway_role, worker_role, market_role) -> dict: ...
def migrate_market(database, runtime_role, gateway_role, worker_role, market_role, key_digest, catalog, *, fault=None) -> dict: ...
# projection/held.py
def held_listings(state) -> HeldListings: ...
def observed_before(time: dict, instant: datetime) -> bool: ...
# projection/references.py
def btc_quote(fetch, now: datetime, timeout: float) -> tuple[CryptoQuote, bytes]: ...
# market/splits.py
def split_factor(previous: Decimal, new: Decimal) -> Decimal | None: ...
def newest_jump_start(rows) -> datetime | None: ...   # round 4, A
# market/store.py
class MarketReader:
    def read(self, connection, held: HeldListings) -> StoredPrices: ...
    def status(self, connection, held: HeldListings, state) -> dict: ...
@dataclass(frozen=True, slots=True)
class StoredPrices:
    securities: Mapping[Listing, Quote]; btc: CryptoQuote | None; splits: Mapping[Listing, datetime]
```

### Tests and expected values

Every test is offline: patch socket connect and DNS as the MKT-009A tests do, and fail if a connection opens. Use the fake provider and a fake `fetch` for Bitcoin, generated UUIDs and synthetic data only. Compare money as `Decimal`; the API keeps full precision, so compare decimal strings with `Decimal(...)` equality, as ANL-012A's literal-keyed rule does.

PostgreSQL fixture M, used by every PostgreSQL case unless a row says otherwise: a synthetic instance migrated `migrate_ingestion` → `migrate_invite_status` → `migrate_preferences` → `migrate_account_closures` → `migrate_bounded_validators` → `migrate_market`, with a market login role created by the test setup the way the worker role is. Users are registered and holdings accepted through the real gateway and worker path with `KURAFOLIO_INGESTION_TEST=1`, as `tests/test_web_v2_analysis_postgres.py` does. FX for every analysis case is `FixedReferences` with 1 USD = 1.4 CAD = 32 TWD and no request-time Bitcoin.

| AC | File | Case | Expected |
|---|---|---|---|
| 01 | `tests/test_market_postgres.py` | M; user U holds 100 `XTSE:VEQT` and 10 `ARCX:VTI`; `FakeQuoteProvider()`; one `tick()` | `wl_market.quotes` has exactly two rows: `XTSE:VEQT` 41.27 CAD and `ARCX:VTI` 287.15 USD, each `as_of` 2026-11-06T20:45:00Z, `fetched_at` 2026-11-06T21:00:00Z, `source` "Synthetic fake", `delay_class` `delayed`, `round` 1. Two `checks` rows `fresh`. No column holds U's IDs. |
| 02 | `tests/test_market_postgres.py` | M; users U and V each hold `ARCX:VTI`; one `tick()` | `ARCX:VTI` appears in exactly one tuple of `provider.latest_calls`, once. One quote row. |
| 03 | `tests/test_web_v2_market_postgres.py` | M; G07: U holds 10 `XNYS:AAA` (USD), the CAD 800 asset of ANL-012A's G07 fixture, and G05 BTC purchases 0.010 + 0.020; store has AAA USD 100 and BTC USD 60000; `GET /api/v2/analysis/crypto` and `/total` in CAD, USD, TWD; then a round stores BTC USD 61000 at a later `as_of`; read again | Before: crypto CAD 2520, USD 1800, TWD 57600; total CAD 4720. After: crypto CAD 2562, USD 1830, TWD 58560; total CAD 4762 (+42). Quantity `0.030` and `fact_generation` equal; `calculation_id` differs; `references.btc.price` USD 61000 with the stored `as_of` and source. |
| 03 | `tests/test_web_v2_analysis.py` (no DB) | Stub reader returns a new price for a listing U does not hold | U's `calculation_id` and document are unchanged (design choice 4). |
| 04 | `tests/test_market_postgres.py` and `tests/test_web_v2_market_postgres.py` | M; U holds 100 `XTSE:VEQT`; round 1 fresh; round 2 with `provider.fail_with = "provider_error"` | Round 2 stores no quote. `checks` `stale`, reason `provider_error`, `stale_since` = round 2's check time. Securities analysis row value CAD 4127, basis `quote`, `value_as_of` `2026-11-06T20:45:00+00:00`, same `calculation_id` as after round 1. `/market/status` lists `XTSE:VEQT` `stale`, reason `provider_error`, `price` 41.27 CAD, `checked_at` = round 2's time. No zero anywhere. |
| 04 | same | A listing that never had a price fails (`no_data`) | `checks` `unavailable`; status `unavailable`, reason `no_data`, `price` null. |
| 05 | `tests/test_web_v2_market_postgres.py` | M; U holds 100 `XTSE:VEQT` with imported market value CAD 4100.00, date-only `2026-11-05`; store empty | Row value CAD 4100.00, basis `source_reported`, `value_as_of` `2026-11-05`, code `source_reported_value`. |
| 05 | same | G09: G07 with no stored price and no imported value for the CAD 800 asset (make it a SECURITY `XTSE:BBB`), AAA USD 100 and BTC USD 60000 stored | Total CAD: `known_subtotal` 3920, `complete_total` null, `counted_count` 2, `position_count` 3, reasons include `value_unavailable`. No row has value 0. |
| 06 | `tests/test_web_v2_market_postgres.py` | M with a leader that has published `manual_min_seconds: 60` but not ticked; three POSTs | Outcomes `queued`, `joined`, `joined`; the same `round` and `checked_at` in all three; HTTP 202. Then one `tick()`: one upstream round (`len(provider.latest_calls)` grows by the batch count of one round). A fourth POST: `recent`, same `round` and `checked_at`, HTTP 200. After setting the runner's `manual_accepted_at` back by 61 s (operator connection): `queued` with a new, higher `round`. |
| 06 | same | No live lease | `unavailable`, HTTP 200, `round` and `checked_at` null; status `refresh_available` false. |
| 07 | `tests/test_market_postgres.py` | M; two runners with different holders start `tick()` together behind a `threading.Barrier` | Exactly one returns a round; the other `{"leader": false}`. One round of provider calls. |
| 07 | same | Leader A's lease expires (set `lease_expires_at` in the past with the operator connection) between `begin` and `finish`; runner B acquires | A's `finish` fails `market_lease_lost`; no row from A is stored; B's token is A's + 1; a pending manual round is still pending for B. |
| 08 | `tests/test_projection_positions.py` and `tests/test_web_v2_market_postgres.py` | G19: U holds 10 `XNYS:SPLT`, imported value USD 1000.00, date-only `2026-11-05`; stored USD 100 at 2026-11-05T21:00:00Z; a round stores USD 50 at 2026-11-06T21:00:00Z | A split flag with factor `2`. The row has `value` null and gap `corporate_action_unresolved`; securities `complete_total` null and `known_subtotal` leaves it out; no document contains USD 500 for it. Status: `needs_newer_import` true. |
| 08 | same | A newer import: 20 `XNYS:SPLT`, date-only `2026-11-07` | Valued USD 1000 (20 × 50), basis `quote`; `needs_newer_import` false. |
| 08 | `tests/test_market_refresh.py` | `split_factor` | 100→50: `2`; 100→51: flagged (1.9608…); 100→33.5: flagged (n = 3); 100→1000: flagged (reverse 10); 100→48: None (4.2% off); 100→60: None. |
| 08 | `tests/test_market_refresh.py` | `observed_before` with flag 2026-11-06T21:00:00Z | instant `2026-11-06T20:00:00-05:00` (01:00Z next day): false; instant `2026-11-06T15:00:00-05:00`: true; date-only `2026-11-06`: true; date-only `2026-11-07`: false; legacy: true. |
| 09 | `tests/test_web_v2_market_postgres.py` | M; U holds `XTSE:VEQT`, V holds `ARCX:VTI`; both priced | U's status lists only `XTSE:VEQT`; V's only `ARCX:VTI`. A price change on VTI leaves U's `calculation_id` unchanged. |
| 10 | `tests/test_market_docs.py` (new, no DB) | Read `docs/market-data.md` | It names `refresh-market`, `--market-file`, `--market-config`, `--refresh-config`, `--once`, `migrate-market`, and every `RefreshSettings` field with its default from the dataclass. |

More cases, each naming the AC it supports where one applies:

- Migration (`tests/test_market_postgres.py`): `0008` → `0009` returns `{"schema_revision": "0009_market_prices", "functions": 71, "ready": <stored flag>}`; a second run only verifies; `verify_inventory` and `verify_runtime_inventory` pass; each fault point leaves `0008` intact and verifiable. `GRANT INSERT ON wl_market.quotes TO <runtime>`, `GRANT SELECT ON wl_market.quotes TO <worker>`, `GRANT USAGE ON SCHEMA wl_ingestion TO <market>` each make both checks raise `migration_target_invalid`.
- RLS and privileges: the runtime role cannot INSERT, UPDATE or DELETE any `wl_market` row or call a market-role function; the market role cannot read `wl_ingestion`, `wl_identity` or `wl_pg` tables; gateway and worker cannot read `wl_market`.
- `needed_listings_v1` parity: three portfolios (one with a funding account holding a SECURITY, one with a partial scope, one with an unlisted ticker); the security part equals the union of `held_listings(read_accepted_state(...)).securities` over the three; BTC present when a portfolio has a Bitcoin instrument.
- `last_activity_v1`: none → null; an anonymous and a revoked session are ignored.
- Backup and restore of an `0009` instance with quotes: the manifest has `PROFILE_0009` and row evidence for the four `wl_market` tables; the restore verifies with `market_migration.verify_inventory(quarantined=True)`; an `0008` manifest still validates unchanged.
- Sessions (`tests/test_market_refresh.py`): `XNYS` at 2026-10-30T13:31Z open (EDT); at 2026-11-02T14:00Z closed and at 14:31Z open (EST); Saturday 2026-10-31 closed; after the 2026-11-02 close (21:00Z) a listing last checked at 20:50Z is due at 21:15Z and not again until the next open; `XTSE` follows `America/Toronto`; an unknown MIC is due every interval at 03:00Z. Idle: last activity 25 h ago gives one check per 24 h.
- Settings: defaults; `securities_interval_seconds: 600` with a `delayed` provider refused; the default raised to 86400 for `end_of_day`; unknown key refused; `manual_min_seconds: 10` refused.
- `btc_quote` gives the same `CryptoQuote` as `LiveReferences._btc` did for a recorded synthetic response (existing references tests still pass).
- `calculation_id` is unchanged for every existing projection and analysis test (empty `split_flags`).
- HTTP contract (`tests/test_web_v2_market.py`, no DB, in the style of `tests/test_web_v2_api.py`): 404 on `identity` and `sources` profiles; 405 with `Allow`; a query parameter 422; POST without origin 403, without CSRF 403, wrong media type 415, body `{"x":1}` 422; no session 401; response bodies validate against the DTOs; the market OpenAPI equals the fixture.
- Revision pins: the list in "Plan amendment (round 1)".

### Do not touch

- The `0004` to `0008` revision modules, their `EXPECTED_*` digests and their rendered text (except through the `0009` re-render).
- `MarketSettings`, `QuoteService` and the provider contract (`market/contract.py`, `config.py`, `service.py`, `unofficial_yahoo.py`).
- The analysis contract, `contract_version` and `tests/fixtures/web_v2/analysis-openapi.json`; the error-code enum.
- FX sources, the currency list (MKT-009C), history and the daily curve (MKT-009D), the import worker and its hand-off.
- `LiveReferences` behaviour, other than moving the Bitcoin body into `btc_quote`.
- Any real instance: never run `refresh-market` or `migrate-market` against one.

### Stop and ask if

- `spec` reports `CHANGED`, or `0007_account_closures` is not on `main` at claim time (Decisions needed item 1), or `0008_bounded_validators` is not the Alembic head on `main`.
- The `0008` guard text does not give exactly `validator_schema.GUARDED` (31) unique definitions with one literal each, or IMP-007Q or another ticket has changed a `0004` renderer since `cd785aa` in a way that moves the guarded text (re-render and re-freeze only if the count check still passes).
- `verify_functions`, `verify_grants` or the restore path cannot take the market role or the `wl_market` namespace through a keyword that defaults to today's behaviour.
- Part G needs a new catalog string, or ANL-012B's merged toolbar differs from its plan (`ToolbarInput`, `ToolbarState`, `onRefresh`).
- Any change would add an error code or touch the analysis contract fixture.
- The OPS-021 compose file exists but cannot take a third service without changing its tested contract.

### Verify

- `PYTHONPATH=src .venv/bin/python -m unittest tests.test_market_refresh tests.test_market_docs tests.test_web_v2_market tests.test_projection_positions tests.test_web_v2_analysis -v`
- `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_market_*.py' -v`
- `KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src .venv/bin/python -m unittest tests.test_market_postgres tests.test_web_v2_market_postgres tests.test_postgres_migration tests.test_account_closures_postgres tests.test_bounded_validators_postgres tests.test_postgres_ingestion_activation -v` on an isolated environment (`scripts/postgres.py test-environment --output work/pg-tests-<isolation_id>`).
- `npm --prefix frontend test`, `npm --prefix frontend run check:source`, `npm --prefix frontend run test:e2e` with `KURAFOLIO_E2E_PORT` from the claim.
- The full suite, `scripts/check_language.py`, `scripts/check_publication.py --worktree`, `scripts/check_pr_image.py`.

## Plan

- [x] Owner Gate A, including the defaults table.
- [x] Owner answers Decisions needed items 1 to 3 (2026-12-04, option (a) of each).
- [ ] This Build plan merges.
- [x] Plan amendment (round 1): revision `0009_market_prices` after `0008_bounded_validators`; activation and restore wiring.
- [x] Part A: revision `0009_market_prices`, `wl_market`, the market role, `migrate-market`, restore profile; migration, grant and RLS tests.
- [x] Part B: `held_listings`, `observed_before`, split detection and the calculator rule; AC-08 unit cases.
- [x] Part C: settings, exchange sessions, `MarketStore`, `RefreshRunner` and `refresh-market`; AC-01, 02, 04 and 07.
- [x] Part D: the two routes, DTOs and market contract file; AC-06 and 09.
- [x] Part E: analysis wiring; AC-03, 05 and 08 end to end.
- [x] Part F: operator documentation, CI and the compose service if OPS-021 is merged; AC-10.
- [x] Part G: toolbar wiring.
- [x] Plan amendment (round 2): review repairs F1 to F3, m1 to m3, T1, T2 and nits; owner decisions O1 and O2 (Decisions needed item 5).
- [x] Plan amendment (round 3): OPS-021 deployment files stay untouched; a separate OPS follow-up ticket updates them (Decisions needed item 6).
- [ ] Review repairs of round 2 built and tested.
- [x] Plan amendment (round 4): review findings A to F at `550304f`; owner decisions A and D (Decisions needed item 7).
- [ ] Review repairs of round 4 built and tested.
- [ ] Independent review before the owner's review.

## Decisions needed

1. **Migration order and resources.** IMP-007T's merged Build plan reserves `0007_account_closures`, and every revision re-renders the guarded `wl_identity` and `wl_ingestion` functions (Context, "Planning check of 2026-12-03"). This ticket's revision therefore must follow `0007` and rewrites inherited function text. It also changes the calculator's inputs and how it values a holding (`projection/model.py`, `projection/positions.py`), which ANL-008 and ANL-112 cover with `calculation-contract` and `projection-policy`, and it edits `Boundary`, `create_app`, `Settings` and `auth.py` in `web_v2`, which ANL-012A and IMP-007U cover with `identity-api`. Its `resources` hold only `market-contract` and `postgres-schema`.
   - (a) Add IMP-007T to `depends_on`, and add `migration-order`, `ingestion-schema-sql`, `calculation-contract`, `projection-policy` and `identity-api` to `resources`. The revision is `0008_market_prices`. MKT-009B then builds after IMP-007T and never at the same time as IMP-007Q, IMP-007U, ETF-010B, MKT-009D or ANL-112.
   - (b) Keep the front matter. Whichever of IMP-007T and MKT-009B builds first takes `0007`, and the other ticket's Build plan is rewritten. Two frontier tickets could then build against the same guarded functions at once.
   - Recommendation: (a). The plan is written for it.
   - **Resolved 2026-12-04: (a).** Relayed by the coordinating session, the owner was asked "MKT-009B: IMP-007T already reserves migration 0007, and both tickets change the same guarded SQL functions. How should the two be ordered?" and answered "(a) After IMP-007T (Recommended)", with the shown description "MKT-009B depends on IMP-007T, takes 0008_market_prices, and adds the resources migration-order, ingestion-schema-sql, calculation-contract, projection-policy and identity-api. It then never builds at the same time as IMP-007Q, IMP-007U, ETF-010B, MKT-009D or ANL-112."
2. **How the refresh process learns which listings users hold.** Positions exist only as the Python reader's walk over tenant-scoped tables under row-level security; no table lists the instruments users hold (Context).
   - (a) An operator-owned SQL function, `wl_market.needed_listings_v1()`, ports the reader's holdings walk and returns only distinct listing identities across all portfolios. The refresh role can call it and sees no tenant, account or quantity data. Cost: the walk exists twice (Python and SQL); a parity test against the Python reader guards against drift.
   - (b) The refresh process runs the Python reader for every portfolio. Exact reuse, but the process that makes outbound HTTP calls to market providers also holds a credential that reads every user's financial rows.
   - (c) The API records the listings a user holds each time it reads their positions (analysis, status, refresh), with a last-seen time and an expiry. No cross-tenant read and no duplicated walk, but a new import is not refreshed until its owner opens a page, and AC-01's "when the refresh process runs once" then needs a page read first.
   - Recommendation: (a). It meets AC-01 as written and keeps the refresh role away from financial data. The plan is written for it.
   - **Resolved 2026-12-04: (a).** Relayed by the coordinating session, the owner was asked "MKT-009B: how should the refresh process find out which listings users hold?" and answered "(a) SQL function (Recommended)", with the shown description "A new database function returns only the distinct listings held across all portfolios, so the refresh role never sees tenant, account or quantity data. The holdings logic then exists in both Python and SQL, with a test that keeps them in step."
3. **Wiring the Stock/Bond toolbar to the market routes.** ANL-012B's Decisions needed item 1 was resolved on 2026-12-03 with option (a): Refresh refetches the analysis until MKT-009B lands, and "MKT-009B then wires its `POST /api/v2/market/refresh` and `GET /api/v2/market/status` into the toolbar's `onRefresh` and `ToolbarState`, as part of the page change ANL-012B 'already expects'". ANL-012B is `ready` and not built, so the toolbar code is not on `main`.
   - (a) Add ANL-012B to `depends_on` and `frontend-analysis` to `resources`; this ticket wires the toolbar in Part G.
   - (b) Build only the backend here and file a small follow-up ticket for the toolbar wiring. Refresh keeps refetching the analysis until that ticket merges.
   - Recommendation: (a). It does what the owner chose for ANL-012B, and ANL-012B, a `standard` ticket with no migration, is likely to merge first anyway. The plan is written for it; under (b) Part G moves to the new ticket.
   - **Resolved 2026-12-04: (a).** Relayed by the coordinating session, the owner was asked "MKT-009B: who connects the Stock/Bond toolbar to the new refresh and status routes?" and answered "(a) This ticket (Recommended)", with the shown description "Add ANL-012B to depends_on and frontend-analysis to resources. This ticket wires up the toolbar (Part G)."

4. **Revision `0008` is taken by the merged `0008_bounded_validators` (plan amendment needed before build).** The Build plan was written from `main` at `b2482eb`, where `0007_account_closures` was the head. `origin/main` now includes `e9b2605` (IMP-115, PR #207, merged 2026-12-20), which adds revision `0008_bounded_validators` after `0007_account_closures` (`validator_schema.py`, `validator_migration.py`, `migrations/versions/0008_bounded_validators.py`). It re-renders the 31 inherited guards to the literal `'0008_bounded_validators'` and replaces `_validate_minimal_v1` and `_validate_plan_v1` with bounded bodies. It also pins the served revision in `context.py`, `projection/accepted.py` `SUPPORTED_REVISIONS`, `ingestion_restore.py` `PROFILE_0008`, `ingestion_activation.py` `INVENTORIES`, `web_v2/auth.py`, `web_v2/operator.py`, `web_v2/__main__.py` and the revision tests. IMP-115 Decisions needed item 8 (a) recorded the rule for this collision: the ticket claimed first takes `0008`, the other becomes `0009` with the first as its predecessor, and its "Stop and ask" sends it back to its planner to renumber before it starts.

   The Build plan names `0008_market_prices` and `0007_account_closures` throughout: `market_schema.REVISION`/`PREDECESSOR`, `migrations/versions/0008_market_prices.py`, `EXPECTED_*_0008`, `PROFILE_0008`, the context/`SUPPORTED_REVISIONS` revision, the guard re-render base, `auth.py`, the operator/restore paths, docs and the test expected values. Alembic has one head, so the market revision cannot be `0008` after `0007`.

   The merged code also adds two wiring points the plan does not name, because IMP-007S merged after `b2482eb`:
   - `ingestion_activation.py` has `INVENTORIES = {validator_schema.REVISION: validator_migration.verify_inventory}` and `activate-ingestion` takes only `--worker-role`; the served revision is now pinned there and `activate_ingestion` calls the inventory with `(runtime_role, gateway_role, worker_role)`. The new revision must be accepted there too, and `market_migration.verify_inventory` needs the market role; the plan's `--market-role` list (`migrate-market`, `backup-ingestion`, `restore-ingestion`, `serve`) does not include `activate-ingestion`.
   - `ingestion_restore.py` now has `PROFILE_0008` for bounded validators and `relations()` adds `wl_ingestion.account_closures` for `0007` and `0008`; the plan's `PROFILE_0008` name and `_inventory`/`relations` text would collide.

   Proposed amendment (precedent: IMP-115 Decisions needed item 8 (a) and IMP-117 item 3 (a), "the next one after whatever has merged"):
   - Use revision `0009_market_prices` with `PREDECESSOR = validator_schema.REVISION` (`0008_bounded_validators`) and `migrations/versions/0009_market_prices.py` with `down_revision = "0008_bounded_validators"`.
   - Build the inherited guard text from `validator_schema.guard_replacements()` followed by `validator_schema.function_ddl()` (turning `CREATE FUNCTION` into `CREATE OR REPLACE FUNCTION`, last definition per name, 31 distinct definitions), then replace `'0008_bounded_validators'` with `'0009_market_prices'` with the count checks; keep the 38 guarded total including the seven market functions.
   - Rename the market constants, digests and restore profile to `0009` (`EXPECTED_STRUCTURE_SHA256_0009`, `PROFILE_0009`, `PROFILES` keeps `PROFILE_0008`), and include bounded validators' replaced functions, `preferences._EXTRA_GATEWAY` and the `wl_ingestion.account_closures` read in the 0009 `_verify_installed` checks.
   - `relations("0009_market_prices")` keeps `wl_ingestion.account_closures` and adds the four `wl_market` tables; context and `SUPPORTED_REVISIONS` name `0009_market_prices`; `web_v2/auth.py` uses `market_migration.verify_runtime_inventory`; revision tests, `tests/fixtures/ingestion/oracle.json` `sql-inventory.revisions` and CI pins/counts move to the 0009 revision.
   - Update `ingestion_activation.py` for 0009 and specify how `activate-ingestion` obtains and verifies the market role (`--market-role` added to `activate-ingestion`, or the inventory called with the market role another documented way), keeping `0008` activation behaviour unchanged.
   - Update Parts A to G, Interfaces summary, Tests and expected values, docs and Verify where they name `0008_market_prices`/`0007` as the market revision or predecessor.

   Please amend the Build plan (round 1) for `0009_market_prices` after `0008_bounded_validators` and the `activate-ingestion`/restore-profile details; the gated sections are unchanged and `spec` still reports `MATCHES` sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9.

   **Resolved 2026-12-21 (Plan amendment round 1).** Revision `0009_market_prices` after `0008_bounded_validators`, with the guard re-render, digests, inventory, migrate, restore, activation (`--market-role` on `activate-ingestion`), test pins and the optional Part G toolbar fields as in Build plan "Plan amendment (round 1)". Basis: precedent: origin/main tickets/IMP-115.md lines 483 and 490; validator_schema.py 5-6 and 17-27; validator_migration.py 6-7, 15-79 and 121-168; ingestion_activation.py 17, 46 and 53; __main__.py 43-44; ingestion_restore.py 47-72 and 742; ingestion_migration.py 183 and 370-371; analysis-page.tsx 87; tickets/MKT-009B.md lines 82 and 319; accepted by the orchestrator.

5. **Review of `81f286e`: two owner questions and the review repairs (plan amendment round 2).** Independent QA, PM and Architect reviews found three majors (F1 round liveness, F2 tick cost, F3 rate-limit starvation and lease renewal), minors m1 to m3, test gaps T1 and T2 and five nits (Context, "Review findings at `81f286e`"). Two questions were product behaviour and went to the owner.

   **Resolved 2026-12-21 (Plan amendment round 2).** Details in Build plan "Plan amendment (round 2)".
   - O1, stored Bitcoin age. Owner: "Add a cutoff at 2× interval (Recommended)" (the owner's selection, given in Traditional Chinese, was the recommended option), with the shown description: stored BTC older than 2 × `btc_interval_seconds` (default 10 minutes) falls back to the request-time fetch, the same as when no refresh process exists; this also covers `btc` turned off. Basis: owner. When the request-time fetch has no price, the older stored price is still used with its own time, because the Requirements keep the last valid price and never use zero (Requirements, "Expected behaviour").
   - O2, Stock/Bond toolbar times. Owner: "Exclude crypto (Recommended)", with the shown description: the Stock/Bond page's as-of and last-checked times use security listings only; no new wording. Basis: owner.
   - F1: `begin_round_v1` closes the same leader's dead round. Basis: precedent: origin/main tickets/MKT-009B.md line 264 (`acquire_lease_v1` abandons a dead leader's round and keeps a pending manual round), extended to the same holder and token.
   - F2: no round without a due listing or pending manual request; cached needed set; plans decoded once; `run()` survives database errors. Basis: precedent: origin/main tickets/MKT-009B.md line 291 (skip what fails to resolve, never fail the call) and line 442 (an empty needed set still completes a manual round); Requirements "fetches each needed listing once per interval".
   - F3: oldest first within the limiter budget, `rate_limited` is not a check, lease renewed per batch. Basis: precedent: origin/main src/kurafolio/market/service.py line 172 ("nothing is cached, so the next request retries") and tickets/MKT-009B.md line 437 (renew between provider batches).
   - m1: precedent: origin/main tickets/MKT-009B.md line 291 (emit only values matching the `Listing` patterns) and the parity oracle. m2: precedent: origin/main src/kurafolio/persistence/ingestion_migration.py line 68 (`_checked_roles`) and Implementation notes "writable only by the refresh process role". m3: precedent: origin/main src/kurafolio/market/contract.py line 202 (`unexpected_shape`) and tickets/MKT-009B.md line 291.
   - T1 and T2: precedent: origin/main tickets/MKT-009B.md lines 634 and 646 (the planned cases). Nits: precedent: round 1 text (digest aliases, `validator_migration.py` lines 6-7 on origin/main), the `quotes` CHECK style (Part A) and the `MarketRefresh.checked_at` meaning on origin/main tickets/MKT-009B.md line 469.
   - Gated sections unchanged; no answer adds an error code or changes the analysis or market contract files.

6. **OPS-021 V2 deployment path cannot start after merging `origin/main` `6f3a3a8`.** `compose.v2.yaml` and `scripts/v2_mvp.py` arrived from `origin/main`; Build plan Part F line 665 said to change no compose file because OPS-021 was not on `main` at claim time, and no OPS-021 file has been changed here. The merged deployment cannot start the served `0009_market_prices` ingestion profile: `scripts/v2_mvp.py` pins `REVISION = "0007_account_closures"` and its `INGESTION_CHAIN` ends at `0007_account_closures` (no `0008_bounded_validators` or `0009_market_prices` step); `operator activate-ingestion` requires `--market-role`, but `v2_mvp.py` invokes it without that flag; `compose.v2.yaml`'s `api` service runs `serve --schema-profile=ingestion` without `--market-role`, which `Settings` now requires and `Auth.ready` verifies with `verify_runtime_inventory`; and `ingestion_activation.INVENTORIES` now accepts only `0009_market_prices`. A real OPS-021 deployment therefore fails at `start` with argparse exit 2 for missing `--market-role` on `activate-ingestion`, and even with the flag would reject the `0007` database with `schema_unsupported`; `compose.v2.yaml` API startup also lacks `market_role`. The offline `tests/test_v2_mvp_script.py` tests mock `Project.web`/`migrate_step`, and opt-in `tests/test_web_v2_deploy_docker.py` is skipped locally, so they pass without proving the merged path can start. Question: should the builder be authorized to update the merged OPS-021 deployment files (`compose.v2.yaml`, `scripts/v2_mvp.py`, and related bootstrap/operator wiring if needed) to provision and pass the market role, migrate through `0008_bounded_validators` and `0009_market_prices`, pin `REVISION = "0009_market_prices"`, and add the `refresh-market` service, or should OPS-021 handle this in a separate/owner-directed change?

   **Resolved 2026-12-23 (Plan amendment round 3).** Owner: "Open a follow-up ticket (Recommended)" (English rendering of the owner's selected option, translated), with the shown description: MKT-009B does not change OPS-021 files and merges per its Build plan; a separate OPS ticket brings `v2_mvp.py` and `compose.v2.yaml` up to `0008`, `0009`, the market role and the refresh-market service, planned by the planner; until that follow-up merges the one-command deployment still cannot activate ingestion, as already on `main`. Basis: owner. Planning check on `origin/main` `6f3a3a8`: `ingestion_activation.py` line 17 accepts only `validator_schema.REVISION` (`0008_bounded_validators`) and `scripts/v2_mvp.py` line 31 pins `REVISION = "0007_account_closures"`, so the gap exists before this branch. Build plan Part F records the rule; the follow-up ticket is filed on a separate planning branch and needs Gate A. Gated sections unchanged.

7. **Review of `550304f`: two owner questions and the review repairs (plan amendment round 4).** Findings are in Context, "Review findings at `550304f`"; two change behaviour or a planned setting and went to the owner.

   **Resolved 2026-12-24 (Plan amendment round 4).** Details in Build plan "Plan amendment (round 4)". The owner chose from options shown in Traditional Chinese; the wording below is an English rendering.
   - A, when an import counts as post-split. Asked: "After a suspected stock split is detected, when does an import count as already holding post-split quantities?" Owner: "Later than the quote that first detected the jump (Recommended)", with the shown description: only the first triggering quote of one jump counts; a correct import made on the split day keeps its value; cost: if the broker's file exported after the first jump still holds the old quantity, a low value is shown (old quantity times new price); all flags are kept and no migration change is needed. Basis: owner.
   - D, shortest refresh lease. Asked: "What minimum should lease_seconds of the price refresh process allow? (the default of 60 seconds does not change)". Owner: "Raise to 30 seconds (Recommended)", with the shown description: a setting below 30 refuses startup, so one provider request of up to 15 seconds cannot use up the whole lease; only the Python settings check changes, SQL still accepts 15 to 300. Basis: owner.
   - B: precedent: origin/main tickets/MKT-009B.md lines 341-352 (`observed_before` and the calculator rule).
   - C: precedent: origin/main tickets/RPT-013A.md line 84 (AC-RPT-013A-02).
   - E: precedent: origin/main tickets/MKT-009B.md lines 580-581 (Refresh polling) and 341-352 (split rule); the docs now describe the planned and built behaviour.
   - F: precedent: origin/main tests/test_web_v2_exports.py line 24 (module guard); the other nits correct wording to match the code at `550304f`.
   - Gated sections unchanged.

## Handoff

- State: `done` on branch `ticket/mkt-009b-store-market-prices-in-postgresql-and-re`; final small repair from `6d35224` in this commit; `pr: https://github.com/gh-slee/kurafolio/pull/223` kept. Claim retained; no push or `gh` action.
- Final small repair items: `docs/market-data.md` split paragraph now states "If no quote on the first post-split trading day is within tolerance, no flag is recorded, and the old quantity is valued at the new price with no gap shown." and the neighbouring tolerance sentence requires a later flagged quote so it no longer implies a flag always follows; `frontend/tests/browser/v2-investments.spec.ts` moved `await server.listen()` inside the `try` so `server.close()` always runs; Log attribution corrected below without rewriting older lines; PR body records the d031f32..6d35224 re-check, omitted changed files checked against `git diff --name-only origin/main...HEAD`, commit provenance for Python/PostgreSQL results, the flaky AC-ANL-012B-03 test as a known follow-up limit, and the new no-flag limit in Risks. No gated section, Build plan, backend code, SQL, DDL or digest change.
- Reviewer attribution (confirmed against the existing Log): the first three review rounds (`81f286e`, `f0b45b8`, and targeted re-check `f0b45b8..cd89418`) were `opencode/opus-5.5`; the reviews of `550304f`, `d031f32` and the wording re-check of `d031f32..6d35224` were `opencode/opus-5.6`. Plan amendments remain as logged.
- Reviews: the independent QA/PM wording re-check of `d031f32..6d35224` (`opencode/opus-5.6`) returned PASS with low findings; `d031f32` QA/PM PASS (AC-MKT-009B-01..10 pass, own PostgreSQL runs: market 22, WebMarket 8, NewerImport 1, analysis 2, exports 2, activation 7, bounded validators 3, closures 20, import routes 17, invite status 18, migration 175, IMP-007G HTTP 16 with 3 expected failures, IMP-007G PostgreSQL 70 with 13 expected failures, all 0 skipped) and Architect PASS from code reading/offline tests/probes with no PostgreSQL run, both over the full `origin/main..d031f32` diff. The re-check ran 90 frontend unit tests; the investments browser spec had 16 passed/1 failed on run 1 (existing test AC-ANL-012B-03 "persists USD", flaky since #152, unrelated to this repair), 17 passed on run 2, then 20 of 20 on targeted repeats. This final commit (wording and test cleanup only) is not independently reviewed.
- Verification on the final repair tree: `npm --prefix frontend test` 90 tests OK; `check:source` 0 violations; `format:check` pass; `KURAFOLIO_E2E_PORT=56500 KURAFOLIO_TEST_PYTHON=.venv/bin/python npx playwright test tests/browser/v2-investments.spec.ts` passed (reported actual count in PR body; the flaky AC-ANL-012B-03 failure may recur); `tests.test_market_docs` passed; `check_language.py` 704 files no violations; `check_publication.py --worktree/--staged/--all-history` passed; `tickets.py check` 187 tickets 0 errors; `tickets.py spec MKT-009B --base origin/main` MATCHES with gated sections unchanged; `tickets.py pr-check` reports `MKT-009B: done, pr: https://github.com/gh-slee/kurafolio/pull/223`; `check_pr_description.py` passed. `scripts/check_pr_image.py` on this final clean commit runs after handoff; its image ID and receipt are recorded in the PR body and return report. Earlier evidence remains: round-4 verification on `14e3c2d` (offline 79, exports 14, gated PG suites market 22/WebMarket 8/NewerImport 1/analysis 2/exports 2/activation 7/bounded validators 3/migration 175/closures 20 all 0 skipped, core-only full 2028 OK/447 skipped, Web full 2141 OK/539 skipped), frontend/browser repair checks on the `3fc5574` tree, containment on the `6d35224` image 5 run/0 skipped.
- Known unrelated failure: CI job `parser-sdk-packages` has failed on `origin/main` since #224 and is owned by ENG-132; do not repair in this ticket. It is named in the PR body and Handoff.
- Deployment limitation (owner decision, Plan amendment round 3): no OPS-021 file is changed here. Until the separate OPS follow-up ticket (ID to be filed on its own planning branch, needs Gate A) merges, the one-command OPS-021 V2 deployment cannot activate ingestion; this was already true on `origin/main` because `ingestion_activation.INVENTORIES` accepted only `0008_bounded_validators` while `scripts/v2_mvp.py` pinned `REVISION = "0007_account_closures"`. This branch serves `0009_market_prices` and adds the `--market-role` requirement to `activate-ingestion` and `serve`; the follow-up updates `scripts/v2_mvp.py`/`compose.v2.yaml` through `0008`/`0009`, provisions/passes the market role and adds the `refresh-market` service.
- Gotchas: no gated section, Build plan, backend code, SQL function, grant, migration, contract fixture or digest changed in this repair; `compose.v2.yaml` and `scripts/v2_mvp.py` are unchanged; 71 functions and digests unchanged. Tests synthetic only; never run refreshes against a real instance. Older leftover `kurafolio-pg-test-*` Docker networks/volumes remain untouched; no current-run Docker resources remain from this repair.
- Follow-ups: the separate OPS deployment ticket above; a follow-up ticket for the Architect's low findings (flag from already stored as_of price not itself stored; split detection ignores currency; 5,001-item cap interaction near 5,000 listings plus multiple flags; backoff from lease acquisition; one error code covering two operator causes); and a follow-up for the flaky existing AC-ANL-012B-03 "persists USD" browser test (flaky since #152, unrelated to this repair, left unchanged here). No follow-up ticket IDs exist yet.

## Log

- 2026-11-11 planner: split out of MKT-009 so the store and scheduler can be built without waiting for the official provider choice.
- 2026-11-11 planner: owner approved Gate A for this ticket on 2026-11-11 and released it (status ready). The owner also approved the proposed refresh intervals.
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved "Expected behaviour", "Defaults approved by the owner on 2026-11-11", "Scope" and "Implementation notes" from Context into Requirements and numbered the acceptance criteria AC-MKT-009B-01 to 10. Spec hash sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9.
- 2026-12-03 claude-code/opus-5.5: wrote the Build plan from `main` at `b2482eb` in plan pull request #145 (https://github.com/gh-slee/kurafolio/pull/145), at the owner's request to plan MKT-009B. Added the Context planning check, the Build plan (revision `0008_market_prices`, `wl_market` and a market login role, the `refresh-market` process run as its own process, the two routes, the analysis wiring with the split rule, the toolbar wiring), new Plan steps and Decisions needed items 1 to 3: `depends_on` and `resources` after IMP-007T's `0007`, including `identity-api` and `projection-policy` (needs the owner's confirmation), how the refresh process learns held listings, and the toolbar wiring with ANL-012B (needs the owner's confirmation). The plan is written for the recommended option of each. Gated sections and front matter are unchanged; `spec` still MATCHES sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9. A build waits for the owner's answers.
- 2026-12-04 claude-code/opus-5.5: recorded the owner's answers to Decisions needed items 1 to 3 in plan pull request #145, relayed by the coordinating session of this planning conversation. Item 1: asked "MKT-009B: IMP-007T already reserves migration 0007, and both tickets change the same guarded SQL functions. How should the two be ordered?", the owner answered "(a) After IMP-007T (Recommended)". Item 2: asked "MKT-009B: how should the refresh process find out which listings users hold?", the owner answered "(a) SQL function (Recommended)". Item 3: asked "MKT-009B: who connects the Stock/Bond toolbar to the new refresh and status routes?", the owner answered "(a) This ticket (Recommended)". With the item 1 and item 3 answers the owner confirmed the front-matter change: `depends_on` was `[MKT-009A, ANL-012A]` and is now `[MKT-009A, ANL-012A, IMP-007T, ANL-012B]`; `resources` was `[market-contract, postgres-schema]` and is now `[market-contract, postgres-schema, migration-order, ingestion-schema-sql, calculation-contract, projection-policy, identity-api, frontend-analysis]`. Build plan Status and Plan steps updated. Gated sections, `gate_approval` and `spec_approved` are unchanged; `spec` still MATCHES sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9.
- 2026-12-21 opencode/deepseek-flash: claimed MKT-009B on branch `ticket/mkt-009b-store-market-prices-in-postgresql-and-re`. Spec `MATCHES` sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9. Blocked before any code: `origin/main` at `cd785aa` includes `0008_bounded_validators` (IMP-115 PR #207), while the Build plan names `0008_market_prices` after `0007_account_closures`; recorded Decisions needed item 4 with the renumber request and the `ingestion_activation.py`/`activate-ingestion` wiring gap. No gated sections or Build plan changed.
- 2026-12-21 opencode/opus-5.5: Plan amendment (round 1). Question: Decisions needed item 4 (revision `0008` taken by `0008_bounded_validators`; activation and restore wiring). Answer: renumber to `0009_market_prices` after `0008_bounded_validators`, with the details in Build plan "Plan amendment (round 1)" and the Context planning check of 2026-12-21. Basis: precedent: origin/main tickets/IMP-115.md lines 483 and 490; validator_schema.py 5-6 and 17-27; validator_migration.py 6-7, 15-79 and 121-168; ingestion_activation.py 17, 46 and 53; __main__.py 43-44; ingestion_restore.py 47-72 and 742; ingestion_migration.py 183 and 370-371; analysis-page.tsx 87; tickets/MKT-009B.md lines 82 and 319; accepted by the orchestrator. Gated sections unchanged; `spec` MATCHES sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9; status `in_progress`.
- 2026-12-21 opencode/deepseek-flash: implemented Parts A to G (revision `0009_market_prices`, `wl_market` schema and market role, held listings, refresh runner and `refresh-market` command, market routes and DTOs, analysis wiring, docs/CI and toolbar wiring) and added the planned tests. Local focused Python and PostgreSQL tests pass (17 market PG tests plus offline modules); frontend unit tests, source check, format check and build pass. E2E, full suite, image/guards and PR body remain before `ready-to-push`.
- 2026-12-21 opencode/deepseek-flash: completed Parts A to G and verification: offline focused suites, 17 new PostgreSQL market tests, import-route/activation/analysis PostgreSQL regressions, frontend unit/source/format/build and 123 browser tests pass; guards pass. Fixed the market-role fixture in the upload settings test after the full-suite pass found it. No push or PR was created from this child; branch is ready to push with `work/pr-body-mkt-009b.md`.
- 2026-12-21 opencode/opus-5.5: Plan amendment (round 2). Question: the independent QA, PM and Architect review of `81f286e` (F1 round liveness, F2 tick cost, F3 rate-limit starvation and lease renewal, m1 to m3, T1, T2, nits) and two product questions, recorded as Decisions needed item 5. Answers in Build plan "Plan amendment (round 2)". Basis: O1 owner: "Add a cutoff at 2× interval (Recommended)"; O2 owner: "Exclude crypto (Recommended)"; F1 to F3, m1 to m3, T1, T2 and nits precedent: origin/main tickets/MKT-009B.md lines 264, 291, 437, 442, 469, 634 and 646; src/kurafolio/market/service.py line 172; src/kurafolio/market/contract.py line 202; src/kurafolio/persistence/ingestion_migration.py line 68; src/kurafolio/persistence/validator_migration.py lines 6-7; accepted by the orchestrator. Gated sections unchanged; `spec` MATCHES sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9; status `in_progress`.
- 2026-12-21 opencode/deepseek-flash: implemented round-2 repairs O1 (stored BTC cutoff and acquire settings), O2 (frontend security-only market times), F1 (abandoned round and try/log), F2 (needed cache, manual_pending, 30s timeout, set-based needed_listings_v1, malformed skip, scale), F3 (request_budget, oldest-first batching, renewal, rate_limited/backoff), m1 (None/non-ASCII unlisted and ASCII trim), m2 (verify_market_runtime role checks), m3 (Python result validation), T1 (newer import in U through gateway/worker), T2 (0008 restore under 0009 code), and nits (MARKET policy label, checks constraints, digest aliases, docs). Re-froze only the two market digests; 0004-0008 digests, EXPECTED_STRUCTURE_SHA256_0009 alias and 71 functions held. Focused offline tests and market/web_v2_market PostgreSQL suites pass locally; final full/gated/frontend/e2e/image/guard runs and PR body refresh remain.
- 2026-12-21 opencode/deepseek-flash: completed round-2 verification: focused offline suites passed; gated PostgreSQL suites via `scripts/run_gated_tests.py --expect-skipped 0` all passed (market 18, web_v2_market 7, analysis PG 2, activation 7, validators 3, import routes 17, migration 175, closures 20); full default suite 1979 tests OK, 439 skipped; frontend test 90 passed, check:source 0 violations, format:check/build passed, e2e 123 passed; language/publication/spec/ticket guards passed. Final PR body validation and `check_pr_image.py` on the final commit complete the ready-to-push handoff; no push/gh action taken.
- 2026-12-21 opencode/deepseek-flash: fixed fresh-review residuals R1-R5: set-based CTE `needed_listings_v1` over immutable JSON decode helper without pg_temp tables; 30s local timeout in `verify_market_runtime`; abandoned round closes on an empty tick; manual reload keyed on begin kind; mappings joined by accepting plan id. Added R1-R5 unit/PG tests; targeted suites pass. Full default suite and final image/PR body checks remain.
- 2026-12-21 opencode/deepseek-flash: completed R1-R5 verification: focused offline suites 76 tests passed; gated PostgreSQL suites via `scripts/run_gated_tests.py --expect-skipped 0` passed (market 21, web_v2_market 7, analysis PG 2, migration 175, activation 7); full default suite 1984 tests OK, 442 skipped; frontend untouched; language/publication/spec/ticket guards passed. Final PR body validation and `check_pr_image.py` on the final commit complete the ready-to-push handoff; no push/gh action taken.
- 2026-12-21 opencode/deepseek-flash: fixed targeted re-check items M1, N1 and N2: abandoned recovery during backoff uses empty targets; helper is STABLE matching convert_from; helper contract/permission/tamper tests added. Targeted unit/PG checks pass; affected suites, full suite and final gates next.
- 2026-12-22 opencode/deepseek-flash: completed targeted re-check fixes M1/N1/N2 and verification: test_market_refresh 18, market PG 22, web_v2_market PG 7, migration 175 gated tests passed; full default suite 1986 tests OK, 443 skipped; frontend untouched. Final PR body validation and check_pr_image on final commit complete the ready-to-push handoff; no push/gh action taken.
- 2026-12-21 opencode/opus-5.5: independent QA+PM review of 81f286e: AC-MKT-009B-01..10 pass; changes requested: major refresh-runner liveness defect (MarketError after begin left running_round set; reproduced), minor stored-BTC precedence after btc off, Stock/Bond as-of included BTC, needed_listings walk every poll, single lease renewal, two test gaps.
- 2026-12-21 opencode/opus-5.5: independent Architect review of 81f286e: changes requested; majors F1 stuck runner, F2 per-poll cross-tenant walk under 5 s timeout, F3 rate-limit starvation and single lease renewal; minors m1-m4; schema, grants, RLS, tenant scoping, contract and 0004-0009 compatibility pass.
- 2026-12-21 opencode/opus-5.5: independent QA/PM re-review of f0b45b8: round-2 items fixed as amended; AC-MKT-009B-01..10 pass; F1 probe no longer reproduces; low running-flag residual and two nits; verdict pass.
- 2026-12-21 opencode/opus-5.5: Architect re-review of f0b45b8: F1-F3, m1-m3, T1, T2, nits, O1/O2 fixed; minor N1 temp-table TEMPORARY dependency, N2 startup 5 s timeout, nits N3/N4; verdict pass with minor findings.
- 2026-12-21 opencode/opus-5.5: targeted QA/Architect re-check of f0b45b8..cd89418: R1-R5 pass; _decode_json_v1 invoker/owner-only, inventory rejects tampering; Minor M1 recovery round skipped rate-limit backoff; verdict pass.
- 2026-12-22 outcome: implemented by opencode/deepseek-flash; independently reviewed by opencode/opus-5.5 (QA/PM, Architect and targeted re-check, three review rounds); three repair rounds; the spec/Build plan required the owner-approved O1 narrowing that stored Bitcoin older than 2× btc_interval_seconds falls back to the request-time quote; OPS-021 compose follow-up remains; last repair round M1/N1/N2 was not independently re-checked.
- 2026-12-22 opencode/deepseek-flash: started CI repair round on PR #223 (head 2a12c99): defer SQLAlchemy imports from `market/store.py` so core-only installs import the Web API and skip opt-in PostgreSQL modules; move the market PostgreSQL suites from the `postgres-ingestion` job, which ran near its 15-minute limit (13m13s in run 50974049824), to a new `postgres-market` job following the `postgres-closures` precedent by owner decision. `status: in_review` during the repair.
- 2026-12-22 opencode/deepseek-flash: repaired PR #223 CI failures on head `2a12c99` with commit `8d130dd`: deferred SQLAlchemy imports in `market/store.py` so core-only Web installs import `web_v2/api.py`; added optional-dependency module/method skips so opt-in PostgreSQL tests skip without SQLAlchemy/psycopg; moved the market PostgreSQL suites from the `postgres-ingestion` job, which ran near its 15-minute limit (13m13s in run 50974049824), to a new `postgres-market` job by owner decision (same pinned image, `KURAFOLIO_INGESTION_TEST=1`, `requirements-pg-test.lock`, `changes`/ticket-only conditions), added `postgres-market` to `test_ci_changes.py` `GATED`, and updated `docs/development.md`. Verification: fresh core-only venv (`requirements-web-test.lock`) full default suite 1959 tests OK, 437 skipped; locked Web venv full default suite 1986 tests OK, 443 skipped; gated market suites via `scripts/run_gated_tests.py --expect-skipped 0` passed (test_market_refresh 18, test_market_postgres 22, test_web_v2_market_postgres 7, 0 skipped); `test_ci_changes` 19 OK; language/publication/spec/ticket guards passed. Final ticket-only commit restores `status: done` with PR URL; PR body validation and `check_pr_image.py` on the final head are reported; no push/gh action taken.
- 2026-12-22 owner decision: keep the new `postgres-market` job; the owner selected "Keep the new postgres-market job (Recommended)" (option translated from the owner's selection in the routing session). This approves the deviation from Build plan Part F line 664 ("add the PostgreSQL modules to the ingestion job") to give the ingestion job headroom following the `postgres-closures` precedent; `status: done` and `pr: https://github.com/gh-slee/kurafolio/pull/223` are unchanged.
- 2026-12-22 outcome: implemented by opencode/deepseek-flash; independently reviewed by opencode/opus-5.5 (QA/PM, Architect and targeted re-check, three review rounds); three review repair rounds; the spec/Build plan required the owner-approved O1 narrowing that stored Bitcoin older than 2× btc_interval_seconds falls back to the request-time quote; OPS-021 compose follow-up remains; last review repair round M1/N1/N2 was not independently re-checked; CI repair round verified by builder self-tests only.
- 2026-12-23 opencode/deepseek-flash: merged origin/main 6f3a3a8 at merge commit 7a950eb; resolved seven conflicts preserving RPT-013A exports and MKT-009B market routes/stored-price pins, adapted ExportHttpTests to stub MarketReader, verified targeted suites 67 OK (1 opt-in skip) and byte-identical analysis/exports/market OpenAPI fixtures. Stopped blocked on Decisions needed item 6 because the merged OPS-021 deploy path cannot start the served 0009 ingestion profile (activate-ingestion/serve need --market-role; v2_mvp pins 0007; activation only accepts 0009); claim retained, no OPS-021 files changed, no push/gh, full/CI/image gates not run.
- 2026-12-23 opencode/opus-5.5: Plan amendment (round 3). Question: Decisions needed item 6 (merged OPS-021 deployment files `scripts/v2_mvp.py` and `compose.v2.yaml` stop at `0007_account_closures` and pass no `--market-role`, while this branch serves only `0009_market_prices`). Answer: change no OPS-021 file on this branch; the Part F "at claim time" compose rule stands; a separate OPS follow-up ticket, filed on its own planning branch with Gate A, updates the deployment; the PR body states the deploy limitation. Basis: owner: "Open a follow-up ticket (Recommended)" (English rendering of the owner's selected option, translated). Gated sections unchanged; `spec` MATCHES sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9; status `in_progress` (the plan-gap rule sets `in_progress`; the builder's last commit restores `done`).
- 2026-12-23 opencode/deepseek-flash: completed merge verification on 7a950eb (with Plan amendment 26a399d): core-only exact CI 2009 OK/440 skipped; Web full 2036 OK/446 skipped; frontend 90 unit and 123 e2e with check:source/format/build; gated PostgreSQL suites 18+22+7+2+175+7+17+20+3+2 all 0 skipped; merge targeted suites 67 OK (1 opt-in skip); OpenAPI generators byte-identical. PR body updated with merge 6f3a3a8 evidence, RPT-013A ValuationInputs integration and Part F round-3 deployment limitation; status done, pr unchanged; final image/guards reported; no push/gh.
- 2026-12-23 outcome: implemented by opencode/deepseek-flash; independently reviewed by opencode/opus-5.5 (QA/PM, Architect and targeted re-check, three review rounds) with prior repairs; merged origin/main 6f3a3a8 resolving RPT-013A and MKT-009B shared web_v2 conflicts while preserving both contracts; OPS-021 deployment compatibility deferred to a separate follow-up ticket by owner decision (Plan amendment round 3), so the one-command V2 deployment cannot activate ingestion until that ticket merges (already true on main since 0008); status done and PR URL unchanged; no push/gh.
- 2026-12-24 opencode/deepseek-flash: took over stale claim (previous heartbeat 2026-12-22T05:40:30Z, no process in worktree) for an `origin/main` merge repair; `spec` MATCHES sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9 and gated sections equal `origin/main` (`7d12dbd`). Set `status: in_review` while merging `origin/main` and adapting the IMP-007G test harness to the served `0009_market_prices` profile (market role, `migrate_market`, `market_role` arguments). No push or `gh` action.
- 2026-12-24 opencode/deepseek-flash: merged `origin/main` `7d12dbd` cleanly at `215b795`; adapted `tests/test_imp007g_pg.py` and `tests/test_imp007g_http.py` to the served `0009_market_prices` profile (synthetic market role, `migrate_bounded_validators` + `migrate_market`, `market_role` on activation/Settings/inventory/backup/restore and `serve --market-role`, restore revision/relation pins moved to 0009, market role added to A07-33 probes). No IMP-007G assertion, oracle, case count or negative case removed. IMP-007G PostgreSQL command passed (70 run, 0 skipped, 13 expected failures); locked Web full default suite passed (2137 tests OK, 537 skipped); core-only full suite exposed two upstream IMP-007G module import errors; added the market suites' optional-dependency skip guard to `test_imp007g_pg.py` and `test_imp007g_http.py`. Remaining verification pending; no push or `gh` action.
- 2026-12-24 opencode/deepseek-flash: completed merge repair verification on `ee5b0ab`: IMP-007G PostgreSQL 70 run/0 skipped/13 expected failures and HTTP 16 run/0 skipped/3 expected failures; gated suites `test_market_refresh` 18, `test_market_postgres` 22, `test_web_v2_market_postgres` 7 (two classes run separately on distinct claim ports), `test_web_v2_analysis_postgres` 2, `test_web_v2_exports_postgres` 2, `test_postgres_migration` 175, `test_postgres_ingestion_activation` 7, `test_postgres_import_routes` 17, `test_account_closures_postgres` 20, `test_bounded_validators_postgres` 3, all 0 skipped; core-only full default suite 2026 OK/447 skipped; locked Web full default suite 2137 OK/537 skipped; frontend unit 90/source 0/format/build; language/publication/spec/tickets guards passed. IMP-007G containment and `check_pr_image.py` run on the final commit; PR body refreshed with evidence; known unrelated `parser-sdk-packages` failure on main since #224 owned by ENG-132; no push or `gh` action.
- 2026-12-24 outcome: implemented by opencode/deepseek-flash; independently reviewed before this merge repair by opencode/opus-5.5 (QA/PM, Architect and targeted re-check, three review rounds); three prior review repair rounds plus builder merge/harness repairs (`7a950eb` for `origin/main` `6f3a3a8`, and `215b795`/`b6d63ec`/`ee5b0ab` for `origin/main` `7d12dbd` adapting IMP-007G acceptance to `0009_market_prices`), which were not independently reviewed; OPS-021 one-command deployment remains on a separate follow-up ticket; status done and PR URL unchanged; no push/gh.
- 2026-12-24 opencode/opus-5.6: Plan amendment (round 4). Question: independent review findings A to F at `550304f`, recorded as Decisions needed item 7. Answers in Build plan "Plan amendment (round 4)". Basis: A owner: "Later than the quote that first detected the jump (Recommended)"; D owner: "Raise to 30 seconds (Recommended)" (English renderings of the owner's selected options, translated); B, C, E and F precedent: origin/main tickets/MKT-009B.md lines 341-352 and 580-581, tickets/RPT-013A.md line 84 and tests/test_web_v2_exports.py line 24, accepted by the orchestrator. Gated sections unchanged; `spec` MATCHES sha256:53960af1621f336883b66c3411adc1efaa2d1e16fec49360ccce80d7afa78ea9; status `in_progress`.
- 2026-12-24 opencode/deepseek-flash: implemented round 4 A (`newest_jump_start`, grouped `_splits`, removed unused `split_factor` import), B/E/F docs (`web-v2-analysis`, `market-data`, `web-frontend`, `web-v2-import-worker`, `web-v2-imports`, STABLE helper docstring), D (`lease_seconds` range 30-300) and tests in `test_market_refresh.py` and `test_web_v2_market_postgres.py` (including the export pinned-calculation test). Targeted checks pass: `test_market_refresh` 20; WebMarketPostgresTests 8 and NewerImportMarketPostgresTests 1 separately on claim ports, 0 skipped. Full verification pending; no push/gh.
- 2026-12-24 opencode/deepseek-flash: implemented and verified round 4 at `14e3c2d`: A `newest_jump_start` + grouped `_splits`, B/E/F docs and docstring wording, C pinned-export test, D `lease_seconds` minimum 30, plus round-4 unit/PG tests. Verification: focused offline 79 OK, exports 14 OK, `test_market_*.py` 88 OK/22 skipped, gated PG suites (market 22, WebMarket 8 + NewerImport 1, analysis 2, exports 2, activation 7, bounded validators 3, migration 175, closures 20) all 0 skipped; core-only full 2028 OK/447 skipped; Web full 2141 OK/539 skipped; frontend 90/source 0/format/build; guards and spec pass. Final commit sets status done and keeps PR #223; final image/containment/publication guards and PR body run after handoff. No push or `gh` action.
- 2026-12-24 outcome: implemented by opencode/deepseek-flash; independently reviewed earlier by opencode/opus-5.5 before this round (QA/PM, Architect and targeted re-check, three review rounds); round-4 independent review findings A-F were fixed by the builder (owner chose A "Later than the quote that first detected the jump" and D "Raise to 30 seconds"); this round-4 repair, the M1/N1/N2 repair, the 7a950eb merge resolution and the 7d12dbd merge/IMP-007G harness adaptation are builder self-tests only and await independent review before the owner's review; no spec/Build plan gaps beyond the recorded owner answers; OPS-021 one-command deployment remains on a separate follow-up ticket; status done and PR URL unchanged; no push/gh.
- 2026-12-24 opencode/deepseek-flash: review repair round on `d031f32`: set `alive.current = true` in the `investments.tsx` effect body for StrictMode remounts; added a Vite dev-server Playwright regression (`AC-MKT-009B development StrictMode remount keeps Refresh polling alive`, verified it fails with the line removed and passes with the fix); clarified `docs/market-data.md` that date-only sources must be dated after the UTC date of the first detecting quote and that a jump starts at the first flagged quote when the first post-split quotes fall outside 3%. Frontend unit 90, source 0, format build passed; `v2-investments.spec.ts` 17 passed; `test_market_docs` passed. PR body review/risk updates and final image/guards pending; no push/gh.
- 2026-12-24 opencode/deepseek-flash: review repair round on `d031f32`: `status: in_review` during repairs then `done`; fixed StrictMode liveness in `investments.tsx` with a Vite dev-server Playwright regression verified to fail without the line, added market-data split timing clarifications, updated PR body review status/risks, and refreshed ticket Handoff/Log.
- 2026-12-24 opencode/opus-5.6: fresh independent QA/PM review of `d031f32`: PASS; AC-MKT-009B-01..10 pass; own PostgreSQL runs: market 22, WebMarket 8, NewerImport 1, analysis 2, exports 2, activation 7, bounded validators 3, closures 20, import routes 17, invite status 18, migration 175, IMP-007G HTTP 16 (3 expected failures), IMP-007G PostgreSQL 70 (13 expected failures), all 0 skipped; covered full `origin/main..d031f32` diff.
- 2026-12-24 opencode/opus-5.6: fresh independent Architect review of `d031f32`: PASS from code reading, offline tests and probes, no PostgreSQL run; covered full `origin/main..d031f32` diff; low findings recorded as known limits for a follow-up ticket (flag from already stored as_of price not itself stored; split detection ignores currency; 5,001-item cap interaction near 5,000 listings plus multiple flags; backoff from lease acquisition; one error code covering two operator causes).
- 2026-12-24 outcome: implemented by opencode/deepseek-flash; independently reviewed by opencode/opus-5.6 (QA/PM and Architect reviews across earlier rounds, including d031f32 PASS with low findings); review repair round fixed StrictMode Refresh liveness, split timing docs and PR review/risk records; this final repair commit is not yet independently reviewed; Architect low findings and OPS-021 follow-up remain; status done and PR URL unchanged; no push/gh.
- 2026-12-24 opencode/deepseek-flash: final small repair on `6d35224`: added the no-flag-on-first-post-split-trading-day limit to `docs/market-data.md` and softened the neighbouring tolerance sentence; moved `server.listen()` inside the `try` in `frontend/tests/browser/v2-investments.spec.ts`; updated PR body with the d031f32..6d35224 re-check, all omitted changed files grouped, commit provenance and known limits; no backend/SQL/DDL/digest/gated/Build plan change.
- 2026-12-24 opencode/deepseek-flash: Log attribution correction for earlier reviews: the first three review rounds (`81f286e`, `f0b45b8`, targeted re-check `f0b45b8..cd89418`) were `opencode/opus-5.5`; the reviews of `550304f`, `d031f32` and `6d35224` (wording re-check) were `opencode/opus-5.6`. Older Log lines are unchanged per the repair instruction.
- 2026-12-24 opencode/opus-5.6: independent QA/PM wording re-check of `d031f32..6d35224`: PASS with low findings; 90 frontend unit tests; investments browser spec 16 passed/1 failed on run 1 (existing AC-ANL-012B-03 "persists USD", flaky since #152, unrelated to this repair), 17 passed on run 2, then 20 of 20 on targeted repeats. Findings repaired in this commit: docs no-flag limit, test server cleanup, attribution, PR body review/files/follow-ups.
- 2026-12-24 outcome: implemented by opencode/deepseek-flash; independently reviewed by opencode/opus-5.6 for the d031f32..6d35224 wording re-check (PASS with low findings) after earlier rounds (first three by opencode/opus-5.5; 550304f, d031f32 and 6d35224 by opencode/opus-5.6); this final wording and test-cleanup commit is not independently reviewed; Architect low findings, the flaky AC-ANL-012B-03 test and OPS-021 deployment follow-up remain; status done and PR URL unchanged; no push/gh.
