---
id: APP-011D
title: Add V2 import upload, review and history UI
priority: P0
status: ready
type: feature
parent: APP-011
depends_on: [APP-011A, IMP-007E, IMP-007U, IMP-007T, IMP-117, IMP-119, IMP-143, IMP-144, APP-011J, ANL-112]
resources: [frontend-imports-ui]
risk: medium
size: M
agent_tier: standard
gate: owner
gate_approval: "owner 2026-11-10, V2 MVP scope as written in this ticket"
review: independent
branch: 
pr: 
spec: docs/specs/v2-drafts/WL-P0-011.md
spec_approved: sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5
updated: 2026-12-31
---

# APP-011D: Add V2 import upload, review and history UI

## Goal

Upload, reconciled preview, decisions, confirmation and import history on the V2 import routes. A user picks an enabled source, uploads a file, reviews what will change, confirms, and lands on their analysis, without choosing a snapshot kind, typing timestamps or creating a portfolio.

## Context

### A smaller page comes first

[APP-011J](APP-011J.md) (filed 2026-12-31) builds the page, its three steps and a plain history for files that only add new data. It refuses every file that changes saved data. This ticket then adds what APP-011J leaves out: replacing saved values, "keep unchanged or mark closed", older files, activities that a second source also reports, the remembered account, automatic matching, and file names and counts in history. The text below was written before that split.

### Current behaviour

Checked on `main` at `5ced227` (2026-12-28). Since `9c0490c`, where the code was read, `main` has changed only files under `tickets/`. All dependencies are done except IMP-143 and IMP-144, which were filed with this plan. Both have Gate A since 2026-12-28 but no Build plan and no code.

- `/app/import` is a placeholder in `frontend/src/v2/shell.tsx` (`placeholder()`, used by the final branch of the route list). The V2 shell, Parser Plugin Store and analysis pages exist and already link to it.
- The import routes, errors, limits and upload rules are in [web-v2-imports.md](../docs/web-v2-imports.md#authenticated-import-control-and-history). The closed request and response shapes are in `src/kurafolio/ingestion/contracts.py`; `ROUTES` lists the nine routes.
- `importableSources()` in `frontend/src/v2/sources-model.ts` already selects what this page may offer.
- The shipped V1 page `frontend/src/components/imports.tsx` marks step 3 current on arrival, asks for timestamps with a UTC offset, "Snapshot kind" and "reference JSON", and its history rows show only a job type and time. Do not repeat these. Its confirmation dialog, and its rule that unsent input survives errors, are worth keeping.

### How an import set behaves

- States: `RECEIVING`, `NORMALIZING`, `RECONCILING`, then `NEEDS_MAPPING`, `CONFLICT` or `READY`; final states are `COMMITTED`, `REJECTED`, `CANCELLED` and `EXPIRED`.
- Every set starts its review in `NEEDS_MAPPING`, including a first import. That preview holds only `source_entity`, `target_candidate` and `diagnostic` rows. Records, conflicts and absent accounts appear only after a complete `Decide` (`review_bundle.py:691-790`).
- Reads do not turn an overdue set into `EXPIRED`; the page must also compare `expires_at` (24 hours after creation).
- A prepare failure in the worker is only logged. The set can stay in `NORMALIZING` or `RECONCILING` until it is cancelled or expires.
- Previews are removed after a final state (`not_found`). Receipts stay.

### What the merged API cannot supply

| Requirement | Merged behaviour | Supplied by |
|---|---|---|
| Each conflict with old and proposed values and allowed choices; AC-04 | A `fact` row has the incoming record only, and `accepted_revision_id` is null for a conflict (`review_bundle.py:753-756`). `ParentDecision` needs a `parent_revision_id` that no response supplies. A changed Bull Bitcoin order keeps its ID and gets a new content hash as revision (`source_builtin.py:188-205`), so it reaches this state (`reconciliation.py:166-181`). | IMP-143 |
| File name in history; AC-07 | `Create`, the raw upload and `SetResult` have no file name, and nothing stores one (`contracts.py`, `web_v2/api.py` upload route). | IMP-144 |
| Counts in history | `SetResult` has none. A receipt has them, one request per row, and its `new_facts` also counts coverage and snapshots. The read limit is 60 per 300 seconds. | IMP-144 |
| Recognising an account imported before | Existing account candidates match only `category` and `role` (`ingestion_schema.py`, `_BASIS_ENTITY_ROWS`). The earlier mapping is not in the preview. Wealthsimple sets both type and label from "Account Type" (`source_formats.py:142-143`), so two accounts of one type look the same. | IMP-143 |

### An ordinary repeat import conflicts

A Bull Bitcoin export has one coverage row per kind, with a fixed ID and a revision made from its content (`source_builtin.py:205-216`). A later export with one more order therefore gets `required_decision: "parent"` on its `crypto_transactions` coverage row, although no order changed. A probe with the public synthetic example file confirmed this, and naming the saved revision as parent resolved it. AC-04 applies to this conflict too, so the page asks one plain question (Decisions needed 6).

## Requirements

### Expected behaviour

- Import Data `/app/import`, three steps: 1 choose an enabled source and file; 2 review; 3 confirm.
- Step 1 lists only sources the user enabled (APP-011C) with each one's format help, and accepts one file up to the server limit.
- Step 2 names any account that earlier imports had and this file lacks, and asks whether to keep it unchanged or mark it closed (owner decision 2026-11-10; a position missing inside a covered account is sold without asking). Step 2 also shows detected accounts, counts of new, duplicate and conflicting records, and each conflict with old and proposed values and the allowed choices. Nothing is booked yet.
- Step 3 confirms the exact preview. On success the user goes to the matching analysis page, which shows "updating" until the new calculation is current.
- A stale or expired preview says why and offers "Upload again"; raw files are not kept, and the page says so.
- History lists past imports with source, file name, date, outcome and counts; a running import can be cancelled.

### Scope

- In scope: the three steps, history, their states, locale keys, tests.
- Out of scope: API sync runs (PLG-102), scheduled imports (IMP-102), changes to the shipped import page (IMP-105, IMP-106).

### Implementation notes

- Reuse `frontend/src/components/data-table.tsx`, `chart.tsx`, `ui/button.tsx`, `lib/format.ts`, `lib/i18n.tsx`, `lib/theme.tsx` and the tokens in `frontend/src/styles.css`. Read [DESIGN.md](../DESIGN.md), [PRODUCT.md](../PRODUCT.md) and [web-frontend.md](../docs/web-frontend.md).
- Browser tests intercept `/api/v2` with Playwright `page.route`, as `frontend/tests/browser/onboarding.spec.ts` does for `/api/v1`.
- Add locale keys in a block named for this ticket to reduce merge conflicts; rebase before the PR.
- Split the page into small components; do not copy `imports.tsx` wholesale.
- Confirmation sends the preview digest and an idempotency token; a retry after an uncertain network result must reuse both.
- Polling must not move focus; announce completion once with `role="status"`.
- The longer draft spec is published as background: [docs/specs/v2-drafts/WL-P0-011.md](../docs/specs/v2-drafts/WL-P0-011.md) (sha256:c1e6032acd9488898f8a71cb0fd8edc2b8867ae4816d33a43bf4c5b9e26b8636). This ticket is written to be sufficient without it.

## Acceptance criteria

- [ ] AC-APP-011D-01: Given a new user with one enabled source, when they upload a valid file and confirm, then they reach the analysis page without creating a portfolio, choosing a snapshot kind or entering a timestamp.
- [ ] AC-APP-011D-02: Given the page is opened with earlier imports in history, then step 1 is current.
- [ ] AC-APP-011D-03: Given a source the user has not enabled, then it is not offered and a link leads to the Parser Plugin Store.
- [ ] AC-APP-011D-04: Given a preview with conflicts, then each shows old and proposed values and confirmation is disabled until every conflict has a decision.
- [ ] AC-APP-011D-05: Given a stale or expired preview at confirmation, then the reason and "Upload again" are shown and nothing is booked.
- [ ] AC-APP-011D-06: Given an uncertain network result on confirmation, then retry reuses the same digest and token and the import is booked once.
- [ ] AC-APP-011D-07: Given two past imports, then their history rows differ in visible text (source, file name, date, outcome).
- [ ] AC-APP-011D-08: Given a wrong format or an oversized file, then the message names the problem and the accepted format.
- [ ] AC-APP-011D-09: Keyboard reachable with visible focus, one `h1` per page, labelled controls, no colour-only meaning; en-CA, zh-TW, zh-CN; light and dark; 375 px and 1024 px.

### Tests

- Browser spec `frontend/tests/browser/v2-import.spec.ts` against mocked import routes, including stale preview and retry.
- Unit tests for step derivation and conflict completeness.

## Draft build plan

**This is not a Build plan yet, so do not build from it.** It was written as if no import page existed. APP-011J now creates the files, `upload`, step 1, confirmation and history, so the planner must rewrite this draft as changes to that page. The section on PR #221 is obsolete because that pull request has merged. The heading is deliberate: the board and the orchestrator look for a section named "Build plan", so this ticket counts as unplanned. It returns to the planning queue when IMP-143, IMP-144 and APP-011J are done. A planner then checks this draft against `main`, fills in the waiting parts and renames the section.

- Based on: `main` at `5ced227` (2026-12-28); the code is the same as at `9c0490c`, where it was read.
- Parts marked (waits for IMP-143) or (waits for IMP-144) need interfaces that are not merged. Their field names are not known yet. Everything else uses merged interfaces and follows the answers in Decisions needed 1 to 6.
- Design: keep the existing identity in [DESIGN.md](../DESIGN.md) and follow [the design workflow](../docs/ui-design-workflow.md). Synthetic data only.

### Files

1. `frontend/src/v2/imports-model.ts` (new): DTO types and the pure functions below. No React.
2. `frontend/src/v2/api.ts` (change): add `upload`. Leave the other exports as they are.
3. `frontend/src/v2/imports.tsx` (new): `ImportPage({ me }: { me: Me })`, the step list, step 1, step 3, polling and mutations.
4. `frontend/src/v2/import-review.tsx` (new): step 2.
5. `frontend/src/v2/import-history.tsx` (new): history and cancel.
6. `frontend/src/v2/imports.css` (new): styles from the tokens in `frontend/src/styles.css`.
7. `frontend/src/v2/shell.tsx` (change): a `/app/import` branch that renders the `h1` as `/app/sources` does, then `<ImportPage key={`${me.user.id}:${me.portfolio.id}`} me={me} />`.
8. `frontend/src/v2/sources.tsx` (change): export the existing `readAll`, `safeLink`, `fill` and `StatusTag` unchanged, so they are not copied.
9. `frontend/src/locales/en-CA.json`, `zh-TW.json`, `zh-CN.json`: one block of `wlP0011d.*` keys at the end of each file, with the same keys in all three.
10. Tests: `frontend/tests/v2-imports.test.ts` and `frontend/tests/browser/v2-import.spec.ts` (new). In `frontend/tests/browser/v2-shell.spec.ts`, only let its fake answer the reads that `/app/import` now makes.
11. Docs: a "V2 Import Data page" section in `docs/web-frontend.md`, and the sentence in `docs/capability-status.md` that calls V2 upload a later stage. Do not claim more than this ticket ships.

### Interfaces

**Routes.** Paths are relative to `/api/v2`. Unsafe methods need the CSRF header that `mutate` sends.

| Call | Body | Answer |
|---|---|---|
| `POST /import-sets` | `{operation_id, members: [{connection_id, installation_id, format_version, declared_bytes}]}`, exactly one member here; also the file name (waits for IMP-144) | 201 `SetResult` |
| `PUT /import-sets/{set}/members/{member}/raw` | the file, `application/octet-stream` | 202 `SetResult` |
| `GET /import-sets?limit=20[&cursor=]` | | `{items: SetResult[], next_cursor}` |
| `GET /import-sets/{set}` | | `SetResult` |
| `GET /import-previews/{preview}?limit=50[&cursor=]` | | `PreviewPage` |
| `PUT /import-sets/{set}/decisions` | `{set_id, decisions}` | 202 `SetResult` |
| `POST /import-previews/{preview}/confirm` | `{operation_id, preview_digest}` | 200 `Receipt` |
| `POST /import-sets/{set}/cancel` | `{operation_id, expected_set_revision}` | 200 `SetResult` |
| `GET /import-receipts/{receipt}` | | `Receipt` |

- `SetResult`: `id, state, revision, created_at, expires_at, members[], preview_id, receipt_id, cleanup_state`. Times are `{tag: "instant", token, zone, fractional_digits}`; format `token` with `formatSourceTime` (`analysis-format.ts:86`).
- (waits for IMP-144) The file name, and the counts of new and duplicate records of a saved import. Both can be missing; never show missing counts as zero.
- `MemberResult`: `id, ordinal, connection_id, installation_id, format_version, state, error_code, cleanup_state`.
- `PreviewPage`: `id, set_id, set_revision, state, preview_digest, expires_at, rows[], next_cursor, can_confirm` and four digests or generations the page does not use. `preview_digest` is null unless the state is `READY`.
- `Receipt`: `id, operation_id, kind, preview_id, new_facts, historical_facts, duplicates, no_change, created_at` and origin fields. `new_facts` includes `historical_facts`.
- Counters and decimals are strings. Never convert an amount or quantity to a JavaScript number; use the helpers in `lib/format.ts` and `analysis-format.ts`.
- Preview rows used, by `type`:
  - `source_entity`: `member_id, entity_kind, local_id, source`. An account `source` has `category, role, label, masked_identifier`; an instrument has `kind, symbol, ticker, mic, currency, source_descriptor`.
  - `target_candidate`: `candidate {member_id, entity_kind, local_id, target {mode, id, version}, body}`. Existing candidates come first, then exactly one with `mode: "proposed"`. The mark on the account used last time: (waits for IMP-143).
  - `mapping`, `authority`, `parent`: the stored decisions, in `mapping`, `authority` and `parent`.
  - `fact`: `collection, local_id, action, accepted_revision_id, record, scope, required_decision`. The saved value and its revision ID on a conflict: (waits for IMP-143).
  - `absent_account`: `account_id, label, last_snapshot_at, position_count, head_count, choice`.
  - `closure_refused`: `closure {account_id, choice}`.
  - `diagnostic`: `diagnostic {code, severity, row_count, duplicate_count}`.
  - Ignore `effect`, `head` and `member`, and any type the page does not know.

**`upload` in `api.ts`.** `upload<T>(path: string, file: Blob): Promise<T>` sends `PUT` through `transport` with `Content-Type: application/octet-stream` and the CSRF token. The browser sets `Content-Length`. It never resends by itself. On `csrf_rejected` it ends the session exactly as `mutate` does; share that code instead of copying it.

**`imports-model.ts`.**

- `MAX_FILE_BYTES = 10_485_760`.
- `fileProblem(file: {name: string; size: number}): "empty" | "large" | "type" | null`. The type check is a case-insensitive `.csv` ending; the server decides whether the content is valid.
- `importStep(set: SetResult | null): 1 | 2 | 3`: 1 without a set, or in `RECEIVING` when no upload is running; 2 for every other state that is not final; 3 when the user has continued from a `READY` review or the set is `COMMITTED`. Pass that choice as a second argument. A final state other than `COMMITTED` gives 1.
- `isExpired(set, now: number): boolean`: state `EXPIRED`, or not final and `expires_at` has passed.
- `pollDelay(attempt: number): number`: 3 s for the first two, 5 s for the next two, then 10 s.
- `recordCounts(rows)`: counts `fact` rows with `collection === "records"` only. New is `append`, `historical`, `correction` and `void`; duplicate is `duplicate` and `mirror`; conflicting is `conflict`.
- `conflicts(rows)`: one entry per question. A snapshot with `required_decision: "authority"` is one entry, and the positions and coverage listed in its `position_local_ids` and `coverage_local_ids` are not repeated, because they inherit it. A conflict with `required_decision: "parent"` is one entry, whether it is a record or a coverage row.
- `conflictsAnswered(conflicts, answers): boolean`.
- `autoMatches(entities, candidates)`: splits the matches into those sent without asking and those to ask about, by the matching rules in step 2.
- `cleanFileName(name: string): string | null`: the rules and the limit wait for IMP-144.
- `buildDecisions(state): Decide`: always `version: 2` with all of `operation_id, expected_set_revision, mappings, new_entities, authorities, parents, closures`. It is a complete replacement, not a patch.
- `destination(roles): string`: all `investment` gives `/app/investments`; all `crypto`, or `crypto` with `funding`, gives `/app/crypto`; anything else gives `/app/total`.
- `importFailure(code): Message`, following the error table below.

**Decide rules.** The server returns `import_invalid` when one is broken.

- One mapping for every `source_entity`. Copy the chosen candidate's `target` unchanged.
- One `new_entities` entry `{kind, id, version, member_id, local_id}` for each proposed target, equal to its mapping; none for an existing target.
- `expected_set_revision` is the `revision` of the last set read. Decide is allowed in `NEEDS_MAPPING`, `CONFLICT` and `READY`.
- An older snapshot is accepted as history only with `{kind: "historical_only", left: {form: "incoming", member_id, collection: "snapshots", local_id}, right: null, evidence_reference: "owner-review"}`.
- To replace a saved value, `parents` has `{member_id, collection, local_id, parent_revision_id, reason}`, with the saved revision ID of that conflict row (waits for IMP-143) and the reason `"owner-review"`.
- `closures` has one `{account_id, choice}` per absent account the user answered. An account with `head_count` above 64 accepts only `keep`.
- At most 128 entries in each list. If a file needs more, show the `import_limit` message and offer cancel.
- After a reload, rebuild the body from the `mapping`, `authority`, `parent` and `absent_account` rows. Those previews hold only the chosen candidate, so offer "Change match" only while the first candidates are still in React state.

### Behaviour

**Page.** One route. The current set is `?set=<uuid>`, so a reload returns to it. Without it, step 1 is current whatever history holds (AC-02). An unknown or foreign ID (`not_found`) clears the parameter and says the import is no longer available. History is a section under the steps.

**Step 1.** Read the catalog and connections with `readAll`. List only `importableSources()`; when a source has several enabled connections, ask which one. Show the formats line "CSV, up to 10 MB", the capability's `format_versions` and the `docs_url` link through `safeLink`. With nothing to offer, use `PageEmpty` with a link to `/app/sources`; otherwise show the same link under the list for sources that are not enabled. If a capability has several `format_versions`, ask which one; with one, use it without asking.

"Upload and review" creates the set, then uploads:

- `installation_id` is the connection's, `declared_bytes` is `file.size`.
- Keep the chosen file and the create body in React state until the server has the file. A retry of create resends the same body.
- After a lost answer, a 5xx or `import_reupload_required` on upload, read the set first. Member `waiting`: nothing was received, so offer to send the file again. `normalizing` or later: go on polling. `reupload_required`: offer to send the same file again. Still `receiving`: keep polling and offer cancel.
- Never upload again without that read.

**Waiting.** Poll the set by `pollDelay` while it is `RECEIVING`, `NORMALIZING` or `RECONCILING`; stop when the page is hidden or unmounted. Do not move focus. Announce the end of the wait once with `role="status"`. After 2 minutes, say it is taking longer than usual and offer cancel. The delays leave room for preview pages inside 60 reads per 300 seconds.

**Step 2.** Read preview pages one after another. On `import_busy` keep the pages already read, wait 30 seconds and continue. On `import_stale`, read the set again and start from the first page. Show nothing as final until the last page has arrived, because absent accounts come last.

1. `NEEDS_MAPPING`: show the detected accounts with label, type and masked number, then settle the matches by these rules (answers 4 and 5):
   - A security or issuer with one existing match takes it; with none, it is added as new. With several, ask.
   - An account with no existing candidate is added as new.
   - An account with a marked candidate has that one selected (waits for IMP-143). The user can change it.
   - An account with existing candidates and no mark is asked about, with nothing selected.
   - Two source accounts cannot take the same existing account. If the rules would do that, ask about both.
   - When nothing needs an answer, send the `Decide` without a click. The review then lists every match the page made ("Matched automatically"), and says plainly which accounts and securities will be added as new. "Change match" reopens the choice. Nothing is booked before step 3.
2. `CONFLICT` or `READY`: show accounts, the three counts, warnings from `diagnostic`, each conflict and each absent account. An absent account offers "Keep unchanged" (selected) and "Mark closed"; say when `head_count` allows only the first.
3. A changed answer sends one `Decide` with all answers ("Apply decisions") and waits again. Show `closure_refused` beside its account.
4. Conflicts by `required_decision`:
   - `authority` on a snapshot: "Add as history only".
   - `parent`: "Saved" and "In this file" side by side, and one choice, "Use the new value". Say that the saved value stays in history. The other way out is "Cancel import". There is no "keep the old value" (answer 1). The saved value's fields: (waits for IMP-143).
   - `parent` on a coverage row: ask once, in plain words, for example "This file covers a longer period than the last import", with the saved and the new period, answered with one click. Never answer it automatically.
   - A `parent` conflict without a saved value: treat it like `unsupported` below.
   - `identity`, `unsupported`, or `authority` on anything else: explain that this file cannot be imported as it is, and offer "Cancel import". There is no decision for these in the API today. IMP-007X, which merges before IMP-143, adds a `competing_streams` preview row for activities that a second connection also reports, and that conflict can be answered in `authorities`. The planner who completes this draft adds that question from the merged code.
5. "Continue" is enabled only when the preview is complete, `can_confirm` is true and no answer is unsent. A disabled button has a visible reason.

A repeated or older holdings file for an account the user closed shows an `unsupported` conflict until IMP-118 lands. The message in step 2 item 4 covers it.

**Step 3.** Summarise the source, file, counts and accounts to close. Confirm in a dialog like the one in `sources.tsx:287-322`.

- Create the body `{operation_id, preview_digest}` once, when the user confirms, and keep it. When `retryable(error)` is true, or the code is `import_commit_uncertain`, show "We could not tell whether this was saved" with "Check again", which resends the same object (AC-06). Disable cancel while the outcome is unknown.
- On success, invalidate every query whose key starts with `["v2", me.user.id, me.portfolio.id, "analysis"]`, plus the history key, then navigate to `destination(roles)`. The analysis page already shows "updating" for cached data that is being fetched again, and its loading state on a first visit. Do not change the analysis pages.
- When `no_change` is true, stay on the page and say that the file held nothing new, with a link to the analysis page.

**Upload again.** For `import_stale`, `import_expired` or `isExpired`, say which happened, that nothing was saved and that the file is not kept. "Upload again" cancels the old set when it is not final, ignores a failed cancel, clears `?set` and returns to step 1 with the same source selected.

**History.** `GET /import-sets?limit=20` with "Show more", in the shared `DataTable`. Columns: source (the catalog name and the connection's `display_label`, or "Source no longer listed"), file name (waits for IMP-144; "Not recorded" when missing), date and time, outcome, and new and duplicate counts (waits for IMP-144; a dash with the text "Not saved" when missing). A set that is not final has "Continue" (sets `?set`) and "Cancel" with a confirmation. Cancel sends the row's `revision`; on `import_stale`, read the set again and show its new state. Cancelling a set that was already committed returns it as `COMMITTED`: say it was already imported. Query key: `["v2", userId, portfolioId, "imports"]`.

**Errors.** Never show a raw code.

| Code | Message and action |
|---|---|
| `import_invalid`, `import_evidence_unsupported` on a member | This source could not read the file. Name the source and "CSV"; choose another file |
| `import_limit`, or a file over the limit | Over 10 MB, or more records than one import allows; choose a smaller export |
| `import_limit` on create | Too many unfinished imports; cancel one in history |
| `import_busy`, `rate_limited`, `authentication_busy` | Too many requests; wait and retry |
| `import_mapping_required`, `import_conflict` | Something still needs an answer; back to step 2 |
| `import_stale`, `import_expired` | As in "Upload again" |
| `source_unavailable`, `source_repreview_required` | The source was turned off or changed; link to `/app/sources` |
| `import_runner_unavailable`, `instance_not_ready`, `source_catalog_unavailable` | Imports are not available on this server now; retry |
| `import_operation_conflict` | Reload the import and try again |
| anything else | General failure; retry only when `retryable(error)` |

A server without the ingestion profile answers 404 to the list. Say that imports are not available on this server.

### Tests

Name the acceptance ID in each test. The browser spec uses a stateful fake of the routes above, as `v2-sources.spec.ts` does; every value is synthetic.

| AC | Case | Expected |
|---|---|---|
| 01 | One enabled source; valid CSV; one new investment account with 3 positions; confirm | `Create` has one member; Decide has a proposed account and its `new_entities` entry; the URL becomes `/app/investments`; no field for snapshot kind, timestamp or portfolio exists |
| 02 | Open `/app/import` with 2 committed sets | Step 1 has `aria-current="step"`; both rows are listed |
| 03 | Two installed sources, one enabled with an enabled connection | Only that one is offered; the link goes to `/app/sources`. With none enabled, the empty state has the same link |
| 04 | A preview with 1 older snapshot (2 positions) and 1 changed order | 2 questions, not 4; saved and proposed values visible (waits for IMP-143); Continue disabled after one answer and enabled only after both are applied and `can_confirm` is true |
| 05 | Confirm returns 409 `import_stale`; separately 409 `import_expired` | A different reason for each, "Upload again", no navigation, no second confirm request |
| 06 | The fake books the import, then drops the first answer; user presses "Check again" | 2 confirm requests with identical bodies; the fake booked 1 import; the user reaches the analysis page |
| 07 | Two committed sets from different sources, files and dates | The visible text of the rows differs in source, file name (waits for IMP-144) and date; each shows its outcome |
| 08 | A `.pdf`; a file of 10,485,761 bytes; a CSV the server rejects with member `import_invalid` | No request for the first two; each message names its problem and CSV; a file of 10,485,760 bytes is accepted |
| 09 | The three locales, light and dark, 375 px and 1024 px, steps 1 to 3 | No axe violations; one `h1`; the whole flow works by keyboard; no horizontal page scroll; polling does not move focus |

Also cover:

- Unit: `importStep` for every state, `recordCounts` (coverage and snapshots not counted), `conflicts` with inherited children, `conflictsAnswered`, `autoMatches` for each matching rule, `buildDecisions` with a mix of existing and proposed targets, `destination` for each role mix, `isExpired` at the exact second and `pollDelay`.
- Browser: a file whose matches are all clear sends one `Decide` by itself and lists the matches; two accounts of one type have the marked one selected (waits for IMP-143) and ask when none is marked; a coverage-only conflict is one question, and nothing is sent before the user answers it.
- Browser: "Mark closed" is sent in `closures`; `import_busy` while reading preview pages continues without losing pages; a lost upload answer is followed by a set read and no second upload; reload with `?set` returns to the review; cancel of a running import.

### Working beside PR #221 (APP-011F)

That unmerged branch also changes `api.ts`, `shell.tsx`, `v2-shell.spec.ts` and the three locale files. This plan uses none of its interfaces. Keep edits to those files additive. If #221 merges first, bring it in with `git merge origin/main`, never a rebase. Keep its `ShellLayout` and its 401 rule, and add only the import branch and `upload`.

The Implementation notes say "rebase before the PR". The merge rule in [tickets/README.md](README.md#rules-that-keep-the-board-consistent) governs that phrase: read it as "bring in the newest `main` before the PR". The gated text itself is unchanged.

### Do not touch

Python code, SQL, contracts, the V1 import page, the analysis pages, `importableSources()` and the gated sections of this ticket. Do not store set contents, file names or financial data in `localStorage` or `sessionStorage`.

### Stop and ask if

- Any part of this plan is still marked as waiting, or the backend it relies on is not on `main`.
- A route, field or error on `main` differs from this plan.
- A conflict appears that none of the rules in step 2 covers.
- Meeting a criterion would need a backend change or a change to a gated section.

## Plan

Each build step fits one session.

- [ ] 0. Before any build: APP-011J, IMP-143 and then IMP-144 merge (the owner's order is OPS-107, IMP-007X, MKT-009C, IMP-143, IMP-144), and a planner completes the draft and renames it "Build plan".
- [ ] 1. `imports-model.ts` with its unit tests, `upload`, the route in `shell.tsx` and the first locale keys.
- [ ] 2. Step 1, waiting and re-upload, with browser cases 01 (up to the review), 03 and 08.
- [ ] 3. Step 2: accounts, counts, conflicts and absent accounts, with case 04.
- [ ] 4. Step 3, "Upload again" and navigation, with cases 01, 05 and 06.
- [ ] 5. History and cancel, with cases 02 and 07.
- [ ] 6. Locales, accessibility and layout (case 09), docs, and synthetic screenshots at 375 px and 1024 px for the pull request. No README image shows this page, so none needs a refresh.

## Decisions needed

None open. On 2026-12-28 the owner answered item 6. Items 1 to 5 were answered earlier: on 2026-12-27, in the orchestrator session, the owner answered all of them with "go rec", which takes the recommended option of each. The same answer added the two backend tickets to `depends_on`:

- **A is [IMP-143](IMP-143.md):** the saved value and its revision ID on a conflict, and the mark on the account used last time.
- **B is [IMP-144](IMP-144.md):** the file name and the record counts.

1. **How should the page handle a record that changed since the last import?** **Answered: (a), owner "go rec", 2026-12-27. IMP-143 supplies the saved value and its revision ID; the user takes the new value or cancels.** AC-04 asks for old and proposed values, and the API gives only the proposed one and no way to accept it.
   - (a) Recommended: ticket A adds the accepted record and its revision ID to the conflict row. The user can use the new value, which keeps the old revision in history, or cancel the import. This meets AC-04 and delays this page.
   - (b) As (a), and also "keep the old value" for a single record. This needs a new kind of decision in the contract and the database, so it is larger.
   - (c) Ship first with the proposed value and cancel only. A Bull Bitcoin export with one changed order then cannot be imported. AC-04 must be changed and approved again.
2. **Where does the file name in history come from?** **Answered: (a), owner "go rec", 2026-12-27. IMP-144 stores a cleaned name that only its owner can see. The owner was told that this needs a migration and stores private data, because a name can contain an account number.** Nothing stores it.
   - (a) Recommended: ticket B stores the name with the import, limited in length and cleaned of control characters, visible only to its owner. A name can contain an account number, so it becomes stored private data. It needs a migration.
   - (b) Leave it out and tell rows apart by source, connection, date and time, outcome and counts. No backend work or new private data; the Requirements and AC-07 must be changed and approved again.
3. **Where do history counts come from?** **Answered: (a), owner "go rec", 2026-12-27. IMP-144 adds new and duplicate counts to `SetResult`.**
   - (a) Recommended: ticket B adds counts of new and duplicate records to `SetResult`. They then match the review step, and history needs one request.
   - (b) Read one receipt per committed row. No backend work, but 20 rows use a third of the read limit, and "new" also counts coverage and snapshots, so it is higher than in the review.
4. **How does the page recognise an account it has imported before?** **Answered: (a), owner "go rec", 2026-12-27. IMP-143 marks the candidate, and the page selects it.** With two accounts of the same type, the preview offers both and does not say which was used last time. A wrong choice puts holdings in the wrong account; choosing "new" creates a duplicate.
   - (a) Recommended: ticket A marks the candidate used by the last accepted import of the same connection and source account. The page selects it and the user can change it.
   - (b) Ask on every import, showing the masked number of the file's account. No backend work, but the existing accounts carry no number to compare with.
5. **May the page send unambiguous matches without asking?** **Answered: (a), owner "go rec", 2026-12-27. The owner was told that this relaxes the merged IMP-007 rule "The owner explicitly chooses existing entities or proposes new entities". The relaxation covers only the matches listed in (a); the server still never chooses.** The merged rule says the owner chooses explicitly ([IMP-007 spec](../docs/specs/imp-007-r7/spec.md)), but a first holdings file can hold dozens of securities.
   - (a) Recommended: the page sends a match by itself only for a security or issuer with one existing match or none, and for an account when no existing account is offered. It lists what it matched, and nothing is booked before confirmation. It always asks about an account that has an existing candidate, unless answer 4 (a) marks one.
   - (b) Ask about every item. This follows the rule literally and makes a first import long.
6. **How should the page treat a Bull Bitcoin file that only covers a longer period?** **Answered: (a), owner "go rec", 2026-12-28. The page asks one plain question; AC-04 stays as approved.** Found on 2026-12-28. Every later Bull Bitcoin export with a new order gets a conflict on its coverage row, although no saved order changed. The user would see it on almost every repeat import.
   - (a) Recommended: show it as one question in plain words, with the saved and the new period, answered with one click. This follows AC-04 as approved, at the cost of an extra click on most Bull Bitcoin imports.
   - (b) Answer it automatically when only the period or basis of the coverage changed, and list it as a notice. Smoother, but AC-04 says each conflict needs a decision, so its text must be changed and approved again.

## Handoff

- State: Gate A is recorded. A draft of the Build plan is written from `main` at `5ced227`; it is not complete and not buildable. Answers 1 to 6 are in it. Not started.
- Next step: APP-011J, IMP-143 and then IMP-144 are built and merged. After that, a planner completes the draft and renames it "Build plan".
- Verify: `npm --prefix frontend run build`; `npm --prefix frontend test`; `npm --prefix frontend run check:source`; `npm --prefix frontend run format:check`; `npm --prefix frontend run test:e2e`
- Gotchas: The browser suite needs local port binding and a headless browser; set `KURAFOLIO_E2E_PORT` to the claim's `port_base`. If your sandbox has neither (see ENG-102), say so here and leave browser criteria unchecked.
- Open questions: none.

## Log

- 2026-11-05 planner: created in the initial backlog plan.
- 2026-11-10 planner: described the target flow per step, added criteria drawn from defects observed in the shipped import page; scope unchanged.
- 2026-11-10 planner: destination name updated to "Parser Plugin Store".
- 2026-11-10 planner: added the absent-account question to the review step by owner decision.
- 2026-11-10 planner: owner approved Gate A for the V2 MVP scope of this ticket on 2026-11-10 and released it (status ready).
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved "Expected behaviour", "Scope" and "Implementation notes" from Context into Requirements and numbered the acceptance criteria AC-APP-011D-01 to 09. Spec hash sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5.
- 2026-11-20 claude-code/opus-5.5: added IMP-007U to depends_on in plan PR #87, because the upload route moved out of IMP-007E into IMP-007U. The owner confirmed the change on 2026-11-20 (Q17). Question: "Three approved tickets still list only IMP-007E/IMP-007F, but upload moved to IMP-007U and activation to IMP-007S. Proposed depends_on changes: APP-011D (import UI) adds IMP-007U; OPS-021 (one-command deploy) adds IMP-007S and IMP-007U; IMP-007G (end-to-end acceptance) adds IMP-007U, IMP-007S and the prepare ticket (IMP-007P, or IMP-007V if split). Confirm?" Owner chose: "Confirm all (Recommended)": "Recorded with your confirmation in each ticket's Log, in the IMP-007E plan PR (#87)." Goal, Requirements and Acceptance criteria are unchanged; the spec hash still matches `spec_approved`.
- 2026-11-21 claude-code/opus-5.5: added IMP-007T to depends_on, because step 2 of the import page asks "keep, or mark closed?" for an absent account and IMP-007T adds that question and stores the answer. Plan PR #95. The owner confirmed the change on 2026-11-21 (Q27). Question: "APP-011D's approved import page already promises the 'keep or mark closed' question in step 2, but it doesn't depend on IMP-007T, which adds that question. Add IMP-007T to APP-011D's depends_on?" The owner chose "Add the dependency (Recommended)". Gated sections, `gate_approval` and `spec_approved` are unchanged (sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5).
- 2026-12-15 opencode/opus-5.5: added IMP-117 to depends_on on planning branch `plan/file-prepare-latency` (PR #183). IMP-117 makes a holdings file prepare and confirm within the ingestion time limits. Without it, confirming a 16-snapshot set has hit the 5-second gateway limit, and prepare fails after about seven accepted imports into one portfolio, so this page's import flow would fail in ordinary use. The owner confirmed on 2026-12-15 in the orchestrator session: to IMP-117 Decisions needed item 2 ("raise to P0 and add IMP-117 to APP-011D's `depends_on`") the owner answered "go rec". Goal, Requirements and Acceptance criteria are unchanged; the spec hash still matches `spec_approved` (sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5).
- 2026-12-24 opencode/opus-5.6: added IMP-119 to depends_on on planning branch `plan/imp-119-decisions-body-limit`. IMP-119 lets the decisions route accept a request as large as the contract allows. Without it, the 77 mappings of the approved AC-IMP-117-01 set (about 19,400 bytes) exceed the 16,384-byte limit, so this page could not submit them. The owner confirmed on 2026-12-24 in the orchestrator session: to IMP-119 Decisions needed item 3 ("P0, and add IMP-119 to APP-011D's `depends_on`") the owner answered "go rec". Also corrected the dependency statements in Context and Handoff. Goal, Requirements and Acceptance criteria are unchanged; the spec hash still matches `spec_approved` (sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5).
- 2026-12-24 opencode/opus-5.6: plan pull request opened: https://github.com/gh-slee/kurafolio/pull/233 (branch `plan/imp-119-decisions-body-limit`, pushed at `ddc0f23` by the orchestrator after the owner approved publication with "approve"). It carries the IMP-119 dependency. `spec` still MATCHES sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5.
- 2026-12-27 opencode/opus-5.6: wrote the Build plan from `main` at `9c0490c` on planning branch `plan/app-011d`, refreshed Context and Handoff, and recorded five owner questions. The merged import API does not supply the old value of a conflict, a file name, history counts or the account match of an earlier import, so the build waits on the answers. Gated sections, `gate_approval`, `spec_approved` and `depends_on` are unchanged.
- 2026-12-28 opencode/opus-5.6: recorded the owner's answers to Decisions needed 1 to 5. The owner answered "go rec" on 2026-12-27 in the orchestrator session, which chose option (a) of each. Filed IMP-143 (review values) and IMP-144 (history fields) and added both to `depends_on`, which the same answer confirmed. Neither has Gate A. Added Decisions needed 6 after a synthetic probe showed that a repeat Bull Bitcoin import conflicts on its coverage row. Renamed the section to "Draft build plan", because `next --plan` and the orchestrator treat any text under "Build plan" as a finished plan. Corrected the advice for PR #221 to a merge instead of a rebase. Gated sections, `gate_approval` and `spec_approved` are unchanged (sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5).
- 2026-12-28 opencode/opus-5.6: merged `origin/main` at `5ced227`, which changed only ticket files, and rechecked the order of the backend tickets. IMP-143 now waits for OPS-107 and IMP-007X. Noted that IMP-007X adds a preview row and a conflict this page must ask about. Gated sections, `gate_approval`, `spec_approved` and `depends_on` are unchanged.
- 2026-12-28 opencode/opus-5.6: recorded the owner's answer to Decisions needed 6. In the orchestrator session the orchestrator listed the open questions of this ticket, IMP-143 and IMP-144 and said that "go rec" means option (a) for each; the owner replied "go rec". Updated the draft plan to match. The owner also gave Gate A for IMP-143 and IMP-144, recorded in those tickets. The draft still waits for their merged interfaces. Gated sections, `gate_approval`, `spec_approved` and `depends_on` are unchanged.
- 2026-12-28 opencode/opus-5.6: planning pull request opened: https://github.com/gh-slee/kurafolio/pull/244
- 2026-12-31 opencode/opus-5.6: the owner chose to build a smaller import page first, filed as APP-011J. Added APP-011J to `depends_on` on branch `plan/app-011d-slim`. Goal, Requirements, Acceptance criteria, `gate_approval` and `spec_approved` are unchanged (sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5).
- 2026-12-31 opencode/opus-5.6: the owner confirmed the new dependency on APP-011J (option (a) of APP-011J Decisions needed 3) in the orchestrator session, answering "approve but this session is for planning and orchestrating v2 progress only" to a request that listed it. Gated sections, `gate_approval` and `spec_approved` are unchanged.
- 2026-12-31 opencode/opus-5.6: planning pull request opened: https://github.com/gh-slee/kurafolio/pull/262
- 2026-12-31 opencode/opus-5.6: added ANL-112 to `depends_on` on branch `plan/anl-112`, because this page offers "Mark closed" and Total must leave a closed account out first. The owner confirmed it in the orchestrator session (ANL-112 Decisions needed 3) with "approve ANL-112, all as recommended". Gated sections, `gate_approval` and `spec_approved` are unchanged (sha256:0c597433e5a0769ec0d413329823746c94b9dc551ad54ea12123b036506476c5).
