---
id: IMP-007T
title: Ask "keep, or mark closed?" for an account missing from a newer holdings file and store the answer
priority: P0
status: blocked
type: feature
parent: IMP-007
depends_on: [IMP-007P, APP-011E]
resources: [ingestion-schema-sql, migration-order, postgres-schema]
risk: high
size: M
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-12-03, Gate A on the revised read-rule bullet as written on PR #142's branch"
review: independent
branch: ticket/imp-007t-ask-keep-or-mark-closed-for-an-account-m
pr:
spec: docs/specs/imp-007-r7/spec.md
spec_approved: sha256:13ddca69d124bbb5abb675b7b69c11346338d3bd5dfb6399a2b4031269d988e3
updated: 2026-12-04
---

# IMP-007T: Ask "keep, or mark closed?" for an account missing from a newer holdings file and store the answer

## Goal

When a newer holdings file from a source no longer lists an account that an earlier file from the same source had, the owner's rule is that the account stays unchanged and the import preview asks whether to keep it or mark it closed. Today nothing asks, and nothing could store the answer: the import contract has no decision or fact that records "closed", so a closed account stays in Total at its last snapshot for ever. Add the question to the import preview, store a "closed" answer as an append-only accepted fact, and publish how the positions calculation reads it.

## Context

- Owner rule, recorded 2026-11-10 in [PRODUCT_CONTEXT.md](PRODUCT_CONTEXT.md) ("Account absent from a newer broker file"): kept unchanged; the import preview asks "keep, or mark closed?". A position missing inside an account the file does cover is sold, without asking. The same rule is in the Requirements of [ANL-008](ANL-008.md) and [APP-011D](APP-011D.md).
- Why P0: APP-011D is an approved MVP ticket, and its Requirements say step 2 of the import page "names any account that earlier imports had and this file lacks, and asks whether to keep it unchanged or mark it closed". That page cannot ask until the import backend offers the question and stores the answer. On 2026-11-21 the owner confirmed adding this ticket to APP-011D's `depends_on` (Q27); the change and the owner's words are in APP-011D's Log.
- Filed from [ANL-008](ANL-008.md) Decision 9, which the owner accepted on 2026-11-20: "file an IMP-007 child for the preview question and the canonical fact, and have ANL-008's successor read it". ANL-008 keeps an absent account at its last snapshot and reads no "closed" state (its reader rule 5).
- Frozen r7 contract bundle, the contract approved as "IMP-007 spec r7": [docs/specs/imp-007-r7/](../docs/specs/imp-007-r7/README.md) (index sha256:75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7; the index lists the SHA-256 of each file). What it has today:
  - The decisions request is the closed `Decisions` shape in [codec-schema.json](../docs/specs/imp-007-r7/codec-schema.json), version 1, with exactly `mappings`, `new_entities`, `authorities` and `parents`. None of them records "closed".
  - [reconciliation.md](../docs/specs/imp-007-r7/reconciliation.md) keys coverage by the domain D = (S, canonical account, fact kind, scope selector) and says disjoint domains "may coexist; do not erase unrelated domains". An account the newer file does not list therefore keeps its own head; nothing marks it closed.
  - Accepted facts are append-only and pin their mapping; a later change never rewrites history ([persistence.md](../docs/specs/imp-007-r7/persistence.md)). `accepted_generation` increments once per set with new authoritative revisions or head changes.
- Merged code: the 0004 tables and functions are in `src/kurafolio/persistence/ingestion_schema.py` (`accept_preview_v1`, `_effects_v1`, `snapshot_heads`, `READ_TABLES`, `policies_ddl`) and `ingestion_migration.py` (grants). The inventory the code is tested against is the `sql-inventory` key of `tests/fixtures/ingestion/oracle.json`, checked by `tests/test_postgres_migration.py`. The Python decision codec is in `src/kurafolio/ingestion/` (`codec.py`, `contracts.py`, `approval.py`).
- Who builds the preview: the ReviewBundle that `prepare_preview_v1` checks is built by `src/kurafolio/ingestion/review_bundle.py` (IMP-007P, `done`), and the import worker runs it (IMP-007V, `done`, `worker.py` `_prepare_once`). The upload route is IMP-007U (`ready`, plan merged in #140). IMP-007P's Build plan listed this question under "Do not touch", so absence detection is new code on top of its builder. On 2026-11-23 the owner confirmed `depends_on: [IMP-007P, APP-011E]` (Decisions needed item 6).
- Migration order: revisions `0004_ingestion`, `0005_invite_status` (APP-011I) and `0006_user_preferences` (APP-011E) are merged, so this ticket's revision is `0007_account_closures` (Decision 2). Hence `migration-order` and `postgres-schema` in `resources`. `0005` and `0006` each added an operator `verify_inventory` and a runtime `verify_runtime_inventory`, a `migrate-*` operator command and a restore profile; the Build plan repeats that pattern. IMP-007S's activation command (not built) lists the revisions the `ingestion` profile serves; it will need `0007_account_closures`.
- Lock queue: `ingestion-schema-sql` is also held by IMP-007Q (`ready`) and IMP-007X (`backlog`); IMP-007N, IMP-007O, IMP-007R and IMP-007W are `done`. They build one at a time. IMP-007Q's plan changes `0004` function text in place; because `0005` to `0007` re-render inherited text from the `0004` renderers, whichever of IMP-007Q and this ticket merges second re-renders and re-freezes its digests (Build plan, "Stop and ask if").
- Planning check of 2026-11-23 (`main` at `9817e3a`), kept for history; the 2026-12-03 check below supersedes its first item:
  - Migrations: `src/kurafolio/persistence/migrations/versions/` stops at `0004_ingestion.py`. `0005_invite_status` (APP-011I) and `0006_user_preferences` (APP-011E) exist only as Build plans. The per-revision pattern this ticket must repeat (a revision module with `REVISION` and `PREDECESSOR`, inherited function replacement, an operator `verify_inventory` and its runtime counterpart, restore profiles per revision) is also only in those plans.
  - Prepare basis: the `heads` resource of `read_plan_basis_v1` (`ingestion_schema.py`, `current_heads` and `_BASIS_ACCEPTED_ROWS`, about lines 3620 to 3705) serves every current activity and snapshot head of the portfolio, so the head of an absent account does reach the builder. But each row is only a `HeadEffect` (`kind`, `key_digest`, `prior_revision_id`, `next_revision_id`, `complete_base_id`, `active`). A snapshot `key_digest` is a hash of the account ID and instrument scope, so it cannot be turned back into an account. The `revisions` rows strip `connection_id` from the source claim, and `typed` holds local IDs of the old input. The `entities` resource serves only targets that match an incoming source entity, so the label of an account the file lacks is not served either. The builder therefore cannot find an absent account's canonical ID, connection or label (Decisions needed item 8). `wl_ingestion.snapshot_heads` stores `account_id` and `latest_revision_id`; the connection is in the lineage `source_claim_bytes` of that revision.
  - Heads per account: `snapshot_heads` is keyed by account plus instrument scope (`SnapshotHeadKey`), so one account can have more than one current holdings head. The approved text says one fact per account and names "the holdings head" in the singular (Decisions needed item 7).
  - Contract surface the change touches: `Decisions` (version 1, closed), `Plan` (version 1, no field for a closure), `ReviewContent` and `PreviewRow` (no row type for the question), `BasisRow` and its `decisions_header.counts` (four collections), `FactsEvent`, and on the SQL side `decide_set_v1`, `_stored_decisions_sql`, `read_plan_basis_v1`, `prepare_preview_v1` (`_PREPARE_REVIEW_ROWS` recomputes every review row), `_validate_plan_v1`, `_references_v1`, `_effects_v1` and `accept_preview_v1`.
- Positions reader: [ANL-008](ANL-008.md) adds `read_accepted_state` in `src/kurafolio/projection/accepted.py`, reading only `READ_TABLES`, `wl_pg.accounts` and `wl_pg.instruments`, with a `SUPPORTED_REVISIONS` list. A new fact table must be readable by the financial reader role under the same forced RLS, or the reader cannot see it.
- Planning check of 2026-12-03 (`main` at `316f694`), from which the Build plan is written:
  - Every dependency is merged: IMP-007P (`review_bundle.py`), APP-011I (`0005_invite_status.py`, `invite_status_schema.py`, `invite_status_migration.py`) and APP-011E (`0006_user_preferences.py`, `preferences_schema.py`, `preferences_migration.py`).
  - Later revisions re-render inherited functions from the current renderers: `0005` and `0006` advance the revision literal in each function that carries it (`guard_replacements`), and `ingestion_migration.verify_functions` compares installed bodies with text rendered from `ingestion_schema.py` at run time. The SQL shape predicates in `decide_set_v1`, `read_plan_basis_v1`, `prepare_preview_v1` and `_validate_plan_v1` are compiled from `contracts.definition(...)` (`Decisions`, `BasisRow`, `ReviewBundle`, `Plan`). So any edit to those definitions or renderers would change `0004` in place and break the installed `0004` to `0006` catalogs. The new contract shapes and function bodies must be rendered only for `0007`.
  - No later revision has yet replaced a `wl_ingestion` function body beyond its revision literal. `verify_functions(extra=...)` counts `inherited + new + extra` rows, so a replaced body cannot be passed as `extra` without double counting.
  - `0006` leaves 31 functions carrying the `'0006_user_preferences'` literal: the 29 re-guarded ones and its own `read_preferences_v1` and `write_preferences_v1`.
  - `tests/test_projection_positions.py::test_ac_anl_008_04_supported_revisions` requires `SUPPORTED_REVISIONS` in `src/kurafolio/projection/accepted.py` to list every revision file from `0004` on, and ANL-008's reader rule 1 says to stop and ask when a revision changes the reader's grants. A `0007` revision with a reader `SELECT` grant therefore cannot merge without a change in `src/kurafolio/projection/`, which the Requirements exclude (Decisions needed item 9). The reader decodes each accepted plan and reads only its `mappings` and `facts`, so a plan with an added `closures` key does not break it.
  - `tests/test_web_v2_imports.py::test_ac_01_openapi_frozen_schema_equality` compares the live OpenAPI document with the frozen r7 `wire-contracts.json` and `codec-schema.json`. Nothing in the live contracts differs from the bundle today, so the amendment needs a tracked overlay that this test applies.
  - The outbox guard `_outbox_guard_v1` and the `outbox` table check accept only the closed version 1 `facts.accepted.v1` payload.
  - Member evidence time: `create_set_v1` writes `provenance.evidence_at` from the database clock in whole UTC seconds (`docs/web-v2-imports.md`), as an `instant` with `zone` null and `fractional_digits` 0.
  - The backup manifest (`ingestion_restore.RELATIONS`) carries row evidence for a fixed list of financial tables.
  - The positions ticket that reads closure facts (Decision 4) is filed as [ANL-112](ANL-112.md) with this plan.

## Requirements

- Scope: detect absent accounts while a holdings import is prepared, show them as a question in the import preview, accept a "keep" or "mark closed" answer for each with the other import decisions, store a "closed" answer as an append-only accepted fact, and document the read rule for the positions calculation. Includes the contract amendment to the live codec, SQL, grants, the inventory update and PostgreSQL tests.
- Non-goals: the import page (APP-011D shows the question); the change to the positions reader (a new positions ticket, filed with this ticket's Build plan, reads closure facts in `read_accepted_state` and adds the closure to the calculation's output; owner answer Q26, Decision 4); crypto, exchange or funding accounts that appear only in activity files; closing an account by hand outside an import; deleting or rewriting any stored fact.
- An account is absent from an incoming holdings file when all of these hold: it belongs to the same source connection as the file; it has a current holdings head from an earlier accepted import; it is not already closed; and the incoming file has no holdings coverage entry for it. An account with a coverage entry is covered, whatever the entry's declared status, and is never asked about. A file from a different connection never makes another connection's account absent.
- The preview lists each absent account with its label, the time of its last accepted snapshot and its position count. The question and the answers are covered by the preview digest, so a changed answer makes the old preview stale, as other decisions do.
- Answers: "keep" or "mark closed" for each absent account, sent through the import decisions and bound to the expected set revision. An unanswered question means "keep" (owner answer Q26, Decision 3): the preview shows the question with "keep" chosen, and confirming without changing it stores nothing. Confirmation is never blocked by an unanswered absent account.
- "Keep" stores nothing and changes no generation; the account stays at its last snapshot, as today.
- "Mark closed" appends one accepted fact per account to a new append-only accepted-fact table in `wl_ingestion`, written by `_effects_v1` from the accepted plan (owner answer Q26, Decision 1). It is not an authority-style decision record. It names the tenant, portfolio, connection, canonical account, each current holdings head of that account with the snapshot revision it points at, and the closing time (the incoming file's evidence time, with its original token). It is pinned in the accepted plan bytes with the rest of the acceptance, increments `accepted_generation` exactly once for the set, and appears in the acceptance's facts event. It never deletes, rewrites or zeroes a snapshot, head, lineage row or source revision, and it inserts no zero position.
- Reopening: a holdings observation for the same account, from a later accepted import and newer than the closing time, makes the account current again; the closure applies only to the heads it names. Closing an account that is not absent, or one that is already closed, is refused.
- Replaying the same acceptance has no effect. Unknown stays unknown: a closure says the account is no longer held as of its closing time and nothing else (no sale price, no proceeds, no cash).
- Migration (owner answer Q26, Decision 2): the new table, the changed functions and their grants go in a new revision, the next free one after `0005_invite_status` (APP-011I) and `0006_user_preferences` (APP-011E) when the Build plan is written. Revision `0004_ingestion` is not changed in place. The new revision has exact grants and inventory verification as `0004` has: an operator inventory check, and a runtime counterpart on the pattern of IMP-007W's `verify_runtime_inventory` so that an `ingestion` instance at the new revision still passes readiness.
- Isolation and grants: the fact is stored under the same tenant and portfolio forced RLS as the other accepted facts. The financial reader role can `SELECT` it; no role gains any other privilege; the runtime role still cannot write accepted facts directly.
- Read rule for the positions calculation, documented in `docs/web-v2-imports.md`: a holdings head whose latest snapshot revision is named by a closure, with no later head for that account, contributes no position, and the calculation names the closure (account and closing time) so the page can say why the account is gone. The new positions ticket implements this rule; this ticket changes `src/kurafolio/projection/` only to add the new revision to `SUPPORTED_REVISIONS`; until the new positions ticket merges, the calculation does not read closures.
- The contract change goes in the live artifacts, not the frozen bundle: the new decision entry and fact shape in the runtime codec schemas in `src/kurafolio/ingestion/contracts.py` (a new `Decisions` version if the shape changes), the prepare-basis addition that gives the review builder, for each current holdings head of the portfolio, its canonical account, that account's label, the connection of its latest snapshot revision, that revision and its time, and the account's position count in it, and the SQL additions in the `sql-inventory` key of `tests/fixtures/ingestion/oracle.json`. The r7 bundle files under `docs/specs/imp-007-r7/` and their index hash stay unchanged; `docs/web-v2-imports.md` records the amendment.

## Acceptance criteria

- [ ] AC-IMP-007T-01: Given accepted holdings for accounts P and Q from one connection, when a newer file from the same connection has coverage only for P, then the preview lists Q as absent with its label, last snapshot time and position count, and does not list P.
- [ ] AC-IMP-007T-02: Given the same accepted state, when a file from a different connection is prepared, then no account of the first connection is listed as absent.
- [ ] AC-IMP-007T-03: Given Q marked closed, when the set is accepted, then exactly one closure fact for Q names each of Q's current holdings heads with its snapshot revision, and the closing time, `accepted_generation` increments once for the set, and Q's earlier snapshot, head, lineage and source revision rows are unchanged.
- [ ] AC-IMP-007T-04: Given Q kept, or given no answer for Q (which means "keep"), when the set is accepted, then no closure fact is stored for Q and the generations are the same as an acceptance without the question.
- [ ] AC-IMP-007T-05: Given an accepted closure, when the same acceptance is replayed, then nothing changes; when an answer changes after the preview was prepared, then that preview is stale and cannot be accepted.
- [ ] AC-IMP-007T-06: Given a closure of Q, when a later accepted file has newer coverage for Q, then Q has a new current head and the closure no longer applies to it; closing an account that is covered or already closed is refused.
- [ ] AC-IMP-007T-07: The financial reader role reads closure facts of its own tenant and portfolio only, never another's; no role gains another privilege; the `sql-inventory` in `tests/fixtures/ingestion/oracle.json` lists every new object and the migration verification passes.
- [ ] AC-IMP-007T-09: The closure table and its grants arrive in a new revision after `0006_user_preferences`, `0004_ingestion` and its expected structure digests are unchanged by this ticket, and on a synthetic instance migrated to the new revision both the operator inventory check and its runtime counterpart pass and refuse a drifted grant.
- [ ] AC-IMP-007T-08: [review] `docs/web-v2-imports.md` documents the question, the stored fact, the contract amendment and the read rule for the positions calculation, and no file under `docs/specs/imp-007-r7/` changes.

## Build plan

- Based on: `main` at `316f694`. Tier `frontier`: independent expected values, negative cases, rollback and stop points are below. Decisions needed item 9 is resolved (a) with Gate A on the revised text (2026-12-03), so the ticket can be claimed once this plan is on `main`.
- Rechecked on 2026-12-04 against `main` at `664b6b1` for Decisions needed item 10: since `316f694` nothing under `src/` or `docs/web-v2-imports.md` changed, and under `tests/` only `tests/test_agent_definitions.py`. Design rules 6 and 11, the `prepare_preview_v1` bullet, the review builder section and the test table are written for item 10 (a), which the owner chose on 2026-12-04.

### Design rules

These rules fill in the approved Requirements where the merged code needs a precise choice. Each is tested below.

1. **Holdings head and its account.** A current holdings head is a `wl_ingestion.snapshot_heads` row with `fact_kind='holdings'`. Its account is `account_id`/`account_version`. Its connection is the `connection_id` in `source` of the lineage `source_claim_bytes` of its `latest_revision_id`. Every lineage row of one revision names the same connection, because the source key includes the connection; if two rows disagree, the basis raises `internal_error`.
2. **An account's connection.** An account belongs to connection C when every current holdings head of the account has connection C. An account whose heads have different connections is never asked about and stays unchanged.
3. **Holdings import.** A set is a holdings import for connection C when at least one member pinned to C has at least one `coverage` entry with `kind='holdings'`. A member with only activity, cash-flow or crypto coverage asks nothing.
4. **Covered.** An account is covered when any member of the set, of any connection, has a `holdings` coverage entry whose `account_local_id` maps (through the set's decided mappings) to that canonical account, whatever the entry's `status`. Coverage is the union over all members. A covered account is never asked about.
5. **Closed.** A head is closed when an `account_closures` row names its `key_digest` with `revision_id` equal to the head's current `latest_revision_id`. An account is closed when every one of its current holdings heads is closed.
6. **Absent.** Account A is absent from the set when: the set is a holdings import for A's connection (rules 2 and 3); A has at least one current holdings head; A is not closed (rule 5); and A is not covered (rule 4). Absence is computed only when the review state is `READY` or `CONFLICT`. A `NEEDS_MAPPING` review has no `absent_account` and no `closure_refused` rows, because its accounts are not mapped yet. Incomplete mappings take precedence over every closure check: the builder chooses `NEEDS_MAPPING` exactly as it does today (`_candidates` returns `None`), before absence is computed, so a `CONFLICT` or `READY` review always has complete mappings (Decisions needed item 10).
7. **Label, time and count.** An absent row names `account_id`, `account_version`, the label from `wl_pg.accounts` at that version, the connection, and its heads sorted by `key_digest` (C collation), each with its `revision_id`. `last_snapshot_at` is the `as_of` (the original `Time` object, token unchanged) of the head revision with the greatest `source_revisions.created_at`, ties broken by `revision_id` (C collation). `position_count` is the sum over the account's heads of the positions the reader would attribute to that head, using the same rules as `projection/accepted.py` lines 128 to 155. Each position in `position_local_ids` is resolved through lineage to a `position` record whose mapped account is the head's account and whose instrument is in the head's scope. The basis row carries the per-head count; the review row carries the sum.
8. **Closing time.** The closing time is `provenance.evidence_at` of the closing member, as stored (an `instant`, zone null, `fractional_digits` 0). The closing member is the member pinned to A's connection with holdings coverage and the greatest `evidence_at`, ties broken by `member_id` (C collation). `closed_at` stores the same instant as `timestamptz`.
9. **Reopening.** A later accepted snapshot that advances a closed head reopens it, because the head then points at a revision the closure does not name. If the incoming member's `evidence_at` is not later than the closing time of an active closure on a head the snapshot would advance, the builder marks that snapshot fact `required_decision: 'unsupported'` and the review is `CONFLICT`. This can happen when a set created before the closure is prepared after it. Only an observation newer than the closing time reopens an account, as the Requirements say.
10. **Partial reopening.** If a later file advances only some heads of a closed account, the advanced heads count again and the still-named heads stay closed. The account is then not closed (rule 5) and can be asked about again. A new closure names every current holdings head of the account, including any still named by an older closure.
11. **Answers.** Decisions version 2 carries `closures`, a list of `{"account_id", "choice"}` with `choice` `keep` or `close`, each `account_id` at most once. A version 1 Decisions object, or a version 2 object without an entry for A, means `keep`. An entry whose account is not absent in this review (covered, already closed, another connection's or unknown) is refused. The review shows a `closure_refused` row for it, a `READY` state becomes `CONFLICT`, and the set cannot be confirmed until new decisions drop or correct the entry. While the review is `NEEDS_MAPPING`, `closures` entries are neither evaluated nor refused: they stay in the stored decisions, the review discloses exactly what a `NEEDS_MAPPING` review discloses today (source entities, the initial target candidates and diagnostics; no decision, fact, effect, head or closure rows), and the first prepare with complete mappings evaluates them. This is the existing rule for `authorities` and `parents`, which `build_review_bundle` also skips in `NEEDS_MAPPING`. A refused entry can only turn `READY` into `CONFLICT`; it never changes `NEEDS_MAPPING`.
12. **Plan version.** The Plan stays version 1 byte for byte when no account is closed. With at least one `close`, it is version 2 and adds `closures`. So a keep-only or unanswered acceptance has the same Plan shape, effects and generations as an acceptance without the question.
13. **Facts event.** The event stays the closed `facts.accepted.v1` payload. Each head named by a stored closure is added to `changed_head_keys`, so the closure appears in the event without a new event version, outbox check or table change. A closure sets `accepted_changed`, so an acceptance whose only change is a closure still increments `accepted_generation` once.

### Contract amendment (live artifacts only)

- `src/kurafolio/ingestion/contracts.py`:
  - Keep `_CORE` and `_WIRE` byte-identical; they stay the frozen r7 definitions.
  - Add `AMENDMENT = 'account-closures-v1'` and two overlay dicts, `_AMENDED_CORE` and `_AMENDED_WIRE`. They hold only the replaced and new definitions, as canonical JSON strings in the same style.
  - Change the signature to `definition(name, namespace='core', *, profile='r7')`. `profile='r7'` returns exactly what it returns today; `profile='live'` returns the overlay entry when there is one, else the r7 entry. Add `CORE_NAMES_LIVE` and `DEFINITION_NAMES_LIVE` next to the existing frozensets.
  - Overlay (core):
    - `ClosureDecision`: `{"account_id": UUID, "choice": {"enum": ["keep","close"]}}`, both required, closed.
    - `HeadPin`: `{"key_digest": Hash, "revision_id": UUID}`, closed.
    - `PlanClosure`: `account_id` UUID, `account_version` Hash, `connection_id` UUID, `closing_member_id` UUID, `closing_time` `Instant`, and `heads` (`HeadPin` items, 1 to 64, sorted by `key_digest`). All required, closed.
    - `Decisions`: `anyOf` [the r7 version 1 object unchanged, a version 2 object]. The version 2 object has the same properties plus `closures` (`ClosureDecision` items, at most 128), `version` enum `[2]`, and all eight keys required.
    - `Plan`: `anyOf` [the r7 version 1 object unchanged, a version 2 object]. The version 2 object adds `closures` (`PlanClosure` items, 1 to 128) and `version` enum `[2]`.
  - Overlay (wire):
    - `BasisRow`: the r7 alternatives plus two more.
      - A `holdings_head` row: `kind` enum `["holdings_head"]`, `key_digest` Hash, `account_id` UUID, `account_version` Hash, `label` string of at most 160, `connection_id` UUID, `revision_id` UUID, `as_of` `Time`, `accepted_at` `Instant`, `position_count` integer 0 to 10000, and `closure`, which is null or `{"closure_id": UUID, "closing_time": Instant}`.
      - A `decision_item` alternative with `collection` enum `["closures"]` and `value` `ClosureDecision`.
      - The `decisions_header` alternative becomes `anyOf` [the r7 one, the same with `version` enum `[2]` and `counts` also requiring `closures` 0 to 128].
    - `PreviewRow`: the r7 alternatives plus two more.
      - `absent_account`: `type`, `ordinal`, `account_id`, `account_version`, `label`, `connection_id`, `last_snapshot_at` (`Time`), `position_count` (integer 0 to 640000), `heads` (`HeadPin`, 1 to 64) and `choice` (`keep`/`close`).
      - `closure_refused`: `type`, `ordinal`, `closure` (`ClosureDecision`).
  - `ReviewContent`, `ReviewDocument`, `ReviewBundle`, `Decide`, `PreviewPage`, `BasisPage`, `BasisCursor`, `FactsEvent`, `ERROR_STATUS` and `ROUTES` are unchanged; under `live` they pick up the overlay through `$ref`.
- `src/kurafolio/ingestion/codec.py`: `_shape` and `validate` resolve references with `profile='live'`. `CORE_NAMES` checks use the live set.
- `src/kurafolio/web_v2/schemas.py` (line 378): build the import OpenAPI components from `definition(..., profile='live')` and `DEFINITION_NAMES_LIVE`.
- `src/kurafolio/persistence/ingestion_schema.py`: `_MinimalScalarPredicate` and `_MinimalErrorPredicate` take `profile='r7'` in `__init__` and pass it to every `definition` call, including `$ref` resolution (lines 243 to 255, 447 to 453). Every existing renderer keeps the default, so all `0004` text is unchanged. The `0007` renderers pass `profile='live'`.
- `docs/specs/imp-007-r7/` is not touched (AC-08). `docs/web-v2-imports.md` records the amendment.

### Files

- `src/kurafolio/persistence/ingestion_schema.py`: parameterize, never rewrite, the renderers that `0007` replaces. Each new keyword defaults to today's output byte for byte.
  - `effects_ddl(*, closures=False)`, `plan_validator_ddl(*, closures=False)`, `reference_validator_ddl(*, closures=False)` and `read_plan_basis_ddl(*, closures=False)`.
  - `prepare_preview_ddl(*, closures=False)`, `decide_ddl(*, closures=False)` (wrap the `DECIDE_DDL` constant so the constant stays) and `immutable_ddl(*, closures=False)` (same for `IMMUTABLE_DDL`).
  - With `closures=True` they compile shapes with `profile='live'` and add the closure SQL below.
  - Keep `_TABLES`, `TABLES`, `TENANT_TABLES`, `READ_TABLES`, `_FOREIGN_KEYS`, `_INDEXES`, `_TRIGGERS`, `_FUNCTIONS`, `inventory()`, `tables_ddl()`, `policies_ddl()` and `triggers_ddl()` unchanged.
- `src/kurafolio/persistence/closure_schema.py` (new, no database access at import). It follows `preferences_schema.py`:
  - Constants: `REVISION = "0007_account_closures"`, `PREDECESSOR = preferences_schema.REVISION`, `TABLE = "account_closures"`, `FUNCTIONS = preferences_schema.FUNCTIONS` (71; this revision adds no function), `GUARDED = 31` and `REPLACED = ("_immutable_v1", "_validate_plan_v1", "_references_v1", "_effects_v1", "decide_set_v1", "read_plan_basis_v1", "prepare_preview_v1")`.
  - `table_ddl()`: the table, its RLS, its two policies and its trigger (below). `inventory()` returns the `0007` additions in the oracle's form.
  - `guard_replacements()`: take `preferences_schema.guard_replacements()` plus `preferences_schema.function_ddl()` with `CREATE FUNCTION` turned into `CREATE OR REPLACE FUNCTION`. Check that exactly 31 definitions match `_DEFINITION`, with 31 distinct names, each containing `'0006_user_preferences'` exactly once. Replace the literal with `'0007_account_closures'` and check there are 31 new literals and no old one. Raise `ValueError("Inherited guard provider changed")` otherwise.
  - `function_ddl()`: the seven `REPLACED` functions rendered with `closures=True`, each with `CREATE OR REPLACE FUNCTION`, in `ingestion_migration.function_ddl()` order. `accept_preview_v1` and `read_preview_v1` are not replaced: accept calls `_effects_v1`, and read pages stored review bytes.
  - `ddl()` = `table_ddl() + guard_replacements() + function_ddl()`. The table comes first because `_effects_v1`'s `%ROWTYPE` and `_immutable_v1` name it; the trigger comes last.
- `src/kurafolio/persistence/closure_migration.py` (new). It follows `preferences_migration.py`:
  - `grants(conn, runtime, gateway, worker)` runs `preferences_migration.grants(...)`, then `GRANT SELECT ON TABLE wl_ingestion.account_closures TO <runtime>`. Nothing else: the table gets no gateway or worker grant, and no new function is granted.
  - `_expected_replaced()` builds the expected tuple of each `REPLACED` function from `closure_schema.function_ddl()` text, never from the catalog.
  - `_verify_installed(...)`:
    - Check the namespaces.
    - Call `_identity_target_inventory(..., extra_functions=preferences' + same, extra_tables=(preferences TABLE,), extra_hashes=preferences')`; `0007` adds nothing in `wl_identity`.
    - Check the source digest.
    - Check `ingestion_migration._structure_digest(...)` against `EXPECTED_STRUCTURE_SHA256_0007` or `EXPECTED_RESTORED_STRUCTURE_SHA256_0007`. Freeze both from a PG18 synthetic installation, as `0006` did.
    - Call `verify_functions(conn, revision=REVISION, extra=preferences_migration._expected_extra() with the 0007 literal, replaced=_expected_replaced())` and require 71.
    - Call `verify_grants(..., extra_gateway=preferences_migration._EXTRA_GATEWAY, extra_read=(("wl_ingestion","account_closures"),))`.
  - `verify_inventory` and `verify_runtime_inventory` take the same arguments and return `{"schema_revision": "0007_account_closures", "functions": 71}`.
  - `migrate_account_closures(database, runtime, gateway, worker, key_digest, catalog, *, fault=None)` is a copy of `migrate_preferences` with advisory lock `1950174004`. It accepts `[PREDECESSOR]` or `[REVISION]`; on `PREDECESSOR` it runs `preferences_migration.verify_inventory`, `command.upgrade`, `grants`, then `fault("after_grants")`. Fault points: `after_table`, `after_functions` (in the revision module), `after_grants` and `before_commit`.
- `src/kurafolio/persistence/migrations/versions/0007_account_closures.py` (new): `revision`, `down_revision = "0006_user_preferences"`. It requires `context.config.attributes["closures_operator"]` and executes `closure_schema.ddl()` with `no_parameters`. Its `downgrade()` raises `RuntimeError("Destructive account closures downgrade is not supported")`.
- `src/kurafolio/persistence/ingestion_migration.py`:
  - `verify_functions(conn, *, revision=..., extra=None, replaced=None)`: `replaced` maps a `wl_ingestion` function name in `new` to its expected tuple and overrides that entry. It never adds to the row count; a name outside `new` raises `migration_target_invalid`.
  - `verify_grants(..., extra_read=())` adds `(namespace, "table", name, runtime_role, "SELECT")` for each pair.
  - Defaults keep `0004`, `0005` and `0006` behaviour identical.
- `src/kurafolio/persistence/context.py`: the `ingestion` profile revision becomes `"0007_account_closures"`.
- `src/kurafolio/web_v2/auth.py` (line 99): import `verify_runtime_inventory` from `closure_migration`.
- `src/kurafolio/web_v2/operator.py` and `src/kurafolio/web_v2/__main__.py`: add operator operation `migrate-account-closures`, with the same arguments and handling as `migrate-preferences` and dispatched to `migrate_account_closures`.
- `src/kurafolio/persistence/ingestion_restore.py`:
  - `PROFILE_0007 = dict(PROFILE_0006, revision=..., functions="71", structure_sha256=EXPECTED_STRUCTURE_SHA256_0007)`.
  - `PROFILES` gains it, and `_inventory` dispatches `0007` to `closure_migration.verify_inventory`.
  - Row evidence: `relations(revision)` returns `RELATIONS` for `0004` to `0006` and `RELATIONS + ("wl_ingestion.account_closures",)` for `0007`. Manifest validation and capture use the manifest's revision. The `0004` to `0006` manifests are unchanged.
- `src/kurafolio/ingestion/review_bundle.py`: absence detection, decisions version 2, review rows and the version 2 Plan (below).
- `src/kurafolio/ingestion/approval.py`: closure bindings (below).
- `src/kurafolio/projection/accepted.py`: only `SUPPORTED_REVISIONS` gains `'0007_account_closures'`, and only under Decisions needed item 9 (a). Change nothing else in `src/kurafolio/projection/`.
- `tests/fixtures/ingestion/oracle.json`:
  - Leave the `sql-inventory` lists as they are (the `0004` catalog).
  - Add `sql-inventory` → `revisions` → `0007_account_closures`, with `tables`, `foreign_keys`, `indexes_and_unique_constraints`, `triggers` and `functions_replaced` (the seven names) in the existing entry formats.
  - The table entry has `"policies": ["runtime_scope","operator_scope"]`, `"immutable": true`, `"scope": "tenant"` and `"reader_select": true`.
- `docs/web-v2-imports.md`:
  - Add "Explicit 0007 account closures", modelled on the `0006` section: operator order, the command, its output, the re-guarded count (31), rollback, and the backup row evidence.
  - Add "Absent accounts: keep, or mark closed?": design rules 1 to 13 in user terms, the review rows, the stored fact, the contract amendment (names of the overlay definitions and the `profile` rule), and the facts event.
  - In "Reading accepted facts", add the read rule from the Requirements and say that ANL-112 implements it.
  - `docs/web-backups.md`: if it lists the manifest relations, add the `0007` row.

### The table

```sql
CREATE TABLE wl_ingestion.account_closures(
 tenant_id uuid NOT NULL, portfolio_id uuid NOT NULL, id uuid NOT NULL,
 plan_id uuid NOT NULL, connection_id uuid NOT NULL,
 account_id uuid NOT NULL, account_version text COLLATE "C" NOT NULL,
 heads_bytes bytea NOT NULL, heads_digest text COLLATE "C" NOT NULL,
 closing_time_bytes bytea NOT NULL, closed_at timestamptz NOT NULL, created_at timestamptz NOT NULL,
 CONSTRAINT account_closures_pk PRIMARY KEY(tenant_id,portfolio_id,id),
 CONSTRAINT account_closures_plan_account_unique UNIQUE(tenant_id,portfolio_id,plan_id,account_id),
 -- FKs, all DEFERRABLE INITIALLY DEFERRED, NO ACTION, as the 0004 tables:
 --  (tenant_id,portfolio_id) -> wl_pg.portfolios; (tenant_id,portfolio_id,plan_id) -> wl_ingestion.accepted_plans(id);
 --  (tenant_id,portfolio_id,account_id,account_version) -> wl_pg.accounts(id,version)
 -- CHECKs from ingestion_schema helpers: heads_bytes canonical JSON 1..8192 bytes with heads_digest its sha256;
 --  closing_time_bytes canonical JSON 1..1024 bytes; account_version and heads_digest ^[0-9a-f]{64}$;
 --  isfinite(closed_at), isfinite(created_at)
);
-- ENABLE and FORCE ROW LEVEL SECURITY; REVOKE ALL FROM PUBLIC;
-- policies runtime_scope and operator_scope with the exact text policies_ddl renders for 0004 tables;
-- index account_closures_account_idx (tenant_id,portfolio_id,account_id);
-- trigger account_closures_guard BEFORE INSERT OR UPDATE OR DELETE FOR EACH ROW EXECUTE FUNCTION wl_ingestion._immutable_v1();
```

`heads_bytes` is the canonical JSON array of `HeadPin`, sorted by `key_digest`. `closing_time_bytes` is the canonical `Instant`. The `0007` `_immutable_v1` adds `'account_closures'` to its table list and changes nothing else.

### SQL changes (`closures=True` renderers)

- **`decide_set_v1`**: the shape check uses the live `Decisions`. For version 2 it also requires distinct `closures[].account_id` values. Everything else is unchanged; references are checked at preparation.
- **`_stored_decisions_sql`**: compiles the live `Decisions`; used by basis and prepare.
- **`read_plan_basis_v1`**:
  - The `decisions` resource emits `counts.closures` and `closures` items (key prefix `5:`) when `version` is 2. The header `version` is the stored one.
  - The `heads` resource adds one `holdings_head` row per current holdings head, keyed `'holdings:'||key_digest`. The row comes from one shared fragment, `_CURRENT_HOLDINGS_SQL`, that yields every field of design rule 7 per head, plus the active closure of rule 5 (latest by `created_at, id`).
  - `accepted_at` is `source_revisions.created_at` of the head revision, as an `Instant`.
  - The existing `snapshot` head rows are unchanged.
- **`prepare_preview_v1`**:
  - `_PREPARE_REVIEW_ROWS` accepts the two new row types. It recomputes the expected absent set from the staged evidence (coverage), the member pins (`members.connection_id`, `provenance.evidence_at`) and the decided mappings (`plan->'mappings'` when a plan is present, else `decisions->'mappings'`), with `_CURRENT_HOLDINGS_SQL` in the same text.
  - It requires the `absent_account` rows to equal that set exactly (a `FULL JOIN` on every field, as the diagnostics check does), and `choice` to equal the decision (absent entry means `keep`).
  - It requires one `closure_refused` row per decision entry whose account is not in the set, in decision order.
  - A `READY` review has no `closure_refused` row.
  - A `NEEDS_MAPPING` review has no row of either type, whatever its stored decisions contain, and the absent set is not computed for it.
  - Mapping guard (item 10): the absent set is computed only for a `READY` or `CONFLICT` review. Before computing it, every `holdings` coverage entry of every staged member must resolve through the decided mappings (as above) to an `account` target; otherwise `import_invalid`. The builder never produces such a review, because complete mappings cover every staged account and every coverage entry names a staged account (`codec.py`); the guard refuses a hand-built `CONFLICT` review whose absent set would be computed from incomplete mappings.
  - A version 2 Plan's `closures` must equal the `close` rows projected to `PlanClosure` (rule 8 for the closing member and time), and a version 1 Plan must have no `close` row.
  - Any mismatch is `import_invalid`.
- **`_validate_plan_v1`**: uses the live `Plan` shape. For version 2 it checks:
  - closures are sorted by `account_id` and unique;
  - each `closing_member_id` is a plan input whose stage `provenance.evidence_at` equals `closing_time` and whose pinned connection is `connection_id`;
  - each closure's heads are sorted and unique;
  - no closure head key is also a `heads[].key_digest` of the same Plan.
- **`_references_v1`**: for each closure, under the caller's locks, the account's current holdings heads must equal `heads` exactly, every head's connection must equal `connection_id` (rule 1), and the account must not already be closed (rule 5). Otherwise `import_stale`. Prepare and accept both run it.
- **`_effects_v1`**: after the head loop, `FOR closure IN payload->'closures'`:
  - Re-check each head `FOR UPDATE` against `latest_revision_id` (`import_stale` if moved).
  - `INSERT` one `account_closures` row with `id = gen_random_uuid()`, `plan_id`, the fields above, `closed_at = (closing_time->>'token')::timestamptz` and `created_at = n`.
  - Append each head key to `head_keys` and set `accepted_changed := true`.
  - A version 1 payload takes exactly today's path.

### Review builder (`review_bundle.py`)

- `_intake`: allow `holdings_head` rows in the `heads` resource (`_row_key` → `('holdings', key_digest)`). Read `closures` items and `counts.closures` for a version 2 header. Rebuild the decisions object with `closures` before checking `digest(decisions) == header['digest']`.
- `_check_references`: each `holdings_head.revision_id` must equal the matching `snapshot` head's `next_revision_id`; otherwise `_fail('$.basis.heads', 'import_stale')`.
- New `_absent(inputs, context, decisions, holdings)` implements rules 2 to 8 and 11. It returns `(absent_rows, refused, closures)`. `build_review_bundle` calls it only when `_candidates` returned a result (state not `NEEDS_MAPPING`), after `_classify`, and folds `refused` into the `CONFLICT` test next to `_unsupported_authority`. When the state is `NEEDS_MAPPING` it is not called, so version 2 `closures` never reach a `NEEDS_MAPPING` review: with the same allocated IDs, its content is byte-equal to the one the same staged input and mappings give with version 1 decisions (item 10).
- `_classify`: for each snapshot head the snapshot would advance (`fact['heads']`), apply rule 9 using `holdings[key].closure` and the member's `provenance.evidence_at` (`codec.compare_time`). Mark the fact `unsupported`. If the times cannot be compared, mark it `unsupported` too.
- `build_review_bundle`:
  - After all member blocks, append one `absent_account` row per absent account, sorted by `account_id`, then one `closure_refused` row per refused entry, in decision order.
  - Any refused entry makes a `READY` state `CONFLICT`.
  - The Plan is version 2 with `closures` sorted by `account_id` when at least one row has `choice: close`, otherwise version 1 exactly as today.
- `approval.validate_review_bundle`:
  - For `READY`, there is no `closure_refused` row. The Plan's `closures` (or their absence) equal the `close` rows projected to `account_id`, `account_version`, `connection_id` and `heads`. Each `closing_member_id` is a staged member, and its decoded `provenance.evidence_at` equals `closing_time`.
  - For any state, `absent_account` rows are sorted and unique by `account_id`.
  - For `NEEDS_MAPPING`, there is no `absent_account` or `closure_refused` row.

### Interfaces

```python
# contracts.py
def definition(name: str, namespace: str = "core", *, profile: str = "r7") -> dict: ...
# closure_schema.py
REVISION: str; PREDECESSOR: str; TABLE: str; FUNCTIONS: int; GUARDED: int; REPLACED: tuple[str, ...]
def table_ddl() -> str: ...; def guard_replacements() -> str: ...; def function_ddl() -> str: ...; def ddl() -> str: ...
def inventory() -> dict: ...
# closure_migration.py
EXPECTED_STRUCTURE_SHA256_0007: str; EXPECTED_RESTORED_STRUCTURE_SHA256_0007: str
def grants(conn, runtime_role, gateway_role, worker_role) -> None: ...
def verify_inventory(conn, *, runtime_role, gateway_role, worker_role, quarantined=False) -> dict: ...
def verify_runtime_inventory(conn, *, runtime_role, gateway_role, worker_role) -> dict: ...
def migrate_account_closures(database, runtime_role, gateway_role, worker_role, key_digest, catalog, *, fault=None) -> dict: ...
# ingestion_migration.py
def verify_functions(conn, *, revision=ingestion.REVISION, extra=None, replaced=None) -> int: ...
def verify_grants(conn, runtime_role, gateway_role, worker_role, *, quarantined=False, owner=None,
                  extra_gateway=(), extra_read=()) -> None: ...
```

### Tests

Fixture S, used by every PostgreSQL case unless a row says otherwise. Build it on a synthetic `0007` instance (`migrate_ingestion` → `migrate_invite_status` → `migrate_preferences` → `migrate_account_closures`). Use the real gateway, worker and builder path with `KURAFOLIO_INGESTION_TEST=1`, as `tests/test_postgres_worker.py` does. Use generated UUIDs and no private data.

- Connection C1, file F1 with evidence time T1. Account P "Synthetic P" has 2 positions; account Q "Synthetic Q" has 3 positions (2 `SECURITY`, 1 `CASH`) and one `holdings` coverage with scope `category SECURITY`, so the reader excludes the cash position and Q's expected count is 2. P's coverage has scope `all`. Both are status `complete`.
- Connection C2, file G1. Account R "Synthetic R" has 1 position.
- File F2 from C1 at evidence time T2 > T1 covers P only, with 2 positions.

Write the expected counts here from the fixture and cross-check them in the test against `len(read_accepted_state(...).holdings[...].positions)` for the same state. The two counts are computed independently.

| AC | Case (test module) | Expected |
|---|---|---|
| 01 | Prepare F2 after F1 and G1 are accepted (`tests/test_account_closures_postgres.py`) | Exactly one `absent_account` row: `account_id` Q, label "Synthetic Q", `connection_id` C1, `last_snapshot_at` equal to F1's stored snapshot `as_of` object, `position_count` 2, `heads` = [Q's head key with F1's revision], `choice` `keep`. No row for P or R. State `READY`; the Plan is version 1. |
| 01 | The same input through `build_review_bundle` with hand-built basis pages (`tests/test_ingestion_review_bundle.py`, no database) | The same row. A member with only activity coverage from C1 gives no row (rule 3). A NEEDS_MAPPING review gives none (rule 6). An account whose two heads have different connections gives none (rule 2). P covered with status `partial` or `unknown` gives none for P (rule 4). |
| 02 | Prepare G2 from C2 covering R only; also F3 from C1 with only activity coverage | No `absent_account` row in either. |
| 02 | Set with members F2 (C1, lacks Q) and H (C3, covers an account mapped to canonical Q) | No row for Q (rule 4). |
| 03 | F2 with decisions v2 `closures: [{Q, close}]`, accepted | One `account_closures` row: Q, C1, `heads_bytes` = canonical `[{"key_digest": hQ, "revision_id": rQ1}]`, `closing_time_bytes` = canonical `provenance.evidence_at` of F2's member, `closed_at` = T2, `plan_id` = the acceptance's plan. `accepted_generation` before + 1. The outbox event `changed_head_keys` contains hQ and hP. Row dumps of Q's `snapshot_heads`, `source_revisions`, `lineage` and `accepted_inputs` rows are byte-equal before and after. The accepted plan has `version` 2 and one closure. No row is inserted into `wl_ingestion.source_revisions` for Q and no zero position exists. |
| 03 | Account Q2 with two heads (scope `category SECURITY` and `category CASH`) absent and closed | One row naming both heads, sorted by key digest. |
| 04 | F2 with decisions v1; with v2 `closures: []`; with v2 `[{Q, keep}]` | Zero `account_closures` rows in each. The accepted plan is version 1 with the same `facts` and `heads` as the v1 run. The `accepted_generation` and `mapping_generation` deltas equal the v1 run's. The `changed_head_keys` set equals the v1 run's. |
| 05 | Confirm the AC-03 acceptance again with the same `operation_id` | The same receipt. Still one closure row; generations and outbox count unchanged. |
| 05 | Preview p1 with `close`, then decide again with `keep`, then confirm p1 | `import_stale`; zero closure rows; the set's new preview shows `choice: keep`. |
| 06 | After AC-03, accept F4 from C1 at T4 > T2 covering Q with 1 position | Q's head now points at F4's revision. The closure row is unchanged and no longer matches the head. A later F5 from C1 lacking Q lists Q as absent again with `position_count` 1. |
| 06 | After AC-03, prepare F6 from C1 lacking Q with `[{Q, close}]` | No `absent_account` row for Q; one `closure_refused` row; state `CONFLICT`; confirm refused. |
| 06 | Decisions `[{P, close}]` on F2 (P covered); `[{R, close}]` (other connection); `[{random UUID, close}]` | One `closure_refused` row each; `CONFLICT`. |
| 06 | Hand-built review bundle for F2 whose Plan closes P (the builder bypassed) sent to `prepare_preview_v1` | `import_invalid`; no preview row. |
| 06 | Item 10, PostgreSQL and `build_review_bundle`: F2 with v2 decisions `[{Q, close}]` whose `mappings` leave one F2 account unmapped | State `NEEDS_MAPPING`; no `absent_account`, `closure_refused`, mapping, authority, parent, fact, effect or head row. Without a database, with a fixed `allocate_id`, the review content is byte-equal to the same mappings with v1 decisions. On PostgreSQL the worker allocates fresh UUIDs per prepare (`worker.py`, `uuid.uuid4()`), so compare the row types and the (`member_id`, `entity_kind`, `local_id`) keys of the `source_entity`, `target_candidate` and `diagnostic` rows with the v1 run, ignoring allocated IDs. Decide again with complete mappings and the same `closures`: Q's `absent_account` row has `choice: close`, state `READY`, Plan version 2. |
| 06 | Item 10: the same incomplete mappings with `[{random UUID, close}]` | `NEEDS_MAPPING` with no closure row; after completing the mappings, one `closure_refused` row and `CONFLICT`. |
| 06 | Item 10: hand-built bundles sent to `prepare_preview_v1`: a `NEEDS_MAPPING` review with a `closure_refused` row; a `NEEDS_MAPPING` review with an `absent_account` row; a `CONFLICT` review whose stored decisions leave a holdings-coverage account unmapped, with or without an `absent_account` row | `import_invalid` each; no preview row. |
| 06 | Set A prepared with `[{Q, close}]`; set B covering Q accepted first; confirm A | `import_stale`; zero closure rows. |
| 06 | Set B created at T_B < T2 covering Q, prepared after the AC-03 closure | Q's snapshot fact `required_decision: unsupported`; `CONFLICT` (rule 9). |
| 06 | Partial reopening: Q2 closed, then a file covers only the CASH head | CASH head advanced and counted by the next absence check. The SECURITY head is still named and closed; Q2 is not closed (rule 5). |
| 07 | Reader role with the AC-03 tenant and portfolio settings; then with another portfolio's settings; then without settings | 1 row; 0 rows; 0 rows. |
| 07 | Reader `INSERT`, `UPDATE` and `DELETE` on `account_closures`; gateway and worker `SELECT` | Permission denied each. |
| 07 | Operator direct `UPDATE`/`DELETE` of a closure row | `import_invalid` from `_immutable_v1`. |
| 07 | `tests/test_postgres_migration.py`: the `0004` `sql-inventory` lists still equal `ingestion_schema.inventory()`, and `sql-inventory.revisions.0007_account_closures` equals `closure_schema.inventory()` | Equal; the counts stay 22, 19, 52 and 22. |
| 09 | `tests/test_closure_schema.py` (no database) | `REVISION`, `PREDECESSOR` and `down_revision` are right. `guard_replacements()` has 31 definitions, all with the new literal and none with the old. The `0004` `function_ddl()` hash in `test_no_raw_payload_or_filename_column` is unchanged. `ingestion_migration.EXPECTED_*`, `preferences_migration.EXPECTED_*` and every `0004` to `0006` renderer output are byte-equal to `origin/main` (compare `function_ddl()`, `preferences_schema.ddl()` and `invite_status_schema` text hashes recorded in the test). `definition(n, ns)` for every r7 name equals the frozen bundle JSON. |
| 09 | `tests/test_account_closures_postgres.py`: migrate `0006` → `0007` | Returns `{"schema_revision": "0007_account_closures", "functions": 71, "ready": ...}`. A second run only verifies. `verify_inventory` and `verify_runtime_inventory` pass. After `GRANT INSERT ON wl_ingestion.account_closures TO <reader>` both raise `migration_target_invalid`; the same after `GRANT SELECT ... TO <gateway>`, and after replacing `_effects_v1` with its `0004` body. `migrate_ingestion`, `migrate_invite_status` and `migrate_preferences` answer `schema_unsupported` on `0007`, and `migrate_account_closures` answers it on `0005`. A fault at each fault point leaves `alembic_version` at `0006_user_preferences` and no `account_closures` table. |
| 09 | Backup and restore a `0007` instance with one closure (`tests/test_account_closures_postgres.py`) | The manifest has `PROFILE_0007` and row evidence for `account_closures`. The restore verifies with `closure_migration.verify_inventory(quarantined=True)` and keeps the closure row byte-equal. A `0006` manifest still validates unchanged. |
| 08 | Review | `docs/web-v2-imports.md` sections as listed; `git diff origin/main -- docs/specs/imp-007-r7/` is empty. |

- Update every test that pins the ingestion revision or the `0006` result to `0007` or to the new migration: `tests/test_web_v2_imports.py` (`test_ac_01_profile_revision`), `tests/test_invite_status_schema.py` (line 189), `tests/test_preferences_schema.py` (line 198), `tests/test_web_v2_api.py` (line 470), and the `target()` chains in `tests/test_web_v2_analysis_postgres.py`, `tests/test_postgres_import_routes.py`, `tests/test_invite_status_postgres.py` and `tests/test_preferences_postgres.py`. The `0006` migration's own cases still run at `0006`.
- `tests/test_web_v2_imports.py::test_ac_01_openapi_frozen_schema_equality`: compare the live OpenAPI document with the frozen bundle overlaid by `contracts._AMENDED_CORE` and `_AMENDED_WIRE`. Add a test that the overlay names are exactly `Decisions`, `Plan`, `ClosureDecision`, `HeadPin`, `PlanClosure`, `BasisRow` and `PreviewRow`.
- `tests/test_ingestion_contract.py`:
  - v2 `Decisions` with a duplicate `account_id` is accepted by the schema and refused by `decide_set_v1` (PostgreSQL case).
  - `choice: "closed"` is `import_invalid`.
  - `closures` in a v1 object is `import_invalid`.
  - A v2 Plan with empty `closures` is `import_invalid` (rule 12).
- Name the AC ID in each test's name or docstring.
- Run:
  - `KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src .venv/bin/python -m unittest tests.test_account_closures_postgres tests.test_postgres_migration tests.test_preferences_postgres tests.test_postgres_worker -v`
  - `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v`
  - `python scripts/check_pr_image.py`

### Rollback

`0007` has no downgrade. To go back, take `backup-ingestion` before `migrate-account-closures` and restore that `0006` backup into a new empty database; closures stored after the backup are lost. A failure inside `migrate_account_closures` rolls back the single operator transaction and leaves `0006` intact (fault-point tests). The code change can be reverted only together with restoring a `0006` backup, because a `0006` build refuses a `0007` catalog.

### Do not touch

- `docs/specs/imp-007-r7/` and its index hash.
- The `0004` to `0006` revision modules, their `EXPECTED_*` digests and any `0004` renderer output.
- `ingestion_schema.READ_TABLES`, `TENANT_TABLES`, `_TABLES` and `inventory()`.
- `accept_preview_v1`, `read_preview_v1`, `_outbox_guard_v1`, the `outbox` table and `FactsEvent`.
- `src/kurafolio/projection/` beyond the one `SUPPORTED_REVISIONS` entry.
- The import page (APP-011D), the upload route (IMP-007U), IMP-007S's activation command, and every other ticket file.
- No new error code.

### Stop and ask if

- IMP-007Q, IMP-007X or any other ticket has merged a change to a `0004` renderer or a contract definition after `316f694`: the inherited text and the frozen `0007` digests move. Rebase, re-render and re-freeze only if the change is outside the seven `REPLACED` functions; otherwise stop.
- Any `0004`, `0005` or `0006` renderer, digest or verification result changes when the `closures` or `profile` keyword keeps its default.
- The guarded literal count at `0006` is not 31, or a replaced function carries a revision literal.
- `_CURRENT_HOLDINGS_SQL` and the reader disagree on a position count for any fixture: the read rules need a planner decision.
- A revision's lineage rows name more than one connection.
- `provenance.evidence_at` of a staged member is not an `instant`, so rules 8 and 9 cannot compare times.
- The backup format needs more than the revision-dependent relation list (for example a new `FORMAT`).
- Any acceptance criterion seems to need a change to Goal, Requirements or Acceptance criteria.

## Plan

- [x] Owner answers Decisions 1 to 4 (2026-11-21: all four recommendations accepted).
- [x] Owner Gate A.
- [x] Owner answers Decisions needed items 6 to 8 (2026-11-23: "Accept 6a, 7a, 8a").
- [x] Owner Gate A on the revised Requirements and AC-03 (items 7 and 8), 2026-11-23.
- [x] Planning session writes the Build plan from merged code and files the new positions ticket (Decision 4): ANL-112, 2026-12-03.
- [x] Owner answers Decisions needed item 9 and gives Gate A on the revised Requirements text (2026-12-03: "(a) Add entry only (Recommended)").
- [x] Owner answers Decisions needed item 10 (2026-12-04: "Option (a)"; no gated text changes).
- [ ] Contract overlay (`contracts.py`, `codec.py`, `schemas.py`) and the `profile` keyword in the predicate compilers, with the r7 byte-identity tests.
- [ ] `closure_schema.py`, `closure_migration.py`, revision `0007_account_closures`, `verify_functions`/`verify_grants` keywords, frozen digests, operator command, restore profile and readiness; AC-07 and AC-09 tests.
- [ ] Closure SQL in the seven replaced functions; review builder and approval; AC-01 to AC-06 tests.
- [ ] `SUPPORTED_REVISIONS` entry (item 9 (a)), the pinned-revision test updates and docs (AC-08).
- [ ] Independent QA and Architect review (`risk: high`, `frontier`).

## Decisions needed

1. **How a "closed" answer is stored.**
   - (a) A new accepted fact in its own append-only table in `wl_ingestion`, written by `_effects_v1` from the accepted plan, with RLS and a reader grant.
   - (b) A new authority-style decision record next to `authority_links`, with no fact row.
   - Recommendation: (a). A closure changes what is held, so it should be a typed accepted fact with provenance and a generation bump, readable like the other facts.
   - **Resolved 2026-11-21: (a)** (owner answer Q26, quoted under item 4).
2. **Migration revision.**
   - (a) The next free revision after those already planned (`0005` APP-011I, `0006` APP-011E) when the Build plan is written, with exact grants and inventory verification as in 0004.
   - (b) Change revision `0004_ingestion` in place.
   - Recommendation: (a). 0004 is merged and may be installed; changing it in place would leave existing databases different from new ones.
   - **Resolved 2026-11-21: (a)** (owner answer Q26, quoted under item 4).
3. **An unanswered question.**
   - (a) It means "keep": the preview shows the question with "keep" chosen, and confirming without changing it stores nothing.
   - (b) Confirmation is blocked until every absent account has an explicit answer, as conflicts are in APP-011D.
   - Recommendation: (a). "Keep" is the data-preserving answer and today's behaviour, so an import never stalls on it; APP-011D still shows the question.
   - **Resolved 2026-11-21: (a)** (owner answer Q26, quoted under item 4).
4. **Which ticket changes the positions reader.**
   - (a) A new positions ticket, filed when this ticket's Build plan is written, that reads closure facts in `read_accepted_state` and adds the closure to the calculation's output.
   - (b) This ticket also changes `src/kurafolio/projection/` and the ANL-008 tests.
   - Recommendation: (a). It follows the 2026-11-20 decision ("ANL-008's successor reads it") and keeps the SQL lock and the projection resources apart.
   - **Resolved 2026-11-21: (a).** The owner was asked "IMP-007T ... has four decisions. Recommendations: (1) new append-only accepted fact table with RLS and a reader grant; (2) the next free migration revision after 0005/0006, not an in-place 0004 change; (3) an unanswered question means 'keep'; (4) a new positions ticket, filed with IMP-007T's Build plan, changes the positions reader. Accept all four?" and chose "Accept all (Recommended)". Requirements and AC-04 and AC-09 state each rule.
5. **Gate A.** The owner approves the Goal, Requirements and Acceptance criteria above, with the answers to items 1 to 4 written into them, or asks for changes.
   - **Resolved 2026-11-21.** Asked "Gate A, the other two. ... Which do you approve exactly as written?" with this ticket listed at sha256:66ca4f184ece07cda36d3d9228fb6d7479ea0abc36b888f325948e160d6b0f69, the owner selected "IMP-007T,PLG-105" (Q33). `gate_approval` and `spec_approved` record it.
6. **`depends_on` and when the Build plan is written.** **Resolved 2026-11-23: (a)** (owner answer quoted under item 8).
   - (a) Set `depends_on: [IMP-007P, APP-011E]` (APP-011E already depends on APP-011I). The Build plan is written once both are `done`, from their merged code.
   - (b) Write the Build plan now against the IMP-007P, APP-011I and APP-011E Build plans, and re-check it when they merge.
   - Recommendation: (a). This ticket's SQL, basis and review changes sit on code that does not exist yet (`review_bundle.py`, the `0005` and `0006` modules and their inventory checks). A frontier plan written against plans would need rewriting after each of the three builds, and `tickets/README.md` asks for plans from merged code. With (a), `next --plan` stops listing this ticket until both are done.
7. **An absent account with more than one holdings head.** **Resolved 2026-11-23: (a)** (owner answer quoted under item 8). The proposed wording is now in Requirements (the "Mark closed" and "Reopening" bullets) and AC-03; the spec hash changed and needs a new Gate A.
   - Today's approved text: "Mark closed" appends "one accepted fact per account" that names "the holdings head and snapshot revision it closes"; AC-03 says "exactly one closure fact for Q names its head and snapshot revision"; the read rule speaks of "a holdings head whose latest snapshot revision is named by a closure". `snapshot_heads` allows several holdings heads per account, one per instrument scope.
   - (a) One fact per account that names every current holdings head of the account, each with the snapshot revision it points at. Proposed gated wording, for the owner's approval: in Requirements, "It names the tenant, portfolio, connection, canonical account, each current holdings head of that account with the snapshot revision it points at, and the closing time ..."; in AC-03, "exactly one closure fact for Q names each of Q's current holdings heads with its snapshot revision, and the closing time"; and in "Reopening", "the closure applies only to the heads it names". The read rule stays per head.
   - (b) One fact per head. "One accepted fact per account" and AC-03's "exactly one closure fact" change to "one per current holdings head of the account".
   - (c) Keep the text and ask the question only for an absent account with exactly one holdings head; an account with several stays unchanged without a question.
   - Recommendation: (a). The owner's question is per account, the user answers once per account, and the read rule already works per head. (c) would contradict "The preview lists each absent account". Either (a) or (b) changes the Requirements and AC-03, so the spec hash changes and the ticket needs a new Gate A before it can be built.
8. **How the builder learns about an absent account.** **Resolved 2026-11-23: (a).** The owner answered items 6 to 8 with "Accept 6a, 7a, 8a". So the approved scope cannot be read either way, the basis addition is also written into the contract-change bullet of Requirements, in the same revision as item 7.
   - The prepare basis gives no canonical account, connection or label for a current holdings head (Context, "Planning check"), so neither IMP-007P's builder nor this ticket can compute the question from the basis as merged.
   - (a) This ticket's new revision extends the basis: a new basis row kind (or resource) for each current holdings head of the portfolio, with its key digest, canonical account ID and label, the connection of its latest snapshot revision, that revision's ID and `as_of`, and its position count for that account. `prepare_preview_v1` recomputes the absent-account rows from the same tables, as `_PREPARE_REVIEW_ROWS` does for other rows. The head's connection is the connection of its latest snapshot revision, read from that revision's lineage source claim. This is counted as part of the contract amendment the Requirements already approve ("Includes the contract amendment to the live codec, SQL, ..."), and `docs/web-v2-imports.md` records it with the rest.
   - (b) Wait for IMP-007X's basis extension. It covers only active activity heads, for the competing-stream check, so it would not carry holdings heads without a change to its own scope.
   - (c) Leave the builder unchanged and have `prepare_preview_v1` add the question rows itself.
   - Recommendation: (a). It keeps one builder that makes the review and one SQL check that recomputes it, as IMP-007P's design does, and needs no change to IMP-007X. (c) would break the rule that the database only checks a review the builder produced. If the owner reads the basis change as outside the approved amendment, it needs a gated wording change and a new Gate A, as IMP-007X's own amendment does.

9. **Adding `0007_account_closures` to the positions reader's `SUPPORTED_REVISIONS`.** Found while writing the Build plan (Context, "Planning check of 2026-12-03").
   - `tests/test_projection_positions.py::test_ac_anl_008_04_supported_revisions` fails unless `SUPPORTED_REVISIONS` in `src/kurafolio/projection/accepted.py` lists every revision file from `0004` on. Without the entry, every positions read on a `0007` instance also returns `projection_schema_unsupported`. ANL-008's reader rule 1 says to add a later revision only if it leaves `READ_TABLES`, `wl_pg.accounts`, `wl_pg.instruments` and the reader's grants unchanged, and to stop and ask otherwise; this revision adds one reader `SELECT` grant. The approved Requirements say "this ticket does not change `src/kurafolio/projection/`".
   - (a) This ticket adds only the `'0007_account_closures'` entry to `SUPPORTED_REVISIONS` and changes nothing else in `src/kurafolio/projection/`. Until ANL-112 merges, the positions calculation does not read closures, so a closed account still shows at its last snapshot, as it does today. The reader does not break on a closure: it reads only `mappings` and `facts` from each accepted plan. Proposed gated wording, for the owner's approval: in the Requirements bullet "Read rule for the positions calculation", replace "this ticket does not change `src/kurafolio/projection/`" with "this ticket changes `src/kurafolio/projection/` only to add the new revision to `SUPPORTED_REVISIONS`; until the new positions ticket merges, the calculation does not read closures". The spec hash changes and the ticket needs a new Gate A before it can be built.
   - (b) Keep the text. This ticket's revision then cannot merge: the guard test fails, and weakening it would let every positions read fail on an upgraded database.
   - (c) Move the reader change into this ticket (reverse Decision 4): it reads closures and adds the closure to the calculation's output. This changes the Non-goals, the read-rule bullet and the resources (`projection-policy`, `calculation-contract`), needs a new Gate A, and makes ANL-112 unnecessary.
   - Recommendation: (a). It is a one-line, read-compatible change that keeps Decision 4's split, and ANL-112 then reads the closures. The Build plan is written for (a).
   - **Resolved 2026-12-03: (a)**, with Gate A on the revised read-rule bullet. Relayed by the coordinating session, the owner was asked "IMP-007T: the new 0007 revision must be listed in the positions reader's SUPPORTED_REVISIONS, but the approved Requirements say the ticket doesn't change src/kurafolio/projection/. Which way? Choosing (a) or (c) also gives Gate A on the revised wording." and answered "(a) Add entry only (Recommended)".

10. **Closure decisions with unresolved mappings.** Raised on 2026-12-04 by the builder (`codex/gpt-6.2-sol`), which claimed the ticket and stopped before implementation. Its question, verbatim: "When a valid version 2 decisions request contains an answer but the review builder cannot resolve a complete mapping, what state and rows should the builder emit and `prepare_preview_v1` accept? Design rule 11 calls for `CONFLICT` with `closure_refused`. The existing builder uses `NEEDS_MAPPING` for unresolved mappings, and the SQL plan excludes closure rows in that state. If `CONFLICT` is the final state, the planned SQL still computes absence for that state using the incomplete mappings. Specify whether and how to suppress that computation and which mapping candidates and fact rows the conflict should disclose."
    - What the merged code does: `build_review_bundle` (`review_bundle.py`) sets `NEEDS_MAPPING` when `_candidates` returns `None`, skips `_classify`, `decision_rows` and `fact_rows`, discloses the `_initial_candidates`, and builds no Plan. It already ignores `authorities` and `parents` in that state (`_unsupported_authority` is checked only outside `NEEDS_MAPPING`). `decide_set_v1` accepts decisions for a set in `NEEDS_MAPPING`. `prepare_preview_v1` does not check whether a non-`READY` state was the right one; it checks the disclosed rows against the staged evidence and, for `READY`, the Plan. Absence needs the decided account mappings (rule 4), so it cannot be computed while they are incomplete.
    - The plan as merged contradicts itself: rule 11 refuses a closure entry in a `NEEDS_MAPPING` review and makes the state `CONFLICT`, while rule 6 and the `prepare_preview_v1` bullet say a `NEEDS_MAPPING` review has no closure rows.
    - (a) Mapping first. Incomplete mappings take precedence: the review stays `NEEDS_MAPPING` and discloses exactly what it does today, with no `absent_account` or `closure_refused` row and no fact rows. The `closures` entries stay in the stored decisions and are evaluated (absent with the chosen answer, or refused) by the first prepare with complete mappings. `prepare_preview_v1` computes the absent set only for `READY` and `CONFLICT`, and refuses as `import_invalid` a review of either state whose decided mappings leave a holdings-coverage account unmapped.
    - (b) Refuse at decide time. `decide_set_v1` refuses a version 2 object with a non-empty `closures` list while the set is `NEEDS_MAPPING`. This adds a refusal path to decide and makes a client that sends mappings and answers together send them twice; decide cannot tell whether the new mappings would be complete without running the builder.
    - (c) Rule 11 as written. The review becomes `CONFLICT` with one `closure_refused` row per entry, the `_initial_candidates` rows and no fact or absent rows. `CONFLICT` then means two different things (fix the decisions, or finish mapping), `prepare_preview_v1` needs a separate `CONFLICT` path with incomplete mappings, and an answer that would be valid once mapped is refused and must be sent again.
    - Recommendation: (a). It matches how the builder already treats `authorities` and `parents`, removes the contradiction without a new state or error code, and keeps the Requirements' refusal of a non-absent account: that refusal happens at the first prepare that can compute absence, and a `NEEDS_MAPPING` set has no Plan, so it cannot be confirmed in between. No gated section changes and the spec hash stays `sha256:13ddca69d124bbb5abb675b7b69c11346338d3bd5dfb6399a2b4031269d988e3`. The Build plan (rules 6 and 11, the `prepare_preview_v1` bullet, the review builder section and three AC-06 test rows) is written for (a).
    - **Resolved 2026-12-04: (a).** Relayed by the coordinating session, the owner was shown options (a) mapping first (recommended), (b) refuse at decide time and (c) rule 11 as written, was asked "Which answer for IMP-007T item 10?" and answered "Option (a)" while plan pull request #150 was open. #150 merged before the answer was pushed, so the answer is recorded in a follow-up pull request. No gated section changes, so no new Gate A is needed; the Build plan was already written for (a).

11. **Canonical head pins exceed the storage limit.** The Build plan allows up to 64 `HeadPin` entries in both `PlanClosure` and `absent_account`, and requires `heads_bytes` to contain the exact canonical JSON array within 8,192 bytes. The live codec admits the synthetic arrays tested here. The canonical arrays with 60, 61 and 64 pins are 8,101, 8,236 and 8,641 bytes, respectively. A close for an account with 61 to 64 current heads can therefore pass the planned shape and fail at storage. What limit should the schema and storage share, and what is the required behavior when an account's current heads exceed the supported limit?

## Handoff

- State: Blocked on Decisions needed item 11. Work in progress contains the initial live contract overlay and focused tests. The SQL closure behavior, migration, readiness and acceptance tests are pending.
- Next step: Resolve item 11 in a planning session and merge the clarified Build plan. Then continue the Build plan.
- Verify: `python3 scripts/tickets.py check` and `python3 scripts/tickets.py spec IMP-007T --base origin/main`. The contract and import HTTP modules pass all 52 tests. The OpenAPI comparison follows the contract references reachable from the import request and success response schemas. Candidate image and PostgreSQL acceptance were not run for this checkpoint.
- Gotchas: The positions reader gets only the supported revision entry. ANL-112 implements the closed-head read rule.
- Open questions: Decisions needed item 11.

## Log

- 2026-11-20 claude-code/opus-5.5: filed from ANL-008 Decision 9. The owner, asked "Accept all 11 recommendations?" for ANL-008, answered "Accept all (Recommended)", which includes filing an IMP-007 child for the preview question and the canonical fact. Priority P0 because the approved MVP ticket APP-011D already promises the question in its import review step. Filed in https://github.com/gh-slee/kurafolio/pull/83; Gate A not given.
- 2026-11-21 claude-code/opus-5.5: recorded the owner's answers of 2026-11-21 in plan pull request #95. Asked "IMP-007T ... has four decisions. Recommendations: (1) new append-only accepted fact table with RLS and a reader grant; (2) the next free migration revision after 0005/0006, not an in-place 0004 change; (3) an unanswered question means 'keep'; (4) a new positions ticket, filed with IMP-007T's Build plan, changes the positions reader. Accept all four?", the owner chose "Accept all (Recommended)". Gated changes: the non-goal names the new positions ticket; an unanswered question means "keep" and never blocks confirmation; "mark closed" writes to a new append-only accepted-fact table through `_effects_v1`; a new Migration bullet puts the table in the next free revision after `0006_user_preferences`, leaves `0004` unchanged, and requires an operator inventory check and a runtime counterpart on IMP-007W's pattern; AC-04 covers no answer; new AC-09 for the revision. Context: APP-011D now depends on this ticket (Q27), IMP-007P and IMP-007U are filed on `main`, the lock list. Spec hash sha256:fd61a31bac0ce6747a1c237d34e25da14386dbf8a91d63094acdb6ad5ec38340 becomes sha256:66ca4f184ece07cda36d3d9228fb6d7479ea0abc36b888f325948e160d6b0f69; still backlog, no Gate A.
- 2026-11-21 claude-code/opus-5.5: recorded Gate A in plan pull request #95. Asked "Gate A, the other two. ... Which do you approve exactly as written?" (Q33) with this ticket listed at sha256:66ca4f184ece07cda36d3d9228fb6d7479ea0abc36b888f325948e160d6b0f69, the owner selected "IMP-007T,PLG-105". `gate_approval` set to "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q33)"; `spec_approved` set to sha256:66ca4f184ece07cda36d3d9228fb6d7479ea0abc36b888f325948e160d6b0f69, which `tickets.py spec` reports as the current hash; status backlog becomes ready. Decisions needed item 5 resolved. No Build plan yet; the planner writes it in a later pull request.
- 2026-11-23 claude-code/opus-5.5: planning check in plan pull request #109; no Build plan written. IMP-007P (build in draft #108), APP-011I and APP-011E are not merged, so the review builder and the `0005`/`0006` revision pattern this ticket extends are not on `main`. Added the findings to Context and Decisions needed items 6 (`depends_on: [IMP-007P, APP-011E]`, owner confirmation needed), 7 (several holdings heads per account; options (a) and (b) change gated text and need a new Gate A) and 8 (the prepare basis carries no account, connection or label for a holdings head). Gated sections unchanged; `spec` still MATCHES sha256:66ca4f184ece07cda36d3d9228fb6d7479ea0abc36b888f325948e160d6b0f69. The new positions ticket (Decision 4) is filed with the Build plan, not now.
- 2026-11-23 claude-code/opus-5.5: recorded the owner's answers in plan pull request #109, relayed by the routing session as the owner's verbatim reply "Accept 6a, 7a, 8a". 6a: `depends_on` set to `[IMP-007P, APP-011E]` with that confirmation. 7a: the "Mark closed" bullet names each current holdings head of the account with its snapshot revision, "Reopening" says "the heads it names", and AC-03 says "names each of Q's current holdings heads with its snapshot revision". 8a: the contract-change bullet now names the prepare-basis addition. Gated text changed: spec hash sha256:66ca4f184ece07cda36d3d9228fb6d7479ea0abc36b888f325948e160d6b0f69 becomes sha256:5336e27bdea018fe651206adce64c240f248aae1986e8a0c24a2c737eb813a90. `spec_approved` and `gate_approval` are left as they were; the ticket cannot be claimed until the owner gives Gate A on the new hash. Still no Build plan.
- 2026-11-23 claude-code/opus-5.5: recorded Gate A in plan pull request #109. The owner was shown the four gated-text changes (the "Mark closed", "Reopening" and contract-change bullets of Requirements, and AC-03) with sha256:5336e27bdea018fe651206adce64c240f248aae1986e8a0c24a2c737eb813a90, and replied "Approve Gate A" (relayed by the routing session as the owner's verbatim reply). `gate_approval` was "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q33)" and is now "owner 2026-11-23, Gate A on the revised text as written on PR #109's branch"; `spec_approved` was sha256:66ca4f184ece07cda36d3d9228fb6d7479ea0abc36b888f325948e160d6b0f69 and is now sha256:5336e27bdea018fe651206adce64c240f248aae1986e8a0c24a2c737eb813a90, which `tickets.py spec` reports as the current hash. Gated text unchanged in this step; status stays ready; still no Build plan, and the ticket waits on IMP-007P and APP-011E.
- 2026-12-03 claude-code/opus-5.5: wrote the Build plan in plan pull request https://github.com/gh-slee/kurafolio/pull/142 from `main` at `316f694`, with IMP-007P, APP-011I and APP-011E merged. Revision `0007_account_closures`; the `0004` to `0006` catalogs stay byte-identical through an r7/live contract overlay and keyword-defaulted renderers. Added Decisions needed item 9 (`SUPPORTED_REVISIONS`): option (a) changes the read-rule bullet of Requirements and needs a new Gate A, and the plan is written for it. Filed ANL-112 for the positions reader (Decision 4). Gated sections unchanged; `spec` still MATCHES sha256:5336e27bdea018fe651206adce64c240f248aae1986e8a0c24a2c737eb813a90.
- 2026-12-03 claude-code/opus-5.5: recorded Gate A in plan pull request https://github.com/gh-slee/kurafolio/pull/142. Relayed by the coordinating session, the owner was asked "IMP-007T: the new 0007 revision must be listed in the positions reader's SUPPORTED_REVISIONS, but the approved Requirements say the ticket doesn't change src/kurafolio/projection/. Which way? Choosing (a) or (c) also gives Gate A on the revised wording.", with option (a) shown as Gate A on the revised read-rule bullet, and answered "(a) Add entry only (Recommended)". Gated change: in the Requirements bullet "Read rule for the positions calculation", "this ticket does not change `src/kurafolio/projection/`" became "this ticket changes `src/kurafolio/projection/` only to add the new revision to `SUPPORTED_REVISIONS`; until the new positions ticket merges, the calculation does not read closures". `gate_approval` was "owner 2026-11-23, Gate A on the revised text as written on PR #109's branch" and `spec_approved` was sha256:5336e27bdea018fe651206adce64c240f248aae1986e8a0c24a2c737eb813a90; they are now "owner 2026-12-03, Gate A on the revised read-rule bullet as written on PR #142's branch" and sha256:13ddca69d124bbb5abb675b7b69c11346338d3bd5dfb6399a2b4031269d988e3, which `tickets.py spec` reports as the current hash. Decisions needed item 9 resolved (a); the Build plan was already written for (a). Status stays ready; ANL-112 stays backlog without Gate A.
- 2026-12-04 claude-code/opus-5.5: planned Decisions needed item 10 in plan pull request https://github.com/gh-slee/kurafolio/pull/150. The builder (`codex/gpt-6.2-sol`) stopped before implementation on 2026-12-04 because design rule 11 made a closure entry in a `NEEDS_MAPPING` review `CONFLICT`, while rule 6 and the `prepare_preview_v1` bullet kept closure rows out of `NEEDS_MAPPING`; its question was recorded only on its local claim branch, so item 10 quotes it here. Item 10 gives options (a) mapping first, (b) refuse at decide time and (c) rule 11 as written, recommending (a); the owner has not answered. Build plan rewritten for (a): rules 6 and 11, the `prepare_preview_v1` bullet with a mapping guard, the review builder section and three AC-06 test rows, rechecked against `main` at `664b6b1`. Gated sections unchanged; `spec` still MATCHES sha256:13ddca69d124bbb5abb675b7b69c11346338d3bd5dfb6399a2b4031269d988e3.
- 2026-12-04 claude-code/opus-5.5: recorded the owner's answer to Decisions needed item 10 in follow-up pull request https://github.com/gh-slee/kurafolio/pull/151. The owner answered while plan pull request #150 was open, but #150 merged (at `e788dd6`) before the answer was pushed, so this pull request records it. Relayed by the coordinating session, the owner was asked "Which answer for IMP-007T item 10?" with options (a) mapping first (recommended), (b) refuse at decide time and (c) rule 11 as written, and answered "Option (a)". Item 10 resolved (a); the Plan step is ticked. The Build plan was already written for (a) and was checked again against it (rules 6 and 11, the `prepare_preview_v1` mapping guard, the review builder and approval checks, the three AC-06 rows). Gated sections unchanged; `spec` still MATCHES sha256:13ddca69d124bbb5abb675b7b69c11346338d3bd5dfb6399a2b4031269d988e3.
- 2026-12-04 codex/gpt-6.2-sol: Resumed the original claim after PR #151 recorded the mapping-first decision on main. The approved spec still matches.
- 2026-12-04 codex/gpt-6.2-sol: Blocked after verifying that the planned 8,192-byte storage limit cannot hold every canonical head-pin array admitted by the planned shape. Preserved the partial contract overlay and recorded the question in Decisions needed item 11.
- 2026-12-04 codex/gpt-6.2-sol: Scoped the OpenAPI comparison to import contract references and reran both affected modules. All 52 tests passed. The head-pin storage question remains open.
