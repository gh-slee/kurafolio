---
id: IMP-007X
title: Extend the prepare basis so the review can ask for a choice between competing source streams
priority: P1
status: ready
type: feature
parent: IMP-007
depends_on: [IMP-007P, IMP-117, IMP-119]
resources: [ingestion-schema-sql, ingestion-review-bundle, migration-order, postgres-schema, ingestion-operator]
risk: critical
size: M
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-12-24, \"approved\" to Gate A on the Goal, Requirements and Acceptance criteria as written at sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36 and the competing-streams-v1 fields in the Build plan, in the orchestrator session"
review: independent
branch: 
pr: 
spec: docs/specs/imp-007-r7/spec.md
spec_approved: sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36
updated: 2026-12-24
---

# IMP-007X: Extend the prepare basis so the review can ask for a choice between competing source streams

## Goal

When a user imports activities from a second connection that maps to the same real account as an earlier connection, and the two streams overlap, the preview must ask which stream is authoritative instead of failing. Today the database refuses such a Plan, and the set waits for cancel or expiry without telling the user why. Give the prepare basis the facts the review builder needs to detect the overlap and show a CONFLICT review that asks for the authority choice.

## Context

Corrected on 2026-12-24 against `main` at `7d12dbd`.

- Filed on 2026-11-22 in plan pull request #105 (IMP-007P) from the owner's answer to IMP-007P Decisions needed item 3: asked "Do you accept the planner's recommendations on decisions 2 to 4?", the owner answered "Accept all three". Item 3 (a) builds IMP-007P without this check and files this follow-up. IMP-007P has merged.
- `_stream_authority_sql` in `src/kurafolio/persistence/ingestion_schema.py` (line 1298 at `7d12dbd`, called from `_references_v1`) refuses a Plan with `import_conflict` when an incoming activity and an active accepted activity of another connection have the same mapped source account and `kind`, overlapping coverage windows for that account and source kind, and no `mirror`, `independent` or `authority` link or decision for that pair. An unknown time comparison counts as overlap. It reads the accepted side from `accepted_basis`, which `_references_v1` fills from every active activity head of the portfolio (the `needed` query, lines 1532 to 1549).
- The check covers activities only. It does not compare snapshots.
- `AcceptedRevisionBasis` in `docs/specs/imp-007-r7/wire-contracts.json`, served by the `revisions` resource of `read_plan_basis_v1`, still has no connection ID, no mapped source account, no mapped kind and no accepted coverage windows. `typed` holds local IDs of the accepted input, whose mappings the basis does not serve. The builder therefore cannot repeat the check.
- The `heads` resource also serves `holdings_head` rows since IMP-007T (`0007_account_closures`). They carry a connection and an account, but for holdings snapshots only.
- Since IMP-007T, contract amendments do not edit the published r7 files. They are `live`-profile overlays (`_AMENDED_CORE`, `_AMENDED_WIRE`) in `src/kurafolio/ingestion/contracts.py`, described in `docs/web-v2-imports.md`; the `r7` profile stays as published.
- The builder (`_across_facts` in `src/kurafolio/ingestion/review_bundle.py`) already finds overlapping streams between members of one set and shows CONFLICT `authority` for them.
- `prepare_preview_v1` checks a CONFLICT review's structure and authority rows but does not check why a fact has a `required_decision`. A CONFLICT review that the builder can produce is therefore already accepted today.
- A CONFLICT `fact` row has `accepted_revision_id: null` and names no counterpart. An `AuthorityDecision` must name the accepted revision. Without another row, the review says that a choice is needed but not against which accepted activity.
- `Decisions.authorities` holds at most 128 entries and each entry covers one pair of revisions. Two streams with 12 unresolved activities each already form 144 pairs. This is inferred from the contract, not measured.
- The API reads at most 16,384 bytes of a JSON body (`src/kurafolio/web_v2/api.py` lines 341 and 355, r7 `protocol-appendix.md`) and answers 413 `body_too_large` above that. A decision request with 128 authority entries and nothing else is at least 32,619 bytes; at most 63 such entries fit, and fewer once the request also carries mappings (computed on 2026-12-24 from the contract shape, compact JSON). IMP-119 fixes this limit; this ticket depends on it and does not change the limit (Decisions needed item 9).
- Under IMP-007V's rule Q25, the refused set is claimed again after each lease lapse until the user cancels it or it expires.
- IMP-007G recorded the defect as IMP-129. In `tests/test_imp007g_pg.py`, `test_defect_a07_09_unresolved_observed_imp_129` pins today's refusal and `test_a07_09_unresolved_two_connections_imp_129` is an expected failure that asserts the CONFLICT review.
- The latest merged revision is `0008_bounded_validators`. A merged revision's rendered SQL is frozen, so changing `read_plan_basis_v1` or `prepare_preview_v1` needs a new revision.

### Overlap with other tickets

| Ticket | State | Relation |
|---|---|---|
| IMP-117 | `ready`, not built | Its Build plan step S4 removes the scan of all active activity heads from `needed` and does not replace it for this check. As first planned, that would have silently stopped refusing competing streams. Its Build plan was corrected on 2026-12-24 (Decisions needed item 3), and this ticket builds on the corrected version. |
| IMP-119 | `backlog`, no Gate A or Build plan | Makes the API accept a decision request as large as the `Decisions` contract allows. AC-IMP-007X-11 needs it for 128 choices, so it merges first. |
| IMP-129 | `backlog` | Records the same defect. Its test change moves here (AC-IMP-007X-10), and it closes when this ticket merges. `mirror` acceptance stays with IMP-007Y and IMP-128. |
| IMP-141 | `backlog` | A choice for a whole stream, for sets with more than 128 competing pairs. Out of scope here. |
| IMP-131, IMP-134 | `backlog` | Overlapping snapshot scopes. Not fixed by this ticket: the database check covers activities only. |
| IMP-007Y | `backlog` | Shares `review_bundle.py`. Until it lands, choosing `mirror` for an incoming activity stays CONFLICT `unsupported`. |
| IMP-122 (pull request #201) | `backlog` | Also replaces `read_plan_basis_v1` and `prepare_preview_v1`; builds must be serialized. |
| MKT-009B (pull request #223) | in progress | Uses revision `0009_market_prices`; affects only the revision number and predecessor. |
| IMP-115, IMP-007R, IMP-007T, IMP-007G | merged | Starting point; no conflict. |

## Requirements

- Frozen r7 contract bundle, the contract approved as "IMP-007 spec r7": [docs/specs/imp-007-r7/](../docs/specs/imp-007-r7/README.md). Its files and hashes stay unchanged. This ticket adds the amendment `competing-streams-v1` to the `live` profile only: the `BasisRow` kinds `accepted_stream` and `accepted_window` in the existing `heads` resource, and the `PreviewRow` type `competing_streams`, with the fields the Build plan lists. Approving this ticket approves that amendment. The Build plan is outside the approved hash, so adding, removing or changing any of those fields, or what one means, needs the owner's renewed approval, quoted in the Log, before it is built.
- Once decisions are stored, the basis gives the builder, for every active accepted activity head that has the same mapped source account and kind as an incoming activity of another connection, exactly the inputs `_stream_authority_sql` uses: the revision's connection, mapped source account, material kind and source kind, and the coverage windows of its accepted input for that account and source kind. It adds nothing for other heads, and reads only the scoped tenant and portfolio.
- The builder shows CONFLICT with `required_decision: 'authority'` on each incoming activity that the database check would refuse for lack of an authority choice, unless the activity already needs another decision, and never because of a pair the check would accept. The review names the competing accepted revisions, up to the 128 choices one decision request can hold, and the total number of unresolved pairs. A READY Plan the builder produces passes `_references_v1`.
- No accepted history, mapping or link changes. Existing previews and stored plans stay valid.
- Real-PostgreSQL tests need the explicit isolated environment; a skipped test is not acceptance.
- The change ships as a new Alembic revision after the latest merged one. No merged revision is edited, and the database check itself does not change.
- Not in scope: the `mirror` effect (IMP-007Y), any change to the authority choices themselves, including a choice for a whole stream, and overlapping snapshot scopes (IMP-131).

## Acceptance criteria

- [ ] AC-IMP-007X-01: The amendment `competing-streams-v1` is approved with this ticket's Gate A before the code changes and is described in `docs/web-v2-imports.md`; the files under `docs/specs/imp-007-r7/` and the `r7` profile are unchanged.
- [ ] AC-IMP-007X-02: For an incoming activity and an active accepted activity of another connection mapped to the same account and kind with overlapping windows and no link, the builder's review is CONFLICT with `required_decision: 'authority'` on the incoming activity, and `prepare_preview_v1` accepts it.
- [ ] AC-IMP-007X-03: With non-overlapping windows, a different mapped account, a different kind or an existing link, the builder's review is READY, and `prepare_preview_v1` accepts the Plan.
- [ ] AC-IMP-007X-04: Every IMP-007P acceptance test still passes, and the oracle vectors are reproduced byte for byte.
- [ ] AC-IMP-007X-05: `docs/web-v2-imports.md` no longer lists this as a limit of the builder.
- [ ] AC-IMP-007X-06: The `live` contract accepts the two basis row kinds and the preview row exactly as specified, and refuses a missing or extra field.
- [ ] AC-IMP-007X-07: The basis returns stream and window rows only for competing heads of the scoped tenant and portfolio, each once across pages, with the account and instruments mapped by the plan that booked the revision.
- [ ] AC-IMP-007X-08: A CONFLICT review caused by accepted streams names each competing accepted revision, up to 128 pairs, and the total count, and `prepare_preview_v1` refuses a review whose listed pairs do not match active accepted heads.
- [ ] AC-IMP-007X-09: Upgrading a database at the predecessor revision leaves accepted rows, stored previews, Plans and links unchanged, an open READY preview can still be confirmed, and backups of the predecessor and of the new revision restore into an empty database.
- [ ] AC-IMP-007X-10: The defect test `test_defect_a07_09_unresolved_observed_imp_129` is deleted and `test_a07_09_unresolved_two_connections_imp_129` passes without its expected-failure marker.
- [ ] AC-IMP-007X-11: When a review is CONFLICT only because of 128 or fewer competing pairs, an `independent` choice for every pair gives a READY preview that can be confirmed.

## Build plan

- Based on: `main` at `7d12dbd`, tier `frontier`.
- Checked on 2026-12-24 against the final gated text above, which carries the owner's answers to Decisions needed items 1 to 7 and AC-IMP-007X-11. The owner gave Gate A on that text the same day. The request-size question found afterwards is resolved: IMP-119 changes the limit and merges before this ticket (Decisions needed item 9).
- IMP-117, with its corrected step S4, and IMP-119 merge first, in either order. Before a build starts, the planner must recheck this plan against both merged tickets: for IMP-117 in particular `revision_bookings`, the competing-head clause of `needed` and the `scale=True` renderers; for IMP-119 the merged limit of the decisions route and the 128-entry bound, against the size of the AC-11 requests with their mappings. Line numbers below are at `7d12dbd`.
- `<REV>` is the next free revision, `<NNNN>_competing_streams`; its predecessor is the latest revision on `main` when the build is claimed. Fix both at claim time and never reuse a number held by an open pull request.

### Contract amendment `competing-streams-v1`

These fields are part of what Gate A approves (Requirement 1): changing one needs the owner's renewed approval. Add them to the `live` overlay only. The `r7` profile and `docs/specs/imp-007-r7/` stay byte-identical. All objects have `additionalProperties: false` and every listed field is required.

Two `BasisRow` kinds, served in the existing `heads` resource:

| Kind | Field | Type |
|---|---|---|
| `accepted_stream` | `revision_id`, `connection_id`, `account_id` | `UUID` |
| | `activity_kind` | same enum as `Activity.kind` |
| | `source_kind` | same enum as `Activity.source_kind` |
| | `window_group` | `Hash` |
| `accepted_window` | `window_group` | `Hash` |
| | `local_id` | `Local` (the accepted coverage row) |
| | `account_id` | `UUID` |
| | `coverage_kind` | same enum as `Coverage.kind` |
| | `instrument_scope` | `CanonicalInstrumentScope` (`tag`, `category`, `instrument_ids`), as `_references_v1` line 1651 builds it |
| | `time` | `SelectorTime` |

`window_group` is the SHA-256 of canonical `{"version":1,"plan_id":...,"member_id":...}` for the booking plan and member of the revision. The plan is part of it because the mapped account and instruments come from that plan's mappings, and two plans can book revisions of one input with different mappings.

One `PreviewRow` type, `competing_streams`, allowed only in a CONFLICT review and at most once:

- `ordinal`: `Counter`, as every row.
- `pair_count`: `Counter`, the number of unresolved pairs of one incoming and one accepted activity.
- `pairs`: 1 to 128 objects `{member_id, local_id, accepted_revision_id, connection_id, account_id}`. The incoming side is always in `records`. Sorted by `member_id`, numeric `local_id`, `accepted_revision_id`; when there are more than 128 pairs, the first 128.

128 is the limit of `Decisions.authorities`. `pair_count` above 128 tells the user that one decision request cannot resolve the set. Pairs between two members of the set are not listed, because both sides are already in the review.

### SQL

Render behind a new keyword `streams=True` on `read_plan_basis_ddl` and `prepare_preview_ddl`. Every existing render stays byte-identical. Do not change `_stream_authority_sql`, `_references_v1`, `_effects_v1` or `accept_preview_v1`.

1. `read_plan_basis_v1`, resource `heads`, only when `decisions IS NOT NULL`. Add three common table expressions and two `UNION ALL` branches:
   - `incoming_streams`: distinct (connection, mapped account ID, `kind`) of each staged `records` row with `record_type = 'activity'`. The connection is `members.connection_id`; the account comes from the stored decisions' mapping for the same member and `source_account_local_id`.
   - `competing`: rows of `activity_heads` with `active`, in the locked `tenant` and `portfolio`, joined to `source_revisions`, its `lineage` row (connection from `source_claim_bytes`) and `revision_bookings` (plan, member, account target). Keep a head when `accepted_change <> 'historical'` and some `incoming_streams` row has the same account and kind and a different connection. A missing booking, lineage or account target returns NULL data, so the existing check raises `internal_error`; never drop such a head.
   - `competing_windows`: for each distinct (booking plan, member) in `competing`, the coverage rows of the accepted input, with account and instruments mapped by that plan's mappings for that member. Keep only windows whose mapped account and `kind` equal the account and `source_kind` of a returned stream in the same group. Decode each needed plan and input once.
   - Keys: `stream:<revision_id>` and `window:<window_group>:<local_id padded to 8 digits>`. One row per window keeps a row well under the page limit; a stream never repeats its windows.
   - Share the match on connection, account and kind with the competing-head clause of IMP-117's `needed` query as one SQL fragment, so the two cannot drift. The two filters added here (`historical` heads, decisions stored) stay outside the fragment.
   - Bounds: at most one stream row per competing head and one window row per accepted coverage row, read 50 rows at a time. A window names at most 2,048 instruments (about 80 KB), so the existing page limit of 4,210,688 bytes holds without a new limit.
2. `prepare_preview_v1`: after the review rows are checked, refuse with `import_invalid` when `competing_streams` appears in a review that is not CONFLICT, appears twice, has unsorted or repeated pairs, or has `pair_count` below the number of pairs or, with fewer than 128 pairs, different from it. For each pair require: an incoming `fact` row in this review with `required_decision = 'authority'`; an active activity head for `accepted_revision_id` in the scoped tenant and portfolio; the row's `connection_id` equal to that revision's connection and different from the member's; `account_id` equal to both mapped accounts; equal `kind`. A failed check of accepted data is `import_stale`; a malformed row is `import_invalid`. The function does not recompute window overlap: a CONFLICT review has no Plan and no accepted effect, and `_references_v1` remains the authority for every READY Plan.

Both functions keep `SECURITY DEFINER`, the pinned `search_path`, the current grants and the existing lease, session and generation checks. The scope comes from the locked set, never from the request.

### Builder (`src/kurafolio/ingestion/review_bundle.py`)

- `_intake`: allow the two kinds in `heads`. `_row_key`: `('stream', revision_id)` and `('window', window_group, int(local_id))`.
- `_check_references`: ignore the new kinds when it collects `heads`. Every `accepted_stream.window_group` must have at least one window (admission requires coverage for each activity), and every window's group must have a stream; otherwise `import_invalid` on `$.basis.heads`. Do not require the stream's revision in `revisions`, which IMP-117 narrows.
- `_across_facts` gains `streams` and `windows`. Move the interval and scope comparison out of `overlaps` into one helper that takes mapped windows, and use it for both cases. It must keep the half-open rules and treat an unknown comparison as overlap.
- For each incoming activity, skip it when its action is `historical` or when it is a duplicate whose accepted revision is the `prior` of another fact that is not a duplicate. Compare every other activity, duplicates included, with each stream of a different connection and the same mapped account and kind. Use the existing `revision_token` and choice rule: any new authority entry for the pair replaces the stored link; `mirror`, `independent` and `authority` satisfy it.
- For an unresolved overlapping pair set `required = 'authority'` on the incoming fact unless it already has another required decision; never lose that earlier value. Count the pair. An accepted head still competes when this set corrects it, as in the database.
- Compare once per class (member, source account, source kind, window group), not once per pair. Do not build a list of all pairs: keep the count and the first 128.
- `build_review_bundle`: add the `competing_streams` row after `closure_refused` when the count is above zero. No ID is requested in a CONFLICT review.
- `src/kurafolio/ingestion/approval.py`: `validate_review_bundle` refuses the row outside CONFLICT and checks order and count as the SQL does.

### Revision `<REV>`

Follow `0008` file by file (`git show --stat e9b2605`):

- New `src/kurafolio/persistence/streams_schema.py`, `streams_migration.py` and `migrations/versions/<REV>.py`. `REPLACED = ("read_plan_basis_v1", "prepare_preview_v1")`; no table, index, trigger, policy or grant changes; the guarded-function count is inherited from the predecessor.
- `migrate_competing_streams` runs in one transaction under the same advisory lock and operator lock as `migrate_bounded_validators`, verifies the predecessor first, supports the same fault points, and verifies only when run again. Operator command `migrate-competing-streams`.
- Update `persistence/context.py`, `ingestion_activation.py`, `ingestion_restore.py` (new profile, predecessor backups still accepted), `projection/accepted.py`, `web_v2/auth.py`, `web_v2/operator.py`, `web_v2/__main__.py`, a new entry in `tests/fixtures/ingestion/oracle.json` `sql-inventory` (earlier entries unchanged), and each test that pins the served revision.
- Stored data: no row is rewritten. Existing previews, Plans, decisions and links keep their bytes and digests, and no generation counter moves, so an open READY preview can still be confirmed. A set that was being refused is prepared again on its next claim and becomes CONFLICT.
- The operator stops the service and worker, upgrades, then starts the matching image. An older worker cannot read the new row kinds and an older image refuses the new revision.
- Rollback: no downgrade. Take a backup before upgrading and restore it into a new empty database with the previous image; imports accepted after the backup are not in it. A failure during the upgrade rolls the transaction back.

### Documentation

- `docs/web-v2-imports.md`: remove this limit from the builder paragraph and keep the IMP-007Y one; describe the amendment by name with its fields; add "Explicit `<REV>` competing streams" (command, order, output, rollback); state the 128-pair limit and what the user can do (import a file with a shorter period, or cancel); update the A07-09 result row.
- Update the latest revision where `docs/web-v2-import-worker.md`, `docs/capability-status.md` and `docs/development.md` name it. Add the CI step to `docs/development.md`.

### Tests

New files: `tests/test_competing_streams.py` (pure builder and contract), `tests/test_streams_schema.py` (renderers) and `tests/test_competing_streams_postgres.py` (opt-in PostgreSQL, real gateway and worker, following `test_bounded_validators_postgres.py`). Expected values are literals written in the test from the table below, never taken from builder or SQL output.

Base case B. Connection C1 has one accepted BUY `a1` in account T, source kind `crypto_transactions`, with an `all` scope window from 2026-01-01T00:00:00Z (inclusive) to 2026-02-01T00:00:00Z (exclusive). A new file on connection C2 has one BUY `b1` on 2026-01-20 mapped to T with the same kind, scope and window. There is no link.

| AC | Case (change from B) | Expected |
|---|---|---|
| 02 | B | CONFLICT, no Plan; `b1` is `conflict`/`authority`; every other fact has no required decision; `prepare_preview_v1` returns `prepared`; accepted rows, heads, links and generations unchanged |
| 02 | Decision `independent` for (`b1`, `a1`), then again with `authority` | READY; after confirm there are 2 activity heads |
| 02 | Two incoming activities, only one with a decision | CONFLICT on the other one only |
| 02 | Time that cannot be compared (date only against an instant) | CONFLICT |
| 02 | Windows meet at 2026-02-01, both boundaries inclusive | CONFLICT |
| 02 | `instruments` {X, Y} against {Y, Z}, compared by mapped ID while local IDs differ | CONFLICT |
| 03 | C2 window starts at 2026-02-01 inclusive and `b1` is on 2026-02-10 | READY, accepted |
| 03 | `b1` mapped to another account; another activity kind; `category` SECURITY against CRYPTO; `instruments` {X} against {Z} with equal local IDs | READY, accepted, each |
| 03 | `b1` imported again after an `independent` choice was stored | READY; `b1` is `duplicate`; the stored link satisfies the pair |
| 03 | Same connection C1, new activity in the same window | READY |
| 03 | The accepted head of `a1` is voided (inactive) | READY; no `accepted_stream` row for `a1` |
| 02 | `b1` imported again with a stored `independent` link, and a new `historical_only` entry for (`b1`, `a1`) | CONFLICT; `b1` keeps the earlier required decision `unsupported`; the new entry replaces the link, as in the database |
| 01 | [review] `git diff origin/main -- docs/specs/imp-007-r7/`, the Gate A record and the overlay | Empty diff; Gate A in the Log precedes the first code commit; the overlay's fields equal the tables above; the amendment is described in `docs/web-v2-imports.md` |
| 04 | Full `tests/test_ingestion_review_bundle.py` and the oracle vectors | Pass unchanged, byte for byte; no existing vector gains a row |
| 05 | [review] The documentation above | Limit removed; IMP-007Y limit kept |
| 06 | Contract | `r7` definitions and all files of `docs/specs/imp-007-r7/` equal `origin/main`; the `live` `BasisRow` accepts both kinds and refuses a missing or extra field |
| 07 | Second tenant and second portfolio with the same shape of data | No `accepted_stream` or `accepted_window` row names any of their IDs, and B in an empty portfolio is READY |
| 07 | C1 has accepted activities in T, in another account and of another kind | Exactly one stream row (`a1`) and one window row; with a C1-only set, none |
| 07 | One accepted input whose revisions were booked by two plans with different account mappings | Two window groups, each with its own account |
| 07 | 101 competing heads (three pages at 50) | All rows once, no window repeated; a changed cursor is `import_stale` |
| 08 | B | One `competing_streams` row; `pair_count` `"1"`; the pair names `b1`, `a1`, C1 and T |
| 08 | 12 accepted against 12 incoming | `pair_count` `"144"`, 128 pairs, sorted |
| 08 | Tampered bundles: row in a READY review, second row, pair for an inactive head, another tenant's revision, wrong connection, wrong count | The fixed code given in the SQL section; no preview stored |
| 09 | Upgrade a predecessor database that has accepted history, an open READY preview and a refused set | Same bytes and digests; the READY preview confirms; the refused set becomes CONFLICT; a second run changes nothing; each fault point leaves the predecessor intact |
| 09 | Restore a predecessor backup and a `<REV>` backup into empty databases | Both verify |
| 08 | An incoming activity that competes and already has another required decision | The earlier decision stays on the fact; the pair is still counted. `prepare_preview_v1` accepts the review |
| 10 | IMP-129 cases in `tests/test_imp007g_pg.py` | Defect test deleted, marker removed, test passes with zero accepted effect; `test_a07_09_independent_two_connections` still passes |
| 11 | 8 accepted activities on C1 and 16 incoming on C2, all competing (128 pairs), no other choice needed; all 128 `independent` entries sent in one request through `PUT /api/v2/import-sets/{set}/decisions`, with the mappings the set needs | First review CONFLICT, `pair_count` `"128"`, 128 pairs listed. After the choice: 202, then READY without a `competing_streams` row; confirmation succeeds; 24 active activity heads, 128 `independent` links. Needs the merged IMP-119 |
| 11 | B, with one `independent` entry for (`b1`, `a1`) | READY; confirmation succeeds; 2 active activity heads |
| 11 | 3 accepted and 43 incoming, all competing (129 pairs) | CONFLICT, `pair_count` `"129"`, 128 pairs listed. With `independent` for the 128 listed pairs: still CONFLICT, `pair_count` `"1"`, the pair left out is listed; 3 active activity heads, no new link. A request with 129 entries is refused with `import_invalid` and stores no decision |
| 10 | IMP-117's two-connection case, which expects `import_conflict` from the worker | Changed to submit a hand-built READY bundle without the authority choice, so the database refusal stays tested |

- **Differential check.** Generate at least 500 synthetic cases from a fixed seed over connection, account, kind, scope, boundary, time type, link, decision, duplicate and void. For each, compare the builder's READY or CONFLICT result with a test-only call of the unchanged `_references_v1` on the Plan built without the new rows. They must agree in every case, with both outcomes present. This compares two implementations; it does not replace the literal cases.
- **Cost check.** With 500 accepted and 500 incoming activities in the same stream, record per-call and total time of `read_plan_basis_v1`, `prepare_preview_v1` time and peak memory. Each worker statement must stay under 15 seconds, basis calls together under 30 seconds, and each peak at most 524,288 KiB (the limits of IMP-117).
- **CI.** Add one step for the PostgreSQL file to the `postgres-closures` job with `--expect-skipped 0`. Skipped tests are not acceptance.

### Do not touch

`docs/specs/imp-007-r7/`, earlier revisions and their renders, `_stream_authority_sql`, `_references_v1`, `_effects_v1`, `accept_preview_v1`, `decide_set_v1`, the authority kinds, the 128 limit, `BASIS_LIMIT`, lease and statement limits, snapshot overlap (IMP-131, IMP-134), the `mirror` effect (IMP-007Y), the API body limits (IMP-119) and the frontend.

### Stop and ask if

- IMP-119 has not merged, or its merged limit does not hold one request with 128 authority choices and the mappings the set needs. AC-11 cannot pass then; do not change the limit here.
- IMP-117 merged without `revision_bookings`, without account targets for activities, or without the corrected `needed` query.
- The merged `needed` query no longer gives `_stream_authority_sql` every competing head.
- The differential check finds a case where the builder and the database disagree. Do not change the database rule to match the builder.
- Any existing oracle vector or renderer hash changes.
- The cost check misses a limit, or a CI job would pass its `timeout-minutes`.
- A stored preview or Plan would have to be changed or made stale.
- A gated sentence does not fit the merged code, or an amendment field has to change (Requirement 1).

## Plan

- [x] Planner corrects the Context and writes the conditional Build plan and the proposed amendment (2026-12-24).
- [x] Owner answers Decisions needed items 1 to 7 (2026-12-24, "go rec"); the planner writes them into the gated text and checks the Build plan against it.
- [x] IMP-117's Build plan is corrected (item 3, 2026-12-24).
- [x] Owner gives Gate A on the final gated text (2026-12-24, "approved").
- [x] Owner answers Decisions needed item 9 (2026-12-24, "go rec"): the limit changes in IMP-119.
- [ ] IMP-117 and IMP-119 merge, in either order; the planner rechecks this Build plan against both.
- [ ] Contract overlay, builder change and pure tests.
- [ ] Basis and prepare SQL, revision `<REV>`, renderer and PostgreSQL tests.
- [ ] Differential, cost, upgrade and restore checks; documentation and CI.
- [ ] Pull request with independent QA and Architect review, then the owner's review.

## Decisions needed

Only the owner answers. On 2026-12-24 the owner answered items 1 to 7 in the orchestrator session with "go rec", accepting the recommended option of each, with one addition to item 1. That answer is not Gate A.

1. **Gated wording.** Resolved: replace it with the planner's proposal, so the published r7 files stay unchanged and only competing heads are served. Addition: Requirement 1 also says that changing the amendment's fields needs renewed owner approval, because the Build plan that lists them is outside the hash.
2. **Shape of the r7 amendment.** Resolved: two row kinds, `accepted_stream` and `accepted_window`, in the existing `heads` resource, `live` profile only. Not chosen: nullable fields on `AcceptedRevisionBasis`, or a new `streams` resource.
3. **Order with IMP-117.** Resolved: correct IMP-117's Build plan, build IMP-117, then this ticket. `depends_on` names IMP-117.
4. **Show which accepted activity competes.** Resolved: the `competing_streams` preview row is part of this ticket.
5. **IMP-129.** Resolved: its test change moves here (AC-IMP-007X-10) and it closes when this ticket merges; `mirror` stays with IMP-007Y.
6. **More than 128 competing pairs.** Resolved: accept the limit here, show the real count and document it. The choice for a whole stream is filed as IMP-141.
7. **Resources.** Resolved: `migration-order`, `postgres-schema` and `ingestion-operator` added, so this build is serialized with MKT-009B, IMP-117 and IMP-122.
8. **Gate A.** Resolved on 2026-12-24: the owner answered "approved" to the exact hash sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36, which includes AC-IMP-007X-11. That approval also covers the fields under "Contract amendment" in the Build plan.
9. **Request size for up to 128 choices.** Resolved on 2026-12-24: the owner answered "go rec" to the orchestrator's recommendation. IMP-119 already covers this defect, so the limit changes only there and `depends_on` names IMP-119. This ticket does not touch the body limit. Background: AC-IMP-007X-11 needs up to 128 choices in one request, because each decision request replaces the one before it, but the API refuses a JSON body above 16,384 bytes, which holds at most 63 choices. The answer does not settle IMP-119's own Decisions needed items and is not Gate A for it.

## Handoff

- State: `ready`, planned, Gate A given on 2026-12-24. Not claimable yet: IMP-117 and IMP-119 have not merged.
- Next step: IMP-119 needs its owner answers, Build plan and Gate A. Once IMP-117 and IMP-119 have both merged, the planner rechecks this Build plan against them before a builder claims this ticket.
- Verify: `python3 scripts/tickets.py spec IMP-007X`
- Gotchas: Shares `ingestion-review-bundle` with IMP-007Y, and the migration and SQL resources with IMP-117, IMP-122 and MKT-009B, so these build one at a time. The revision number is fixed only at claim time.
- Open questions: none.

## Log

- 2026-11-22 claude-code/opus-5.5: filed in plan pull request https://github.com/gh-slee/kurafolio/pull/105 from the owner's answer to IMP-007P Decisions needed item 3 ("Accept all three", relayed to the planning session by the coordinating session). Status backlog; no Gate A yet.
- 2026-12-24 opencode/opus-5.6: planned on branch `plan/imp-007x` from `origin/main` at `7d12dbd` at the owner's request "plan IMP-007X". Corrected the Context, wrote the Build plan and proposed the amendment `competing-streams-v1`. The owner then answered Decisions needed items 1 to 7 in the orchestrator session with "go rec", accepting each recommendation plus the orchestrator's addition that changing the amendment's fields needs renewed owner approval. Wrote the answers into Requirements and AC-IMP-007X-01 and 06 to 10, set `depends_on` and `resources`, corrected IMP-117's Build plan, filed IMP-141 and noted the test move in IMP-129. The gated text changed and its hash is new. This is not Gate A: `gate_approval` and `spec_approved` stay empty and the ticket stays `backlog`. Plan pull request not opened (ready-to-push).
- 2026-12-24 opencode/opus-5.6: Gate A. The orchestrator showed the owner four decisions, the exact hash sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36 and the publication scope; the owner replied "approved". Added AC-IMP-007X-11 as approved, confirmed that `python3 scripts/tickets.py spec IMP-007X` prints that hash, then recorded `gate_approval`, `spec_approved` and `status: ready` (from `backlog`). The approval also covers the `competing-streams-v1` fields in the Build plan, which did not change. Added the AC-11 test rows. While writing them, found that the API's 16,384-byte body limit holds at most 63 choices, so AC-11 cannot pass through the API for larger sets; recorded as open Decisions needed item 9. The owner had not seen this when approving. Plan pull request not opened (ready-to-push).
- 2026-12-24 opencode/opus-5.6: the owner answered Decisions needed item 9 in the orchestrator session with "go rec", accepting the orchestrator's recommendation instead of the two options listed here: IMP-119 already exists for the request-size limit, so this ticket depends on it and does not change the limit. Added IMP-119 to `depends_on` and updated the Context, Build plan, Plan and Handoff. This does not answer IMP-119's own questions and is not Gate A for it. No gated section, `gate_approval` or `spec_approved` changed. Plan pull request not opened (ready-to-push).
- 2026-12-24 opencode/opus-5.6: plan pull request opened: https://github.com/gh-slee/kurafolio/pull/231 (branch `plan/imp-007x`, pushed at `6bc0d9a` by the orchestrator after the owner approved publication with "approved"). `spec` still MATCHES sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36.
