---
id: IMP-007V
title: Add the import worker's prepare step that brings a normalized set to a preview
priority: P0
status: done
type: feature
parent: IMP-007
depends_on: [IMP-007F, IMP-007P]
resources: [v2-import-worker]
risk: critical
size: M
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q32)"
review: independent
branch: ticket/imp-007v-add-the-import-worker-s-prepare-step-tha
pr: https://github.com/gh-slee/kurafolio/pull/136
spec: docs/specs/imp-007-r7/spec.md
spec_approved: sha256:4b99ed6139aa7ea5e31268a7f185c93b2b57e28a6c808d107422763bc827ad6b
updated: 2026-12-03
---

# IMP-007V: Add the import worker's prepare step that brings a normalized set to a preview

## Goal

After every file of an import set is normalized, and again after the user answers the review's questions, the import worker must build the set's preview without a human step. Add the worker's prepare step: it claims the set's prepare lease, reads the basis, builds the `ReviewBundle` with IMP-007P's builder and passes it to `prepare_preview_v1`. A worker whose lease has lapsed must not publish a preview. With this ticket, an uploaded file reaches a preview that the user can confirm.

## Context

- Filed on 2026-11-20 in plan pull request #86 from the owner's decision Q16, which moved the prepare step, the former AC-IMP-007F-04 and the prepare case of AC-IMP-007F-05 out of IMP-007F, so that IMP-007F (worker and launcher) can finish without waiting for IMP-007P.
- Builds on IMP-007F's worker (`src/kurafolio/ingestion/worker.py`, `worker_sql.py`, merged in PR #116). In the merged code `worker_sql.CALLS` holds six names without `read_plan_basis_v1` and `prepare_preview_v1`, `WorkerSQL.call` raises `ValueError` for a `claim_plan_v1` request whose `work_kind` is not `"cleanup"`, and the worker does no prepare work: a normalized set waits in `NORMALIZING` until the user cancels it or it expires. Both tickets hold the `v2-import-worker` resource. The Build plan is written from IMP-007F's merged code.
- Builder: IMP-007P's `src/kurafolio/ingestion/review_bundle.py` (merged in PR #108). This ticket imports it and does not change it. Its `RESOURCES` tuple has eight resources, and `build_review_bundle` refuses a basis without exactly one terminal page for each of them.
- Merged SQL (`main` at `3ab27ab`, `src/kurafolio/persistence/ingestion_schema.py`, IMP-007L):
  - `claim_plan_v1{work_kind: "prepare"}` (`_PREPARE_CLAIM_SQL`) picks, oldest first, a set in `NORMALIZING` or `RECONCILING` that has not expired, has a stored prepare session, has every member `admitted` with its stage, and has no live prepare lease. The lease lasts until `LEAST(now + 60 s, set expiry, the user's session expiry, the session's last activity + 1800 s)`, cut to whole seconds, and cannot be renewed. A candidate whose user session changed or ended is skipped. A replay with the same `claim_request_id` and token returns `already_claimed`.
  - `read_plan_basis_v1` serves eight resources (`inputs`, `entities`, `mappings`, `revisions`, `heads`, `authorities`, `decisions`, `context`) in pages of at most 50 rows and 4,210,688 bytes, each carrying the set revision and the accepted, mapping and control generations. The frozen `docs/specs/imp-007-r7/wire-contracts.json` lists only the first six in its `ReadBasisRequest`, `BasisPage` and `BasisCursor` enums; the merged `contracts._WIRE` copies, the SQL and the builder all use eight, and the frozen bundle stays as it is (Requirements). It keeps no replay cache: a retry regenerates the page under the same live lease and pins, or returns `import_stale` (`wire-contracts.json#/basis_read_policy`).
  - `prepare_preview_v1` takes `p_bytes` = the encoded `ReviewBundle` (at most 16,777,216 bytes) and a `PreparePreviewRequest` with `bundle_digest`, `payload_bytes`, `expected_set_revision` and the three generations. It returns a `PreviewAck` with state `NEEDS_MAPPING`, `CONFLICT` or `READY`. A stale fence, token or pin is refused.
  - `decide_set_v1` moves a reviewed set to `RECONCILING` with revision + 1, cancels any live prepare lease of the set and bumps the control generation, so the worker prepares the new revision.
  - No worker function reports that a set cannot be prepared. A bundle the worker cannot build leaves the set where it is; the owner accepted that for the MVP (Decision 1).
- Tests to reuse: `tests/test_postgres_migration.py` (`prepare_preview_call`, the `basis_call` helpers, `test_renew_refuses_a_lapsed_or_foreign_lease` for forcing expiry with `session_replication_role=replica`) and IMP-007F's `tests/test_postgres_worker.py` and `tests/test_ingestion_worker.py`. Expected values for the two example files: oracle `builtin-inputs.json` (`wealthsimple_expected`, `bull_expected`). The IMP-007F plan had these AC-01 cases, which the Build plan here should keep (the oracle wins if it disagrees):
  - `examples/data/wealthsimple-holdings.csv`, set created and reserved through `create_set_v1` and `reserve_member_v1` (`reserve`, then `bind`) or the IMP-007U route, a fake launcher running the child logic in-process, and a test API peer that posts the handoff: the set reaches a preview with no test step between upload and preview; after the decisions the review requires (if any) through `decide_set_v1`, the preview is READY and `accept_preview_v1` books 3 accounts and 6 positions, CAD native sum 565, USD native sum 150, `as_of` 2024-02-01T10:00:00-05:00, coverage `partial`, membership `unknown`.
  - `examples/data/bull-orders.csv`, the same way: 2 accounts, 3 completed orders, 2 completed buys, BTC 0.00400000, LBTC 0.00300000, purchase cost CAD 700.00, funding CAD 1000.00, contribution boundary `unclassified`, no wallet truth; no contribution and no wallet balance booked.
  - A Docker variant of both through the real launcher and child, with the same values.
- The upload route that hands files to the worker is IMP-007U's (filed in plan pull request #87). AC-01 allows the SQL functions while it is not merged.
- Block of 2026-12-02 (Decisions needed item 3), found on the build PR #136. Both example sets reach a READY preview in CI job `postgres-ingestion`, and the AC-02 to AC-05 PostgreSQL tests pass. `accept_preview_v1` on the example sets did not book. Two causes, read from the code and CI logs:
  - **`import_conflict` is a test-seed defect.** `seed()` uses `create_seed()`, which uses `accept_seed()` (`tests/test_postgres_migration.py`, `accept_seed`). That points `accepted_inputs_installation_fk` at `wl_sources.synthetic_installation_ids`, and the table holds only the oracle pin's installation ID. The plan's `_example_member` moves the member to the example descriptor's `install`. It adds `install` only to `synthetic_worker_installation_ids`, which is the target of `members_installation_fk`. Accept then inserts `accepted_inputs.installation_id = pin->>'installation_id'` (`src/kurafolio/persistence/ingestion_schema.py`, `_effects_v1`, the `INSERT INTO wl_ingestion.accepted_inputs` near line 1603), and the plan's pin is the member's `install` (the recheck near line 1947 compares them). Accept runs `SET CONSTRAINTS ... accepted_inputs_installation_fk ... IMMEDIATE` near line 1974, and its handler maps `foreign_key_violation` to `import_conflict` near line 1983. `accepted_inputs_installation_fk` is the only foreign key in that list whose target is in `wl_sources`; the others point to `wl_pg` rows that the seed or accept itself writes. The accept SQL is correct; the fixture is wrong.
  - **The server crash is memory pressure in the test container, supported but not proven.** `WorkerPostgresTests.setUpClass` (`tests/test_postgres_worker.py`) starts PostgreSQL with `--memory 512m` and a 512 MB tmpfs data directory, whose pages count against the same limit. "terminating connection because of crash of another server process" is what PostgreSQL prints after a backend is killed. The crash site moved between runs: the real-launcher Wealthsimple test on 0b4843f, then the first Bull accept on c26a838, where it came before the deferred FK check could return `import_conflict`. In run 46937866942 for 3883b87, which tested the merge with `main` before #126, the unchanged `IngestionAppendOnlyPostgresTests` (512 MiB at that point) failed 13 cases with "server closed the connection unexpectedly". That is the pattern IMP-008 reproduced locally with OOM kills at 512 MiB, and PR #136 does not touch that file. IMP-008 (#126, merged at `3e0c571`) raised that class to 1 GiB and added failure-only memory diagnostics. `WorkerPostgresTests` overrides `setUpClass`, so it still uses 512 MiB and never registers `report_memory_diagnostics`, and its failures print no counters. On f44aae2 (PR #136 after merging `3e0c571`), job 143913743954 shows exactly that: the migration class passed all 173 tests at 1 GiB, the worker class failed 8 cases with the same crash at 512 MiB, and no diagnostics line was printed.
- Block of 2026-12-03 (Decisions needed item 4, Amendment 1's "the crash persists at 1 GiB" stop). On d1d3ec2, which has A1-1 and A1-2, the worker class failed 8 cases in run 47009023127, job 143921793740. The failure-only diagnostics line printed:

  ```text
  status=running oom_killed=true memory.max=1073741824 memory.peak=1073741824 memory.current=262721536 memory.swap.max=1073741824 memory.swap.current=0 events.max=369 events.oom=15 events.oom_kill=10 backend_sigkill=5
  ```

  What the job shows:
  - Five killed calls. `test_ac_01_bull_example_reaches_a_preview_and_books` is the first test of the class, and its accept died about 5 s after the class started. The real-launcher accepts for both providers and the in-process Wealthsimple accept died too. In AC-02 `a_first`, worker B's `read_plan_basis_v1` was killed, with no accept running. Five killed calls matches `backend_sigkill=5`.
  - After each kill, the test's cleanup `DROP DATABASE` failed during crash recovery, so those databases stayed in the tmpfs.
  - Later tests in the same container passed. Among them were the oracle-plan accept `test_ac_03_confirming_the_same_preview_twice_books_once` and AC-04, which prepares the real Wealthsimple set to READY. AC-04 runs `_references_v1` (with `_validate_plan_v1` and `_validate_minimal_v1` on the stored stage) through `prepare_preview_v1` (`ingestion_schema.py` near line 4240), and accept runs the same check again near line 1954 before `_effects_v1`.
  - A1-1 is still unverified, because no accept returned.

  The cause is not proven. Two readings fit, and the job kept nothing that separates them:
  - **(a) Fixture pressure.** The cgroup counts the tmpfs data directory (data files and `pg_wal`), `shared_buffers` and every process started by `docker exec`. That includes the `psql` clients of `sql_on` (`tests/test_postgres_worker.py` near line 288). The OOM killer picks the largest process, which is not necessarily the one allocating, and killing it frees none of the tmpfs or shared memory.
    - `events.oom_kill=10` against `backend_sigkill=5` means about two kills per event, which fits a cgroup full of memory that cannot be reclaimed.
    - Each worker test copies the template database with `CREATE DATABASE ... TEMPLATE postgres` (`fresh_database`). On PostgreSQL 15 or later that writes the copy to WAL. Nothing checkpoints by time within a one-minute class run.
    - IMP-008 measured a 837 MB peak for the migration class at 1 GiB. That class uses one database and rolls most work back.
    - The AC-02 kill during a basis read also points to background pressure.
  - **(b) Accept memory.** `accept_preview_v1`'s own body or `_effects_v1` may use a lot of private memory on a plan the IMP-007P builder made from real example data. No other test accepts such a plan. The oracle-plan accept passes in the same container.

  Raising the limit again (c) is not justified by this evidence. A 3-order import should not need more than 1 GiB, and an unbounded allocation would hit any limit.
- Review finding F1 (independent review of PR #136 on 0b4843f). After a refused claim, `_prepare_loop` loops at once, as the plan said. `WorkerSQL.call` turns a lost connection into `WorkerCallError('internal_error')` with no retry, because the SQLSTATE is not in `RETRY_SQLSTATES`. With PostgreSQL down, or under a persistent refusal such as `credentials_changed`, the loop writes a `worker_call` ERROR and a `prepare_refused` WARNING per iteration at connection-failure speed. `_cleanup_loop` waits 1 to 2 s after every pass.

## Requirements

- Frozen r7 contract bundle, the contract approved as "IMP-007 spec r7": [docs/specs/imp-007-r7/](../docs/specs/imp-007-r7/README.md) (index sha256:75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7; the index lists the SHA-256 of each file), notably [spec.md](../docs/specs/imp-007-r7/spec.md), [sql-appendix.md](../docs/specs/imp-007-r7/sql-appendix.md), [sql-inventory.json](../docs/specs/imp-007-r7/sql-inventory.json), [contract-appendix.md](../docs/specs/imp-007-r7/contract-appendix.md) and [acceptance.md](../docs/specs/imp-007-r7/acceptance.md).
- Real-PostgreSQL tests need the explicit isolated environment; a skipped test is not acceptance. Use the claim's `isolation_id` and `port_base`.
- Scope: the prepare step of IMP-007F's worker. Add `read_plan_basis_v1` and `prepare_preview_v1` to the worker's fixed list of SQL functions and allow `claim_plan_v1` with `work_kind: "prepare"`. Every other rule of IMP-007F's worker stays as it is.
- The prepare loop: claim with `claim_plan_v1{work_kind: "prepare"}` using a fresh 256-bit token and a fresh `claim_request_id` for each claim, and never reuse either. Under the claimed lease, read every basis resource with `read_plan_basis_v1`, following each cursor to the end. Build the bundle with IMP-007P's builder, check it with `approval.validate_review_bundle`, and call `prepare_preview_v1` with the encoded bundle and the pins from the lease and the basis pages. Every call carries the lease's fence and token.
- One lease covers the whole step and is never renewed (IMP-007F decision D6). If less than 5 seconds remain before the lease's `expires_at`, the worker gives up the step: it sends no further call with that fence, and a later claim after expiry starts again from the basis.
- A worker whose lease has lapsed, or whose set changed revision or generation, must not publish: the database refuses a stale fence, token or pin, and the worker treats the refusal as the end of the step.
- The worker sends only a bundle that the builder returned and the check accepted, built from basis pages read under one lease with one set of pins. The worker never edits, completes or guesses a bundle.
- A refusal by the builder or the check (owner answer Q25): the worker sends nothing more under that lease, logs the builder's or the check's fixed error code with the function name, `request_id` and set ID on each attempt, and ends the step. The set's state, revision and generations stay as they were. No function reports such a set, so it is claimed again each time its lease lapses, until the user cancels it or it expires; other sets are still served while its lease is live. `docs/web-v2-imports.md` says that a set the worker cannot prepare waits for cancel or expiry. This ticket adds no SQL for it; a SQL ticket that rejects such a set is filed later only if refusals happen in practice.
- Basis pages and the bundle live only in memory for the step and are dropped when the step ends. Nothing from them is written to the journal, a file or a log. Logs carry only the function name, `request_id`, set ID and a fixed code.
- Not in scope: the builder's content (IMP-007P), any SQL, grant or DTO change, the upload route (IMP-007U), the launcher, and renewal of prepare leases. The frozen r7 bundle and `oracle.json` stay as they are.

## Acceptance criteria

- [ ] AC-IMP-007V-01: Given the example Wealthsimple holdings file and the example exchange orders file uploaded through the IMP-007U upload route (or its SQL functions if IMP-007U is not merged), the worker brings each set to a preview without a human step, and a confirmation then books the facts.
- [ ] AC-IMP-007V-02: A worker that stalls while it holds a prepare lease cannot publish after the lease expires: a second worker claims the set with a new fence, the first worker's late `prepare_preview_v1` is refused, and exactly one preview exists.
- [ ] AC-IMP-007V-03: Each prepare step runs under one lease that is never renewed; when less than 5 seconds of the lease remain, the worker sends no further call with that fence, and a later claim builds the preview from a fresh basis.
- [ ] AC-IMP-007V-04: After the user's decisions move a set to `RECONCILING`, the worker prepares the new revision without a human step, and a call with the earlier lease's fence is refused.
- [ ] AC-IMP-007V-05: A bundle that IMP-007P's builder or `approval.validate_review_bundle` refuses is never sent; no preview is created; the set's state, revision and generations are unchanged; the worker logs the fixed error code on each attempt, with no basis content; and after the lease lapses the set is claimed again and refused the same way.
- [ ] AC-IMP-007V-06: The worker's fixed list of SQL functions gains exactly `read_plan_basis_v1` and `prepare_preview_v1`, `claim_plan_v1` accepts `work_kind: "prepare"`, and every other rule checked by AC-IMP-007F-01 still holds.
- [ ] AC-IMP-007V-07: No basis page, bundle byte or financial value appears in the worker journal, a file or a log after a prepare step, whether it succeeded, was refused or gave up.
- [ ] AC-IMP-007V-08: `docs/web-v2-imports.md` and `docs/web-v2-import-worker.md` say that sets now reach a preview without a human step, and no longer say that sets stop after normalization; `docs/web-v2-imports.md` says that a set the worker cannot prepare waits until it is cancelled or expires.

## Build plan

- Based on: `main` at `3ab27ab` (after #127 and #128). IMP-007F (#116), IMP-007P (#108) and IMP-007L (#46) are merged. Amendment 1 (below) is based on `main` at `3e0c571`, after IMP-008 (#126) merged, and overrides the text above where they differ. Amendment 2 is based on `main` at `1e338c1` and overrides both where they differ.
- Tier: `frontier`, `risk: critical`, `review: independent`. The reviewer model's fresh-context QA review and a second Architect review are required before the owner's review (tickets/README.md, "Reviews").

### Before you claim

1. Run `python3 scripts/tickets.py spec IMP-007V`. It must report `MATCHES` against `sha256:4b99ed6139aa7ea5e31268a7f185c93b2b57e28a6c808d107422763bc827ad6b`. If it reports `CHANGED`, do not build.
2. Run `git log 3ab27ab..origin/main -- src/kurafolio/ingestion/ src/kurafolio/persistence/ingestion_schema.py src/kurafolio/persistence/ingestion_migration.py tests/test_postgres_worker.py tests/test_ingestion_worker.py .github/workflows/ci.yml`. If the prepare claim, basis or prepare SQL, `ingestion_schema.WORKER` (IMP-007Q, IMP-007R), `review_bundle.py`, `approval.py` or the worker changed, re-check every rule below against the new code before you edit, and stop and ask if one no longer holds.
3. If IMP-007U (the upload route) is `done` on `main`, AC-01 must upload through that route, which this plan does not cover. Stop and ask for a plan amendment.
4. The Handoff still describes the pre-plan state ("neither is merged"). Overwrite it when you claim.

### Files

- `src/kurafolio/ingestion/worker_sql.py`: two new names and contracts, the `claim_plan_v1` kind check, request guards for the two new names, an optional `not_after` deadline and an injectable clock. Update the module docstring ("six fenced TRANSACTION functions", "this worker never claims prepare work").
- `src/kurafolio/ingestion/worker.py`: the prepare loop and step. Update the module docstring ("fenced normalize and cleanup loops").
- `tests/test_ingestion_worker.py`: change the two AC-IMP-007F-01 tests named under AC-06 below, and add the unit cases below. Default suite; no PostgreSQL.
- `tests/test_postgres_worker.py`: new gated methods in `WorkerPostgresTests` and a per-provider member helper. Change no other existing method except as AC-01 says for `_wealthsimple_member`.
- `.github/workflows/ci.yml`: job `postgres-foundation` runs `test_postgres_*.py` without `KURAFOLIO_INGESTION_TEST`, so every new method in `WorkerPostgresTests` is one more skip. Raise `--expect-skipped` (172 at `3ab27ab`) by the number of methods you add, counted on your build base, and keep the comment above it true. Job `postgres-ingestion` keeps `--expect-skipped 0` for `test_postgres_worker.py`; it already exports `KURAFOLIO_LAUNCHER_CHILD_IMAGE`, so the Docker variant of AC-01 runs there.
- `docs/web-v2-import-worker.md`, `docs/web-v2-imports.md`, `docs/capability-status.md`: AC-08, passages listed below.
- `tickets/IMP-007V.md`: status, Handoff, Log and Plan ticks.

### Interfaces

`worker_sql.py`:

```python
CALLS = ('claim_member_v1', 'renew_member_v1', 'admit_stage_v1', 'finish_member_v1',
         'claim_plan_v1', 'cleanup_set_v1', 'read_plan_basis_v1', 'prepare_preview_v1')
_CONTRACTS = {...,  # the six merged entries unchanged
    'read_plan_basis_v1': ('ReadBasisRequest', 'BasisPage', False),
    'prepare_preview_v1': ('PreparePreviewRequest', 'PreviewAck', True),
}

class WorkerSQL:
    def __init__(self, database, worker_id, *, sleep=time.sleep, jitter=random.random,
                 clock=lambda: datetime.now(timezone.utc)): ...
    def call(self, name, request, payload=None, *, token, not_after=None): ...
```

- Keep the import-time check that every name in `CALLS` is in `ingestion_schema.WORKER` (both new names are there, `execute: ingestion_worker_only`). Do not require equality.
- Before any connection, `call` raises `ValueError` when: the name is not in `CALLS`; `claim_plan_v1` has a `work_kind` other than `"cleanup"` or `"prepare"`; `read_plan_basis_v1` or `prepare_preview_v1` has `work_kind` other than `"prepare"` or a non-null `member_id`. The merged `takes_bytes` rule already requires `bytes` for `prepare_preview_v1` and `None` for `read_plan_basis_v1`.
- `not_after` is an aware `datetime` or `None`. Before every attempt, the first and each retry, if it is set and `self._clock() > not_after`, log `worker_call function=<name> request_id=<id> code=lease_margin` and raise `WorkerCallError('lease_margin')` without executing. `lease_margin` is a worker-local code and never comes from PostgreSQL. With `not_after=None` every merged behaviour is unchanged.
- `ImportWorker.__init__` builds its own `WorkerSQL(..., clock=clock)` when `sql` is `None`, so both clocks agree.

`worker.py` additions:

```python
from . import approval, review_bundle   # module references, so tests can patch each one

PREPARE_MARGIN = timedelta(seconds=5)
BASIS_LIMIT = 50
BASIS_ORDER = review_bundle.RESOURCES
# ('inputs', 'entities', 'mappings', 'revisions', 'heads', 'authorities', 'decisions', 'context')

class ImportWorker:
    def _prepare_loop(self): ...   # thread target; started by start(), joined by stop()
    def _prepare_once(self): ...   # one claim and at most one step; returns an outcome string
```

- Call `review_bundle.build_review_bundle(...)` and `approval.validate_review_bundle(...)` through the module names. The builder binds its own copy of `validate_review_bundle`, so a test that patches `approval.validate_review_bundle` changes only the worker's check.
- Prepare state lives in local variables of `_prepare_once`. Never put a prepare lease in `self._attempts`, or `LeaseKeeper` would send `renew_member_v1` for it. Write nothing to `WorkerJournal` for prepare.

### The prepare step

`_prepare_once()` does the following and returns `'no_work'`, `'prepared'`, `'refused'` or `'gave_up'`.

1. Claim. `token = secrets.token_hex(32)` (256 bits) and `claim_request_id = str(uuid.uuid4())`, both new for every claim and never reused. Send `claim_plan_v1` with `{'version': 1, 'realm_digest': config.realm_digest, 'credential_epoch': config.credential_epoch, 'work_kind': 'prepare', 'claim_request_id': ...}`. `no_work` (or a null `lease`) returns `'no_work'` without logging. `claimed` and `already_claimed` both give this worker's lease: `already_claimed` can only be the replay of this same request after a WorkerSQL retry, because the ID is new each time. Check `lease['work_kind'] == 'prepare'` and `lease['member_id'] is None`; otherwise end the step with `internal_error`.
2. Deadline. `not_after = _time(lease['expires_at']) - PREPARE_MARGIN`. Before building each later request, if `self.clock() > not_after` or `self._stop` is set, send nothing more and end the step with code `lease_margin` or `stopping`. Pass `not_after` to every later `sql.call`. Exactly 5.000 s left still sends; 4.999 s left does not.
3. Basis. For each resource in `BASIS_ORDER`, start with `cursor = None` and call `read_plan_basis_v1` with `{'version': 1, 'realm_digest', 'credential_epoch', 'job_id': lease['job_id'], 'set_id': lease['set_id'], 'member_id': None, 'work_kind': 'prepare', 'fence': lease['fence'], 'request_id': str(uuid.uuid4()), 'resource': resource, 'cursor': cursor, 'limit': BASIS_LIMIT}`. Append the page unchanged, set `cursor = page['next_cursor']` unchanged, and repeat until it is `None`; then go to the next resource. Every page must have `resource` equal to the request, `job_id` and `fence` equal to the lease's, and `set_revision`, `accepted_generation`, `mapping_generation`, `control_generation` equal to the first page's. A mismatch ends the step with `import_stale` (function `read_plan_basis_v1`) before any further call. These are the merged AC-IMP-007P-02 order and paging, except that the limit is 50, not 7.
4. Build. `preview_id = str(uuid.uuid4())` and `allocate_id = lambda slot: str(uuid.uuid4())`. Call `review_bundle.build_review_bundle(pages, preview_id=preview_id, allocate_id=allocate_id)`. An `IngestionError` ends the step with `error.code` (function `build_review_bundle`); any other exception ends it with `internal_error`.
5. Check. `raw = codec.encode(bundle)` and `stages = {row['id']: codec.encode(row['minimal']) for page in pages if page['resource'] == 'inputs' for row in page['rows']}`. Call `approval.validate_review_bundle(raw, stages=stages)`. An `IngestionError` ends the step with `error.code` (function `validate_review_bundle`); any other exception ends it with `internal_error`. These are the same bytes the next step sends.
6. Publish. Send `prepare_preview_v1` with `payload=raw` and `{'version': 1, 'realm_digest', 'credential_epoch', 'job_id', 'set_id', 'member_id': None, 'work_kind': 'prepare', 'fence', 'request_id': str(uuid.uuid4()), 'bundle_digest': codec.sha256(raw), 'payload_bytes': len(raw), 'expected_set_revision': first_page['set_revision'], 'accepted_generation': first_page['accepted_generation'], 'mapping_generation': first_page['mapping_generation'], 'control_generation': first_page['control_generation']}`. The four pins come from the basis pages only. `LeaseAck` carries none, and they are not the bundle's values: a READY review and Plan carry `set_revision` + 1, while the SQL compares the request with the lease's `prepare_set_revision`. `prepared` and `already_prepared` are success when the ack's `job_id`, `fence` and `preview_id` match; a mismatch is `internal_error`.
7. End. On any end, in a `finally` block, clear `pages` and drop `bundle`, `raw` and `stages`. Never retry a call under the same lease with a new `request_id`, and never send a call after a refusal. WorkerSQL's own retry of the same request is the only resend, and it stops at `not_after`.

Log lines. These are the only lines the prepare path writes, at INFO for success and WARNING otherwise, through `LOG` (`kurafolio.ingestion.worker`):

```text
prepare_finished function=prepare_preview_v1 request_id=<uuid> set_id=<uuid> code=<needs_mapping|conflict|ready>
prepare_refused function=<claim_plan_v1|read_plan_basis_v1|prepare_preview_v1|build_review_bundle|validate_review_bundle|worker> request_id=<uuid> set_id=<uuid|none> code=<fixed code>
prepare_gave_up function=<next function> request_id=<uuid> set_id=<uuid> code=<lease_margin|stopping>
```

- `request_id` is the ID of the request that failed. For the builder, the check or a `worker` failure it is the step's `claim_request_id`. `set_id` is `none` only before a lease exists.
- `code` is a `WorkerCallError.code`, an `IngestionError.code`, `lease_margin`, `stopping` or `internal_error`. Never log `IngestionError.field`, an exception message, a traceback, a token, a digest, a preview ID or any page or bundle value. Do not use `LOG.exception` anywhere in the prepare path, unlike `_cleanup_loop`.

`_prepare_loop()`: while the stop event is not set, call `_prepare_once()` inside `try`. On an unexpected exception, log `prepare_refused function=worker request_id=<claim id or none> set_id=none code=internal_error` and wait 2 s. After `'prepared'`, loop at once. After any other outcome (`'no_work'`, `'refused'` or `'gave_up'`), wait `1 + secrets.randbelow(1000) / 1000` s through `self._stop.wait(...)` and return if it is set (Amendment 1, F1). `start()` starts it as thread `prepare` after the cleanup thread; `stop()` sets the event and joins it with a 5 s timeout, as for cleanup. One prepare step runs at a time per worker and uses no `MAX_ACTIVE` slot.

Refusals and what follows:

| Event | Worker | Database afterwards |
|---|---|---|
| `claim_plan_v1` refused (`import_busy`, `credentials_changed`, ...) | log `prepare_refused function=claim_plan_v1`, return `'refused'` | unchanged |
| A basis page or `prepare_preview_v1` refused (`import_stale`, `import_invalid`, `session_changed`, ...) | log, send nothing more, return `'refused'` | set unchanged; the lease lapses at `expires_at` |
| Page pins or lease fields mismatch | log `import_stale`, send nothing more | unchanged |
| Builder or check refusal (Q25) | log its code, send nothing more, return `'refused'` | set state, revision and generations unchanged; no preview; the set is claimed again after its lease lapses |
| Less than 5 s left, or stopping | log `prepare_gave_up`, return `'gave_up'` | unchanged; a later claim after expiry starts again from `inputs` with `cursor: None` |

### Tests

Name the acceptance ID in each test name or docstring. Unit tests use `FakeSQL`, `FakeClock`, `FakeConfig` and `InlineExecutor` from `tests/test_ingestion_worker.py`. Add a `PrepareSQL(FakeSQL)` that answers `claim_plan_v1{work_kind: 'prepare'}` with a `LeaseAck` (`work_kind: 'prepare'`, `member_id: None`, fence counting up from 1, `expires_at` = its clock + 60 s, whole seconds). It serves the pages of `tests.test_ingestion_review_bundle.oracle_basis('first-use', page_size=1, initial=True)`, with `job_id`, `fence` and every cursor's `job_id`, `fence` and `expires_at` rewritten to the current lease. It asserts that each request's `cursor` equals the previous page's `next_cursor`. It answers `prepare_preview_v1` with a contract-valid `PreviewAck` built from the request and the decoded bundle. `PrepareSQL.call` accepts `not_after=None` (the merged `FakeSQL.call` takes only `token`), and every test wrapper around a worker's `sql.call` (AC-02, AC-03, AC-04) forwards `*args, **kwargs` unchanged. PostgreSQL tests are new methods of `WorkerPostgresTests` (`KURAFOLIO_INGESTION_TEST=1`, the claim's `KURAFOLIO_PORT_BASE`).

| AC | Test | Case | Expected |
|---|---|---|---|
| 01 | PG `test_ac_01_wealthsimple_example_reaches_a_preview_and_books` | `examples/data/wealthsimple-holdings.csv` through the in-process child launcher (below), the worker's `_prepare_loop` running in a thread | below |
| 01 | PG `test_ac_01_bull_example_reaches_a_preview_and_books` | `examples/data/bull-orders.csv`, the same way | below |
| 01 | PG `test_ac_01_examples_through_the_real_launcher_and_child` | both files through `Launcher` and `_MappedEngine` with `KURAFOLIO_LAUNCHER_CHILD_IMAGE`, as `test_ac_02_real_child_reaches_stage_admitted_through_the_worker` does, one subtest per file, each on its own `fresh_database()` (`seed()` creates a fixed table and uses a fixed `creation_operation_id`, so two sets cannot share a database); skip only when the variable is unset (CI sets it) | the same values as the two in-process tests, and no container left with the instance label |
| 02 | PG `test_ac_02_a_stalled_worker_cannot_publish_after_expiry` | Workers A and B on one database. Wrap A's `sql.call` so that its first `prepare_preview_v1` first forces A's lease to lapse (`session_replication_role=replica` UPDATE of `created_at` and `expires_at`, as in `test_ac_05_cleanup_lease_lapses_and_the_next_claim_fences_it`). A's in-memory `expires_at` stays about 60 s ahead, so A really sends the call. Two orders, as subtests on fresh databases: (a) B runs `_prepare_once()` before A's call goes through; (b) A's call goes through first, then B runs | A's call raises `import_stale` and A sends nothing more. B's lease fence = A's + 1. Exactly one `previews` row for the set, with B's `preview_id`. A logs `prepare_refused function=prepare_preview_v1 ... code=import_stale` |
| 02 | unit `test_ac_02_stale_publish_ends_the_step` | `PrepareSQL` raises `WorkerCallError('import_stale')` on `prepare_preview_v1` | no further call with that fence; no second `prepare_preview_v1`; outcome `'refused'` |
| 03 | unit `test_ac_03_margin_stops_calls_and_next_claim_reads_a_fresh_basis` | `PrepareSQL` advances the `FakeClock` by 10 s on every basis read | the first call with `clock > expires_at - 5 s` is not sent; no `prepare_preview_v1` and no `renew_member_v1` for the fence; outcome `'gave_up'`. After the clock passes `expires_at`, the next `_prepare_once()` claims fence 2, reads all eight resources in `BASIS_ORDER` (each first request has `cursor: None`) and sends `prepare_preview_v1` with fence 2 |
| 03 | unit `test_ac_03_five_second_boundary` | `prepare_preview_v1` due at exactly 5.000 s and at 4.999 s before `expires_at` | sent at 5.000 s; not sent at 4.999 s |
| 03 | unit `test_ac_03_worker_sql_retry_honours_not_after` | a `Retrying(WorkerSQL)` raising SQLSTATE `40001` once while its clock moves past `not_after` | exactly one `_execute`; `WorkerCallError('lease_margin')`. With `not_after=None` the merged retry test still passes |
| 03 | PG `test_ac_03_one_unrenewed_lease_then_a_fresh_basis` | worker and WorkerSQL share a clock function; after the `inputs` read it returns `expires_at - 4.999 s` | one prepare lease row, still `active` with its original `expires_at`; no preview; no further call. After forced expiry, `_prepare_once()` claims fence 2, reads from `inputs` again and creates one preview |
| 04 | PG `test_ac_04_decisions_reconcile_and_the_worker_prepares_the_new_revision` | Wealthsimple set prepared to NEEDS_MAPPING at revision `r` (capture lease 1's token, `job_id`, fence, its exact `prepare_preview_v1` request and bytes). Decide all proposed candidates through `decide_set_v1` | set `RECONCILING` at `r + 1`, control generation + 1. Replaying lease 1's exact `prepare_preview_v1` raises `import_stale`; a new `read_plan_basis_v1` with lease 1's fence and token raises `import_stale`. The next `_prepare_once()` claims fence 2; its pages carry `set_revision` `r + 1`; the preview is READY at `r + 2`; the set is READY |
| 05 | unit `test_ac_05_builder_refusal_is_logged_and_nothing_is_sent` | patch `review_bundle.build_review_bundle` to raise `IngestionError('import_invalid', '$.basis.inputs')` | no `prepare_preview_v1`; exactly one line `prepare_refused function=build_review_bundle request_id=<claim id> set_id=<set> code=import_invalid`; `$.basis` not in any log |
| 05 | unit `test_ac_05_check_refusal_is_logged_and_nothing_is_sent` | patch `approval.validate_review_bundle` to raise `IngestionError('import_invalid', '$.review.content_digest')` | as above with `function=validate_review_bundle` |
| 05 | unit `test_ac_05_unexpected_error_is_internal_error_without_text` | the builder raises `KeyError('Synthetic label 565.00')` | code `internal_error`; neither `Synthetic` nor `565.00` in any log (do not check a bare `565`: digits occur inside the logged UUIDs) |
| 05 | unit `test_ac_05_other_sets_are_served_while_a_refused_lease_is_live` | `PrepareSQL` offers set X, then set Y; the builder refuses X only | X refused and nothing sent for it; the next `_prepare_once()` prepares Y |
| 05 | PG `test_ac_05_refused_bundle_is_never_sent_and_the_set_is_claimed_again` | Wealthsimple set admitted; builder patched to refuse; then, separately, the check patched to refuse | no `previews` row; set state, revision and the three root generations equal their values before; one log line per attempt; a second `_prepare_once()` while the lease is live returns `'no_work'`; after forced expiry it claims fence 2 and is refused the same way, with a second log line |
| 06 | unit `test_ac_01_calls_are_the_six_worker_functions_and_nothing_else` (rename to `test_ac_06_calls_are_the_eight_worker_functions`; keep `AC-IMP-007F-01` in its docstring beside `AC-IMP-007V-06`) | the merged AC-IMP-007F-01 test | `CALLS` equals the 8-tuple above; every name is in `ingestion_schema.WORKER`. Replace the scan that forbids `read_plan_basis_v1`, `prepare_preview_v1` and `'prepare'` in `worker*.py` with a name-based scan in the same `assertNotIn` style: for every `name` in `{f['name'] for f in ingestion_schema.inventory()['functions']} - set(CALLS)`, assert `name` does not appear in any `worker*.py`. Do not use a `[a-z_]+_v1` pattern: `worker.py` already holds the literal `'native_discovery_v1'`, which is a payload kind, not a function |
| 06 | unit `test_ac_01_refuses_unknown_and_prepare_names_before_connecting` (rename to `test_ac_06_refuses_unknown_names_and_kinds_before_connecting`; keep `AC-IMP-007F-01` in its docstring) | the merged test, with the database that raises on `engine` | still refused: an unknown name, `wl_ingestion.claim_member_v1`, `claim_plan_v1` with `work_kind: 'normalize'`, `read_plan_basis_v1` with `work_kind: 'cleanup'` or a non-null `member_id`, `read_plan_basis_v1` with `payload=b'x'`, `prepare_preview_v1` with `payload=None`. Accepted: `claim_plan_v1` with `work_kind: 'prepare'` reaches `_execute` (use a `Retrying`-style subclass) |
| 06 | PG, existing | `test_ac_01_worker_role_reads_and_gateway_functions_are_denied` and `test_ac_01_request_id_replay_returns_the_same_claim` | still pass unchanged |
| 07 | unit `test_ac_07_prepare_writes_no_basis_to_journal_files_or_logs` | a success, a builder refusal and a margin give-up, with `assertLogs('kurafolio', 'DEBUG')` | every record from `kurafolio.ingestion.worker` with a `prepare_` prefix matches the three formats above in full, and every `kurafolio.ingestion.worker_sql` record matches `worker_call function=\S+ request_id=\S+ code=[a-z_]+`. The full-line match is the main guarantee. On top of it, no log contains a 64-hex digest (stage digest, `content_digest`), an account `label` or `source_account_key`, an amount written with a decimal point (for example `0.003`), or the exact `preview_id`. Do not check bare integers such as `150` or `1000`, which occur inside random UUIDs; `journal.records()` and the journal directory listing are unchanged |
| 07 | PG, inside the AC-01, AC-03 and AC-05 tests | the same helper `_assert_content_free(logs, worker, minimal)` | the same, on real example data |
| 08 | unit `test_ac_08_docs_say_sets_reach_a_preview` | read the three docs | none contains "Until IMP-007V", "never prepares work", "Neither process performs preparation" or "No worker calls the builder until IMP-007V"; `docs/web-v2-imports.md` contains a sentence saying a set the worker cannot prepare waits until it is cancelled or expires |

AC-01 setup and expected values:

- Generalize `_wealthsimple_member(name, child_image)` into `_example_member(name, provider, image_digest)`, and keep `_wealthsimple_member` as a thin wrapper so `test_ac_02_real_child_reaches_stage_admitted_through_the_worker` is unchanged. Wealthsimple: `builtin_descriptors`, `wealthsimple-holdings-footer-v1`, `identity_policy: 'snapshot_semantic'`. Bull: `import_descriptors`, `bullbitcoin-orders-utc-v2` (the PLG-105 V2 path; v1 and v2 give the same expected values), `identity_policy: 'provider_scoped_stable'` and `ParseContext(..., account_alias='synthetic-bull')`. Both use entry point `kurafolio.ingestion.runner_child:main`. In-process runs use image digest `'2' * 64`.
- In-process child launcher: a `FakeLauncher` subclass whose `start()` computes `payload` with the child's logic: `runner_child._fixed_adapter(registrations() + import_registrations(), metadata['format_version']).normalize(raw, export_version=..., context=source.decode(source_v2.ParseContext, context['parser_context']))`, then `source_v2.canonical_json(batch).encode()`. Do not mock `discovery.admit_parser2`: the booked facts must come from the real projection.
- Upload: the set is created and reserved with `create_set_v1` and `reserve_member_v1` (`reserve`, then `bind`) as `seed()` does, since IMP-007U is not merged. The handoff is `worker.handoff(metadata, context, raw)` followed by `worker._executor.run()`, as the merged IMP-007F tests do; the handoff transport is covered by AC-IMP-007F-01.
- No human or test step: start `threading.Thread(target=worker._prepare_loop, daemon=True)` before the handoff, then poll the database every 0.2 s for at most 30 s until the set has a preview. The test never calls a prepare function or `_prepare_once()` itself. Stop the loop with the worker's stop event in cleanup.
- Decisions: read the stored review (`review_bytes` of the set's preview). Its state must be `NEEDS_MAPPING`. Build decisions as `proposed_ready` in `tests/test_ingestion_review_bundle.py` does: map every `target_candidate` with `target.mode == 'proposed'`, the matching `new_entities`, no authorities or parents, and `expected_set_revision` = the review's `set_revision`. Send them with `gateway_statement('decide_set_v1', ...)`. Poll again until the set is `READY`, then confirm with `accept_statement` (`preview_digest` = `digest(plan)` of the stored `plan_bytes`).
- Before confirming, read the stage `minimal_bytes` to resolve local IDs. Check every booked `source_revisions.typed_bytes` equals `codec.encode` of its staged row, as `tests/test_ingestion_sale_postgres.py` does. Compare amounts as `Decimal`.
- Expected values are the independent literals in `tests/fixtures/ingestion/oracle.json` `builtin-inputs.json`. The oracle wins if code disagrees; never edit the oracle.

| Oracle field | Booked assertion |
|---|---|
| `wealthsimple_expected.accounts` 3 | `wl_pg.accounts` rows for the portfolio = 3 |
| `positions` 6 | 6 `records` revisions, each `record_type: 'position'` |
| `cad_native_positions_sum` 565, `usd_native_positions_sum` 150 | sum of `market_value.amount` by currency: CAD 565, USD 150 |
| `as_of` 2024-02-01T10:00:00-05:00 | the one `snapshots` revision has `as_of.token` equal to it |
| `coverage` partial | every `coverage` revision has `status: 'partial'` |
| `membership` unknown | one `membership` revision with `status: 'unknown'` |
| `bull_expected.accounts` 2 | `wl_pg.accounts` rows = 2 |
| `completed_orders` 3, `completed_buys` 2 | 3 `records` revisions with `status: 'completed'`; 2 of them `kind: 'BUY'` |
| `btc` 0.00400000, `lbtc` 0.00300000 | sum of `ACQUISITION` leg quantities of the BUY records by asset symbol (via the stage's `assets`) |
| `purchase_cost_cad` 700.00 | sum of `acquisition_cost_cad.amount` of the BUY records |
| `funding_cad` 1000.00, `contribution_boundary` unclassified | sum of `cash_flow.cash_amount.amount` of the `FUNDING` records = 1000; each has `cash_flow.boundary: 'unclassified'` and `legs: []`; record kinds are only `BUY` and `FUNDING` |
| `wallet_truth` false | no `snapshots` revision and no `snapshot_heads` row for the portfolio |

Both sets end `COMMITTED` with one receipt.

### Docs (AC-08)

- `docs/web-v2-import-worker.md`: the intro sentence "Neither process performs preparation; that is IMP-007V." becomes a description of the prepare step: after every member is admitted, and again after the user's decisions, the worker claims the set's prepare lease, reads the basis, builds and checks the review and publishes one preview. Replace the bullet "Until IMP-007V, a set whose members normalize stays `NORMALIZING`..." with the prepare lease rules (one lease of at most 60 s, never renewed, 5 s margin) and the waiting rule below.
- `docs/web-v2-imports.md`: in the worker bullet, "exactly six database calls (...) and never prepares work" becomes the eight calls and the prepare step, and "Until IMP-007V lands, a normalized set waits in NORMALIZING..." is removed. Add: "A set the worker cannot prepare waits until the user cancels it or it expires; the worker logs a fixed code on each attempt." Change "The prepare branch stays with IMP-007V." (storage fragments paragraph) and "No worker calls the builder until IMP-007V." (builder paragraph) to say the worker's prepare step calls them.
- `docs/capability-status.md`: drop "prepare work (IMP-007V)" from "The remaining stages are ...", keep the other items, and re-check that the next sentence ("No new financial booking, browser workflow or workspace migration is activated.") is still true; with IMP-007U and IMP-007S unmerged it should be.

### Rollback

Revert the pull request. No schema, grant, migration or data change is made. A set whose step was in flight keeps its state; its prepare lease lapses within 60 s, and under the reverted worker it waits for cancel or expiry as before.

### Do not touch

`review_bundle.py`, `approval.py`, `codec.py`, `contracts.py`, `ingestion_schema.py`, `ingestion_migration.py` and the grants, the frozen `docs/specs/imp-007-r7/` bundle (including its six-resource enums) and `oracle.json`, the launcher, `handoff_server.py`, the journal format, `LeaseKeeper`, and normalize and cleanup behaviour. No renewal for prepare leases (D6). No SQL to reject an unpreparable set (Q25).

### Stop and ask if

- `spec` reports `CHANGED`, a "Before you claim" check fails, or IMP-007U merged.
- The worker role is denied `EXECUTE` on `read_plan_basis_v1` or `prepare_preview_v1` under the merged grants.
- The builder or the check refuses a real example basis, or either example set is CONFLICT after all proposed mappings are decided. Do not change the builder, and do not add authority decisions to force READY.
- A booked value differs from `builtin-inputs.json`.
- A refusal in AC-02 or AC-04 comes back with a code other than `import_stale`.
- A prepare claim on a member rebuilt by `_example_member` returns `no_work` or `source_unavailable`. Check first that the seeded session's `expires_at` and `last_activity + 1800 s` are in the future, since the claim skips a set whose session ended. Do not change member pins beyond what `_wealthsimple_member` already does. Amendment 1's insert into `wl_sources.synthetic_installation_ids` is a fixture row, not a member pin, and is required.
- One step on an example set does not fit in one lease with the 5 s margin.
- The new PostgreSQL methods push job `postgres-ingestion` past its 15-minute timeout.
- Any log line would need a field outside the three formats above.

### Amendment 1 (2026-12-02): accept on the example sets, fixture memory and the refusal wait

This amendment answers Decisions needed item 3 and review finding F1 (Context, "Block of 2026-12-02"). It changes test fixtures and one loop wait. It changes no SQL, grant, DTO, `review_bundle.py`, `approval.py` or gated text. Do the three steps in order, and push after each one so CI shows which fix cleared which failure.

Before you start, merge `origin/main` into the build branch again after this amendment's pull request merges. The earlier merge of `3e0c571` (f44aae2) does not carry this amendment. `tests/test_postgres_worker.py`, `tests/test_postgres_migration.py`, `.github/workflows/ci.yml` and both worker docs changed in #126; re-run the "Before you claim" step 2 check against the new base. `tickets/IMP-007V.md` will conflict. Resolve it this way:

- Context, Build plan, Decisions needed: take `main`'s text. `main`'s Decisions needed item 3 replaces the branch's.
- Plan: take `main`'s list, then tick again the items the branch had ticked.
- Front matter, Handoff and Log: keep the branch's, add `main`'s new Log line in date order, and set `status: in_progress` with an `updated` date when you resume.

**A1-1. Seed fix for `import_conflict` (AC-01).** In `_example_member` (`tests/test_postgres_worker.py`), inside the existing `session_replication_role=replica` transaction, add `install` to the accepted-input FK target as well:

```python
"INSERT INTO wl_sources.synthetic_installation_ids VALUES('" + install + "') ON CONFLICT DO NOTHING;"
```

Put it next to the existing `synthetic_worker_installation_ids` insert. The table already exists in every database built by `seed()`, which runs `accept_seed()`'s `CREATE TABLE` and `ALTER TABLE ... accepted_inputs_installation_fk`. Do not drop or retarget the constraint again, and do not change `accept_seed`, `create_seed` or `seed`. `_wealthsimple_member` calls `_example_member`, so `test_ac_02_real_child_reaches_stage_admitted_through_the_worker` also gets the row. That test never accepts, so its assertions do not change.

**A1-2. Worker fixture memory and diagnostics (the crash).** In `WorkerPostgresTests.setUpClass` (`tests/test_postgres_worker.py`), follow the pattern of the parent class `pg.IngestionAppendOnlyPostgresTests` from #126:

- Set `cls.failure_seen = True` as the first statement, so a failed setup reports.
- Right after `cls.addClassCleanup(cls.remove_owned_container)`, add `cls.addClassCleanup(cls.report_memory_diagnostics)`. Class cleanups run last-in first-out, so the diagnostics are taken before the container is removed.
- Replace `'--memory', '512m'` with `'--memory', cls.MEMORY`. The class inherits `MEMORY = '1g'` from the parent. Keep `--tmpfs ...size=512m`, `--cpus 1` and `--pids-limit 128`, and add no `--memory-swap`. This is the same limit the owner approved as IMP-008 D9 for the parent fixture.
- Set `cls.failure_seen = False` as the last statement of `setUpClass`, after the roles and grants succeed.
- Reuse `pg.container_memory_diagnostics` and the inherited `report_memory_diagnostics` and `run` unchanged. Do not edit `tests/test_postgres_migration.py`.

No new test is needed for this: the merged `IngestionFixtureDiagnosticsTests` cover the helper, and the independent review checks the four lines. The diagnostics line holds only allowlisted counters and no SQL or data.

**A1-3. Wait after every outcome except `'prepared'` (F1).** `_prepare_loop` waits `1 + secrets.randbelow(1000) / 1000` s through `self._stop.wait(...)` after `'no_work'`, `'refused'` and `'gave_up'`, and loops at once only after `'prepared'`. The unexpected-exception branch keeps its 2 s wait. `_prepare_once`, the log formats and every AC test that calls `_prepare_once()` directly are unchanged. The PostgreSQL AC-01 tests run `_prepare_loop` and poll for up to 30 s, which leaves room for one wait.

Add one unit test in `tests/test_ingestion_worker.py` (default suite, no PostgreSQL):

| Test | Case | Expected |
|---|---|---|
| `test_prepare_loop_waits_after_every_outcome_but_prepared` (docstring names review finding F1) | Patch `worker._prepare_once` to return `'refused'`, `'prepared'`, `'gave_up'`, `'no_work'` in turn. Replace `worker._stop` with a fake event whose `is_set()` turns true after the fourth `_prepare_once` call and whose `wait(d)` records `d` and returns `False`. Run `worker._prepare_loop()` in the test thread | exactly four `_prepare_once` calls and exactly three recorded waits, after the first, third and fourth outcomes, each with `1 <= d < 2`. No wait follows `'prepared'` |

Add a second case to the same test, or a sibling test: `_prepare_once` raises `RuntimeError` once and then stops the loop. One `prepare_refused function=worker request_id=none set_id=none code=internal_error` line is logged and one wait of exactly 2 is recorded. Match the logged line in full.

**CI.** No PostgreSQL method is added, so `postgres-foundation --expect-skipped` and `postgres-ingestion --expect-skipped 0` stay as the merge with `3e0c571` leaves them. Recount the skips after the merge, because #126 changed the `postgres-foundation` count, and keep the comment above it true.

**Order and evidence.** Push A1-1 and A1-2 together, then A1-3. Record in the Handoff and the PR description:

- the `postgres-ingestion` run and job for each pushed head, and
- the diagnostics line if any `WorkerPostgresTests` case fails (it prints only on failure).

A clean run prints no line, and that is the expected result.

**Stop and ask (in addition to the list above):**

- Accept still returns `import_conflict` after A1-1 with no server crash. Then the cause is not the installation FK. Do not change the accept SQL; set `blocked` with the run link. The planner will then decide on a SQL ticket.
- The server still crashes at 1 GiB. Set `blocked` with the diagnostics line (`events.oom_kill`, `backend_sigkill`, `memory.peak`). Do not raise the limit above 1 GiB, add swap, or change `--cpus`, `--pids-limit` or the tmpfs size.
- Any accept code other than `ok: true` on either example set after both fixes, or a job time above 15 minutes.

**Rollback.** As above: revert the pull request. A1-1 and A1-2 are test-only, and A1-3 only changes how long an idle or refused worker waits.

### Amendment 2 (2026-12-03): measure where the memory goes, then apply the matching fix

This amendment answers Decisions needed item 4 (Context, "Block of 2026-12-03"). A1-1, A1-2 and A1-3 stay as built. It changes only `tests/test_postgres_worker.py` and, under rule R1 below, the worker container's PostgreSQL settings. It changes no SQL, grant, DTO, builder, check, gated text, `tests/test_postgres_migration.py` or the parent fixture.

Keep these as they are: the 1 GiB limit, Docker's default swap, the 512m tmpfs, `--cpus 1` and `--pids-limit 128`.

Merge `origin/main` into the build branch after this amendment's pull request merges. Resolve `tickets/IMP-007V.md` the same way as for Amendment 1.

**A2-1. Accept memory sampler (test-only, prints only on failure; push it alone).** In `tests/test_postgres_worker.py`:

- A module function `_container_sample(command, container)`.
  - It makes exactly one call: `docker exec <container> sh -c '<script>'`, with a 5 s timeout.
  - The fixed script prints:
    - `memory.current`;
    - the `anon`, `shmem`, `file` and `kernel` lines of `/sys/fs/cgroup/memory.stat`;
    - `du -sk "$PGDATA/pg_wal" "$PGDATA/base"`. The image sets `PGDATA`, and `docker exec` inherits it.
    - for every `/proc/[0-9]*/status`, the `Name:` and `RssAnon:` lines.
  - It parses the output with fixed regexes into integers: `current`, `anon`, `shmem`, `file`, `kernel`, `wal_kb`, `base_kb` and `proc_anon_kb` (the largest `RssAnon`), plus `proc_comm`, the `Name:` of that process.
  - `proc_comm` is kept only if it matches `[a-z_-]{1,15}`; otherwise it is `other`. Any field it cannot read is `unavailable`, and an `OSError`, `SubprocessError` or non-zero exit makes every field `unavailable`.
  - It reads no command line and no SQL, and puts no database name in its output.
- A module function `_parse_container_sample(stdout)` that does the parsing above, so it can be tested without Docker.
- In `WorkerPostgresTests.setUpClass`, after the DDL succeeds, run one `SELECT current_setting('server_version_num')||' '||current_setting('shared_buffers')||' '||current_setting('max_wal_size');` through `cls.sql`. Keep it as `cls.server_settings` after checking it against `[0-9]+ [0-9A-Za-z]+ [0-9A-Za-z]+`; otherwise use `unavailable`.
- In `_drive_example`, around the existing `labelled_on(... accept_statement ...)` call only:
  - take one sample before it;
  - start a daemon thread that samples every 0.2 s until the call returns or raises, and keeps the maximum of each integer field plus the `proc_comm` of the largest `proc_anon_kb`;
  - stop and join the thread in a `finally`.
- If the call raises, or `accepted['ACCEPT']['ok']` is not true, print one line to `sys.stderr`, cut to 1024 characters, before the existing assertion fails:

  ```text
  Synthetic accept memory: provider=<wealthsimple|bullbitcoin> server=<server_version_num shared_buffers max_wal_size> samples=<n> before_current=<..> before_anon=<..> before_shmem=<..> before_wal_kb=<..> before_base_kb=<..> max_current=<..> max_anon=<..> max_shmem=<..> max_file=<..> max_kernel=<..> max_wal_kb=<..> max_base_kb=<..> max_proc_anon_kb=<..> max_proc_comm=<..>
  ```

  Nothing else changes in the test. A passing accept prints nothing.
- A no-Docker test class `ContainerSampleParseTests` in the same file, outside the gated class, so it runs in the default suite. `test_parse_reads_only_the_fixed_counters` feeds `_parse_container_sample` a synthetic output with two processes and an extra unknown line, and expects the exact dict. `test_parse_marks_malformed_fields_unavailable` feeds a truncated output. These add no PostgreSQL method, so the `--expect-skipped` counts stay as they are.

Push A2-1 by itself and copy every `Synthetic accept memory` line and the `Synthetic PostgreSQL memory diagnostics` line into the Handoff and the PR description.

**A2-2. Decision rule.** Read the first failing accept's line (the in-process Bull test runs first) and apply the first rule that matches:

| Rule | Condition on that line | Builder action |
|---|---|---|
| R1 WAL in tmpfs | `max_wal_kb` ≥ 262144 (256 MiB) | Fixture fix, already approved by this plan: in the worker class's `docker run`, append `postgres -c max_wal_size=64MB -c min_wal_size=32MB` after `cls.IMAGE`. Push it alone. If every accept then books, continue with the open Plan items. If not, stop with the new lines |
| R2 database files | `max_base_kb` ≥ 262144 | Stop with the lines. The planner decides on the database fan-out of `fresh_database` |
| R3 one backend | `max_proc_anon_kb` ≥ 409600 (400 MiB) and `max_proc_comm` is `postgres` | Stop with the lines. The planner files a SQL ticket for accept memory on real example plans, and IMP-007V depends on it. Do not change the accept SQL here |
| R4 a client | `max_proc_anon_kb` ≥ 409600 and `max_proc_comm` is `psql` | Stop with the lines. The test harness is at fault, and the planner amends it |
| R5 none | none of the above | Stop with the lines |

**Stop and ask (in addition to Amendment 1 and the main list):**

- Once an accept returns, it returns `import_conflict`. A1-1 has not cleared the installation FK; stop as Amendment 1 says.
- After R1, AC-02 `a_first` still fails. Record its first failing call and code; the AC-02 assertions do not change.
- Any wish to raise the memory limit, add swap, or change the tmpfs size, `--cpus` or `--pids-limit`: these need an owner decision (IMP-008 D9 set 1 GiB).

**Rollback.** As above. A2-1 is test-only. R1 changes only the disposable test container's PostgreSQL settings.

## Plan

- [x] Owner answers Decision 1 (2026-11-21: (a)).
- [x] Planner writes the Build plan from the merged IMP-007F and IMP-007P code, after Gate A (plan pull request; takes effect when merged).
- [x] `worker_sql.py`: the two new `CALLS` names and contracts, the `prepare` claim kind, the request guards and `not_after`; update the two AC-IMP-007F-01 unit tests (AC-06).
- [x] `worker.py`: `_prepare_once` and `_prepare_loop`, the log formats and the 5 s margin; unit tests for AC-02, 03, 05, 07 and 08. Commit and push.
- [x] Real-PostgreSQL tests for AC-01 (both files in-process, then the Docker variant through the real launcher and child), 02, 03, 04, 05 and 07; raise `postgres-foundation --expect-skipped`. Commit and push.
- [x] Docs (AC-08); full suite, `check_language.py`, publication guards and `check_pr_image.py`; pull request with the independent QA and Architect reviews.
- [x] Planner answers Decisions needed item 3 and review finding F1 with Build plan Amendment 1 (plan pull request; takes effect when merged).
- [x] After the plan pull request merges, merge `origin/main` into the build branch and resolve `tickets/IMP-007V.md` as Amendment 1 says.
- [x] Amendment 1 steps A1-1 (seed row) and A1-2 (1 GiB worker fixture and diagnostics); push and record the `postgres-ingestion` result.
- [x] Amendment 1 step A1-3 (wait after every outcome but `'prepared'`) and its unit test; push, rerun the independent review on the new head and refresh the PR body.
- [x] Planner answers Decisions needed item 4 with Build plan Amendment 2 (plan pull request; takes effect when merged).
- [x] After that plan pull request merges, merge `origin/main` into the build branch and resolve `tickets/IMP-007V.md` as Amendment 1 says.
- [x] Amendment 2 step A2-1 (accept memory sampler and its parse tests); push alone and record every diagnostics line.
- [x] Amendment 2 step A2-2: apply R1 and push alone, or stop as the rule says (not needed: no accept failed on 3935089).

## Decisions needed

Only the owner answers. The planner recommends an option.

1. What happens when the builder or the check refuses a set's basis. No worker function reports that a set cannot be prepared, and `claim_plan_v1` hands out the oldest eligible set first, so the same set is claimed again each time its lease lapses (about once a minute) until the user cancels it or it expires. Other sets are still served while its lease is live. (a) Accept that for the MVP: the worker logs a fixed code on each attempt, and the docs say that a set that cannot be prepared waits until it is cancelled or expires. (b) File a SQL ticket for a worker function that rejects the set with a fixed code under the prepare lease, so the user sees the failure at once; it shares the `ingestion-schema-sql` lock with IMP-007N, IMP-007O, IMP-007Q and IMP-007R. The planner recommends (a) now and (b) as a follow-up if refusals show up in practice.
   **Resolved 2026-11-21: (a).** Asked "IMP-007V (prepare step): if the ReviewBundle builder refuses a set's basis ... What now?", the owner chose "Accept for MVP (Recommended)": the worker logs a fixed code each attempt; the docs say such a set waits for cancel or expiry; a SQL ticket is filed later only if it happens in practice. Requirements, AC-05 and AC-08 state this rule.
2. Gate A: the owner approves the Goal, Requirements and Acceptance criteria above, with the answer to item 1 written into them, or asks for changes.
   **Resolved 2026-11-21.** Asked "Gate A, tickets rewritten with your decisions. Which do you approve exactly as written?" with this ticket listed at sha256:4b99ed6139aa7ea5e31268a7f185c93b2b57e28a6c808d107422763bc827ad6b, the owner selected "IMP-007Q,IMP-007R,IMP-007V" (Q32). `gate_approval` and `spec_approved` record it.
3. Acceptance of the example sets fails against real PostgreSQL (builder, owner or planner answers; found 2026-12-02 in CI job `postgres-ingestion` of PR #136). Both sets reach a READY preview, but `accept_preview_v1` returned `import_conflict` (Bull, 0b4843f) or the PostgreSQL server crashed (real-launcher Wealthsimple on 0b4843f, Bull on c26a838 and 3883b87). Question: should a planner amend the plan (fix the seed, or file a SQL ticket for accept on real example data), or is a local server log needed first?
   **Answered 2026-12-02 by the planner: amend the Build plan (Amendment 1).** `import_conflict` is a test-seed defect: `_example_member` does not add the example installation ID to `wl_sources.synthetic_installation_ids`, the fixture target of `accepted_inputs_installation_fk` (Context). The crash matches the memory pressure IMP-008 reproduced at 512 MiB, and the worker fixture still runs at 512 MiB without diagnostics. Amendment 1 adds the seed row, the 1 GiB limit and the failure-only diagnostics. No SQL ticket is filed, and no local log is required first, because the diagnostics line in CI tells an OOM kill from another crash. If either failure survives the fixes, the builder stops and the planner decides again with that evidence. Review finding F1 is accepted in the same amendment (step A1-3). Goal, Requirements and Acceptance criteria are unchanged, so no Gate A is needed. The owner can still reject the 1 GiB worker fixture when reviewing the plan pull request.
4. The crash persists at 1 GiB (builder, owner or planner answers; found 2026-12-03 on d1d3ec2, run 47009023127). With A1-1 and A1-2, the accept of every real example set, and one basis read in AC-02 `a_first`, is killed by the cgroup OOM killer (`events.oom_kill=10`, `backend_sigkill=5`, `memory.peak` = 1 GiB). Question: is this (a) a fixture or test-scope issue, (b) a memory problem in `accept_preview_v1` on real example data that needs its own SQL ticket, or (c) a reason to raise the limit above the owner-approved 1 GiB?
   **Answered 2026-12-03 by the planner: not (c); measure first (Amendment 2).** The job kept no figure that tells (a) from (b) (Context, "Block of 2026-12-03"). Amendment 2 adds a failure-only sampler around the accept call that splits the cgroup into anonymous memory, shared memory and tmpfs, WAL and database file sizes, and the largest process. Its rule then sends the build one of three ways: R1 applies a pre-approved fixture fix (`max_wal_size=64MB` in the worker container); R3 stops for a SQL ticket; the other rules stop for the planner. Goal, Requirements and Acceptance criteria are unchanged, and no owner decision is needed unless the owner wants the limit raised, which the planner does not recommend.

## Handoff

- State: Done on the branch. All Plan items are ticked; Amendments 1 and 2 are built. `postgres-ingestion` passed on 3935089 (run 47027781795, job 143984937248; 30 `WorkerPostgresTests` run, 0 skipped, every AC-IMP-007V test ok). No `Synthetic accept memory` or `Synthetic PostgreSQL memory diagnostics` line was printed (they print only on failure), so A2-2's rules R1 to R5 were not needed. The earlier out-of-memory crash on d1d3ec2 (`oom_killed=true`, `events.oom_kill=10`, `backend_sigkill=5`, 1 GiB) did not reproduce and its cause is unproven. The independent review ran twice (0b4843f, 96f4996); round 2 had one must-fix test finding (F-1), repaired in e906938 along with F-3.
- Next step: the owner's review. Recheck the CI on the final head.
- Verify: `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_ingestion_*.py' -v` and `KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_postgres_*.py' -v`
- Gotchas: The build sandbox cannot bind a port, so the PostgreSQL tests only ran in CI. A prepare lease never renews (D6). `_example_member` returns the catalog digest it wrote.
- Open questions: none.

## Log

- 2026-11-20 claude-code/opus-5.5: filed in plan pull request #86 from the owner's decision of 2026-11-20 on "IMP-007F problem: the repo's pr-check fails any PR from the ticket's branch unless the ticket is done ... How should this work?": the owner chose "Split prepare out (Recommended)": "Move the prepare step and AC-04 to a new ticket (IMP-007V) that depends on IMP-007F and IMP-007P. IMP-007F (worker + launcher) finishes after PR 2, unblocking IMP-007S. Same pattern as the IMP-007E upload split." AC-IMP-007V-01 is the former AC-IMP-007F-04, with "the IMP-007E routes (or their SQL functions if 007E is not merged)" changed to the IMP-007U upload route, which now owns upload; AC-IMP-007V-02 is the prepare case of AC-IMP-007F-05. Status backlog; no Gate A yet.
- 2026-11-21 claude-code/opus-5.5: recorded the owner's answer of 2026-11-21 in plan pull request #95. Decision 1: asked "IMP-007V (prepare step): if the ReviewBundle builder refuses a set's basis ... What now?", the owner chose "Accept for MVP (Recommended)": the worker logs a fixed code each attempt; the docs say such a set waits for cancel or expiry; a SQL ticket is filed later only if it happens in practice. Gated changes: a new Requirements bullet states that rule (the worker logs the builder's or the check's fixed error code with the function name, `request_id` and set ID, sends nothing more and ends the step; the set is reclaimed after each lapse until cancel or expiry); AC-05 adds the log and the reclaim; AC-08 adds the docs sentence. Spec hash sha256:6daff94ac59979da4c3fc2e0b2a2abbc9dacac823c566afb651e91e2e22c49fe becomes sha256:4b99ed6139aa7ea5e31268a7f185c93b2b57e28a6c808d107422763bc827ad6b; still backlog, no Gate A.
- 2026-11-21 claude-code/opus-5.5: recorded Gate A in plan pull request #95. Asked "Gate A, tickets rewritten with your decisions. Which do you approve exactly as written?" (Q32) with this ticket listed at sha256:4b99ed6139aa7ea5e31268a7f185c93b2b57e28a6c808d107422763bc827ad6b, the owner selected "IMP-007Q,IMP-007R,IMP-007V". `gate_approval` set to "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q32)"; `spec_approved` set to sha256:4b99ed6139aa7ea5e31268a7f185c93b2b57e28a6c808d107422763bc827ad6b, which `tickets.py spec` reports as the current hash; status backlog becomes ready. Decisions needed item 2 resolved. No Build plan yet; the planner writes it in a later pull request.
- 2026-11-29 claude-code/opus-5.5: wrote the Build plan in plan pull request #132, from `main` at `3ab27ab` after IMP-007F (#116) and IMP-007P (#108) merged. Context corrected: `read_plan_basis_v1` and the builder use eight basis resources (`decisions` and `context` besides the six named before); the frozen r7 bundle still lists six and stays unchanged. Goal, Requirements and Acceptance criteria are unchanged; the spec hash still matches `spec_approved`. No new owner decision.
- 2026-12-01 claude-code/sonnet-5.5: claimed IMP-007V with `--worktree-path` (the sandbox cannot create worktrees); status ready becomes in_progress. No owner model override.
- 2026-12-02 claude-code/opus-5.5: answered Decisions needed item 3 and review finding F1 in plan pull request #137 with Build plan Amendment 1, from `main` at `3e0c571`. `import_conflict` comes from the AC-01 seed (`_example_member` leaves the example installation ID out of the `accepted_inputs_installation_fk` fixture target); the server crash matches memory pressure in the 512 MiB worker fixture. The amendment adds the seed row, the 1 GiB worker fixture with the failure-only diagnostics from #126, and a 1 to 2 s wait after every prepare outcome except `prepared`. Goal, Requirements and Acceptance criteria are unchanged and the spec hash still matches `spec_approved`; no Gate A is needed. The claim, status and Handoff stay with the builder on PR #136.
- 2026-12-02 claude-code/sonnet-5.5: set blocked. CI `postgres-ingestion` on 0b4843f and c26a838 shows the example sets reach READY but `accept_preview_v1` returns `import_conflict` (Bull) or crashes the PostgreSQL server (Wealthsimple real launcher on 0b4843f, Bull on c26a838); no server log is available. Question recorded under Decisions needed item 3.
- 2026-12-03 claude-code/opus-5.5: answered Decisions needed item 4 in plan pull request #138 with Build plan Amendment 2, from `main` at `1e338c1`. The crash at 1 GiB on d1d3ec2 (run 47009023127) does not tell fixture pressure from accept memory, so the amendment adds a failure-only sampler around the accept call and a rule: a pre-approved `max_wal_size=64MB` fixture fix if WAL fills the tmpfs, otherwise stop for the planner (a SQL ticket if one backend holds the memory). The limit stays at 1 GiB. Goal, Requirements and Acceptance criteria are unchanged and the spec hash still matches `spec_approved`; no Gate A is needed. The claim, status and Handoff stay with the builder on PR #136.
- 2026-12-03 claude-code/sonnet-5.5: set blocked again by Amendment 1's stop-and-ask rule. After A1-1 and A1-2 (head d1d3ec2) `postgres-ingestion` still crashes the PostgreSQL server in the example accept: `oom_killed=true memory.max=1073741824 memory.peak=1073741824 events.oom_kill=10 backend_sigkill=5`. Limit not raised, no SQL touched.
- 2026-12-03 claude-code/sonnet-5.5: resumed after Amendment 2 (plan pull request #138). Merged `main`, built A2-1 and pushed it alone; `postgres-ingestion` passed on 3935089 with no failure line, so the A2-2 rules did not apply. Status in_review for the repeat independent review.
- 2026-12-03 claude-code/sonnet-5.5: IMP-007V done on PR #136. Implemented by claude-code/sonnet-5.5, reviewed by claude-code/opus-5.5 (two independent review rounds), 2 review repair rounds (round 1: log scoping, loop wait and housekeeping; round 2: the loop test order and F-3). The Build plan failed to say: the example-set accept seed row and the worker container memory (Amendments 1 and 2), and the wait after a refused claim (F1, Amendment 1).
