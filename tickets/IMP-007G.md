---
id: IMP-007G
title: Prove V2 import acceptance: recovery, concurrency, containment and restore
priority: P0
status: in_progress
type: review
parent: IMP-007
depends_on: [IMP-007E, IMP-007F, IMP-007U, IMP-007S, IMP-007V]
resources: []
risk: critical
size: L
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-10-31, IMP-007 spec r7 (covers all child tickets)"
review: independent
branch: ticket/imp-007g-prove-v2-import-acceptance-recovery-conc
pr: 
spec: docs/specs/imp-007-r7/spec.md
spec_approved: sha256:664665500763474ff48fd3779d3e8052c27f181133a0db1193bd429171b5e2b0
updated: 2026-12-20
---

# IMP-007G: Prove V2 import acceptance: recovery, concurrency, containment and restore

## Goal

Independent end-to-end acceptance of AC-WL-P0-007-01..04 on a synthetic instance, including races, shared capacity, cleanup and restore into two independently empty targets.

## Context

- r7 [acceptance.md](../docs/specs/imp-007-r7/acceptance.md), [failure-restore.md](../docs/specs/imp-007-r7/failure-restore.md) and [oracle.json](../docs/specs/imp-007-r7/oracle.json). The r7 fixtures: [fixtures/case-matrix.json](../docs/specs/imp-007-r7/fixtures/case-matrix.json); the fixture files themselves are tracked in `tests/fixtures/ingestion/oracle.json`, as the bundle index explains.
- Background only: the revision 1 planning draft [docs/specs/v2-drafts/WL-P0-007.md](../docs/specs/v2-drafts/WL-P0-007.md) (sha256:fa0971a0da787cb327484c92144e4a5ecd916db4ad0328e03b408d647190acd5), which the r7 bundle supersedes.

### Where to start

- SQL fragments and the function inventory: `src/kurafolio/persistence/ingestion_schema.py`. Existing providers and operator commands: `src/kurafolio/persistence/migration.py`, `source_migration.py`, `migrations/`, `scripts/postgres.py`.
- Python reference checks and DTO codecs: `src/kurafolio/ingestion/` (`approval.py`, `codec.py`, `contracts.py`, `cursors.py`, `reconciliation.py`).
- V2 HTTP application and DTO style: `src/kurafolio/web_v2/api.py`, `web_v2/schemas.py`.
- Tests to extend: `tests/test_postgres_migration.py`, `tests/test_ingestion_*.py`, `tests/test_web_v2_api.py`, `tests/test_web_v2_sources.py`; vectors in `tests/fixtures/ingestion/oracle.json`.
- Public status and boundaries: [web-v2-imports.md](../docs/web-v2-imports.md). Product intent: [PRODUCT_CONTEXT.md](PRODUCT_CONTEXT.md).

### State of `main` at `8962afc` (2026-12-19)

Implemented (merged):

- IMP-123 (PR #204, `8962afc`): a worker built from the operator's catalog file now admits uploads; before it, every such upload ended `import_evidence_unsupported`. `tests/test_ingestion_worker.py` covers the catalog-file path.
- The `0004` to `0007` ingestion profile with its operator commands in `src/kurafolio/web_v2/operator.py`: `migrate-ingestion`, `activate-ingestion` (IMP-007S), `backup-ingestion` and `restore-ingestion` (`src/kurafolio/persistence/ingestion_restore.py`, both with a test-only `fault=` hook). The authenticated import routes (IMP-007E), upload (IMP-007U), the dedicated worker and trusted launcher (IMP-007F) and the prepare step (IMP-007V).
- Developer self-tests, which are not independent acceptance (r7 `acceptance.md`, "Evidence ownership"): `tests/test_postgres_migration.py` (178 tests, SQL functions one at a time, including `synthetic_restore_two` and restore barrier faults), `test_postgres_worker.py`, `test_postgres_import_routes.py`, `test_postgres_ingestion_activation.py`, `test_ingestion_containment.py` and `test_ingestion_readiness.py`. No test in the repository names an A07 case today.
- CI: the `postgres-ingestion`, `launcher-readiness`, `postgres-identity` and `postgres-sources` jobs in `.github/workflows/ci.yml`, each through `scripts/run_gated_tests.py --expect-skipped N`. Native Linux CI is `linux/amd64` only. The Docker Desktop (Apple Silicon) column of `docs/web-v2-import-worker.md` is separate evidence.

Not on `main`, and relevant to the cases:

- OPS-021 (compose deployment) is `ready`, not merged. The instance therefore comes from the IMP-007D to 007F operator commands, as Requirements allow.
- IMP-109 (`backlog`): no command ends the quarantine `restore-ingestion` leaves, so a restored target cannot become ready (A07-34 "ready last", A07-21 "restore").
- IMP-007Z (`backlog`): the worker refuses native-discovery members before launch (A07-01 native first use, A07-14).
- IMP-007Y and IMP-007X (`backlog`): an incoming fact under a `mirror` decision and overlapping connection streams end in CONFLICT `unsupported` or a database refusal (A07-09).
- IMP-007Q, IMP-112, IMP-115, IMP-117 (`ready` or `backlog`): late launcher proof, slow hand-off, ingestion SQL memory and large-file time limits (A07-25, A07-28, A07-23, A07-36).
- IMP-113 and IMP-107: intermittent `postgres-ingestion` failures (out-of-memory and two flaky tests).

## Requirements

- Frozen r7 contract bundle, the contract approved as "IMP-007 spec r7": [docs/specs/imp-007-r7/](../docs/specs/imp-007-r7/README.md) (index sha256:75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7; the index lists the SHA-256 of each file), notably [spec.md](../docs/specs/imp-007-r7/spec.md), [sql-appendix.md](../docs/specs/imp-007-r7/sql-appendix.md), [sql-inventory.json](../docs/specs/imp-007-r7/sql-inventory.json), [contract-appendix.md](../docs/specs/imp-007-r7/contract-appendix.md) and [acceptance.md](../docs/specs/imp-007-r7/acceptance.md).
- Real-PostgreSQL tests need the explicit isolated environment; a skipped test is not acceptance. Use the claim's `isolation_id` and `port_base`.

### What to check

The approved acceptance list has 36 cases, A07-01 to A07-36, in `acceptance.md` of the r7 bundle, with literal expected values in `oracle.json` (a different file from the tracked test vectors in `tests/fixtures/ingestion/oracle.json`, which hold the fixture inputs; see the [bundle index](../docs/specs/imp-007-r7/README.md)). Work through all of them on a disposable synthetic instance started from the OPS-021 compose file, or from the IMP-007D to 007F commands if 021 is not merged. They fall into six groups:

| Group | Cases | What it proves |
|---|---|---|
| Booking | A07-01 to 14 | First import, replay, overlap, duplicates, snapshots, corrections, multi-account and precision book the expected facts once |
| Tampering and staleness | A07-15 to 18 | An altered or outdated preview, a disabled source or an ended session books nothing |
| Isolation | A07-19, 26, 27, 33 | Two users never see each other's data; no file bytes remain in the database, logs or backups; roles can do only what is granted |
| Races and faults | A07-20 to 25, 35 | Concurrent confirm and cancel give one result; a failure at any statement leaves no partial booking |
| Limits and containment | A07-28 to 31, 36 | Upload limits at, below and above each threshold; the parser container cannot reach the network, host files or the Docker socket |
| Compatibility and restore | A07-32, 34 | The shipped application's paths are unchanged; a backup restores into two separate empty instances with unaccepted work inactive |

Derive every expected value yourself from the fixture files. Do not call the implementation to compute what it should return. A case you could not run is recorded as NOT RUN with the reason, never as passed.

## Acceptance criteria

- [ ] AC-IMP-007G-01: All four epic acceptance criteria pass with independently derived expected values.
- [ ] AC-IMP-007G-02: A results table lists each of A07-01 to A07-36 as PASS, FAIL or NOT RUN, with the command or test that produced it. It is committed under `docs/` or linked from the pull request, with no private data.
- [ ] AC-IMP-007G-03: Restore into two empty targets keeps unaccepted authority inactive.
- [ ] AC-IMP-007G-04: Findings are recorded; repairs go back through the owning child ticket.
- [ ] AC-IMP-007G-05: Each FAIL has a bug ticket that names the case, the expected value and the observed value. A FAIL in booking, isolation, or races and faults blocks OPS-015; the pull request says so plainly.
- [ ] AC-IMP-007G-06: The cases are automated where they can be, as opt-in PostgreSQL or Docker tests, so they run again in CI and for OPS-015.

## Build plan

- Based on: `main` at `8962afc` (first written from `a51214e`; refreshed after IMP-123 merged in #204).
- Review: `agent_tier: frontier`, `risk: critical`, `review: independent`. A QA reviewer and an Architect reviewer on the reviewer model run on the PR before the owner's review.

### Before you claim

- The owner answered Decisions needed items 1 to 4 on 2026-12-19, each with option (a); the plan below follows those answers. If a later owner answer changes one, a planner amends the plan first.
- The builder session must not have implemented any of IMP-007A to 007F, 007U, 007S or 007V (Handoff, Gotchas). Name the session's board name in the claim's Log line and say that it implemented none of them.
- Run `python3 scripts/tickets.py spec IMP-007G` and stop unless it prints `State: MATCHES the approved spec`.
- Claim with `--worktree`. Use the claim's `isolation_id` as `KURAFOLIO_TEST_ISOLATION` and as the prefix of every container, database, role, Compose project, temporary directory and queue name. Use ports from `port_base` to `port_base + 99` and set `KURAFOLIO_TEST_PORT` and `KURAFOLIO_PORT_BASE` to `port_base` (the variables `tests/test_postgres_worker.py:368-381`, `test_postgres_import_routes.py:32-39` and `test_postgres_ingestion_activation.py:45-54` read).

### What this ticket delivers

This is a `review` ticket. It adds tests, one results document, CI steps and bug tickets. It changes no file under `src/`, `migrations/`, `frontend/` or `scripts/`, and no fixture under `tests/fixtures/` or `docs/specs/imp-007-r7/`. A defect is recorded and ticketed, never fixed here (AC-IMP-007G-04).

### Files

- `tests/test_imp007g_support.py` (new, helper; renamed by Amendment 3 so the publication allowlist accepts it; it defines no test methods, like `tests/test_identity_support.py`, so discovery imports it and runs nothing). Independent expected values. Imports only the standard library (`json`, `hashlib`, `decimal`, `csv`, `pathlib`). It reads `docs/specs/imp-007-r7/oracle.json`, `docs/specs/imp-007-r7/fixtures/case-matrix.json`, `docs/specs/imp-007-r7/README.md` and `tests/fixtures/ingestion/oracle.json`. It contains:
  - `bundle_hashes()`: SHA-256 of each r7 bundle file, checked against the index in `README.md` (index sha256 `75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7`).
  - `canonical(value) -> bytes`: its own canonical JSON serializer, written from `docs/specs/imp-007-r7/contract-appendix.md` and `codec-schema.json`, not imported from `kurafolio.ingestion.codec`. It must reproduce every digest the fixture files carry; a mismatch is a stop condition, not a reason to switch to the production codec.
  - `materialize(case_id, branch)`: builds a branch variant only by the explicit source-ID/time/quantity/status/coverage overrides the case matrix lists, applied to the raw CSV and the expected typed shape together, with hashes recomputed by `canonical` (`fixture-appendix.md`, "Matrix and independent execution").
  - `expected(case_id, branch) -> dict`: the literal expected counts, heads, quantities and states for one branch, computed from the raw fixture rows with `Decimal` and eight-decimal BTC, never from a production function.
  - `DELTA_ZERO = {'ACCEPT_audit': 0, 'ACCEPT_receipts': 0, 'accepted_financial_rows': 0, 'accepted_generation': 0, 'mapping_generation': 0, 'outbox': 0}` for every "books nothing" branch.
- `tests/test_imp007g_oracle.py` (new, ungated, runs in the core suite). Proves the oracle is independent and agrees with the bundle (table below, rows O1 to O4).
- `tests/test_imp007g_pg.py` (new, gated by `KURAFOLIO_INGESTION_TEST=1`). Booking, tampering and staleness, isolation (A07-19, 26 database part, 27, 33), races and faults, A07-34, A07-35 and the database part of A07-36. The name avoids the `test_postgres_*.py` pattern, which the `postgres-foundation` job runs with `--expect-skipped 197`, and the `test_ingestion_*.py` and `test_web_v2_import*.py` patterns.
- `tests/test_imp007g_http.py` (new, gated by `KURAFOLIO_INGESTION_TEST=1`). A07-28 on the real ASGI application, A07-18 and A07-21 over HTTP, and A07-36 with two API processes.
- `tests/test_imp007g_containment.py` (new, gated by `KURAFOLIO_LAUNCHER_TEST=1` and `KURAFOLIO_LAUNCHER_CHILD_IMAGE`). A07-26 log part, A07-29, A07-30, A07-31.
- `tests/test_imp007g_compat.py` (new, ungated). A07-32 frozen-hash part.
- `docs/web-v2-imports.md`, new section "Independent acceptance results (IMP-007G)" (Amendment 3). The results table of AC-IMP-007G-02 and the environment record (below). AC-IMP-007G-02 allows `docs/` or a PR link; a committed section is what OPS-015 can cite.
- `docs/web-v2-imports.md`, section "Remaining acceptance": one paragraph that links the results document and states, truthfully, which groups passed. `docs/capability-status.md`: only if a row there claims or denies import acceptance; change that row and nothing else.
- `.github/workflows/ci.yml`: the steps of Decisions needed item 3 (a): two steps in the `postgres-ingestion` job (`test_imp007g_pg.py`, `test_imp007g_http.py`) and one in `launcher-readiness` (`test_imp007g_containment.py`), each `scripts/run_gated_tests.py --expect-skipped 0`. Raise a job's `timeout-minutes` only as far as measured runs need, and say why in the PR.
- `tickets/<new bug IDs>.md` (new): one per distinct root cause behind a FAIL (Decisions needed item 2 (a)): it lists every affected case with its expected and observed value, and names the existing owning ticket, if any, in Context and `depends_on`. Also one follow-up ticket for a native Linux `arm64` CI runner for the containment tests (item 4 (a)). Each is filed with the next free `IMP` number (`python3 scripts/tickets.py check` catches collisions).
- `tickets/IMP-007G.md`: Handoff, Log, ticks, `status`, `pr:` and the outcome line only.

### Interfaces (merged code, reuse; do not change)

- PostgreSQL harness: `tests/test_postgres_migration.py` `IngestionAppendOnlyPostgresTests` (line 1876): `IMAGE = 'postgres@sha256:edb0c08dc33befd0262ab3b5cf1c4f3f8cfd8b09e88c05b45adee29d6761ddb6'`, `MEMORY = '1g'`, `--network none`, `--pull never`, nonce-owned removal, `sql(cls, statement)`. Subclass it as `tests/test_postgres_worker.py:360` does (`import test_postgres_migration as pg`). Keep its memory diagnostics.
- Worker and launcher in tests: `tests/test_postgres_worker.py` `_InProcessLauncher` (line 292) runs the reviewed child logic in process while the worker admits for real. Use it for the booking and races groups. Use the real launcher and the candidate child image only in `test_imp007g_containment.py`.
- Instance provisioning: `tests/test_postgres_ingestion_activation.py` `ActivationPostgresTests.provision()` and `run_cli()` drive `migrate-ingestion` and `activate-ingestion` as an operator would; `activate_ingestion(database, *, runtime_role, gateway_role, worker_role, key_digest, catalog_bytes, catalog_digest, runtime_digest, installation_ids, worker_id, peer_identity, credential_epoch, readiness, fault=None)` (`src/kurafolio/persistence/ingestion_activation.py:27`).
- Backup and restore: `backup_ingestion(config, path, roles)` (`ingestion_restore.py:328`) and `restore_ingestion(config, path, receipt, roles, *, resume=False, fault=None)` (line 717), with the barrier names the existing tests use (`after_archive_load`, `after_restore_verification`, `after_restore_epoch`, `after_identity_invalidation`, `before_restore_commit`; `tests/test_postgres_migration.py:1403-1416`).
- Migration faults: `migrate_ingestion(database, runtime_role, gateway_role, worker_role, key_digest, catalog, *, fault=None)` (`ingestion_migration.py:503`).
- HTTP: `src/kurafolio/web_v2/api.py` import routes (confirm calls `accept_preview_v1`, line 708) and the upload route; the ASGI driving style of `tests/test_postgres_import_routes.py` and `tests/test_web_v2_import_upload.py`. Multi-process HTTP: the pattern of `tests/test_web_v2_native.py` (sixteen-process races).
- Containment: `tests/test_ingestion_containment.py` `LauncherContainmentTests` (line 127) and `tests/test_ingestion_readiness.py` `DockerReadinessTests` (line 829).
- Gated runner: `scripts/run_gated_tests.py --expect-skipped N -- <unittest args>`. Each FAIL test is marked `@unittest.expectedFailure` with its bug ticket ID in the docstring (Decisions needed item 3 (a)). Before relying on it, confirm the script counts an expected failure as a success and not as a skip; if it does not, stop and ask.

### Independence rules (AC-IMP-007G-01)

- `tests/test_imp007g_support.py` and every expected value in the new tests come from the fixture files and the literals of `case-matrix.json` and r7 `oracle.json`. Never call `kurafolio.ingestion.reconciliation`, `review_bundle`, projection, prepare, approval or any SQL function to compute an expected value. Driving the implementation to get the observed value is the point of the test.
- Where `case-matrix.json` gives a literal (for example A07-03 `future_008_quantity_btc` `0.03500000`, A07-28 `raw_limit_bytes` `10485760`), compute the same value from the raw rows in `expected()` and assert the two agree in `test_imp007g_oracle.py`. The matrix status is `R6_COORDINATOR_PROPOSED_NOT_INDEPENDENT_QA`; agreement is the independent approval the r7 `acceptance.md` asks for.
- Each branch starts from a fresh synthetic state. Never sum effects across branches, and never compare 008 future quantities with 007 balances (`fixture-appendix.md`).

### Tests

Every test names its case and the acceptance criterion in its name or docstring, for example `test_a07_03_overlap_books_z_once` with docstring `"A07-03; AC-IMP-007G-01, AC-IMP-007G-06."`. Observed counts come from SQL reads over the tables the r7 `sql-inventory.json` lists, before and after, per branch.

Oracle tests (`tests/test_imp007g_oracle.py`, core suite):

| Row | Case | Expected |
|---|---|---|
| O1 | Every r7 bundle file hashed | Equals the index in `docs/specs/imp-007-r7/README.md` |
| O2 | AST of `tests/test_imp007g_support.py` | No `import kurafolio` or `from kurafolio` anywhere |
| O3 | `canonical()` over each fixture body that carries a digest | Every fixture digest reproduced |
| O4 | `expected(case, branch)` for every case and branch the matrix lists | Equals the matrix literal; for A07-01 WS: accounts 3, instruments 5, new mapping rows 8, positions 6, snapshot heads 3, source revisions 11, ACCEPT receipts 1, outbox 1; Bull: accounts 2, instruments 3, new mapping rows 5, activity heads 3, eligible BUYs 2, source revisions 6, ACCEPT receipts 1, outbox 1; parser2 first use: 2 accounts, 2 instruments, 4 mappings, 3 source revisions, 1 activity head, 3 lineage rows, `accepted_generation` and `mapping_generation` 0 to 1; native first use: 2 source revisions and 2 lineage rows |

Case tests. "Δ0" means every field of `DELTA_ZERO` is 0 and every financial table equals its pre-state row for row.

| Case | File | Branches and how they run | Expected (from `expected()`; key literals) |
|---|---|---|---|
| A07-01 | pg | WS-only and Bull-only public examples, one combined 4-member set, parser2 first use, native first use, and one branch whose worker reads descriptors from a catalog file (IMP-123 path); quotes and renderers not configured | Counts in O4; unmapped accounts reach `NEEDS_MAPPING` then `READY`; no BTC or valuation row invented. Native branch: today refused (IMP-007Z) |
| A07-02 | pg, http | Exact same-operation replay; new duplicate operation; source disabled and preview expired after success | Replay: all six fields 0 and no rows at all; new duplicate: receipts 1, audit 1, financial generations 0, outbox 0 |
| A07-03 | pg | Bull `[x,y]` then `[y,z]`, z = `0.005` | Heads x, y, z once each; no second y; future 008 `0.03500000` |
| A07-04 | pg | Equal time and quantity, distinct IDs x and y at `0.010` | 2 facts, 2 heads, future `0.02000000`; reimport of x Δ0 |
| A07-05 | pg | Missing-ID indistinguishable twins with identical file hashes | `CONFLICT`; Δ0; no hash-only identity |
| A07-06 | pg | T1 A10/B5 complete, then T2 A7; complete-empty; all, category and explicit scopes | Latest `s2`, complete base `s2`, T2 items `{A: 7}`, T1 retained, empty complete `{}`, stored synthetic zero rows 0 |
| A07-07 | pg | Partial T2 A7, empty partial, disjoint and overlapping scopes | Latest `s2`, complete base `s1`, B last seen `5`, B current `null`, empty partial is not zero, disjoint coexist, unresolved overlap `CONFLICT` |
| A07-08 | pg | Older T2 after T3 A8; equal UTC offsets; different same-time; parent-linked A9; foreign, missing, cyclic parents | Head after older `T3-r1`, older historical only, equal offsets same instant, unlinked same time `CONFLICT`, corrected head `T3-r2` with A `9` and prior `8` retained; invalid parents Δ0 |
| A07-09 | pg | TFSA/RRSP; two connections one account: mirror, independent, unresolved | No label merge; real accounts 2; mirror 1 economic group with 2 source evidences; independent 2; unresolved `CONFLICT`. Mirror and overlap: today unsupported (IMP-007Y, IMP-007X) |
| A07-10 | pg | Same ticker, different MIC and currency; BTC on two networks | Distinct instruments 4; no ticker or network merge |
| A07-11 | pg | BUY 0.010 + 0.020, transfer, balance, funding, optional third BUY 0.005, pending to completed to void and correction | Base eligible x, y (future `0.03000000`); with z eligible x, y, z (`0.03500000`); fees not added twice; contribution `null`; unlinked cancel `CONFLICT` |
| A07-12 | pg | Null and zero cost and fees, signed security, date-only, 1 sat, sub-sat, lifecycle rates | Nullness, tokens and precision survive staging, accept and restore; `0.00000001` kept; sub-sat `REJECTED`; no invented timestamp |
| A07-13 | pg | Quotes, FX and export backend absent; unknown format; unsupported profile; `PULL_API` | Supported CSV accepts facts only; unknown format rejected; `PULL_API` and unsupported profile unavailable; reference and renderer calls 0 |
| A07-14 | pg | Unknown first mapping, remap after raw deletion, real reparse after version or alias change | Remap gives a new immutable Plan and digest with no child call; real reparse needs a new upload; no archive reconstructed |
| A07-15 | pg, http | Alter raw, context, discovery, minimal, Plan, hash, ordinal, local ref, external ref, one at a time | Each rejected at its boundary; Δ0; no content in the error body |
| A07-16 | pg | Installation, availability, enablement, connection disable and re-enable (ABA) | New effect `import_stale`, Δ0; old matching receipt still replays after current authentication |
| A07-17 | pg | Mapping, authority and accepted generation change between preview and lock | `import_stale`, Δ0; old Plan not recomputed |
| A07-18 | http | Logout, credential disable, restore after queue or lock wait; expiry exactly at the deadline | Denied, Δ0, no private body; equality is expired |
| A07-19 | pg | Two users with the same IDs; pooled connection reuse after a failed transaction and a savepoint | Cross-scope rows 0; foreign and missing give the same nondisclosing result; no retained role or scope |
| A07-20 | pg | Two confirms in separate processes behind a barrier; cancel against commit in both orders; stale duplicate worker | Admissible effects 1; same-operation receipts 1; cancel first gives `CANCELLED` and no effect; commit first gives `COMMITTED` and the original receipt; late worker denied |
| A07-21 | pg, http | Accepted COMMIT acknowledgement lost (drop the client connection after commit); expire preview or change source or mapping; retry with the same and a new session; after restore | Same realm authenticated retry returns the original bytes and zero new effect; changed payload `operation_conflict`; fresh GET reads history; old-realm POST no effect. The restore branch needs a ready restored target (IMP-109) |
| A07-22 | pg | Fault after each entity, fact, head, lineage, generation, receipt, audit and outbox statement inside `accept_preview_v1` | Δ0 and every table and counter equal to the pre-state (method below) |
| A07-23 | pg | Forced serialization failure and deadlock; total deadline; counters at their maximum | At most 3 whole attempts within 20 s; no wrap, no partial commit, no hidden timeout success |
| A07-24 | pg | Two accounts or files where the last member fails or changes | Whole set Δ0; a smaller new set gives one ACCEPT receipt and event and one accepted-generation increment |
| A07-25 | pg | Crash, disconnect, cancel and expiry at each state and child boundary of the `failure-restore.md` fault table | Unproven raw gives `reupload_required`; a proven stage recovers by digest within its TTL; no terminal revival; old fence never publishes |
| A07-26 | pg, containment | Forbidden canaries in unused fields, comments, file name and `source_fields`, plus allowed typed markers | Canary count 0 in live responses, tables, `pg_wal` files copied out of the test container, `pg_dump`, worker, launcher and API logs and the backup archive, before and after cleanup; allowed typed values retained exactly |
| A07-27 | pg, http | Guessed raw handles, paths, symlinks, cross-job access | No file read; no path or payload in a response; Δ0 |
| A07-28 | http | Real ASGI: headers, chunks, deadlines, CL plus TE, short body, framing, output overflow; at, below and above each threshold | `413` over size, `411` missing length, `415` encoding, `408` timeout, `400` bad framing; raw limit `10485760`, payload limit `4194304`; over-limit output never decoded |
| A07-29 | containment | Effective network, host file, Docker socket, environment, read-only and privilege probes in the real child | Every denial observed; API and worker have no Docker socket; a missing control fails readiness; each platform not tested is `NOT RUN` |
| A07-30 | containment | CPU, memory, PIDs, stdout, stderr, wall clock, descendants, cancellation, cleanup failure | CPU rlimit 2 s, memory 256 MiB, PIDs 16, stderr 65536 bytes, wall 10 s; owned descendants reaped; no unrelated child touched; a failed cleanup keeps its quota |
| A07-31 | containment | Wrong peer, mTLS, job, image, nonce, fence; replayed or substituted output; arbitrary flags and paths | Unauthorized launches 0; no wrong-child cancel; no pull or build; journal holds 0 financial bytes |
| A07-32 | compat, plus the existing suites | Frozen providers, domain, parser and transport v1 source hashes; legacy CLI, Web, report and archive suites | Frozen bytes unchanged (hashes from the r7 bundle); `python -m unittest discover -s tests` green with the same skips as `main`; no legacy archive cleanup; no automatic profile enable |
| A07-33 | pg | Real per-role DML, column, DDL and EXECUTE probes; altered predecessor, inventory and roles; `migrate_ingestion` faults | Only declared functions allowed; no direct financial write; drift never ready; no stamp or repair |
| A07-34 | pg | One backup restored into two independently empty targets; corrupt, missing, foreign, dangling, newer, nonempty and uninitialized inputs; every barrier fault | Exact accepted input and Plan bytes; distinct new realms; bad targets never ready; expired unaccepted payloads purged before ready; no later write invented; old forms, jobs and sessions invalid. "Ready last" and receipt history on the restored target need IMP-109 |
| A07-35 | pg | Outbox consumer failure after acceptance; duplicate delivery | Acceptance preserved; 1 financial outbox event per effect; no render inside the commit; no second acceptance |
| A07-36 | http, pg | Error, log, DTO and locale precision; two API processes with concurrent quotas and rates; worker restart | Sets per user 8, per instance 64; parallel same user 1, instance 4; no float in finance; no raw or secret in an error; en-CA, zh-TW and zh-CN contracts unchanged |

A07-22 method: in the disposable test database only, as the bootstrap superuser, add one `AFTER INSERT` statement-level trigger per target table that raises when a session setting such as `imp007g.fault_table` names that table, run the confirm, then drop the triggers in the same test and assert the structure digest is back to its activated value (`_structure_digest`, as `test_postgres_ingestion_activation.py:288-290` reads it). Precedent: `tests/test_postgres_migration.py:1991-1994` installs triggers on synthetic databases. If the readiness or inventory guard refuses the confirm because of the test trigger, stop and ask; do not weaken a guard.

A07-20, A07-23 and A07-36 races: real separate processes or connections, ordered by explicit barriers (advisory locks or a pipe), never `sleep` timing. Repeat each race at least 20 times and record the count.

### Results document (AC-IMP-007G-02, -03, -05)

The section "Independent acceptance results (IMP-007G)" of `docs/web-v2-imports.md` holds:

- An environment record: `main` base and HEAD commits, OS, architecture, Docker engine version, PostgreSQL image digest, child image ID, Python version, the r7 index hash and the `tests/fixtures/ingestion/oracle.json` hash, the exact commands and the counts of tests run, skipped and failed.
- One row per case, A07-01 to A07-36: verdict `PASS`, `FAIL` or `NOT RUN`, the test ID that produced it, and for a FAIL the expected value, the observed value and the bug ticket. A case with several branches takes the worst branch verdict (FAIL over NOT RUN over PASS) and lists each branch.
- Platform rows for A07-29 and A07-30 kept separate: native Linux `amd64` (CI), Docker Desktop Apple Silicon (local, if the builder has it), native Linux `arm64` (`NOT RUN`, no runner; follow-up ticket per Decisions needed item 4 (a)), native Windows containers (`NOT RUN`: unsupported, r7 `runner.md`). Desktop evidence is never relabelled Linux.
- A plain statement of whether any FAIL falls in booking (A07-01 to 14), isolation (A07-19, 26, 27, 33) or races and faults (A07-20 to 25, 35), and that such a FAIL blocks OPS-015. Repeat that sentence in the PR description.
- No private data: synthetic fixtures only, no host paths, user names or account labels.

Classification follows Decisions needed item 1 (a): the product path exists and returns something other than the expected value, including a refusal by a known missing feature, is `FAIL`; a required environment is missing is `NOT RUN`. Never `PASS` from a mock, a skipped test or a developer self-test.

### Negative cases

Every "books nothing" branch asserts Δ0 and the exact pre-state, not only an error code. Every refusal asserts the closed error code and that the response body carries no payload bytes, path or canary. Every tamper branch changes exactly one boundary (`fixture-appendix.md`).

### Rollback

The PR adds tests, one document, CI steps and ticket files, and changes no runtime code or data. Reverting the squash commit removes everything. Test resources are disposable and owned by nonce and `isolation_id`; each test removes only what it created, and `scripts/postgres.py cleanup-test-environment --config <file>` removes recorded synthetic resources if a run is interrupted. Never run anything against a personal instance, volume or portfolio.

### Do not touch

- `src/`, `migrations/`, `scripts/`, `frontend/`, `docker/` and any deployment file. A defect is a bug ticket.
- `docs/specs/imp-007-r7/` and `tests/fixtures/ingestion/` (spec material; a change is a change to every ticket that relies on it).
- Existing tests and their CI expected-skip counts, except adding steps for the new files. Do not mark an existing test skipped or expected-failure.
- Other tickets' files: file new tickets instead (tickets/README.md, "Edit only your own ticket file").

### Stop and ask if

- A value `expected()` derives from the fixtures disagrees with a literal in `case-matrix.json` or r7 `oracle.json`, or `canonical()` cannot reproduce a fixture digest. Do not choose either side.
- A merged owner decision changed an r7 threshold (for example a limit in A07-28, A07-30 or A07-36) so that the r7 literal and the merged behaviour differ for a reason a ticket records. The approved oracle is still r7; the owner decides how to record it.
- A case can only run by changing production code, a fixture, a guard or an existing test.
- A test-side fault trigger, role probe or canary scan would need access beyond the disposable synthetic database and containers.
- A FAIL's root cause is already being fixed under a live claim, so a new bug ticket would duplicate it (Decisions needed item 2 covers the default).
- `scripts/run_gated_tests.py` does not count expected failures as the plan assumes, or a new job cannot meet its time limit.
- Any result would need a private file, account, real portfolio or owner configuration.

### Verify

- `python3 scripts/tickets.py spec IMP-007G --base origin/main`
- `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v` (core suite, includes the oracle and compat tests)
- `KURAFOLIO_INGESTION_TEST=1 KURAFOLIO_TEST_ISOLATION=<isolation_id> KURAFOLIO_TEST_PORT=<port_base> PYTHONPATH=src .venv/bin/python scripts/run_gated_tests.py --expect-skipped 0 -- discover -s tests -p 'test_imp007g_pg.py'`
- The same for `test_imp007g_http.py`.
- `KURAFOLIO_LAUNCHER_TEST=1 KURAFOLIO_LAUNCHER_CHILD_IMAGE=<image id from python scripts/check_pr_image.py> PYTHONPATH=src .venv/bin/python scripts/run_gated_tests.py --expect-skipped 0 -- discover -s tests -p 'test_imp007g_containment.py'`
- `.venv/bin/python scripts/check_language.py`, `.venv/bin/python scripts/check_publication.py --staged`, `python3 scripts/tickets.py check`, `python scripts/check_pr_image.py`.

### Amendment 1 (2026-12-20): A07-07 scope variants

The owner chose Decisions needed item 5 (a): these inputs are fixed here, and the builder uses exactly these and no others. They extend the "only explicit overrides from the case matrix" rule for A07-07 only. The main A07-07 branches (partial T2 A7, empty partial) still use the published fixtures unchanged.

Evidence for the shape and the rule (merged, `origin/main` at `7e6c9a3`): `docs/specs/imp-007-r7/codec-schema.json` `$defs/InstrumentScope`; `src/kurafolio/ingestion/codec.py:145-149` (`all`: no IDs, null category; `category`: no IDs, non-null category; `instruments`: one or more sorted IDs, null category); `docs/specs/imp-007-r7/reconciliation.md:37,50-51`; disjointness in `src/kurafolio/persistence/ingestion_schema.py:1236-1239` and `src/kurafolio/ingestion/review_bundle.py:517-523` (two `category` scopes with different categories, or two `instruments` scopes with no shared instrument, are disjoint; every other pair overlaps, including mixed tags).

Base fixtures, from `tests/fixtures/ingestion/oracle.json`: seed `snapshot-t1-native.json` and `snapshot-t1-minimal.json` first (complete, `scope_id` `positions`, `observation_id` `s1`, A `10`, B `5`, scope `all`). In every variant, asset local ID `"0"` is A and `"1"` is B (both `SECURITY`, `CAD`, `XTSE`), in both the minimal and native fixtures. Each variant set starts from a fresh state with T1 seeded.

How each variant is built: copy the named T2 fixture pair (native and minimal). Change only the coverage entry's `instrument_scope`, `scope_id` and `observation_id`, and for the second-connection branches the connection and alias as stated. Apply the same change to the native `instrument_scope` (`{"tag", "category", "instruments": [<instrument refs of the same assets, sorted>]}`) and to the minimal `instrument_scope` (`{"tag", "category", "asset_local_ids": [<sorted>]}`). Recompute every digest that covers a changed body with `canonical()` from `tests/test_imp007g_support.py`. The linked fields listed in Amendment 2 change with them (amended 2026-12-20). Nothing else changes: positions, quantities, times, revisions and status stay as published.

| Variant | Set 1 (accepted first) | Set 2 | Expected |
|---|---|---|---|
| V1 category disjoint | `snapshot-t2-partial` pair; scope `{tag: category, category: SECURITY}`; `scope_id` `positions-security`; `observation_id` `s2-security` | `snapshot-t2-empty-partial` pair; scope `{tag: category, category: CASH}`; `scope_id` `positions-cash`; `observation_id` `s2-cash` | Both sets accepted, one ACCEPT receipt each; two partial heads coexist and neither replaces the other; T1 `s1` stays the complete base for the `all` domain; A latest `7` in the SECURITY domain; B current `null`, B last seen `5`; the CASH domain empty partial is not zero; stored synthetic zero rows 0 |
| V2 explicit disjoint | `snapshot-t2-partial` pair; scope `{tag: instruments, asset_local_ids: ["0"]}` (A); `scope_id` `positions-a`; `observation_id` `s2-a` | `snapshot-t2-empty-partial` pair; scope `{tag: instruments, asset_local_ids: ["1"]}` (B); `scope_id` `positions-b`; `observation_id` `s2-b` | As V1: both accepted, two heads coexist, `s1` complete base, B current `null`, B last seen `5`, no zero row |
| V3 explicit overlap, two connections | `snapshot-t2-partial` pair from the published connection `10000000-0000-4000-8000-000000000030`; scope `{tag: instruments, asset_local_ids: ["0","1"]}`; `scope_id` `positions-ab`; `observation_id` `s2-ab` | `snapshot-t2-empty-partial` pair from a second connection `10000000-0000-4000-8000-000000000031`, kind `FILE_IMPORT`, provider `synthetic.qa`, its alias mapping `source_account_key` `investment` to the same account; scope `{tag: instruments, asset_local_ids: ["0"]}`; `scope_id` `positions-a`; `observation_id` `s2-a` | Set 1 accepted. Set 2: `CONFLICT` with no authority choice; it never reaches `READY`; Δ0 |
| V4 mixed-tag overlap, two connections | As V3 set 1, but scope `{tag: category, category: SECURITY}`; `scope_id` `positions-security`; `observation_id` `s2-security` | As V3 set 2 (connection `...031`), scope `{tag: instruments, asset_local_ids: ["0"]}`; `scope_id` `positions-a`; `observation_id` `s2-a` | As V3: set 2 `CONFLICT`, Δ0 |
| V5 overlap, one connection | V3 set 1 | V3 set 2 scope and keys, but from the published connection `...030` | `CONFLICT` per `reconciliation.md:51`; Δ0. Record what is observed |

Raw input (amended 2026-12-20 by Amendment 2): the native discovery JSON is the payload for V1 to V5, and the raw bytes are the published snapshot CSV bytes, unchanged. No CSV encoding of a category or explicit scope exists in merged code: parser2 discovery always emits scope `all` (`src/kurafolio/ingestion/discovery.py:461`), only native discovery carries a domain scope (`discovery.py:229-231`), and nothing under `src/` parses the snapshot CSVs. Do not invent a CSV column or value; record the CSV form as not applicable.

Two branches for each variant:

- Upload branch: upload the variant through the upload route and worker. The worker refuses native members before launch today (IMP-007Z), so record the branch as `FAIL` under Decisions needed item 1 (a), observed `import_evidence_unsupported`, with the bug ticket for the IMP-007Z root cause (item 2 (a)), and mark the test `@unittest.expectedFailure` (item 3 (a)).
- SQL-level branch: admit the variant's minimal evidence through native admission for its own namespace context, as `test_admit_accepts_native_evidence_for_its_own_namespace_context` in `tests/test_postgres_migration.py` does, then prepare, decide and confirm through the gateway functions. This branch gives the reconciliation verdict for the table above. If V3 or V4 ends in a database refusal of the Plan instead of a `CONFLICT` review, record `FAIL` with that observed code; the root cause is the one IMP-007X describes.

O4 covers V1 to V5: `expected('A07-07', <variant>)` returns the values in the Expected column, built from these literals and the base fixture rows, never from production code.

Results document: label every A07-07 V1 to V5 row "planner-authored inputs (IMP-007G Build plan, Amendments 1 and 2), not r7-frozen vectors", next to its verdict, and add the raw-bytes statement of Amendment 2.

Stop and ask if: a variant fails `codec.py` shape validation as written; the native fixture's instrument references cannot be mapped one to one onto asset local IDs `"0"` and `"1"`; or the second connection cannot be added without changing a published fixture file.

### Amendment 2 (2026-12-20): linked fields, connection references and raw bytes for the A07-07 variants

Amendment 1 changed the coverage `observation_id` without the fields merged code links to it, so every V1 to V5 copy failed validation (Decisions needed item 6). This amendment keeps the same variants, scopes, connections and expected results.

Linked fields (precedent, accepted by the orchestrator). Merged rules on `origin/main` at `7e6c9a3`: in Minimal, each record needs a coverage entry with its `observation_id` (`src/kurafolio/ingestion/codec.py:398-401`), and each snapshot's coverage `observation_id` and each position's `identity.observation_id` must equal `snapshot.source_id` (`codec.py:524-537`); in native discovery, each snapshot's coverage reference is resolved through a selector built from the coverage row's `scope_id`, `observation_id` and `revision` (`src/kurafolio/ingestion/discovery.py:215-225`), and the frozen domain validator `decode_domain_v1` checks the same link. In each copy, with `<obs>` and `<scope_id>` the variant's values from the Amendment 1 table:

- Minimal copy: `coverage[0]` `instrument_scope`, `scope_id = <scope_id>`, `observation_id = <obs>` (as Amendment 1); every `snapshots[].source_id = <obs>`; every `records[].identity.observation_id = <obs>` (only the t2-partial copy has a record, the position for A).
- Native copy (the discovery `domain`): `coverage[0]` `instrument_scope` (`instruments` = instrument references `10000000-0000-4000-8000-000000000101` for `"0"` and `...102` for `"1"`, sorted), `scope_id`, `observation_id`; every `snapshots[].source_id = <obs>`; every `snapshots[].coverage[].selector.source_id = <scope_id>` and `.observation_id = <obs>`; every `snapshots[].items[].identity.source.observation_id = <obs>`.
- Connection references, set 2 of V3 and V4 only: replace `10000000-0000-4000-8000-000000000030` with `10000000-0000-4000-8000-000000000031` in every connection reference of the native domain: `connections[].id`, `aliases[].connection`, `coverage[].connection`, `snapshots[].connection`, `snapshots[].coverage[].selector.connection` and `snapshots[].items[].identity.source.connection`. The Minimal copy has no connection field; create that set on connection `...031`, so its child context namespace names `...031`. V5 keeps `...030`.
- Unchanged: position `identity.source_id` (`A`), every `revision`, times, quantities, status, ephemeral snapshot and fact IDs, accounts and assets.
- Digests: recompute every digest over a changed body with `canonical()`, including the Minimal `provenance.discovery_sha256` (the hash of the changed discovery payload).

Raw bytes (owner, 2026-12-20, Decisions needed item 6). The SQL-level native admission branch passes the published snapshot CSV bytes unchanged as `raw` (`snapshot-t2-partial.csv` or `snapshot-t2-empty-partial.csv` from `tests/fixtures/ingestion/oracle.json`); `admit_native` requires `provenance.raw_sha256 == sha256(raw)` (`discovery.py:136-142`), so the published `raw_sha256` stays valid. Only the typed scope is planner-authored. The upload branch uses the same raw bytes.

Results document: for every A07-07 V1 to V5 row, state that the raw CSV bytes are the published all-scope snapshot CSV while the typed scope is the variant's category or explicit scope, so raw and typed scope do not match, and that these are test-only, planner-authored inputs, not r7-frozen vectors.

O4 three-way probe: `tests/test_imp007g_oracle.py` adds one check per variant copy (V1a, V1b, V2a, V2b, V3a, V3b, V4a, V4b, V5b; V5a is V3a) that the Minimal copy passes `decode(..., 'Minimal')`, the native domain passes `decode_domain_v1`, and `_native_projection` of the native copy equals the Minimal copy in `accounts`, `assets`, `coverage`, `snapshots` and `records`. These calls only prove the inputs are well formed; they never compute an expected value, so the O2 import rule does not apply to `tests/test_imp007g_oracle.py` (it still applies to `tests/test_imp007g_support.py`). A planner probe on 2026-12-20 passed all nine copies with these edits and failed all nine with Amendment 1 alone.

### Amendment 3 (2026-12-20): publishable paths, A07-06 and A07-01 inputs, and a general construction rule

Decisions needed items 7, 8 and 9 (resolved 2026-12-20). This amendment replaces the two unpublishable paths everywhere above and fixes the remaining inputs, so that no case waits for another planner round.

#### Paths (item 8, precedent)

- The helper is `tests/test_imp007g_support.py`; the earlier name `tests/imp007g_oracle.py` is not used. `scripts/check_publication.py:202-204` admits a depth-2 `tests/` file only when its name starts with `test_` and ends with `.py`. Precedent: `tests/test_identity_support.py` is a `test_`-prefixed helper with a base class and no test methods, imported by eight test modules. O2 checks the AST of `tests/test_imp007g_support.py`. `tests/test_imp007g_oracle.py` keeps its name.
- The results go in a new section, "Independent acceptance results (IMP-007G)", of `docs/web-v2-imports.md`, which `PUBLIC_DOCS` in `scripts/check_publication.py` lists; no separate results document is created. This meets AC-IMP-007G-02 ("committed under `docs/`"). Precedent for a committed evidence table in an allowlisted document: the platform matrix in `docs/web-v2-import-worker.md`. The "Remaining acceptance" paragraph of the same file links to the new section.
- Do not change `scripts/check_publication.py`.

#### A07-06 category and explicit complete scopes (item 7, owner)

Variants C1 to C4 follow every rule of Amendments 1 and 2: the same linked-field edits, raw bytes = the published CSV bytes unchanged (`snapshot-t2-complete.csv` or `snapshot-t2-empty-complete.csv`), the planner-authored label and the raw/typed scope mismatch statement in the results, an upload branch recorded `FAIL` under IMP-007Z, a SQL-level native admission branch, and the O4 three-way probe. Each starts from a fresh state with T1 seeded (`snapshot-t1` pair: scope `all`, complete, `s1`, A `10`, B `5`). The main A07-06 branches (published T2 complete and complete-empty, scope `all`) are unchanged.

| Variant | Base pair | Scope; `scope_id` / `observation_id` | Expected |
|---|---|---|---|
| C1 | `snapshot-t2-complete` | `{tag: category, category: SECURITY}`; `positions-security` / `s2-security` | SECURITY domain: latest = complete base = `s2-security`, items {A: 7}; `all` domain stays `s1` {A: 10, B: 5}; stored synthetic zero rows 0 |
| C2 | `snapshot-t2-empty-complete` | `{tag: category, category: CASH}`; `positions-cash` / `s2-cash` | CASH domain: empty complete valid, latest = complete base = `s2-cash`, items {}; `all` domain unchanged; zero rows 0 |
| C3 | `snapshot-t2-complete` | `{tag: instruments, asset_local_ids: ["0"]}`; `positions-a` / `s2-a` | {A} domain: latest = complete base = `s2-a`, items {A: 7}; `all` domain unchanged; zero rows 0 |
| C4 | `snapshot-t2-empty-complete` | `{tag: instruments, asset_local_ids: ["1"]}`; `positions-b` / `s2-b` | {B} domain: latest = complete base = `s2-b`, items {}, no B zero row; `all` domain keeps B `5`; zero rows 0 |

The coexistence of each variant with the T1 `all` head follows the coverage domain key, which includes the scope selector (`docs/specs/imp-007-r7/reconciliation.md:37`), as V1 already assumes. A planner probe on 2026-12-20 passed C1 to C4 with these edits (Minimal decode, `decode_domain_v1`, projection equals Minimal). O4's three-way probe covers C1 to C4.

#### A07-01 combined set (item 7, owner)

The cap is 1 to 4 members per set (`docs/specs/imp-007-r7/ingestion-api.md:11`; Create schema `maxItems` 4 in `src/kurafolio/ingestion/contracts.py:110`). Two parts:

1. Frozen r7 combined vector, SQL level: the two `mixed-set` members (`minimal-parser2.json` and `snapshot-t2-complete-minimal.json`) with `mixed-set-decisions.json`, asserted against `mixed-set-expected.json`: inserted rows `accepted_inputs` 2, `accepted_plans` 1, `activity_heads` 1, `snapshot_heads` 1, `foundation_accounts` 3, `foundation_instruments` 4, `foundation_issuers` 0, `mappings` 7, `lineage` 6, `source_revisions` 6, `authority_links` 0, `receipts` 1, `audit` 1, `outbox` 1; `accepted_generation_delta` 1, `mapping_generation_delta` 1. Any required member invalid: every listed count 0.
2. Four-member cap set: one set of exactly four members, each on its own connection: the two `mixed-set` members, the public `examples/data/wealthsimple-holdings.csv` and the public `examples/data/bull-orders.csv`. WS and Bull are parsed by the in-process launcher (`_InProcessLauncher`) and admitted at SQL level. Every first-use mapping decision creates a new target; no member maps to an entity another member proposes (r7 B07-07: no fuzzy matching). Expected: the mixed-set inserted rows above plus the case-matrix WS counts (accounts 3, instruments 5, new mapping rows 8, source revisions 11, snapshot heads 3, positions 6, activity heads 0) plus the case-matrix Bull counts (accounts 2, instruments 3, new mapping rows 5, source revisions 6, activity heads 3, eligible BUYs 2); receipts 1, audit 1, outbox 1, `accepted_generation` +1 and `mapping_generation` +1, each once for the set and not summed. A create with a fifth member is refused by the Create schema with Δ0. The upload branch of the four-member set is `FAIL` under IMP-007Z (it contains a native member), recorded as for the A07-07 variants. If the review offers no way to give each member its own new targets, record `FAIL` with the observed review.

Label part 2 planner-authored in the results; part 1 is an r7 frozen vector.

#### General construction rule (item 9, owner)

Applies to every branch whose r7 `oracle.json` `given` literals are not already a complete fixture: A07-08 (O07-09, O07-10), A07-09 (O07-11), A07-10 (O07-21), A07-11 (O07-12, O07-13, O07-22) and A07-12 (O07-15), and any other branch in the same position. The builder constructs each input deterministically:

1. Base fixture: snapshot branches (A07-08, the signed-security branch of A07-12) start from the `snapshot-t2-complete` pair; activity branches start from the parser2 trade fixture (`trade.csv`, `parser2.json`, `minimal-parser2.json`); A07-10 starts from the `snapshot-t1` pair with asset fields overridden.
2. Literal values come only from the cited O07 `given` and the case-matrix action.
3. Fixed defaults for anything those do not give: accounts `source_account_key` `tfsa` with label `TFSA` and `rrsp` with label `RRSP`, both role investment; connections c1 = `10000000-0000-4000-8000-000000000030` and c2 = `10000000-0000-4000-8000-000000000031` (as Amendment 2); the BTC balance observation is a CRYPTO BTC (network `bitcoin`) holdings position of `0.03000000`; the transfer is an activity with `source_type` `transfer`; funding is `source_type` `deposit`, CAD `2200.00`, direction `in`.
4. Linked fields change as the merged validators require (the Amendment 2 rule), and every digest over a changed body is recomputed with `canonical()` from `tests/test_imp007g_support.py`.
5. Probe: native copies pass the O4 three-way probe; parser2 copies pass Minimal decode, and parser2 admission where a raw form exists.
6. Raw bytes: parser2 branches rewrite the raw CSV consistently in the `trade.csv` grammar (`id,created_at,completed_at,payin_cad,payout_btc,unused`), as the A07-03 action directs; native branches keep the published raw bytes, with the raw/typed mismatch statement.
7. Label every such row planner-authored (IMP-007G Build plan, Amendment 3) in the results.
8. A literal or default that cannot be represented under the codec schema is recorded `FAIL` with the observed validation error, and gets a bug ticket under Decisions needed item 2 (a). It is not a reason to stop.

### Amendment 4 (2026-12-20): A07-35 delivery and other cases on inactive or unbuilt interfaces

Decisions needed item 10 (owner) and the planner's scan of A07-20 to A07-36 (precedent, accepted by the orchestrator after checking `origin/main` at `7e6c9a3`).

#### A07-35 (item 10, owner)

In 007 no consumer exists: "Consumer failure cannot undo COMMIT; no consumer/valuation/report work is activated here" (`docs/specs/imp-007-r7/protocol-appendix.md:51`). Merged code keeps every `wl_ingestion.outbox` row undispatched: the CHECK `dispatched_at IS NULL` and the `_outbox_guard_v1` trigger on INSERT, UPDATE and DELETE (`src/kurafolio/persistence/ingestion_schema.py`). The existing dispatcher (`src/kurafolio/persistence/outbox.py`) reads and updates `wl_pg.outbox`, the foundation outbox; it does not test this path and is not used. A07-35's expected values (`acceptance.md` A07-35; matrix `accepted_effect` `preserved`, `financial_outbox_per_effect` 1, `render_inside_commit` false, `second_acceptance` false; `failure-restore.md` "Outbox consumer/rendering failure") concern acceptance staying intact. Verify the 007 contract as written, with no runtime change, on the first-use fixtures:

| Branch | What happens | Expected |
|---|---|---|
| B1 consumer disabled or failing | No consumer runs. A read-only test double in `tests/test_imp007g_pg.py`, connected as the ordinary financial role (SELECT only, `sql-appendix.md:31`), reads the event and then raises; done before and after ACCEPT | Acceptance preserved (receipt, heads and generations equal the first-use expected values); exactly 1 `wl_ingestion.outbox` row for the receipt; `dispatched_at` NULL |
| B2 duplicate delivery | The double reads the same event twice | Same `id`, `payload_digest` and `payload_bytes`; 0 new rows; no second receipt or head change |
| B3 redelivery attempts through SQL | INSERT of a copy, UPDATE of `dispatched_at`, DELETE, each as the gateway, worker and runtime roles | Refused (`import_invalid` or no privilege); Δ0 |
| B4 render inside the commit | ACCEPT with quote, FX and report backends unavailable and patched to raise if called; plus a static check that the ingestion accept path imports no report or render module | ACCEPT succeeds; render and reference calls 0 |
| B5 replay | Exact same-operation retry; then a new operation on the same preview | Retry: 0 new outbox rows (as A07-02). New operation: refused; outbox stays 1 |

The double never writes and grants no delivery authority; do not add a dispatcher, grant or guard change. Results-row note: "Dispatch and consumer retry are outside 007 (`protocol-appendix.md:51`); the double is read-only and grants no delivery authority. A real consumer's own retry needs acceptance under the ticket that activates it." A07-35 may be `PASS`; it is `FAIL` only if a branch observes otherwise.

#### Other cases (scan, precedent)

- A07-21 restore branch, A07-34 "ready last" and receipt history on the restored target, and A07-18's "restore after wait" branch: no command ends the restore quarantine (IMP-109, `backlog`). Record each such branch `FAIL` with the observed `instance_not_ready` refusal, under the IMP-109 root-cause bug ticket (Decisions needed items 1 (a) and 2 (a)). Everything up to quarantine (two empty targets, barrier faults, refusals, realm rotation, old sessions invalid) runs and gets its own verdict.
- A07-23: no gap. The retry and deadline are merged in `src/kurafolio/persistence/ingestion_store.py:49-83` (3 attempts on 40001/40P01 within the deadline). Inject 40001 and 40P01 with the A07-22 test-trigger method.
- A07-30: no gap. Merged limits equal the r7 literals: `src/kurafolio/ingestion/launcher_engine.py:24-25` (`--memory 268435456`, `--pids-limit 16`, `--ulimit cpu=2:2`); stderr limit 65536 (`src/kurafolio/ingestion/runner_client.py:135`).
- A07-25: no gap. The late launcher proof (IMP-007Q) is not merged, but A07-25's expected values do not include slot release; record slot behaviour as observed.
- A07-29 and A07-31: no gap. Use the merged containment and readiness harnesses (`tests/test_ingestion_containment.py`, `tests/test_ingestion_readiness.py`); native Linux `arm64` per Decisions needed item 4 (a).
- A07-36 "all 3 locale contracts preserved": the import UI (APP-011D) is not merged, so V2 import errors are code-only DTOs with no locale copy. Assert that the error DTOs carry codes only, and run the existing en-CA, zh-TW and zh-CN locale suites unchanged.

## Plan

- [x] Owner answers Decisions needed items 1 to 4 (2026-12-19, all option (a)).
- [x] Session 1: `tests/test_imp007g_support.py` and `tests/test_imp007g_oracle.py` (O1 to O4); the "Independent acceptance results (IMP-007G)" section of `docs/web-v2-imports.md` with all 36 rows `NOT RUN`.
- [x] Session 2: booking A07-01 to 07 in `test_imp007g_pg.py`, including the A07-07 variants V1 to V5 of Amendments 1 and 2, the A07-06 variants C1 to C4 and the A07-01 combined and four-member sets of Amendment 3.
- [x] Session 3: booking A07-08 to 14, with inputs built by the Amendment 3 general construction rule.
- [x] Session 4: tampering and staleness A07-15 to 18; isolation A07-19, 27, 33.
- [x] Session 5: races and faults A07-20 to 25, 35 (A07-35 branches B1 to B5 of Amendment 4).
- [x] Session 6: restore A07-34 and the restore branch of A07-21 and A07-12; IMP-109 branches per Amendment 4.
- [x] Session 7: HTTP A07-28, 36; canaries A07-26.
- [x] Session 8: containment A07-29 to 31 (Linux CI and Desktop rows); compatibility A07-32.
- [ ] Session 9: CI steps (item 3), results table final, bug tickets for every FAIL, docs status paragraph, PR with the OPS-015 statement, independent QA and Architect review.

## Decisions needed

Only the owner answers. All four items were answered on 2026-12-19.

1. **How to classify a case that hits a known missing feature, and whether to wait for some fixes first.** At first writing IMP-123 made every upload through a catalog-file worker fail (fixed in #204 since); IMP-109, IMP-007Z, IMP-007Y and IMP-007X leave parts of A07-01, 09, 14, 21 and 34 unbuilt (Context, "State of main").
   - (a) **Recommended.** Run now. A product path that returns something other than the approved expected value, including a refusal from a missing feature, is `FAIL` with the observed code; only a missing environment is `NOT RUN`. Booking and restore FAILs from these gaps then block OPS-015, which is the honest state, and the automated tests show when each gap closes. Scope: several bug tickets (item 2).
   - (b) As (a), but first add IMP-123 to `depends_on`, because a one-line, already planned fix would otherwise turn the whole booking group into FAIL for one cause when run against a deployed worker configuration. Changing `depends_on` needs the owner's confirmation in the Log. The other gaps stay FAILs.
   - (c) Add IMP-123, IMP-109, IMP-007Z, IMP-007Y and IMP-007X to `depends_on` and run once they merge. Fewer FAILs, but no acceptance evidence until several backlog tickets without plans are built.
   - (d) Record cases that need an unbuilt feature as `NOT RUN`. Cheaper, but r7 `acceptance.md` says mandatory groups must actually run or their scope stays blocked, and NOT RUN in booking would not block OPS-015 under AC-IMP-007G-05, which hides the gap.
   - Trade-off between (a) and (b): (b) delays the start until IMP-123 merges (it is `ready` with a Build plan). Booking tests that inject descriptors, as `tests/test_postgres_worker.py` does, run either way; IMP-123 only affects the catalog-file path. Since IMP-123 merged (#204), the catalog-file branch of A07-01 is expected to pass; booking otherwise runs through injected descriptors, as `tests/test_postgres_worker.py` does.

   **Resolved 2026-12-19: option (a).** The owner chose, in the orchestrator session: "Run now, record as FAIL (Recommended)" (translated from Traditional Chinese). No `depends_on` change.

2. **Bug tickets for FAILs whose cause already has a ticket.** AC-IMP-007G-05 asks for a bug ticket that names the case, the expected and the observed value. The existing tickets (IMP-123, IMP-109, IMP-007Z, IMP-007Y, IMP-007X) do not name A07 cases, and this ticket may not edit them.
   - (a) **Recommended.** One new bug ticket per distinct root cause, listing every affected case with its expected and observed value and naming the existing owning ticket in Context and `depends_on`. The new ticket closes when the owning ticket merges and its A07 tests pass. Keeps AC-05 literal without editing other tickets.
   - (b) No new ticket where one exists; the results table cites the existing ticket, and the owner or a later planning session adds the A07 detail to it. Fewer tickets, but AC-IMP-007G-05 is not met as written until that edit lands.

   **Resolved 2026-12-19: option (a).** The owner chose, in the orchestrator session: "Open one new bug ticket per root cause (Recommended)" (translated from Traditional Chinese).

3. **How the new tests run in CI (AC-IMP-007G-06), and how a FAIL case behaves there.** A test that asserts the approved value fails while the defect exists, which would make every PR red.
   - (a) **Recommended.** Add `test_imp007g_pg.py` and `test_imp007g_http.py` as two steps of the existing `postgres-ingestion` job and `test_imp007g_containment.py` as a step of `launcher-readiness`, each through `run_gated_tests.py --expect-skipped 0`. Mark each FAIL test `@unittest.expectedFailure` with the bug ticket in its docstring. CI stays green, the FAIL stays visible, and the fix ticket must remove the marker because an unexpected success fails the run. Cost: the `postgres-ingestion` job's 15-minute limit may need raising; IMP-113 and IMP-107 flakiness is shared.
   - (b) A new separate `imp-007-acceptance` job with its own time limit, same markers. Isolates time and flakiness from the existing job; one more required check to configure.
   - (c) No CI wiring: documented opt-in commands only, run by hand and by OPS-015. AC-IMP-007G-06 asks for automation "so they run again in CI", so (c) meets it only partly.

   **Resolved 2026-12-19: option (a).** The owner chose, in the orchestrator session: "Add to the existing jobs, FAIL uses expectedFailure (Recommended)" (translated from Traditional Chinese). A job timeout may be raised.

4. **Native Linux `arm64` evidence for A07-29 and A07-30.** r7 `acceptance.md` requires evidence per declared platform and architecture; the launcher declares `amd64` and `arm64` (`docs/web-v2-import-worker.md`), and CI runs only `linux/amd64`.
   - (a) **Recommended.** Record native Linux `arm64` as `NOT RUN` with the reason, and run the Docker Desktop Apple Silicon row locally if the builder has it, recorded as Desktop evidence. A NOT RUN in limits and containment does not block OPS-015 under AC-IMP-007G-05. File a follow-up ticket for an `arm64` CI runner.
   - (b) Add an `ubuntu-24.04-arm` job for `test_imp007g_containment.py` in this ticket. Full evidence now; more CI scope and runner cost in a review ticket.

   **Resolved 2026-12-19: option (a).** The owner chose, in the orchestrator session: "Record as NOT RUN, open a follow-up ticket (Recommended)" (translated from Traditional Chinese).

5. **Which fixture overrides define the A07-07 scope branches for O4?** The Build plan permits only explicit overrides from the case matrix, applied to both raw CSV and the expected typed shape. The A07-07 action says to clone category and explicit scopes for disjoint and overlapping variants, but does not give the category, asset membership or raw representation for either variant. The referenced snapshot Minimal fixtures have `instrument_scope.tag = "all"`; their CSV rows use `scope=positions`. O07-07 and O07-08 specify all-scope partial and empty snapshots, not the category or explicit variants. Which frozen values and raw representation should `materialize()` use for the two branches, or may the builder define deterministic test-only inputs under the existing acceptance contract?

   **Resolved 2026-12-20: option (a).** The owner chose, in the orchestrator session: "(a) The planner fixes the test inputs in the Build plan (Recommended)" (translated from Traditional Chinese). Build plan Amendment 1 holds the inputs.

6. **Which linked identity fields may change in Amendment 1?** The amendment changes the coverage observation ID from `s2` but permits no related changes to snapshot or position fields. Both unmodified V1 Minimal inputs decode successfully. Applying exactly the authorized coverage edits in memory makes the populated SECURITY set fail with `import_invalid` at `$.records[].coverage` and the empty CASH set fail with `import_invalid` at `$.snapshots[].coverage_local_ids`. The snapshot `source_id` and populated position `identity.observation_id` still contain `s2`. The native snapshot also carries a coverage selector with the original `positions`/`s2` keys. Should the amendment authorize updating the linked identities and native coverage selectors in each copy (and specify which connection references change), or prescribe other fixture inputs? No published fixture or guard was changed.

   **Resolved 2026-12-20.** Linked identities, native selectors, connection references, digests and the O4 three-way probe: `precedent`, accepted by the orchestrator after checking `src/kurafolio/ingestion/codec.py:398-401`, `:524-537` and `src/kurafolio/ingestion/discovery.py:136-142`, `:215-225` on `origin/main` at `7e6c9a3`. Raw bytes: `owner`; the owner answered in the orchestrator session on 2026-12-20: "Keep the published CSV raw bytes as they are (Recommended)" (translated from Traditional Chinese). Build plan Amendment 2 holds both.

7. **What inputs should O4 use for branches outside the published vectors?** A07-06 requires complete and complete-empty snapshots for all, category and explicit scopes. The matrix names the published T1/T2 complete and empty-complete pairs, all of which use `instrument_scope.tag = "all"`. The amendments authorize scope overrides for A07-07 only, with partial inputs and a raw/typed mismatch approved for that case. Which concrete scope, instrument membership, linked identities and raw binding should the complete-scope branches use? Likewise, which four members and independent expected effects define A07-01's combined set? Its named `mixed-set-plan.json` and `mixed-set-expected.json` describe two members, not four. Please distinguish fixed vectors from cases where the builder may construct deterministic test inputs under the frozen contract.

   **Resolved 2026-12-20: option (a), owner.** The owner chose, in the orchestrator session: "(a) C1 to C4 variants + mixed-set + four-member set (Recommended)" (translated from Traditional Chinese). Build plan Amendment 3 holds the A07-06 variants C1 to C4 and the two-part A07-01 specification.

8. **Which publication-approved paths may hold the oracle and results?** The required staged publication check rejects the two exact paths named in the Build plan, `tests/imp007g_oracle.py` and `docs/web-v2-import-acceptance.md`, as outside the public allowlist. Changing the allowlist in `scripts/check_publication.py` is outside this ticket's scope. Specify compliant locations, or arrange a separate approved allowlist change. The builder did not bypass the guard.

   **Resolved 2026-12-20: option (a), precedent**, accepted by the orchestrator after checking on `origin/main` that `tests/test_identity_support.py` is a helper with a base class and no test methods, imported by eight test files, and that `web-v2-imports.md` is in `PUBLIC_DOCS` of `scripts/check_publication.py` (depth-2 `tests/` rule at lines 202-204). The helper becomes `tests/test_imp007g_support.py`; the results go in a new section of `docs/web-v2-imports.md` (Build plan Amendment 3).

9. **How are inputs built for branches whose r7 `given` literals are not a complete fixture?** Found by the planner's scan in round 3: A07-08, A07-09, A07-10, A07-11 and A07-12 have only elementary literals in r7 `oracle.json` (`given` of O07-09 to O07-15, O07-21, O07-22), and the rule "overrides only from the matrix" does not cover their asset, kind or account-label fields.
   - (a) **Recommended.** A general construction rule with fixed defaults, written in the Build plan.
   - (b) Answer case by case in further amendments; no planner rounds remain in this routing session.
   - (c) Frozen r7 vectors for each case; needs Gate A and a separate ticket.

   **Resolved 2026-12-20: option (a), owner.** The owner chose, in the orchestrator session: "(a) Adopt the general construction rule (Recommended)" (translated from Traditional Chinese). Build plan Amendment 3 holds the rule and its defaults.

10. **What interface should the A07-35 consumer-failure and duplicate-delivery branches exercise?** The Build plan calls for an outbox consumer failure and duplicate delivery after a real financial commit. The r7 SQL appendix says `facts.accepted.v1` events remain undispatched in 007 and grant no delivery authority. The protocol appendix explicitly leaves the consumer inactive. The existing dispatcher uses `wl_pg.outbox`, not `wl_ingestion.outbox`. What should produce the observed failure and redelivery for the ingestion event without adding runtime code, changing a guard, or claiming that the unrelated dispatcher tested this path? This is a delivery-interface question, not input construction under Amendment 3.

   **Resolved 2026-12-20: option (a), owner.** The owner chose, in the orchestrator session: "(a) Verify against the 007 contract, without changing runtime code (Recommended)" (translated from Traditional Chinese). Build plan Amendment 4 holds branches B1 to B5 and the results-row note.

## Handoff

- State: ready-to-push for owner/orchestrator review on branch `ticket/imp-007g-prove-v2-import-acceptance-recovery-conc` after the fourth independent-review repair round (reviewer Opus, CHANGES REQUIRED on HEAD f3a8abf, no blockers). Same claim/worktree `work/worktrees/imp-007g`, isolation `wl-imp-007g-c919`, port base `26900`. No new owner decisions in this round; earlier owner F4 and F10 decisions remain recorded in the Log (both translated from Traditional Chinese from the orchestrator session). M1: A07-12 signed/date-only/legacy branches assert HTTP 200 and exact typed tokens unconditionally; no refusal/CONFLICT fallback. M2: A07-08/A07-11 observed states/codes pinned; foreign parent uses a real revision from a second tenant/portfolio; remove/fork/wrong-claim/missing/foreign variants run through import decisions (`CONFLICT` or `RECONCILING` + `code=import_invalid`, Δ0); trigger-disable/private `_verify_history` cycle stand-in removed. Cyclic branch is not expressible through import decisions (parent decisions must reference accepted basis revisions), so A07-08 is FAIL under new ticket IMP-135 (booking FAIL, blocks OPS-015). M3: A07-23 split into generations-only, fences-only and cancel branches with pinned `import_invalid` 422 refusal, Δ0 and maxima unchanged, plus max-1 positive control landing exactly on int8 max; lock timeout tightened to >=1.8/<5.0 s. M4: A07-21 mapping change driven through product new connection/authority; retry bodies equal stored receipt `result_bytes` across retries. M5: distinct-operation race and new two-READY-sets same-facts race each repeated 20× with lock barrier; two-ready race PASS (one explicit loser, one receipt/outbox/generation, one COMMITTED set); A07-36 two-process quota race uses one 10-thread barrier round (deviation recorded). m1: fifth-member refusal moved to independent plain test (observed 422 `import_invalid`, Δ0). m2: sub-sat row/comment record test-side codec-level `codec.validate` refusal before worker admission. m3: A07-18 password change and +1us expiry branches added; restore-after-wait expected test proves a real lock wait with waiting count >=1 and Δ0. m4: A07-34 compares source vs both targets roots generations, receipts, activity/snapshot heads and lineage; unrevoked empty DB label; new IMP-136 barrier-fault tests (observed both ready flags true immediately after all five barriers, expected false) plus expectedFailure and plain defect test. m5: A07-32 pins literal SHA-256 of frozen migration providers 0001-0003, domain v1 modules, parser source modules and transport_v1; drops file-existence tautologies; row wording narrowed. m6: A07-02 exact replay patches worker parser handoff and asserts parser_reruns 0, cites A07-16/A07-21 replay tests. m7: ticket isolation/port values replaced by placeholders; IMP-125 Verify points at `test_imp007g_http.Imp007gHttpTests`. m8: Method deviations records `restored_target_response` create-time `instance_not_ready` observation. Architect note: IMP-132 records protocol-appendix:13 duplicate-facts interpretation tension; FAIL retained. Results: core 1999 tests, 490 skipped, 0 failed, 0 errors (1057.829 s); focused subset 90 tests, 81 skipped, 9 passed (0.631 s); pg 65 run, 0 skipped, 0 failed, 0 errors, 12 expected failures (1020.672 s); http 12 run, 0 skipped, 0 failed, 0 errors, 3 expected failures (140.480 s); containment on Docker Desktop Apple Silicon 4 run, 0 skipped, 0 failed, 0 errors (37.862 s). Booking FAILs A07-01/06/07/08/09 and races-and-faults FAILs A07-20/21/35 block OPS-015; no isolation-group FAIL, but A07-26 containment is NOT RUN pending native Linux amd64 so isolation is not fully proven for OPS-015 under r7 mandatory-groups rule. Native Linux amd64 containment CI-pending; arm64/Windows NOT RUN (IMP-127). Independent QA/Architect review is NOT RUN in this builder session and must be started by the orchestrator; PR body rewritten from full merge-base diff with four review rounds addressed and CI timing placeholders.
- Next step: Orchestrator pushes branch and opens/updates PR with canonical description; run fresh independent QA and Architect review; owner decides IMP-133 and IMP-135 questions; planner resolves IMP-134 overlap rule; remote CI provides native Linux amd64 containment evidence and fills timing placeholders; delete plain defect tests/remove expectedFailure markers as owning fixes IMP-125/126/128/129/130/131/132/136 and IMP-109 land.
- Verify: `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests`; gated commands in the results section of `docs/web-v2-imports.md`; environment setup in [postgres-foundation.md](../docs/postgres-foundation.md) and [web-v2-imports.md](../docs/web-v2-imports.md)
- Gotchas: Must be a different agent session from the implementers of 007A-F. Test-only deviations are documented in the results section. Do not reintroduce a builder-invented plugin alias for A07-01; exact frozen descriptors share plugin `synthetic.qa`. Gated tests require KURAFOLIO_TEST_ISOLATION and KURAFOLIO_TEST_PORT/PORT_BASE. Do not reintroduce the removed trigger-disable/private `_verify_history` cycle stand-in.
- Open questions: Owner decisions on IMP-133 specification conflict and IMP-135 cyclic A07-08 expression/expectation; IMP-109 finalize-ingestion-restore missing; IMP-134 planner resolution of all/category/explicit overlap; IMP-136 barrier ready-flag fix; optional note: A07-23 exhaustion/deadline code observed `instance_not_ready` (closed union allows `internal_error` or `instance_not_ready`), import_busy question not separately ticketed.

## Log

- 2026-11-05 planner: created in the initial backlog plan.
- 2026-11-10 planner: owner re-confirmed this ticket for the V2 MVP on 2026-11-10; released (status ready), added starting files and verify commands.
- 2026-11-13 planner: added the six groups of the 36 approved acceptance cases and three acceptance criteria about recording results. Scope is unchanged.
- 2026-11-17 planner: the owner confirmed in conversation ("Confirm all six") the changes PR #64 made to this ticket after its approval. The approval in gate_approval covers the text as it stands now.
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved the bullet naming the r7 contract bundle, the "Real-PostgreSQL tests" bullet of Where to start and "What to check" from Context into Requirements and numbered the acceptance criteria AC-IMP-007G-01 to 06. Spec hash sha256:664665500763474ff48fd3779d3e8052c27f181133a0db1193bd429171b5e2b0, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:664665500763474ff48fd3779d3e8052c27f181133a0db1193bd429171b5e2b0.
- 2026-11-20 claude-code/opus-5.5: added IMP-007U and IMP-007S to depends_on in plan PR #87, because the upload route moved out of IMP-007E into IMP-007U and activation is IMP-007S. The owner confirmed the change on 2026-11-20 (Q17). Question: "Three approved tickets still list only IMP-007E/IMP-007F, but upload moved to IMP-007U and activation to IMP-007S. Proposed depends_on changes: APP-011D (import UI) adds IMP-007U; OPS-021 (one-command deploy) adds IMP-007S and IMP-007U; IMP-007G (end-to-end acceptance) adds IMP-007U, IMP-007S and the prepare ticket (IMP-007P, or IMP-007V if split). Confirm?" Owner chose: "Confirm all (Recommended)": "Recorded with your confirmation in each ticket's Log, in the IMP-007E plan PR (#87)." The same confirmation covers adding IMP-007V (the prepare step); that waits for a small follow-up PR after #86 and #87 merge, because IMP-007V is filed in #86 and `tickets.py check` rejects a dependency missing from the tree. Goal, Requirements and Acceptance criteria are unchanged; the spec hash still matches `spec_approved`.
- 2026-11-21 claude-code/opus-5.5: added IMP-007V (the worker's prepare step, moved out of IMP-007F) to depends_on now that #86 and #87 have merged and IMP-007V is on main. This completes the change deferred from PR #87. The owner confirmed it on 2026-11-20 (Q17). Question: "Three approved tickets still list only IMP-007E/IMP-007F, but upload moved to IMP-007U and activation to IMP-007S. Proposed depends_on changes: APP-011D (import UI) adds IMP-007U; OPS-021 (one-command deploy) adds IMP-007S and IMP-007U; IMP-007G (end-to-end acceptance) adds IMP-007U, IMP-007S and the prepare ticket (IMP-007P, or IMP-007V if split). Confirm?" Owner chose: "Confirm all (Recommended)". The prepare step was split into IMP-007V (Q16), so IMP-007V is the prepare ticket. Goal, Requirements and Acceptance criteria are unchanged; the spec hash still matches `spec_approved`.
- 2026-12-19 opencode/opus-5.5: wrote the first Build plan from `main` at `a51214e` on the owner's request "plan IMP-007G". Added Context "State of main", Build plan, Plan and Decisions needed items 1 to 4 (open; a builder waits for them). Goal, Requirements and Acceptance criteria are unchanged; the spec hash still matches `spec_approved`.
- 2026-12-19 opencode/opus-5.5: recorded the owner's answers to Decisions needed items 1 to 4, given in the orchestrator session on 2026-12-19, all option (a): item 1 "Run now, record as FAIL (Recommended)", item 2 "Open one new bug ticket per root cause (Recommended)", item 3 "Add to the existing jobs, FAIL uses expectedFailure (Recommended)", item 4 "Record as NOT RUN, open a follow-up ticket (Recommended)" (translated from Traditional Chinese). Merged `origin/main` at `8962afc` and refreshed the plan for IMP-123 (done, #204). No `depends_on` change; Goal, Requirements and Acceptance criteria are unchanged.
- 2026-12-19 opencode/opus-5.5: opened plan PR https://github.com/gh-slee/kurafolio/pull/206 with the owner's approval of this publication scope. `pr:` stays empty for the build PR.
- 2026-12-19 opencode/gpt-6.2-sol: claimed the build after checking the merged plan and approved spec. This session implemented none of IMP-007A to IMP-007F, IMP-007U, IMP-007S or IMP-007V.
- 2026-12-19 opencode/gpt-6.2-sol: blocked during Session 1 on the missing raw and typed fixture overrides for the A07-07 scope branches. Kept the claim and returned Decisions needed item 5 to the orchestrator without changing the approved spec or Build plan.
- 2026-12-20 opencode/opus-5.5: Plan amendment (round 1). Question: Decisions needed item 5, which fixture overrides define the A07-07 category and explicit scope branches, given that the published vectors use scope `all` and the case matrix gives no category, asset membership or raw form. Basis: owner: "(a) The planner fixes the test inputs in the Build plan (Recommended)" (translated from Traditional Chinese), answered in the orchestrator session on 2026-12-20. Added Build plan Amendment 1 (variants V1 to V5, native-JSON raw input, IMP-007Z upload-branch FAIL rule, SQL-level native admission branch, planner-authored labelling), resolved item 5, refreshed Handoff and set `status: in_progress`. Goal, Requirements and Acceptance criteria are unchanged.
- 2026-12-20 opencode/gpt-6.2-sol: resumed on the existing claim, reproduced both V1 fixture validation refusals with the exact coverage edits, and blocked under Amendment 1's stop rule. Kept the claim and recorded Decisions needed item 6; the approved spec and Build plan are unchanged.
- 2026-12-20 opencode/opus-5.5: Plan amendment (round 2). Question: Decisions needed item 6, which linked identity fields, native selectors and connection references change with the Amendment 1 coverage edits, since those edits alone failed validation. Basis: precedent: `src/kurafolio/ingestion/codec.py:398-401`, `:524-537` and `src/kurafolio/ingestion/discovery.py:136-142`, `:215-225` on `origin/main` at `7e6c9a3`, accepted by the orchestrator, for the linked fields, selectors, connection references, digests and O4 three-way probe; owner: "Keep the published CSV raw bytes as they are (Recommended)" (translated from Traditional Chinese, orchestrator session 2026-12-20), for the raw bytes and the results-document mismatch statement. Added Build plan Amendment 2, resolved item 6, refreshed Handoff and set `status: in_progress`. Goal, Requirements and Acceptance criteria are unchanged.
- 2026-12-20 opencode/gpt-6.2-sol: implemented and verified the amended A07-07 fixture probe. The publication guard rejected two plan-named paths, so the partial oracle checkpoint is preserved locally in a stash rather than committed on the branch. Blocked on Decisions needed items 7 and 8; the claim is retained and gated sections and Build plan are unchanged.
- 2026-12-20 opencode/opus-5.5: Plan amendment (round 3), the final planner round in this routing session. Questions: Decisions needed item 7 (A07-06 category and explicit complete-scope inputs; A07-01 four-member set), item 8 (publishable paths for the oracle helper and results) and item 9 (inputs for branches with only elementary r7 literals, found by the planner's scan). Basis: item 8 precedent: `tests/test_identity_support.py`, and `PUBLIC_DOCS` and lines 202-204 of `scripts/check_publication.py`, on `origin/main`, accepted by the orchestrator; item 7 owner: "(a) C1 to C4 variants + mixed-set + four-member set (Recommended)"; item 9 owner: "(a) Adopt the general construction rule (Recommended)" (both translated from Traditional Chinese, orchestrator session 2026-12-20). Added Build plan Amendment 3, replaced the two old paths throughout the Build plan and Plan, resolved items 7 to 9, refreshed Handoff and set `status: in_progress`. Goal, Requirements and Acceptance criteria are unchanged.
- 2026-12-20 opencode/gpt-6.2-sol: recovered the draft at the Amendment 3 paths and extended the static oracle checks. Blocked on Decisions needed item 10, the A07-35 delivery interface. The claim is retained; the Build plan and gated sections are unchanged.
- 2026-12-20 opencode/opus-5.5: Plan amendment (round 4), authorized beyond the three-round cap by the owner's words "CONTINUE NEXT ROUND HERE" (2026-12-20). Question: Decisions needed item 10, what interface the A07-35 consumer-failure and duplicate-delivery branches exercise when 007 activates no consumer; plus the planner's scan of A07-20 to A07-36 for other inactive or unbuilt interfaces. Basis: item 10 owner: "(a) Verify against the 007 contract, without changing runtime code (Recommended)" (translated from Traditional Chinese, orchestrator session 2026-12-20); scan rows precedent: `protocol-appendix.md:51`, the `wl_ingestion.outbox` CHECK `dispatched_at IS NULL` in `ingestion_schema.py`, `persistence/outbox.py` targeting `wl_pg.outbox`, `ingestion_store.py` retry (3 attempts, 40001/40P01, deadline), `launcher_engine.py:24-25` limits and IMP-109 `backlog`, on `origin/main` at `7e6c9a3`, accepted by the orchestrator. Added Build plan Amendment 4, resolved item 10, refreshed Handoff and set `status: in_progress`. Goal, Requirements and Acceptance criteria are unchanged.
- 2026-12-20 opencode/deepseek-flash: took over the live claim from `opencode/gpt-6.2-sol` on the owner's instruction "continue task but but use the new opencode go deekseep flash builder" (usage limit stopped the previous builder), approved with `takeover --owner-approved`. Worktree `work/worktrees/imp-007g`, isolation `wl-imp-007g-c919`, port base `26900`. This session implemented none of IMP-007A to IMP-007F, IMP-007U, IMP-007S or IMP-007V.
- 2026-12-20 opencode/deepseek-flash: completed static O3/O4 coverage, built the disposable PostgreSQL/HTTP acceptance harness and tests on isolation `wl-imp-007g-c919` port `26900`, added CI steps, documented results, and filed IMP-125 to IMP-131. Results: pg 32 run/0 skipped/0 failed/4 expected failures; http 3 run/0 skipped; core static 9 passed; containment NOT RUN locally. Booking FAILs block OPS-015; ready-to-push for independent review.
- 2026-12-20 opencode/deepseek-flash: finished all remaining branches and final checks on branch head before this record. Core suite 1984 tests/475 skipped/0 failed; pg 47 run/0 skipped/0 failed/7 expected failures; http 8 run/0 skipped/0 failed/3 expected failures; containment on Docker Desktop Apple Silicon 11 run/0 skipped/0 failed; focused IMP-007G subset 75 tests/66 skipped/9 passed. Prepared canonical PR description; independent QA/Architect review NOT RUN; status ready-to-push for owner/orchestrator push and review. Outcome: opencode/deepseek-flash; reviewer not started; 0 repair rounds; plan/spec gaps resolved by Amendments 1-4 and Decisions needed items 1-10.
- 2026-12-20 opencode/deepseek-flash: first independent-review repair round on HEAD 31de818. Addressed all QA Q1-Q12 and Architect A1-A6 findings: rewrote A07-26 raw/canary/product-log scans, independent contained-launcher probes (no Base self-tests), r7 payload/raw thresholds, product-code assertions replacing tautologies, A07-03/04/06/07/08/18/19/20/21/22/25/27/28/34/35/36 missing branch assertions, IMP-132/IMP-133 FAIL tickets with expectedFailure pins, A07-22 public-schema fault objects with firing counter and recovery, lock-overlap race proof, product-clock expiry tests with replica only for A07-23 int8 setup, CI isolation/env validation, and docs/PR OPS-015 grouping. Final repair counts: core 1982 tests/473 skipped/0 failed; focused 73/64 skipped/9 passed; pg 51/0 skipped/0 failed/10 expected failures; http 9/0 skipped/0 failed/3 expected failures; containment 4/0 skipped/0 failed. Status ready-to-push; independent QA/Architect review NOT RUN and must be started by orchestrator. Outcome: opencode/deepseek-flash; repair round 1; reviewer not started; plan/spec gaps resolved by Amendments 1-4 and Decisions needed items 1-10.
- 2026-12-20 opencode/deepseek-flash: completed the second independent-review repair round on HEAD 7b0c446 for all findings F1-F10, including the owner F4 decision (translated from Traditional Chinese): "(a) Record it as a specification conflict for the owner to decide later (Recommended)". F1/F3 expectedFailure tests now contain expected-only r7 assertions, with separately named plain `test_defect_*` tests pinning observed defect signatures (for deletion by the owning fix tickets); IMP-126 expected tests invoke a finalize step that raises a clear missing IMP-109 command; IMP-133 expected test calls product `migrate_sources` and the defect test observes its `source_context_invalid` refusal. F2 records A07-21 and A07-35 (plus A07-20 distinct-operation race) as races-and-faults OPS-015 blockers in docs, PR text and Handoff. F4 records IMP-133 as an r7 mixed-set fixture versus catalog v1 one-ACTIVE-installation specification conflict, owner decision pending. F5 cites failure-restore.md:11 and protocol-appendix.md:13 and notes A07-35 matrix literals pass. F6 sets A07-26 containment and A07-31 worst-branch verdicts to NOT RUN until native Linux amd64 evidence. F7 adds missing branches/product-driven A07-17 changes/exact codes. F8 fixes A07-22 wording, clock-injection digest recheck and product-driven A07-18 disable. F9 fixes CI env nit and prepares PR CI timing placeholder. F10 rewords opener, notes O4 qualitative oracle-vs-oracle transcription, fixes containment env literal, adds A07-26 positive controls and live-response scans. Final repair counts: core 1994 tests/485 skipped/0 failed; focused 85/76 skipped/9 passed; pg 60/0 skipped/0 failed/11 expected failures; http 12/0 skipped/0 failed/3 expected failures; containment 4/0 skipped/0 failed. Outcome: implementing model opencode/deepseek-flash; reviewing model opencode/opus-5.5 (second independent review, repair round 2); spec/Build plan missing: IMP-133 owner specification decision pending (r7 fixture versus catalog v1 conflict) and IMP-109 finalize-ingestion-restore missing; independent QA/Architect review NOT RUN in this builder session.
- 2026-12-20 opencode/deepseek-flash: recorded owner F10 decision from the orchestrator session: "(a) Note the contradiction in the results table and open a planning ticket (Recommended)" (translated from Traditional Chinese). Opened planning ticket IMP-134 linked from IMP-131 and the A07-07 row; started third independent-review repair round on HEAD 2f4fae9 addressing F1-F11. Same claim/worktree/isolation/port base.
- 2026-12-20 opencode/deepseek-flash: completed the third independent-review repair round on HEAD 2f4fae9 for F1-F11, including owner F10 decision (translated from Traditional Chinese): "(a) Note the contradiction in the results table and open a planning ticket (Recommended)". F1 A07-23 prepares at int8-maximum roots counters so preview pins maxima (observed refusal RequestError import_invalid 422, delta zero, maxima unchanged), adds fence maxima, held-lock 2 s timeout, product confirm 20 s deadline budget proof, closed-union exhaustion/deadline assertions; F2 A07-34 closed refusal codes/fresh target/no swallowed assertion; F3 IMP-133 expectedFailure full combined booking and fifth refusal with helper following owner resolution; F5 A07-12 restore precision; F6 argparse stderr assertion and IMP-126 helper alignment note; F7 closed-union code/observation; F8 IMP-133 literal counts and IMP-130 protocol-appendix:11 tension; F9 stale test names; F10 tension/IMP-134/null base/all-domain base DB read/observed B current; F11 opener/image equivalence/Checks/zero matcher/Bull accounts/isolation-not-fully-proven sentence. Final repair counts: core 1995 tests/486 skipped/0 failed (915.620 s); focused 86/77 skipped/9 passed; pg 61/0 skipped/0 failed/11 expected failures (652.337 s); http 12/0 skipped/0 failed/3 expected failures (111.060 s); containment 4/0 skipped/0 failed (36.889 s). Outcome: implementing model opencode/deepseek-flash; reviewing model opencode/opus-5.5 (independent review rounds 1-3, repair round 3); spec/Build plan missing: IMP-133 owner specification decision and IMP-134 planner overlap rule pending, IMP-109 finalize-ingestion-restore missing; independent QA/Architect review NOT RUN in this builder session.
- 2026-12-20 opencode/deepseek-flash: started fourth independent-review repair round on HEAD f3a8abf addressing M1-M5, m1-m8, IMP-132 architect note and PR-body nit; added tickets IMP-135 (A07-08 cycle not expressible through import) and IMP-136 (barrier fault ready flags true). Same claim/worktree/isolation/port base.
- 2026-12-20 opencode/deepseek-flash: completed the fourth independent-review repair round on HEAD f3a8abf for M1-M5, m1-m8, IMP-132 architect note and PR-body nit, with no new owner decisions. M1 A07-12 removes refusal fallbacks and asserts 200/exact tokens unconditionally; m2 records codec-level sub-sat refusal. M2 pins A07-08/A07-11 observed states/codes, uses a real second-tenant/portfolio foreign revision, drives remove/fork/wrong-claim/missing/foreign through import decisions and removes the trigger-disable/private `_verify_history` cycle stand-in; cyclic branch is not expressible and A07-08 becomes FAIL under new IMP-135 (booking FAIL blocking OPS-015). M3 splits A07-23 generations-only/fences-only/cancel plus max-1 positive control landing on int8 max, pins `import_invalid` 422 signatures and tightens lock timeout to >=1.8/<5.0 s. M4 drives A07-21 mapping change through product connection/authority and asserts stored receipt bytes equality. M5 repeats distinct-operation race 20x and adds 20x two-READY-sets same-facts race (PASS); A07-36 one 10-thread barrier round deviation recorded. m1 fifth-member refusal moved to independent plain test (observed 422 `import_invalid`, delta zero). m3 A07-18 password change, +1us expiry and restore-wait lock proof with delta zero. m4 A07-34 source/target roots, receipts, heads and lineage equality, unrevoked-empty label, and new IMP-136 barrier ready-flag tests (observed both true immediately after all five barriers vs expected false). m5 A07-32 literal frozen source SHA-256 pins and no file-existence tautologies with narrowed wording. m6 A07-02 parser-rerun guard asserts parser_reruns 0 and cites A07-16/A07-21 replays. m7 ticket placeholders and IMP-125 HTTP Verify target. m8 restored_target_response observation documented. IMP-132 protocol-appendix:13 tension recorded; FAIL retained. Final repair counts: core 1999 tests/490 skipped/0 failed (1057.829 s); focused 90/81 skipped/9 passed (0.631 s); pg 65/0 skipped/0 failed/12 expected failures (1020.672 s); http 12/0 skipped/0 failed/3 expected failures (140.480 s); containment 4/0 skipped/0 failed (37.862 s); check_language, check_publication, tickets check (183 tickets, 0 errors), spec MATCHES approved, check_pr_image passed on final clean commit, PR body rebuilt/validated. Outcome: implementing model opencode/deepseek-flash; reviewing model opencode/opus-5.5 (independent review rounds 1-4, repair round 4); spec/Build plan missing: IMP-133 and IMP-135 owner/planner decisions, IMP-134 planner overlap rule, IMP-109 finalize-ingestion-restore; independent QA/Architect review NOT RUN in this builder session.
