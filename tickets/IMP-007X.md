---
id: IMP-007X
title: Extend the prepare basis so the review can ask for a choice between competing source streams
priority: P1
status: in_review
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
branch: ticket/imp-007x-extend-the-prepare-basis-so-the-review-c
pr: https://github.com/gh-slee/kurafolio/pull/248
spec: docs/specs/imp-007-r7/spec.md
spec_approved: sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36
updated: 2026-12-28
---

# IMP-007X: Extend the prepare basis so the review can ask for a choice between competing source streams

## Goal

When a user imports activities from a second connection that maps to the same real account as an earlier connection, and the two streams overlap, the preview must ask which stream is authoritative instead of failing. Today the database refuses such a Plan, and the set waits for cancel or expiry without telling the user why. Give the prepare basis the facts the review builder needs to detect the overlap and show a CONFLICT review that asks for the authority choice.

## Context

Corrected on 2026-12-27 against `main` at `9c0490c`, after IMP-119 and IMP-117 merged. Line numbers are at that commit. `ingestion_schema.py` means `src/kurafolio/persistence/ingestion_schema.py`.

- Filed on 2026-11-22 in plan pull request #105 (IMP-007P) from the owner's answer to IMP-007P Decisions needed item 3: asked "Do you accept the planner's recommendations on decisions 2 to 4?", the owner answered "Accept all three". Item 3 (a) builds IMP-007P without this check and files this follow-up. IMP-007P has merged.
- `_stream_authority_sql` (`ingestion_schema.py` line 1563, called from `_references_v1`) refuses a Plan with `import_conflict` when an incoming activity and an active accepted activity of another connection have the same mapped source account and `kind`, overlapping coverage windows for that account and source kind, and no `mirror`, `independent` or `authority` link or decision for that pair. An unknown time comparison counts as overlap. It covers activities only, not snapshots.
- It reads the accepted side from `accepted_basis`, which `_references_v1` fills from the `needed` query. Since IMP-117 (`0010_import_scale`), that is `_SCALE_NEEDED_SQL` (line 1982). It loads competing heads only for incoming activities whose action is neither `historical` nor `duplicate` (CTEs `incoming_activities` and `competing_heads`), while `_stream_authority_sql` still loops over duplicates. **A set whose only matching activities are duplicates is therefore accepted without a choice**, unless another part of `needed` loads the head. Up to `0009` the query loaded every active activity head, so that set was refused. IMP-117's plan did not mention this narrowing (Decisions needed item 10).
- `AcceptedRevisionBasis`, served by the `revisions` resource of `read_plan_basis_v1`, still has no connection ID, mapped source account, mapped kind or accepted coverage windows. IMP-117 added only `tip` and narrowed the resource to revisions the set can reach (`_BASIS_SCALE_CTES`, line 5095). The builder therefore cannot repeat the check.
- The `heads` resource serves `head` and `holdings_account` rows (`_BASIS_SCALE_ACCEPTED_ROWS`, line 5292). `holdings_account` replaced `holdings_head` in the `live` profile and describes holdings snapshots only.
- `0010` added `revision_bookings`: for every accepted revision, its booking plan, member, fact and, for records, the mapped account (`account_target_bytes`). It is the source for the mapped account and the plan whose mappings apply.
- Contract amendments are profile overlays in `src/kurafolio/ingestion/contracts.py`, not edits of the published r7 files. There are three profiles: `r7`, `closures` (frozen at `0007`) and `live`. **Every `scale=True` renderer uses `live`** (lines 1441, 5390 and 5838), so extending `live` would change the frozen SQL of `0010`.
- `src/kurafolio/web_v2/schemas.py` line 407 publishes the `live` definitions, so a new `PreviewRow` type also changes the OpenAPI document. No frontend source names the preview rows.
- The builder (`_across_facts` in `src/kurafolio/ingestion/review_bundle.py`, line 463) already finds overlapping streams between members of one set and shows CONFLICT `authority` for them.
- `prepare_preview_v1` checks a CONFLICT review's structure and authority rows but not why a fact has a `required_decision`. A CONFLICT review that the builder can produce is therefore already accepted today.
- A CONFLICT `fact` row has `accepted_revision_id: null` and names no counterpart. An `AuthorityDecision` must name the accepted revision. Without another row, the review says that a choice is needed but not against which accepted activity.
- `Decisions.authorities` holds at most 128 entries and each entry covers one pair of revisions. Two streams with 12 unresolved activities each already form 144 pairs.
- IMP-119 raised the body limit of the decisions route to 524,288 bytes (`DECISIONS_BODY_BYTES`, `src/kurafolio/web_v2/api.py` line 63). By its ticket, 128 authorities with 128 mappings take at most 201,337 bytes and the largest valid body 341,366, so the requests of AC-IMP-007X-11 fit.
- One set holds at most 1,000 rows (`records`, `coverage` and `snapshots` together) and 64 snapshots since IMP-117. The test sets below fit.
- Under IMP-007V's rule Q25, the refused set is claimed again after each lease lapse until the user cancels it or it expires.
- Tests pin today's refusal in two places: `test_defect_a07_09_unresolved_observed_imp_129` in `tests/test_imp007g_pg.py` (line 2701; the expected failure is at line 2709), and cases 1 and 4 of `test_ac_imp_117_04_reference_scope_cases` in `tests/test_ingestion_scale_postgres.py` (line 1835).
- The latest merged revision is `0010_import_scale`. A merged revision's rendered SQL is frozen, so changing `read_plan_basis_v1` or `prepare_preview_v1` needs a new revision.
- The `0010` upgrade raises `control_generation` for portfolios with open sets (`stale_ddl`, `src/kurafolio/persistence/scale_schema.py` line 206), which makes open previews stale. AC-IMP-007X-09 does not allow that here.

### Overlap with other tickets

| Ticket | State on 2026-12-27 | Relation |
|---|---|---|
| IMP-117 | merged (`9c0490c`) | Predecessor revision `0010_import_scale`; its merged SQL is the base of this plan. |
| IMP-119 | merged | Decisions route accepts 524,288 bytes; enough for AC-IMP-007X-11. |
| MKT-009B | merged (`0009_market_prices`) | `0010` takes a market role argument; the new revision keeps it. |
| IMP-129 | `backlog` | Records the same defect. Its test change moves here (AC-IMP-007X-10), and it closes when this ticket merges. `mirror` acceptance stays with IMP-007Y and IMP-128. |
| IMP-141 | `backlog` | A choice for a whole stream, for sets with more than 128 competing pairs. Out of scope here. |
| IMP-131, IMP-134 | `backlog` | Overlapping snapshot scopes. Not fixed by this ticket: the database check covers activities only. |
| IMP-007Y | open | Shares `review_bundle.py`. Until it lands, choosing `mirror` for an incoming activity stays CONFLICT `unsupported`. |
| IMP-007Q | `ready` | Shares `ingestion-schema-sql`; build one at a time. |
| IMP-122 (open pull request #201) | not on `main` | Also replaces `read_plan_basis_v1` and `prepare_preview_v1` in a new revision; build one at a time. |
| AUTH-102, AUTH-103, IMP-107, IMP-109, IMP-110, IMP-121, IMP-142 | open | Share the migration, schema or operator resources. Whichever merges first takes the next revision number. |
| OPS-107 (branch only) | not on `main` | Plans the one-command deploy up to the latest migration. If it has merged when this build is claimed, `<REV>` must join its migration list. |
| MKT-009C | `ready`, no Build plan on `main` | Its resources are `currency-policy` and `market-contract` and it names no migration. If its plan adds one, it competes for the revision number. |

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

- Based on: `main` at `9c0490c`, tier `frontier`. Line numbers are at that commit.
- Rechecked on 2026-12-27 against merged IMP-117 and IMP-119 and the gated text above, which did not change. The amendment fields did not change either.
- The owner answered Decisions needed items 10 and 11 on 2026-12-27 with "go rec": 10 (a) and 11 (a). This plan is written to those answers; a different answer later needs a plan change first.
- `<REV>` is the next free revision, `<NNNN>_competing_streams`; its predecessor is the latest revision on `main` when the build is claimed (`0010_import_scale` today). Fix both at claim time and never reuse a number held by an open pull request. If the predecessor is no longer `0010` and it changed a function named here, stop and ask.

### Contract amendment `competing-streams-v1`

These fields are part of what Gate A approves (Requirement 1): changing one needs the owner's renewed approval. Add them to the `live` overlay only, after freezing a copy of today's `live` (next section). The `r7` profile and `docs/specs/imp-007-r7/` stay byte-identical. All objects have `additionalProperties: false` and every listed field is required.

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
| | `instrument_scope` | `CanonicalInstrumentScope` (`tag`, `category`, `instrument_ids`), with the mapped instrument IDs sorted in `C` order, as `_references_v1` builds it for heads |
| | `time` | `SelectorTime` |

`window_group` is the SHA-256 of canonical `{"version":1,"plan_id":...,"member_id":...}` for the booking plan and member of the revision. The plan is part of it because the mapped account and instruments come from that plan's mappings, and two plans can book revisions of one input with different mappings.

One `PreviewRow` type, `competing_streams`, allowed only in a CONFLICT review and at most once:

- `ordinal`: `Counter`, as every row.
- `pair_count`: `Counter`, the number of unresolved pairs of one incoming and one accepted activity.
- `pairs`: 1 to 128 objects `{member_id, local_id, accepted_revision_id, connection_id, account_id}`. The incoming side is always in `records`. Sorted by `member_id`, numeric `local_id`, `accepted_revision_id`; when there are more than 128 pairs, the first 128.

128 is the limit of `Decisions.authorities`. `pair_count` above 128 tells the user that one decision request cannot resolve the set. Pairs between two members of the set are not listed and not counted, because both sides are already in the review.

### Contract profiles

Follow IMP-117's step for `closures`:

1. Add a profile `scale` to `contracts.py`, equal to today's `live` definitions in every namespace. Switch every `scale=True` renderer from `live` to `scale`. The rendered SQL of `0010` stays byte-identical; the render hashes in `tests/test_scale_schema.py` (line 26) prove it and must not be edited.
2. Extend `live` with the two basis kinds and the preview row. Only the `streams=True` renders, the Python decoders and OpenAPI use it.
3. In `test_contract_profiles_freeze_closures_and_add_live_fields`, move the pinned `live` digest to `scale`, keep the `r7` and `closures` digests, and pin the new `live` digest.
4. The OpenAPI document gains the new `PreviewRow` branch through `PreviewPage`. This is additive and expected. Update `tests/test_web_v2_imports.py` (`test_ac_01_openapi_frozen_schema_equality`, `test_account_closures_openapi_overlay_names`) only where they compare those definitions.

### SQL

Render behind a new keyword `streams=True` on `read_plan_basis_ddl` (line 5387) and `prepare_preview_ddl` (line 5835). It requires `closures=True, scale=True`; any other combination raises. Every existing render stays byte-identical. Do not change `_stream_authority_sql`, `_references_v1`, `_effects_v1` or `accept_preview_v1`.

1. `read_plan_basis_v1`, resource `heads`, only when `decisions IS NOT NULL`:
   - **Shared fragment.** Move the text of the CTEs `active_heads`, `head_meta` and `competing_heads` out of `_SCALE_NEEDED_SQL` into one helper that takes the tenant and portfolio names, as `_head_facts_sql` and `_holdings_summary_sql` do. `_SCALE_NEEDED_SQL` is then built from it and must render byte-identically. Each caller supplies its own `incoming_activities` (`account_id`, `kind`, `connection_id`).
   - **`incoming_activities` in the basis:** distinct values over each staged `records` row with `record_type = 'activity'` in `scoped_stages`, duplicates included, because the basis does not know the actions. The connection is `members.connection_id`; the account is the target ID of the stored decisions' mapping for the same member and `source_account_local_id`. An activity without that mapping adds nothing.
   - **Streams:** `competing_heads` joined to `source_revisions` with `accepted_change <> 'historical'`. This filter stays outside the fragment. Connection and account come from `head_meta`; `activity_kind` and `source_kind` from `typed_bytes`; plan and member from `revision_bookings`.
   - **Windows:** for each distinct (booking plan, member), the coverage rows of the accepted input (`accepted_inputs.canonical_bytes`), with account and instruments mapped by that plan's mappings (`accepted_plans.canonical_bytes`) for that member. Keep only windows whose mapped account and `kind` equal the account and `source_kind` of a returned stream in the same group. Decode each needed plan and input once, in `MATERIALIZED` CTEs.
   - **Guard:** in the prequery block for `heads`, when decisions are stored and the set has an incoming activity, run the broken-head check that starts `_SCALE_NEEDED_SQL` (missing booking, account target or lineage raises `internal_error`). In the same block raise `internal_error` when a needed plan or input does not match its stored digest. Never drop such a head silently.
   - Keys: `stream:<revision_id>` and `window:<window_group>:<local_id padded to 8 digits>`. One row per window keeps a row well under the page limit; a stream never repeats its windows.
   - Do not run the validators again on accepted documents (IMP-117's trust rule).
   - Bounds: at most one stream row per competing head and one window row per accepted coverage row, read 50 rows at a time. A window names at most 2,048 instruments (about 80 KB), so the existing page limit of 4,210,688 bytes holds without a new limit.
2. `prepare_preview_v1`: `_PREPARE_REVIEW_ROWS` (line 5557) maps an unknown row type to NULL and refuses it, so give `competing_streams` its own branch. The bundle shape accepts the row through the `live` `ReviewDocument`. After the row loop, refuse with `import_invalid` when the row appears in a review that is not CONFLICT, appears twice, has unsorted or repeated pairs, or has `pair_count` below the number of pairs or, with fewer than 128 pairs, different from it. For each pair require:
   - an incoming `fact` row in this review for `member_id`, `records` and `local_id` with a `required_decision` that is not null, and a staged activity behind it, otherwise `import_invalid`. The value need not be `authority`, because an earlier required decision is kept;
   - an active activity head for `accepted_revision_id` in the scoped tenant and portfolio, otherwise `import_stale`;
   - `connection_id` equal to that revision's connection and different from the member's; `account_id` equal to both mapped accounts; equal `kind`. A mismatch is `import_stale`.

   Read the accepted side once for all pairs, not once per pair. The function does not recompute window overlap: a CONFLICT review has no Plan and no accepted effect, and `_references_v1` remains the authority for every READY Plan.

Both functions keep `SECURITY DEFINER`, the pinned `search_path`, the current grants and the existing lease, session and generation checks. The scope comes from the locked set, never from the request.

### Builder (`src/kurafolio/ingestion/review_bundle.py`)

- `_intake` (line 60): allow the two kinds in `heads`. `_row_key` (line 39): `('stream', revision_id)` and `('window', window_group, int(local_id))`.
- `_check_references` (line 140): it ignores head kinds it does not know; keep that when it collects `heads`. Every `accepted_stream.window_group` must have at least one window (admission requires coverage for each activity), and every window's group must have a stream; otherwise `import_invalid` on `$.basis.heads`. Do not require the stream's revision in `revisions`, which IMP-117 narrowed.
- `_across_facts` gains `streams` and `windows`. Move the interval and scope comparison out of `overlaps` (line 519) into one helper that takes mapped windows, and use it for both cases. It must keep the half-open rules and treat an unknown comparison as overlap.
- **Which accepted heads compete.** The basis serves every head that matches by connection, account and kind. The builder must count only the heads the merged database check loads, or it would show CONFLICT for a pair the check accepts. An accepted stream `h` counts when at least one of these holds:
  - (a) some incoming activity whose action is neither `historical` nor `duplicate` has the same mapped account and kind as `h` and another connection;
  - (b) `h` is an accepted side of an authority entry in the stored decisions;
  - (c) `h` matches an economic claim of an incoming activity (`economic_references`, `cash_flow.counterpart`, `cash_flow.cash_leg_of`), by the claim rule `_across_facts` already uses;
  - (d) `h` is in the economic group of an accepted revision that has the source key of an incoming fact. The `head` rows and `revisions` give this group.

  Presence in `revisions` alone is not a reason: that resource also holds revisions reached only through stored links.
- **Which incoming activities compare.** Skip an activity when its action is `historical`, or when its accepted revision is the `prior` of another fact that is not a duplicate. Compare every other activity, duplicates included, with each counted stream of a different connection and the same mapped account and kind. Use the existing `revision_token` and choice rule: any new authority entry for the pair replaces the stored link; `mirror`, `independent` and `authority` satisfy it.
- For an unresolved overlapping pair set `required = 'authority'` on the incoming fact unless it already has another required decision; never lose that earlier value. Count the pair. An accepted head still competes when this set corrects it, as in the database.
- Run this after every other rule has set an action, so a duplicate is known as one.
- Compare windows once per class (member, source account, source kind, window group), not once per pair. Do not build a list of all pairs: keep the count and the first 128 in the required order.
- `build_review_bundle` (line 683): add the `competing_streams` row after `closure_refused` (line 787) when the count is above zero. No ID is requested in a CONFLICT review.
- `src/kurafolio/ingestion/approval.py`: `validate_review_bundle` (line 12) refuses the row outside CONFLICT and checks order and count as the SQL does.

### Revision `<REV>`

Follow `0010` file by file (`git show --stat 9c0490c`), without its tables and backfill:

- New `src/kurafolio/persistence/streams_schema.py`, `streams_migration.py` and `src/kurafolio/persistence/migrations/versions/<REV>.py`. `REPLACED = ("read_plan_basis_v1", "prepare_preview_v1")`, plus the functions that hold the revision literal: 38 today, 31 inherited and 7 in `wl_market`. Build those from `scale_schema.guard_replacements()` and check the count. The two replaced functions must also carry the new literal wherever they carry the old one. The inventory stays at 71 functions. No table, index, trigger, policy or grant changes, so the structure digests stay equal to those of `0010`.
- `migrate_competing_streams` has the arguments of `migrate_import_scale` (`scale_migration.py` line 235), including the market role. It runs in one transaction under the same advisory and operator locks, verifies the predecessor first, supports the same fault points for the phases it has, and only verifies when run again. Operator command `migrate-competing-streams`.
- **Stored documents.** Do not copy `stale_ddl`: no generation counter moves. To keep IMP-117's trust rule, the upgrade validates what the new revision will read:
  - every accepted input and every stage of a non-terminal set, with `validation_ddl()` as `0010` does;
  - every stored Plan that can still be confirmed (set `READY`, current preview revision, equal generations, not expired), with `_validate_plan_v1`. `import_stale` means that the Plan can no longer be confirmed: count it and leave it, because confirmation repeats these state checks and refuses it. Any other refusal aborts with `migration_target_invalid` and changes nothing.
  - The operator output gives counts only, never document content. The validators themselves are byte-identical to `0010`.
- Update `persistence/context.py` (line 47), `persistence/ingestion_activation.py` (lines 11 to 18), `persistence/ingestion_restore.py` (lines 14 to 99: add the new profile; `PROFILE_0010` and older backups stay accepted), `projection/accepted.py` (line 10), `web_v2/auth.py` (line 99), `web_v2/operator.py` (lines 140 to 164) and `web_v2/__main__.py` (lines 30 to 91), and add an entry to `sql-inventory` in `tests/fixtures/ingestion/oracle.json` (earlier entries unchanged).
- Tests that pin the served revision: `test_invite_status_schema`, `test_invite_status_postgres`, `test_postgres_migration`, `test_web_v2_api`, `test_imp007g_pg`, `test_postgres_ingestion_activation`, `test_preferences_schema`, `test_web_v2_imports`, `test_ingestion_image_identity`, `test_web_v2_analysis_postgres`, `test_ingestion_activation`, `test_market_postgres`, `test_account_closures_postgres`, `test_postgres_import_routes`. Change only the revision name, the added migration step or the next unknown label. One exception: `test_account_closures_postgres` also gets the change in "Item 42 measurement" below. Search for `0010_import_scale` at claim time, because the list can grow.
- Stored data: no row is rewritten. Existing previews, Plans, decisions and links keep their bytes and digests, so an open READY preview can still be confirmed. A set that was being refused is prepared again on its next claim and becomes CONFLICT.
- The operator stops the service and worker, upgrades, then starts the matching image. An older worker cannot read the new row kinds and an older image refuses the new revision.
- Rollback: no downgrade. Take a backup before upgrading and restore it into a new empty database with the previous image; imports accepted after the backup are not in it. A failure during the upgrade rolls the transaction back.

### Documentation

- `docs/web-v2-imports.md`: remove this limit from the builder paragraph and keep the IMP-007Y one; describe the amendment by name with its fields; add "Explicit `<REV>` competing streams" (command, order, output, rollback); state the 128-pair limit and what the user can do (import a file with a shorter period, or cancel); update the A07-09 result row.
- `docs/web-v2-imports.md` also needs: the served revision (lines 4, 532 and 552 to 566), the basis rows (line 471), the builder limit (lines 488 to 494), a new section after the `0010` one (line 734), the A07-09 result row (line 1251) and the finding list (from line 1597), where unresolved streams no longer fail but `mirror` still does.
- Update the latest revision where `docs/web-v2-import-worker.md` (line 205), `docs/market-data.md` (line 116), `docs/capability-status.md` (line 23) and `docs/development.md` (line 558) name it. Add the CI job to `docs/development.md`.

### Tests

New files: `tests/test_competing_streams.py` (pure builder and contract), `tests/test_streams_schema.py` (renderers) and `tests/test_competing_streams_postgres.py` (opt-in PostgreSQL, real gateway and worker, following `test_import_scale_upgrade_postgres.py` for the upgrade and `test_ingestion_scale_postgres.py` for sets). Expected values are literals written in the test from the table below, never taken from builder or SQL output.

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
| 03 | `b1` imported again after an `independent` choice was stored, with a new activity `b2` of the same account and kind that has its own `independent` entry for (`b2`, `a1`) | READY; `b1` is `duplicate`; the stored link satisfies its pair |
| 03 | `b1` accepted earlier with a window that does not overlap `a1` and without a link; then `b1` alone imported again with a wider window that overlaps | READY, accepted; `b1` is `duplicate`; no `competing_streams` row, although the basis serves `a1` (merged rule, Decisions needed item 10) |
| 02 | The same file with a new activity `b2` of the same account and kind, no choice | CONFLICT; `authority` on `b1` and `b2`; `pair_count` `"2"` |
| 03 | Same connection C1, new activity in the same window | READY |
| 03 | The accepted head of `a1` is voided (inactive) | READY; no `accepted_stream` row for `a1` |
| 02 | `b1` imported again with a stored `independent` link, and a new `historical_only` entry for (`b1`, `a1`) | CONFLICT; `b1` keeps the earlier required decision `unsupported`; the new entry replaces the link, as in the database |
| 01 | [review] `git diff origin/main -- docs/specs/imp-007-r7/`, the Gate A record and the overlay | Empty diff; Gate A in the Log precedes the first code commit; the overlay's fields equal the tables above; the amendment is described in `docs/web-v2-imports.md` |
| 04 | Full `tests/test_ingestion_review_bundle.py` and the oracle vectors | Pass unchanged, byte for byte; no existing vector gains a row |
| 05 | [review] The documentation above | Limit removed; IMP-007Y limit kept |
| 06 | Contract | `r7`, `closures` and `scale` digests are the pinned values and all files of `docs/specs/imp-007-r7/` equal `origin/main`; the `live` `BasisRow` accepts both kinds and the `live` `PreviewRow` the new row, and each refuses a missing or extra field; `closures` and `scale` refuse all three |
| 04 | Every `scale=True, streams=False` render, `_references_v1` included | The hashes pinned in `tests/test_scale_schema.py`, unedited |
| 07 | Second tenant and second portfolio with the same shape of data | No `accepted_stream` or `accepted_window` row names any of their IDs, and B in an empty portfolio is READY |
| 07 | C1 has accepted activities in T, in another account and of another kind | Exactly one stream row (`a1`) and one window row; with a C1-only set, none |
| 07 | One accepted input whose revisions were booked by two plans with different account mappings | Two window groups, each with its own account |
| 07 | 101 competing heads (three pages at 50) | All rows once, no window repeated; a changed cursor is `import_stale` |
| 08 | B | One `competing_streams` row; `pair_count` `"1"`; the pair names `b1`, `a1`, C1 and T |
| 08 | 12 accepted against 12 incoming | `pair_count` `"144"`, 128 pairs, sorted |
| 08 | Tampered bundles: row in a READY review, second row, pair for an inactive head, another tenant's revision, wrong connection, wrong account, unsorted pairs, wrong count | The fixed code given in the SQL section; no preview stored |
| 09 | Upgrade a predecessor database that has accepted history, an open READY preview, an expired READY preview and a refused set | Same bytes, digests and generation counters; the open READY preview confirms; the expired one is counted, not refused by the upgrade; the refused set becomes CONFLICT; a second run changes nothing; each fault point leaves the predecessor intact |
| 09 | A stored stage, accepted input or confirmable Plan altered in the test so that validation refuses it | `migration_target_invalid`; the database stays at the predecessor |
| 09 | Restore a predecessor backup and a `<REV>` backup into empty databases | Both verify |
| 08 | An incoming activity that competes and already has another required decision | The earlier decision stays on the fact; the pair is still counted. `prepare_preview_v1` accepts the review |
| 10 | IMP-129 cases in `tests/test_imp007g_pg.py` | Defect test deleted, marker removed, test passes with zero accepted effect; `test_a07_09_independent_two_connections` still passes |
| 11 | 8 accepted activities on C1 and 16 incoming on C2, all competing (128 pairs), no other choice needed; all 128 `independent` entries sent in one request through `PUT /api/v2/import-sets/{set}/decisions`, with the mappings the set needs, above 16,384 bytes | First review CONFLICT, `pair_count` `"128"`, 128 pairs listed. After the choice: 202, then READY without a `competing_streams` row; confirmation succeeds; 24 active activity heads, 128 `independent` links |
| 11 | B, with one `independent` entry for (`b1`, `a1`) | READY; confirmation succeeds; 2 active activity heads |
| 11 | 3 accepted and 43 incoming, all competing (129 pairs) | CONFLICT, `pair_count` `"129"`, 128 pairs listed. With `independent` for the 128 listed pairs: still CONFLICT, `pair_count` `"1"`, the pair left out is listed; 3 active activity heads, no new link. A request with 129 entries is refused with `import_invalid` and stores no decision |
| 10 | Cases 1 and 4 of `test_ac_imp_117_04_reference_scope_cases`, which expect `RECONCILING` with `import_conflict` from the worker | Through the worker both become CONFLICT with `authority`. For each, a hand-built READY bundle without the choice is also submitted, and the database still refuses it with `import_conflict`. Cases 2, 3 and 5 pass unchanged |

- **Differential check.** Generate at least 500 synthetic cases from a fixed seed over connection, account, kind, scope, boundary, time type, link, decision, duplicate (alone and beside a new activity), economic claim and void. For each, compare the builder's READY or CONFLICT result with a test-only call of the unchanged `_references_v1` on the Plan built without the new rows. They must agree in every case, with both outcomes present. This compares two implementations; it does not replace the literal cases.
- **Cost check.** With 500 accepted and 500 incoming activities in the same stream, record per-call and total time of `read_plan_basis_v1`, `prepare_preview_v1` time and peak memory. Each worker statement must stay under 15 seconds, basis calls together under 30 seconds, and each peak at most 524,288 KiB (the limits of IMP-117).
- **CI.** Add a job `postgres-competing-streams` to `.github/workflows/ci.yml`, copied from `postgres-closures` (line 369), with `timeout-minutes: 30`, that runs `test_competing_streams_postgres.py` with `--expect-skipped 0`, and add it to `GATED` in `tests/test_ci_changes.py` (line 210). A step in `postgres-closures` is too tight: that job stops at 15 minutes and has taken up to 10m55s. `postgres-import-scale` has a 60-minute limit and has taken up to 36m51s. Skipped tests are not acceptance.

### Item 42 measurement (Plan amendment round 1)

Basis: the owner's answer to Decisions needed item 12, 2026-12-28. This replaces, for `tests/test_account_closures_postgres.py`, how IMP-007T's Build plan "Memory rule" judges repeated-batch runaway (its item 42 (a)). The 2% threshold, the comparison of the last three batches and the minimum of five batches stay.

Change only `tests/test_account_closures_postgres.py`, beyond the revision-name edits already allowed. Change no SQL, renderer, contract or other assertion.

1. In `BackendMemory.repeated_batch`, keep the sampled batch maximum for printing. Also store two maxima over the batch's calls, taken from each call's `reading` (tuple index 6):
   - `retained` = `post['RssAnon']`
   - `peak` = `post['VmHWM'] - min(pre['RssFile'] + pre['RssShmem'], post['RssFile'] + post['RssShmem'])`
2. Add a pure module function `runaway_growth(retained, peaks)` that takes KiB integers. It returns `False` for fewer than five batches. For each series, `baseline = series[-3]` and `last = max(series[-2:])`. It returns `True` only if `last * 100 > baseline * 102` for both series and the retained `last - baseline > 2048`.
3. In `assert_limits`, raise the `Item 42` error only when `runaway_growth` is true, and include both series in the message. Keep the existing `RSS batches` line and also print both new series with their ratios. Leave Item 29, `CEILING_KIB`, the sampler and `assert_closing_differential` unchanged.
4. Add `BackendMemoryRuleTests(unittest.TestCase)` in the same file, with no Docker and no skip. "Both" means that the same series is used for `retained` and `peaks`.

   | Case | `runaway_growth` |
   |---|---|
   | Both flat, five batches | `False` |
   | Retained flat at 240448; peaks `[286000, 286000, 286600, 294100, 294100]` | `False` |
   | Retained `[230000, 230000, 230000, 240000, 240000]`; peaks flat at 286000 | `False` |
   | Both `[33668, 33668, 33668, 34576, 34576]` | `False` |
   | Both `[230000, 240000, 250000, 260000]` (four batches) | `False` |
   | Both `[230000, 233450, 236900, 240350, 243800]` | `True` |
   | Both `[34000, 35536, 37072, 38608, 40144]` | `True` |

5. With no other test containers running, run the full file five times, one after another, with zero skips. Record every run and its largest retained and peak ratios in the Log, passing or not.

Stop and set `blocked` if any of the five runs fails Item 42, if retained growth (`last` against `baseline`) exceeds 1.5% on any worker series, or if a CI run fails Item 42. Do not rerun to get a pass, and do not adjust the thresholds. The recorded logs that already fit this rule do not replace these runs.

### Do not touch

`docs/specs/imp-007-r7/`, earlier revisions and their renders, `_stream_authority_sql`, `_references_v1`, `_effects_v1`, `accept_preview_v1`, `decide_set_v1`, the authority kinds, the 128 limit, `BASIS_LIMIT`, lease and statement limits, snapshot overlap (IMP-131, IMP-134), the `mirror` effect (IMP-007Y), the API body limits (IMP-119), the `needed` rule of `0010` and the frontend.

### Stop and ask if

- The build cannot follow the recorded answers to Decisions needed items 10 (a) and 11 (a).
- The predecessor at claim time is not `0010_import_scale` and changed a function, profile or table this plan uses.
- The shared fragment cannot be extracted without changing the rendered `_references_v1` of `0010`.
- The differential check finds a case where the builder and the database disagree. Do not change the database rule to match the builder.
- Any existing oracle vector or renderer hash changes, or the `r7`, `closures` or `scale` contract digest does.
- The cost check misses a limit, or a CI job would pass its `timeout-minutes`.
- A stored preview or Plan would have to be changed or made stale, or the upgrade refuses a Plan that `0010` would confirm.
- A gated sentence does not fit the merged code, or an amendment field has to change (Requirement 1).
- A stop condition of "Item 42 measurement" is met.

Result of the 2026-12-27 recheck of the earlier conditions, from reading the merged code; nothing was run on PostgreSQL:

| Earlier condition | Result |
|---|---|
| IMP-119 missing or its limit too small | Does not hold: 524,288 bytes against at most 201,337 for 128 choices and 128 mappings. |
| IMP-117 without `revision_bookings`, account targets or the corrected `needed` query | Does not hold: all three are in `0010`. |
| `needed` no longer gives every competing head | **Holds for sets whose matching activities are all duplicates.** The builder rule above follows the merged check, as the owner chose in Decisions needed item 10. |
| Builder and database disagree | Would have held for the earlier rule "duplicates included"; corrected above. The differential check still has to prove it. |
| Existing vector or renderer hash changes | Would have held, because `0010` renders from `live`; the `scale` profile avoids it. |
| Cost limit or CI time | Not measured. The planned CI step moved to its own job. |
| Stored preview made stale | Would have held if `<REV>` had copied `0010`'s `stale_ddl`; the upgrade validates instead, as the owner chose in Decisions needed item 11. |
| Gated sentence or amendment field does not fit | Does not hold. |

## Plan

- [x] Planner corrects the Context and writes the conditional Build plan and the proposed amendment (2026-12-24).
- [x] Owner answers Decisions needed items 1 to 7 (2026-12-24, "go rec"); the planner writes them into the gated text and checks the Build plan against it.
- [x] IMP-117's Build plan is corrected (item 3, 2026-12-24).
- [x] Owner gives Gate A on the final gated text (2026-12-24, "approved").
- [x] Owner answers Decisions needed item 9 (2026-12-24, "go rec"): the limit changes in IMP-119.
- [x] IMP-117 and IMP-119 merged; the planner rechecked this Build plan against both (2026-12-27).
- [x] Owner answers Decisions needed items 10 and 11 (2026-12-27, "go rec"): 10 (a) and 11 (a).
- [ ] Contract profiles and overlay, builder change and pure tests.
- [ ] Basis and prepare SQL, revision `<REV>`, renderer and PostgreSQL tests.
- [ ] Differential, cost, upgrade and restore checks; documentation and CI.
- [x] Owner answers Decisions needed item 12 (2026-12-28, "(c) Correct the check (Recommended)"); the planner adds "Item 42 measurement" to the Build plan (round 1).
- [ ] Item 42 measurement change, its pure tests and five serial full runs of `test_account_closures_postgres`.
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
10. **A set that only repeats known activities.** Resolved on 2026-12-27: the owner answered "go rec" in the orchestrator session, accepting recommendation (a). Not chosen: (b). Background: Since `0010`, the database asks for no authority choice when all matching incoming activities are duplicates, even if the repeated file covers a longer period that now overlaps another connection. Up to `0009` it refused such a set. A duplicate books no new activity, and the check applies again, to the duplicates too, as soon as the file brings a new activity of that account and kind. IMP-117's plan did not state this change.
    - (a) Keep the merged rule and make the builder follow it. The gated text fits: the review never shows CONFLICT "because of a pair the check would accept".
    - (b) Restore the wider check. That changes `_references_v1`, which this ticket's Requirements exclude ("the database check itself does not change"), so it needs its own ticket, built first.
    - Recommendation: (a). It asks the user nothing when nothing is booked, and no accepted amount changes. Not verified by a run: the finding comes from reading `_SCALE_NEEDED_SQL`; the literal test and the differential check will confirm it.
11. **Open READY previews and the trust rule.** Resolved on 2026-12-27: the owner answered "go rec" in the orchestrator session, accepting recommendation (a). Not chosen: (b) and (c). Background: IMP-117's approved rule trusts a stored document only when the serving revision validated it, and `0010` met it by making open previews stale. AC-IMP-007X-09 requires that an open READY preview can still be confirmed, so this upgrade cannot do the same.
    - (a) The upgrade validates accepted inputs, open stages and confirmable Plans with the unchanged validators, moves no counter, and aborts on a refusal. It takes longer on a large database, and one bad document blocks the upgrade, as in `0010`. The stored review of such a preview is not validated again: it is only displayed, its digest is checked on each read, and the new contract only adds a row type.
    - (b) Trust the documents without validating again, because the validators are byte-identical to `0010`. Faster, but it is an exception to the approved rule.
    - (c) Make open previews stale as `0010` did. This needs a change to AC-IMP-007X-09 and a new Gate A.
    - Recommendation: (a). It meets both approved texts for every document that confirmation uses.

12. **Closure Item 42 batch-peak failures after `0011_competing_streams`.** Resolved on 2026-12-28 in the orchestrator session, through the question tool. Class: `owner`.
    - Asked: "May IMP-007X change IMP-007T's Item 42 (your 2026-12-12 answer, "Repeated-batch runaway only") so that it fails only when both retained memory and true peak grow more than 2% over the last three batches, and retained growth is above 2 MiB? The 1 GiB ceiling, the 512 MiB checks and all product SQL stay unchanged."
    - Answered: "(c) Correct the check (Recommended)". The option's description named what is given up: gateway leaks below about 1 MiB per batch, and peaks that grow but are fully released. It also named five full runs in a row or the build stops.
    - Effect: Build plan, "Item 42 measurement". Item 42 is in IMP-007T's Build plan, not in gated text, so no Gate A changes.
    - Not chosen: (a) change the `prepare_preview_v1` shape SQL, for example by caching its statements. Its effect on this path was not measured and it would raise retained memory; a trial that compacted the string checks still failed the full file. (b) Proceed with the test red and file a follow-up, which would leave `postgres-closures` failing at random and could hide a real leak.
    - Symptom: `test_ac_imp_007t_03_06_head_pin_boundaries` and `test_ac_imp_007t_06_65_heads_remain_keep_only` fail only Item 42 in `BackendMemory.assert_limits` (`last * 100 > baseline * 102` on the sampled peak). Every functional assertion passes, and every peak is below the 1 GiB ceiling.
    - The flake predates this branch. CI job 160982642866 failed Item 42 on `0010` (277,632 against 271,536 KiB), one of 12 completed CI jobs read. `origin/main` also failed both tests locally under load (`work/base-closure-full.log`) and passed alone. This branch has not run on CI, so its failure rate there is unknown.
    - Cause, as far as shown: the bounded, uncached shape check in `prepare_preview_v1`. With it replaced by `shape_status:=0`, one run was flat (`work/diag-trivial.log`). The 20 ms `RssAnon` sampler catches that short allocation in some batches and misses it in others. That glibc sometimes keeps the memory is inferred, not proven. The failure remains with `jit=off` and with the `scale` definitions.
    - It is not only sampling. In most local head-pin series of this branch, the kernel's true peak also rises by about 7.5 MiB near batch 8, then stays level or falls back. The cause of that step is unexplained. Retained memory over the same batches is flat (at most 1.0001).
    - Evidence for the new rule, recalculated from recorded `HIGHWATER` lines and not from new runs. Worker series failing the old rule, the true peak alone, and retained memory alone: CI `0010` 1, 0 and 0 of 36; local `origin/main` 2, 0 and 0 of 8; local unmodified branch 4, 5 and 0 of 10. No recorded worker or gateway series fails the new rule. Without the 2 MiB floor, one gateway series of the compaction trial fails on a 908 KiB step. With simulated leaks of 1.5% to 3% per batch on the 10 branch worker series, the new rule finds all 10 and the old rule 7. Leaks near 1% per batch are found unreliably by both rules.

## Handoff

- State: `in_review` (PR #248, repairs complete; re-review pending); branch `ticket/imp-007x-extend-the-prepare-basis-so-the-review-c`; worktree `work/worktrees/imp-007x`; isolation `wl-imp-007x-a7a7`; port base 22500; claim `opencode/deepseek-flash`. No push, PR edit or comment performed.
- Repair commits: `dc76b64` (S1 mapped account/kind windows), `df6d4d5` (all other review repairs and tests), `cf048cb` (normal merge of `origin/main` `5b528e8` OPS-107, no conflicts), `42f4cb1` (0011 in V2 deployment chain and tests). Ticket Handoff/Log commit follows.
- S1: `review_bundle.incoming_windows_for` now maps incoming facts and coverage rows through `MappingIndex` to target account IDs/source kinds and uses the mapped account in cache keys; `accepted_overlaps` uses the same mapped class. Added the exact PostgreSQL reproduction, control, and two-members-of-one-set case; before fix control passed and two tests failed (`work/s1-before.log`), after fix 3 tests OK 26.206 s (`work/s1-after.log`). No oracle vector changed.
- F4/S2: `_across_facts` indexes new choices and latest stored links once by unordered reference-token pair, preserving new-choice replacement of stored links. Extended `test_ac_imp_007x_cost_500_by_500` to 500 x 500 with no choices, 128 decisions and 500 stored links, measuring builder time; final full running timings builder 0.978 / 1.058 / 0.967 s (SQL calls and memory inside plan limits). Cost test `work/cost-500.log` 46.679 s OK.
- F1: `web_v2/__main__.py` imports `verify_market_runtime` from `streams_migration`; `tests/test_web_v2_market.py` `MarketRefreshCliWiringTests` covers the wiring and passes.
- F2: corrected `docs/web-v2-imports.md` mirror wording (satisfies pair but CONFLICT `unsupported` until IMP-007Y) and removed IMP-007X attribution from snapshot overlap/A07-07 finding list.
- T1: inactive accepted head now matches listed pair in kind, account and connection; temporary in-memory mutation removing the active predicate from `prepare_preview_v1` made the tamper test fail as expected (`work/t1-mutation.log`; normal test passes).
- T2: differential expanded to 574 fixed-seed cases (492 READY / 82 CONFLICT, 0 mismatches) with per-dimension counts: category-scope 8/8, date-only-unknown 6/6, instrument-scope-overlap 8/8, two-local-accounts-one-target 6/6, rule-b 3/3, rule-c 3/3, rule-d 6/0 (plus existing dimensions); representative date-only, two-account, category and instrument cases passed through real `read_plan_basis_v1` (`IMP-007X REAL BASIS SUBSET`).
- T3: renamed misleading tests to accurately describe their assertions (`test_ac_imp_007x_07_active_accepted_stream_kind_is_buy`, `test_ac_imp_007x_04_oracle_vectors_have_no_competing_rows`).
- T4: added SQL tamper cases repeated-pairs (`import_invalid`), null-required-decision (`import_invalid`), wrong-kind-alone (`import_stale`) and record-not-activity (`import_invalid`), all asserting literal codes and no stored preview.
- T5: not run from a real populated 0010 predecessor. Existing `tests/test_import_scale_upgrade_postgres.py` helper hard-codes frozen predecessor commit `81022585097b40a879b4e69d08bfd924ae619cba` (`0009_market_prices`) and rejects a frozen tree containing `0010_*`; current app/worker pins `0011_competing_streams`, and no existing helper can populate a real migrated 0010 database while keeping production code unchanged. The existing history test still populates through 0011 and converts the catalog back to 0010; the real-0010 test has empty ingestion tables. Populated 0010->0011 upgrade history remains unproven until a frozen-0010 predecessor helper is added.
- F3 (measurement only, no paging redesign): 2,000 accepted (4 x 500 plans) + 50 incoming activities. Non-overlapping: outcome `gave_up`/`lease_margin`, total 81.585 s; 48 basis calls 51.089 s (max 2.706 s), builder 0.346 s, prepare call attempted 30.073 s; exceeds the 60 s lease less 5 s margin (55 s usable). Overlapping: outcome `prepared` CONFLICT, total 39.615 s; 48 basis calls 39.046 s (max 2.338 s), builder 0.331 s, prepare 0.190 s. Raw data `work/f3-measure.json`, log `work/f3-measure.log`. **Open question returns to owner/planner:** the 2,000-head non-overlapping prepare violates the 55 s lease usable window although the 500 x 500 plan limit passes; no redesign was authorized or made.
- F5 (answered, no behaviour added): the Build-plan guard's “never drop such a head silently” covers the broken accepted head checks (missing booking, account target or lineage) and needed plan/input digest checks. A missing instrument mapping in an accepted coverage window only omits that instrument ID from the basis window scope (the head and window are not dropped); unchanged `_references_v1` still guards every READY Plan, and adding an error would exceed the plan's stated guard.
- Merge/OPS-107: merged `origin/main` `5b528e8` at `cf048cb`; checked merged `docs/capability-status.md` and `docs/market-data.md` text for accuracy. Applied Build-plan line 66: `scripts/v2_mvp.py` sets `REVISION = "0011_competing_streams"`, keeps the `0010_import_scale` step labelled `migrate-import-scale`, and appends `(REVISION, "migrate-competing-streams", True)` (market role required); `scripts/v2_bootstrap.py` adds 0011 to `MARKET_REVISIONS`; `docs/web-v2-deploy.md` updates head and rollback wording; tests add 0011 chain/head/step/backup-role coverage, stopped-at-0010 resume, 0012 synthetic drift fixture, and Docker 0010->0011 upgrade + restore. No OPS-107 assertion weakened.
- Verification on repair/merged code: `tests.test_v2_mvp_script` 72 tests OK 0.464 s; opt-in `tests.test_web_v2_deploy_docker` full 3 tests OK 1086.859 s (`test_0010_project_upgrade_to_0011_and_restore`, first-run, legacy; refresh timing was measured while unrelated transient containers appeared in the watcher log `work/deploy-run/containers.log`, so its timing is labelled as taken under load); PostgreSQL suites on unchanged product SQL/tests: pure review 60 tests OK 29.662 s, `tests.test_competing_streams_postgres` 26 tests OK 408.807 s zero skips (differential and real basis above; cost builder 0.978/1.058/0.967 s), `tests.test_market_postgres` 27 tests OK 231.334 s, `tests.test_ingestion_scale_postgres` 13 tests OK 277.553 s, `tests.test_imp007g_pg -k a07_09` 4 tests OK 33.778 s (expected failures=1); full no-Docker suite on merged code `42f4cb1` 2286 tests OK 768.786 s (skipped 588). Merge/OPS diff changes no `src/` or tests used by those PostgreSQL suites (`git diff --name-only df6d4d5..42f4cb1 -- src tests` lists only `tests/test_v2_mvp_script.py` and `tests/test_web_v2_deploy_docker.py`).
- Open questions: (1) F3 2,000-head non-overlapping prepare exceeds the 60 s lease less 5 s margin: should paging be redesigned, or is this accepted and tracked separately? (2) T5 populated 0010->0011 upgrade history needs a frozen-0010 predecessor helper or is accepted as unproven for now.
- Next step: commit this Handoff/Log; run `scripts/check_language.py`, `scripts/check_publication.py --worktree` and `--all-history`, `scripts/tickets.py spec IMP-007X --base origin/main`, `scripts/tickets.py check`, and `scripts/check_pr_image.py` on final clean HEAD; refresh/validate `work/pr-body-imp-007x.md`; return `ready-for-review`/`blocked` question without pushing.

## Log

- 2026-11-22 claude-code/opus-5.5: filed in plan pull request https://github.com/gh-slee/kurafolio/pull/105 from the owner's answer to IMP-007P Decisions needed item 3 ("Accept all three", relayed to the planning session by the coordinating session). Status backlog; no Gate A yet.
- 2026-12-24 opencode/opus-5.6: planned on branch `plan/imp-007x` from `origin/main` at `7d12dbd` at the owner's request "plan IMP-007X". Corrected the Context, wrote the Build plan and proposed the amendment `competing-streams-v1`. The owner then answered Decisions needed items 1 to 7 in the orchestrator session with "go rec", accepting each recommendation plus the orchestrator's addition that changing the amendment's fields needs renewed owner approval. Wrote the answers into Requirements and AC-IMP-007X-01 and 06 to 10, set `depends_on` and `resources`, corrected IMP-117's Build plan, filed IMP-141 and noted the test move in IMP-129. The gated text changed and its hash is new. This is not Gate A: `gate_approval` and `spec_approved` stay empty and the ticket stays `backlog`. Plan pull request not opened (ready-to-push).
- 2026-12-24 opencode/opus-5.6: Gate A. The orchestrator showed the owner four decisions, the exact hash sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36 and the publication scope; the owner replied "approved". Added AC-IMP-007X-11 as approved, confirmed that `python3 scripts/tickets.py spec IMP-007X` prints that hash, then recorded `gate_approval`, `spec_approved` and `status: ready` (from `backlog`). The approval also covers the `competing-streams-v1` fields in the Build plan, which did not change. Added the AC-11 test rows. While writing them, found that the API's 16,384-byte body limit holds at most 63 choices, so AC-11 cannot pass through the API for larger sets; recorded as open Decisions needed item 9. The owner had not seen this when approving. Plan pull request not opened (ready-to-push).
- 2026-12-24 opencode/opus-5.6: the owner answered Decisions needed item 9 in the orchestrator session with "go rec", accepting the orchestrator's recommendation instead of the two options listed here: IMP-119 already exists for the request-size limit, so this ticket depends on it and does not change the limit. Added IMP-119 to `depends_on` and updated the Context, Build plan, Plan and Handoff. This does not answer IMP-119's own questions and is not Gate A for it. No gated section, `gate_approval` or `spec_approved` changed. Plan pull request not opened (ready-to-push).
- 2026-12-24 opencode/opus-5.6: plan pull request opened: https://github.com/gh-slee/kurafolio/pull/231 (branch `plan/imp-007x`, pushed at `6bc0d9a` by the orchestrator after the owner approved publication with "approved"). `spec` still MATCHES sha256:306fe8c5eaef9ab4f58d0b9a38c48bd77e6a619fe54ad840006af437fffd5d36.
- 2026-12-27 opencode/opus-5.6: rechecked the Build plan on branch `plan/imp-007x-recheck` from `origin/main` at `9c0490c` at the owner's request "pick up IMP-007X", because IMP-117 and IMP-119 have merged. Corrected the Context, line numbers, predecessor, file and test lists. Changed the plan where merged code made it wrong: the builder follows the narrower `needed` rule for duplicates, a frozen `scale` contract profile protects `0010`'s SQL, the upgrade validates stored documents instead of making previews stale, two IMP-117 test cases change instead of one, and the PostgreSQL tests get their own CI job. Added Decisions needed items 10 and 11. No gated section, amendment field, `gate_approval` or `spec_approved` changed. By reading only; nothing was run on PostgreSQL. Plan pull request not opened (ready-to-push).
- 2026-12-27 opencode/opus-5.6: the owner answered Decisions needed items 10 and 11 in the orchestrator session with "go rec", accepting the recommended option of each: 10 (a) and 11 (a). Marked both Resolved, kept the options not chosen, and updated the Build plan, Plan and Handoff to match; the substance of the plan did not change. This is not a new Gate A and not publication approval. No gated section, amendment field, `gate_approval` or `spec_approved` changed. Plan pull request not opened (ready-to-push).
- 2026-12-28 opencode/opus-5.6: plan pull request opened: https://github.com/gh-slee/kurafolio/pull/240 (branch `plan/imp-007x-recheck`, pushed at `72b9db6` by the orchestrator after the owner approved the publication scope with "approve").
- 2026-12-28 opencode/deepseek-flash: claimed for build on branch `ticket/imp-007x-extend-the-prepare-basis-so-the-review-c`; worktree `work/worktrees/imp-007x`, isolation `wl-imp-007x-a7a7`, port base 22500. Predecessor on origin/main remains `0010_import_scale`.
- 2026-12-28 opencode/deepseek-flash: build implementation and tests checkpoint on branch `ticket/imp-007x-extend-the-prepare-basis-so-the-review-c`. Added `competing-streams-v1`, frozen `scale` profile, streams SQL in `read_plan_basis_v1`/`prepare_preview_v1`, builder/approval competing-stream support, revision `0011_competing_streams`, restore/operator wiring, docs and CI job. Pure builder/schema tests pass; selected PostgreSQL tests AC02/AC07/AC09/AC10/AC11 pass. Full no-Docker suite running; independent QA/Architect review and additional AC07/AC08/AC09/AC04 differential/cost coverage remain.
- 2026-12-28 opencode/deepseek-flash: updated the IMP-117 scale acceptance cases that now pass through streams-aware builder: `test_ac_imp_117_04_reference_scope_cases` cases 1 and 4 now expect CONFLICT with authority and a single competing row; `test_import_scale_upgrade_postgres` upgrades to `0011_competing_streams` before attaching the current served image. Added AC-09 upgrade fault/idempotence PostgreSQL test, updated docs/CI and validated PR body structure.
- 2026-12-28 opencode/deepseek-flash: verification checkpoint. Pure tests 14 passed; new PostgreSQL file 8 tests passed in 80.876 s; existing A07-09 unresolved and independent tests passed. Full no-Docker discovery 2283 tests / 638 skipped / 1 failure (stale ticket machine path) fixed; `test_tickets` 33 tests pass afterward. Fixed `test_competing_streams_postgres.py` so unittest discovery does not collect the imported IMP-007G test class. All gated sections unchanged.
- 2026-12-28 opencode/deepseek-flash: completed Tests-table coverage: AC-02/03/07/08/09/10 literal PostgreSQL cases, 500 fixed-seed differential check (458 READY / 42 CONFLICT, full agreement), 500x500 cost check within limits, and AC-10 hand-built READY refusal. Full remaining PostgreSQL verification and final clean-commit gates pending.
- 2026-12-28 opencode/deepseek-flash: completed and committed all implementation/test fixes; full PostgreSQL verification clean except the pre-existing-mechanism closure Item 42 flake. Fixed `test_postgres_ingestion_activation` fixture levels/duplicate import (7 tests OK 132.170 s) and restored separate 0010 + 0011 JIT inventory coverage in `test_market_postgres` (27 tests OK 378.359 s). Full `test_competing_streams_postgres` 23 tests OK 416.882 s zero skips (differential 458/42, 0 mismatches; cost 4.980 s basis, 1.095 s prepare, peak 283,908 KiB). Root-caused closure failures to uncached bounded shape planning transient + 2% Item 42 sampling; diagnostic proof in `work/` and options in Decisions needed item 12. Set `status: blocked`, kept claim; no push/PR/publication. HEAD before this ticket-only commit `504ecd7`.
- 2026-12-28 opencode/opus-5.6: Plan amendment (round 1). Question: Decisions needed item 12, asked in the orchestrator session through the question tool: "May IMP-007X change IMP-007T's Item 42 (your 2026-12-12 answer, "Repeated-batch runaway only") so that it fails only when both retained memory and true peak grow more than 2% over the last three batches, and retained growth is above 2 MiB? The 1 GiB ceiling, the 512 MiB checks and all product SQL stay unchanged." Basis: owner: "(c) Correct the check (Recommended)". Added "Item 42 measurement" to the Build plan with its pure tests, five serial full runs and stop conditions, allowed that change beside the revision-name edits, and corrected item 12's root-cause text. Evidence came from recorded logs; the planner ran no database test. Set `status: in_progress`; the claim stays with opencode/deepseek-flash. No gated section, `gate_approval` or `spec_approved` changed. Not pushed.
- 2026-12-28 opencode/deepseek-flash: built "Item 42 measurement" steps 1 to 4 in `tests/test_account_closures_postgres.py`: retained/peak batch series from each call reading, `runaway_growth`, changed `assert_limits` with ratio diagnostics and both-series message, and no-Docker `BackendMemoryRuleTests`; committed as `65c1899`. Ran the full file five times serially with no other test containers at each start, zero skips, 21 tests each, all OK: run 1 18:36:56Z 274.970 s worker retained 1.000000/all 1.004461 peak 1.019574 (`pedantic_tu` appeared during run); run 2 18:41:41Z 301.436 s worker retained 1.000000/all 1.005911 peak 1.025512 (waited for `pedantic_tu`; OPS-107 test containers appeared during and persisted after run); run 3 18:55:06Z 243.188 s worker retained 1.000000/all 1.004697 peak 1.020140 (waited for OPS-107 containers); run 4 18:59:10Z 273.599 s worker retained 1.000000/all 1.005910 peak 1.026221; run 5 19:03:44Z 294.211 s worker retained 1.000014/all 1.005911 peak 1.025410. Stop conditions not met: no Item 42 failure, no worker retained growth > 1.5%; no reruns, no threshold changes, owner containers untouched. Ready for final gates.
- 2026-12-28 opencode/deepseek-flash: final gates on `d171589ca09de5bc9ea7e9aa30e692bb8f720589`: no-Docker suite 2229 tests OK in 894.269 s (skipped 583), `check_language.py` 725 files pass, `check_publication.py --worktree` 918 and `--all-history` 3568 pass, `tickets.py spec` MATCHES approved hash and gated sections unchanged, `tickets.py check` 193/0, `check_pr_image.py` passed image `sha256:05d6632c12e5f58bc05cdcc97cdc03eba5bb7ede3a166d03c429841e0e08bf35` with smoke health/browser_assets/anonymous_api_401/worker_once true. Recorded the final Handoff/Log update; image check to be repeated on this ticket-only commit. No push or publication.
- 2026-12-28 opencode/deepseek-flash: merged `origin/main` `5f900d2` (including #221 V2 frontend and #245 IMP-133 supplement) into the branch with merge commit `c60ee1f16df2a5785a6fdabb19663d459004b2d8` (no rebase; clean). Checked new main code/tests/docs for stale revision names, migration chains stopping at 0010 and documentation contradictions: none needed edits; A07-01 supplement row, A07-09 result and finding list are consistent. On merged code ran `tests.test_imp007g_pg` (71 tests, 0 skipped, 1991.031 s, OK with 12 expected failures; #245 removed the A07-01 expectedFailure marker now passing, so 13 before became 12) and `tests.test_competing_streams_postgres` (23 tests, 0 skipped, 398.398 s, OK; differential 458/42 with 0 mismatches; cost basis 18 calls 5.186 s, prepare 1.200 s, peak 284,732 KiB, bound 294,492 KiB). No Item 42 failure and no rerun. Final gates on this HEAD remain.
- 2026-12-28 opencode/deepseek-flash: repaired QA/Architect findings on the same claim: S1 mapped incoming windows/cache keys (`dc76b64`, before log `work/s1-before.log` 2 failures, after `work/s1-after.log` 3 OK); F4/S2 indexed choices/stored links with 128-decision and 500-link 500x500 cost checks; F1 streams runtime import + wiring test; F2 docs wording/attribution; T1 matched inactive head + in-memory active-check mutation failed as expected; T2 574-case differential 492 READY/82 CONFLICT 0 mismatches with per-dimension counts and real `read_plan_basis_v1` subset; T3 renamed two tests; T4 four SQL tamper cases with literal codes/no preview; T5 real populated-0010 predecessor not run because existing upgrade helper only builds frozen 0009 and current worker pins 0011 (unproven); F3 measured 2,000 accepted + 50 incoming: non-overlap gave_up 81.585 s / basis 48 calls 51.089 s / prepare call 30.073 s exceeds 55 s lease margin; overlap prepared 39.615 s / basis 39.046 s / prepare 0.190 s; F5 answered no extra guard needed per plan. Merged `origin/main` `5b528e8` OPS-107 at merge commit `cf048cb` (normal merge) and added 0011 deploy step in `42f4cb1`: `scripts/v2_mvp.py` REVISION 0011, chain labels 0010/migrate-import-scale then 0011/migrate-competing-streams with market role, `scripts/v2_bootstrap.MARKET_REVISIONS` 0009-0011, docs and tests updated incl. Docker 0010->0011 upgrade+restore (3 tests OK 1086.859 s, timing under transient containers labelled); scripts suite 72 OK; PostgreSQL repair rechecks (`df6d4d5`) pure 60 OK, competing 26 OK 408.807 s zero skips, market 27 OK 231.334 s, ingestion_scale 13 OK 277.553 s, a07_09 4 OK 33.778 s (1 expected failure); full suite on merged `42f4cb1` 2286 OK 768.786 s skipped 588. Open questions: F3 paging/lease question and T5 populated-0010 history unproven. Ticket stays `in_review`; no push/PR edit/comment.\n