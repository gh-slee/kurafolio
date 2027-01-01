---
id: APP-011J
title: Add a first V2 Import Data page for files that only add new data
priority: P0
status: done
type: feature
parent: APP-011
depends_on: [APP-011A, APP-011C, IMP-007E, IMP-007U, IMP-007T, IMP-117, IMP-119]
resources: [frontend-imports-ui, frontend-shell, frontend-i18n]
risk: medium
size: M
agent_tier: standard
gate: owner
gate_approval: "owner 2026-12-31, \"approve but this session is for planning and orchestrating v2 progress only\", in the orchestrator session, to Gate A on the full Goal, Requirements and Acceptance criteria of APP-011J at sha256:d9f420be77459b0614c3d01f73169bd6de17470c2ff074a32542af7d6ec47176"
review: independent
branch: ticket/app-011j-add-a-first-v2-import-data-page-for-file
pr: https://github.com/gh-slee/kurafolio/pull/265
spec:
spec_approved: sha256:d9f420be77459b0614c3d01f73169bd6de17470c2ff074a32542af7d6ec47176
updated: 2026-12-31
---

# APP-011J: Add a first V2 Import Data page for files that only add new data

## Goal

Give the owner a working import page in the new application now, as a trial version. A user picks an enabled source, uploads a file, reviews what it adds, confirms, and lands on their analysis. A file that would change something already saved is refused with a plain explanation, and nothing from it is saved. [APP-011D](APP-011D.md) later adds the answers for those files.

## Context

### Why this ticket exists

On 2026-12-31 the owner decided, in the orchestrator session, to build this smaller page without waiting for IMP-143 and IMP-144. The owner approved the text below (Gate A) the same day.

- APP-011D keeps its approved text, its two backend dependencies and the rest of the work: replacing saved values, "keep or mark closed", older files, remembered accounts, file names and counts in history.
- The old application stays the record of truth until IMP-109 (finishing a restore) and ANL-112 (closed accounts left out of the calculation) are done.
- This page is a trial version, so a new finding stops it only if it can cause wrong money, lost data or leaked data.

### What the merged API supports

Checked on `main` at `ee23423` (2026-12-31) with synthetic files and the shipped parsers. The probe used the real gateway, worker prepare step and HTTP confirm on a disposable PostgreSQL. It placed the file content directly, so the upload, launcher and handoff were not part of it.

| Case | Wealthsimple holdings | Bull Bitcoin orders |
|---|---|---|
| First import | `READY`, confirmed, 11 new facts | `READY`, confirmed, 6 new facts |
| Exact same file again | `READY`, `no_change: true`, 11 duplicates | `READY`, `no_change: true` |
| Newer file, nothing else changed | `READY`, confirmed, 10 new facts and 1 duplicate | not applicable |
| Newer file with an account more or fewer | `CONFLICT`, `parent` on the membership row | not applicable |
| Newer file with one more order | not applicable | `CONFLICT`, `parent` on one coverage row |
| Older file | `CONFLICT`, `authority` on the snapshot | not probed |

- The membership and coverage revisions are made from the file content (`src/kurafolio/source_builtin.py:104-105` and `:206-214`), so any change to the account list or the orders changes them. The review then requires a parent (`src/kurafolio/ingestion/review_bundle.py:361-373`), and no response supplies the ID to send.
- In practice a user can import Wealthsimple every month while the same accounts are in the file, and Bull Bitcoin once. Every later Bull Bitcoin export with a new order is refused until IMP-143 and APP-011D are done.

### A wrong account match is not detected

An existing account candidate matches on type and role only (`_BASIS_ENTITY_ROWS` in `src/kurafolio/persistence/ingestion_schema.py`), and a saved account has no number to compare with. In a probe with two accounts of the same type, swapping the two matches in a newer file gave `READY` and was confirmed without a warning, which puts holdings in the wrong account. IMP-143 marks the account used last time. Until then this page must not ask a question the user cannot answer, so it refuses such a file.

### Existing code

- `/app/import` is a placeholder in `frontend/src/v2/shell.tsx` (`placeholder()`, the last branch of the route list). Other pages already link to it.
- `importableSources()` and `retryable()` in `frontend/src/v2/sources-model.ts` were written for this page to use.
- Routes, errors and limits: [web-v2-imports.md](../docs/web-v2-imports.md#authenticated-import-control-and-history). Closed shapes: `src/kurafolio/ingestion/contracts.py`, profile `live`.

## Requirements

### Expected behaviour

- Import Data `/app/import` has three steps: 1 choose an enabled source and file; 2 review; 3 confirm. It says that it is a trial version, that it cannot yet handle a file that changes saved data, and that the existing application stays the main record.
- Step 1 offers only sources the user enabled, shows each one's format, and accepts one CSV file up to 10 MB.
- Step 2 first shows the accounts and securities found in the file and which of them will be added as new. A security with exactly one saved match uses it; an account or security with no saved match is added as new.
- When exactly one saved account could match an account in the file, the page asks whether it is the same account. No answer is preselected.
- When the page cannot tell which saved account or security is meant, because several match or because two entries of the file match the same one, it does not ask. It says that this file cannot be handled yet.
- Step 2 then lists every new entry with its account, quantity, value and date, and says how many entries were already saved. Unknown values are shown as unknown, not as zero.
- A file that would change, replace, close or contradict anything already saved, or that lacks an account saved earlier, is refused: the page says it cannot be handled yet, what kinds of data are affected, that nothing was saved, and what to do next. There is no way to confirm it.
- Anything in the review that the page does not know is treated as "cannot be handled yet". The page never hides it.
- Step 3 confirms exactly the review that was shown. On success the user goes to the matching analysis page, which reads the new data. When the file held nothing new, the page says so.
- A stale or expired review says why and offers "Upload again". Files are not kept, and the page says so.
- Every failure has a plain message with one next step, including an import with more than 128 accounts, securities and issuers, a busy server and too many unfinished imports.
- History lists past imports with source, date and time, and outcome. A running import can be cancelled.

### Rules

- Nothing is saved before the user confirms.
- Amounts and quantities stay decimal strings; JavaScript numbers are never used for them.
- No file content, file name or financial data goes into browser storage or the address.
- A repeated confirmation after a lost answer uses the same request, so the import is saved once.

### Scope

- In scope: the page, its three steps, history, texts in en-CA, zh-TW and zh-CN, tests and documentation. Only the frontend changes.
- Out of scope: everything listed for APP-011D in Context, the 128 limit itself (IMP-142), the V1 import page, the analysis pages and any backend change.

## Acceptance criteria

All data is synthetic.

- [ ] AC-APP-011J-01: Given a new user with one enabled source, when they upload a valid file and confirm, then they reach the analysis page for that kind of account without creating a portfolio, choosing a snapshot kind or entering a timestamp.
- [ ] AC-APP-011J-02: Given a file with only new data, then before confirmation the review names every account and security to be added and lists every new entry with account, quantity, value and date; an unknown value is not shown as zero.
- [ ] AC-APP-011J-03: Given a file that was already imported, then the review says that nothing is new, and confirming it reports that nothing changed.
- [ ] AC-APP-011J-04: Given a newer holdings file with the same accounts and one possible saved match for each, then the page asks about each account with nothing preselected, sends nothing until all are answered, and after confirmation opens the analysis page.
- [ ] AC-APP-011J-05: Given an account or security with several saved matches, or two entries of the file with the same saved match, then the page says the file cannot be handled yet, offers no choice and sends no decisions.
- [ ] AC-APP-011J-06: Given a review with a conflict of any kind, a missing account, or a row or action the page does not know, then the page says the file cannot be handled yet, names the affected kinds of data and the next step, says that nothing was saved, and offers no confirmation.
- [ ] AC-APP-011J-07: Given a stale or expired review at confirmation, then the reason and "Upload again" are shown and nothing is saved.
- [ ] AC-APP-011J-08: Given a lost answer to the confirmation, then the retry sends an identical request and the import is saved once.
- [ ] AC-APP-011J-09: Given a wrong file type, an empty file or a file over 10 MB, then nothing is sent; given a file the source cannot read, more than 128 accounts, securities and issuers, a busy server or too many unfinished imports, then the message names the problem and one next step.
- [ ] AC-APP-011J-10: Given earlier imports, then step 1 is current when the page opens, history rows show source, date and time and outcome, and an unfinished import can be cancelled.
- [ ] AC-APP-011J-11: Given a source the user has not enabled, then it is not offered and a link leads to the Parser Plugin Store.
- [ ] AC-APP-011J-12: The trial notice is visible in all three steps. The page is usable by keyboard with visible focus, has one `h1`, labelled controls and no colour-only meaning, in en-CA, zh-TW and zh-CN, light and dark, at 375 px and 1024 px.

## Build plan

- Based on: `main` at `ee23423` (2026-12-31).
- Design: keep the identity in [DESIGN.md](../DESIGN.md), follow [the design workflow](../docs/ui-design-workflow.md), and read [PRODUCT.md](../PRODUCT.md) and [web-frontend.md](../docs/web-frontend.md). Synthetic data only.

### Files

1. `frontend/src/v2/imports-model.ts` (new): types and the pure functions below. No React.
2. `frontend/src/v2/api.ts`: add `upload`; other exports stay as they are.
3. `frontend/src/v2/imports.tsx` (new): `ImportPage({ me }: { me: Me })` with the notice, the step list, step 1, waiting, step 3 and the mutations.
4. `frontend/src/v2/import-review.tsx` (new): step 2 (matching, review, refusal).
5. `frontend/src/v2/import-history.tsx` (new): history and cancel.
6. `frontend/src/v2/imports.css` (new): styles from the tokens in `frontend/src/styles.css`.
7. `frontend/src/v2/shell.tsx`: a `/app/import` branch that renders `<h1 tabIndex={-1}>{t(page.label)}</h1>` as `/app/sources` does, then ``<ImportPage key={`${me.user.id}:${me.portfolio.id}`} me={me} />``. Keep `placeholder()`, which other routes still use.
8. `frontend/src/v2/sources.tsx`: export `readAll`, `safeLink`, `fill` and `StatusTag` unchanged.
9. `frontend/src/locales/en-CA.json`, `zh-TW.json`, `zh-CN.json`: one block of `app011j.*` keys at the end, the same keys in each.
10. Tests: `frontend/tests/v2-imports.test.ts` and `frontend/tests/browser/v2-import.spec.ts` (new). `v2-shell.spec.ts` and `v2-settings.spec.ts` open `/app/import`; only extend their fakes to answer `/sources`, `/source-connections` and `/import-sets` with empty lists.
11. Docs: a "V2 Import Data page" section in `docs/web-frontend.md`, the V2 upload sentences in `docs/capability-status.md`, and the sentence about the Import Data page in `docs/web-v2-deploy.md`. State the limits of the trial version, including the Bull Bitcoin one.

### Interfaces

Paths are relative to `/api/v2`.

| Call | Body | Answer |
|---|---|---|
| `POST /import-sets` | `{operation_id, members: [{connection_id, installation_id, format_version, declared_bytes}]}`, one member | 201 `SetResult` |
| `PUT /import-sets/{set}/members/{member}/raw` | the file | 202 `SetResult` |
| `GET /import-sets?limit=20[&cursor=]` | | `{items: SetResult[], next_cursor}` |
| `GET /import-sets/{set}` | | `SetResult` |
| `GET /import-previews/{preview}?limit=50[&cursor=]` | | `PreviewPage` |
| `PUT /import-sets/{set}/decisions` | `{set_id, decisions}` | 202 `SetResult` |
| `POST /import-previews/{preview}/confirm` | `{operation_id, preview_digest}` | 200 `Receipt` |
| `POST /import-sets/{set}/cancel` | `{operation_id, expected_set_revision}` | 200 `SetResult` |

- `SetResult`: `id, state, revision, created_at, expires_at, members[], preview_id, receipt_id, cleanup_state`. Times are `{tag: "instant", token, zone, fractional_digits}`. Format a `token` with `formatSourceTime(token, locale, zone)` from `analysis-format.ts`; the zone comes from `usePreferences`, with `"UTC"` as the fallback.
- States: `RECEIVING, NORMALIZING, RECONCILING, NEEDS_MAPPING, CONFLICT, READY`, then the final `COMMITTED, REJECTED, CANCELLED, EXPIRED`.
- `MemberResult`: `id, ordinal, connection_id, installation_id, format_version, state, error_code, cleanup_state`. States: `waiting, receiving, normalizing, admitted, reupload_required, rejected, cancelled, expired, committed`.
- `PreviewPage`: `id, set_id, set_revision, state, preview_digest, expires_at, rows[], next_cursor, can_confirm` and digests and generations that this page ignores. `preview_digest` is null unless the state is `READY`.
- `Receipt`: the page uses `id` and `no_change`.
- Counters and decimals are strings.
- Preview rows used, by `type`:
  - `source_entity`: `member_id, entity_kind ("account" | "instrument" | "issuer"), local_id, source`. An account `source` has `category, role ("investment" | "crypto" | "funding"), label, masked_identifier`; an instrument has `kind, symbol, ticker, mic, currency`; an issuer has `label`.
  - `target_candidate`: `candidate {member_id, entity_kind, local_id, target {mode: "existing" | "proposed", id, version}, body}`. In `NEEDS_MAPPING` an entity has zero or more existing candidates and exactly one proposed. In later states only the chosen one is listed.
  - `mapping`: `mapping {member_id, entity_kind, local_id, target}`.
  - `fact`: `member_id, collection ("records" | "coverage" | "snapshots" | "membership"), local_id, action, record, scope, required_decision`. `record` is set only for `records`.
  - `diagnostic`: `diagnostic {code, severity, row_count, duplicate_count}`.
- `record` is one of two shapes, by `record_type`:
  - `position`: `source_account_local_id, asset_local_id, name, quantity, market_value {amount, currency} | null, as_of {token}`.
  - `activity`: `source_account_local_id, event_time {token}, kind, source_type, status, legs: [{account_local_id, asset_local_id, quantity, role}], cash_flow: {cash_amount {amount, currency}, direction, ...} | null`. A deposit, withdrawal or other cash movement has empty `legs` and carries its amount only in `cash_flow` (`src/kurafolio/ingestion/codec.py:430-445`); every other activity has legs and a null `cash_flow`.

**`upload` in `api.ts`.** `upload<T>(path: string, file: Blob): Promise<T>` sends `PUT` through `transport` with `Content-Type: application/octet-stream` and the CSRF token. It never resends. On `csrf_rejected` it ends the session as `mutate` does for a signed-in user; move those two lines into a shared helper.

**`imports-model.ts`.**

- `MAX_FILE_BYTES = 10_485_760`, `MAX_MAPPINGS = 128`.
- `fileProblem(file: {name: string; size: number}): "empty" | "large" | "type" | null`. The type check is a case-insensitive `.csv` ending.
- `isFinal(state): boolean` and `isExpired(set, now: number): boolean`. The second is true for state `EXPIRED`, or when the set is not final and `now >= expires_at`. Reads do not change an overdue set to `EXPIRED`.
- `importStep(set: SetResult | null, confirming: boolean): 1 | 2 | 3`: 1 without a set or for `REJECTED`, `CANCELLED` and `EXPIRED`; 3 for `COMMITTED`, or for `READY` when `confirming`; otherwise 2.
- `pollDelay(attempt: number): number`: 3,000 ms for attempts 0 and 1, 5,000 for 2 and 3, then 10,000.
- `matchPlan(rows)` returns `{kind: "tooMany", count}`, `{kind: "ambiguous", entities}` or `{kind: "ask", questions, automatic}`, checked in that order:
  1. More than `MAX_MAPPINGS` `source_entity` rows: `tooMany`.
  2. An entity with two or more existing candidates, or an existing target offered to two or more entities of the file: `ambiguous`, listing those entities.
  3. Otherwise each account with one existing candidate is a question. Every other entity is automatic: its one existing candidate, or the proposed one when there is none.
- `buildDecisions(set, plan, answers, operationId): Decide`: `{set_id, decisions: {version: 2, operation_id, expected_set_revision: set.revision, mappings, new_entities, authorities: [], parents: [], closures: []}}`.
  - One mapping `{member_id, entity_kind, local_id, target}` per `source_entity`, with the candidate's `target` copied unchanged.
  - One `new_entities` entry `{kind, id, version, member_id, local_id}` per proposed target, with the same ID and version as its mapping.
- `reviewResult(page, rows): Review`, the only place that decides whether a file may be confirmed. `supported` is true only when all of these hold; otherwise it returns the refusal reasons.
  - `page.state === "READY"`, `page.can_confirm`, `page.preview_digest !== null` and all pages were read.
  - Every row `type` is one of `source_entity, target_candidate, mapping, fact, effect, head, member, diagnostic`.
  - Every `fact` has `required_decision === null` and `action` is `append` or `duplicate`.
  - Every `append` in `records` is a `position` or `activity` whose account and assets are found in the `source_entity` rows, and every such `activity` has at least one leg or a `cash_flow`.
- `refusalReasons(rows)`: a list without repeats, in this order: `missingAccount` (an `absent_account` row; use its `label`), `older` (`authority` on a snapshot), `accountList` (`parent` on `membership`), `orders` (`parent` on `coverage`), `changed` (any other fact that is not `append` or `duplicate`, or that has a `required_decision`), `otherSource` (`competing_streams`), `unknown` (anything else that failed the check above). It also returns the number of affected facts per collection.
- `newEntries(rows)`: one entry for each `append` in `records`: `{id, account, what, direction, quantity, value, at, status}`, with `direction` null except for a cash movement.
  - Position: `what` is `name`, `quantity` is the unchanged string, `value` is `market_value` or null, `at` is `as_of.token`, `status` is null.
  - Activity: `what` is `kind`, `quantity` joins the legs as `<quantity> <asset>`, or is `<amount> <currency>` from `cash_flow.cash_amount` when there are no legs, `value` is null, `at` is `event_time.token`, `status` is `status`. A cash movement also returns `direction`, which the page shows in words next to `what`, for example "Funding, money in"; the amount itself is always positive. The asset name is `symbol`, else `ticker`, else `currency`.
- `counts(rows)`: `{records, supporting, saved}`: `append` facts in `records`, `append` facts in the other collections, and all `duplicate` facts.
- `destination(roles): string`: only `investment` gives `/app/investments`; only `crypto` or `funding` gives `/app/crypto`; anything else, or no role, gives `/app/total`.
- `importFailure(code: string, at: "create" | "upload" | "member" | "review" | "confirm"): {message: Message; action: "file" | "restart" | "history" | "sources" | "wait" | "retry"}`, following the error table.

### Behaviour

**Page.** The current set is `?set=<uuid>`; without it, step 1 is current. An unknown ID (`not_found`) clears the parameter and says that the import is no longer available. The trial notice is static text above the steps, and history is a section below them. Step list: an `ol` with `aria-current="step"`.

**Step 1.** Read catalog and connections with `readAll` and list `importableSources()`. Ask for the connection when a source has several, and for the format when the capability has several `format_versions`. Show "CSV, up to 10 MB", the format version and the `docs_url` through `safeLink`. Always show the link to `/app/sources`; with nothing to offer, use `PageEmpty` with it. "Upload and review":

1. Check `fileProblem`; send nothing when there is one.
2. Create the set with the connection's `installation_id` and `declared_bytes: file.size`. A retry resends the same body.
3. Set `?set`, then upload. Keep the file in React state until the member has left `waiting`, `receiving` and `reupload_required`.
4. After any failed or lost upload, read the set before anything else. `waiting` or `reupload_required`: offer "Send the file again". Any other state: go on polling. Never upload again without that read.
5. After a reload the file is gone. In `RECEIVING` with `waiting` or `reupload_required`, offer "Upload again" instead.

**Waiting.** Poll the set by `pollDelay` in `RECEIVING`, `NORMALIZING` and `RECONCILING`; stop when the page is hidden or unmounted, and on `import_busy` wait 30 seconds. Announce the end once with `role="status"` and do not move focus. After 2 minutes say that it takes longer than usual and offer "Cancel import"; a failed prepare step is only logged on the server, so a set can stay there.

**Step 2, matching (`NEEDS_MAPPING`).** Read all preview pages. On `import_busy` keep the pages read, wait 30 seconds and continue. On `import_stale` read the set again and start over.

- List the accounts (label, type, masked number when there is one) and securities, each with one marker:
  - An automatic entity is marked "Already saved" (existing target) or "Will be added as new" (proposed target).
  - An account with a question is marked "Answer below" until one of its radio buttons is chosen. After that the marker follows the current answer: "Already saved" for "Yes, the same account", "Will be added as new" for "No, add it as a new account". It changes at once when the user changes the answer, before "Check this file", and only for that account.
  - "Answer below" uses the neutral `StatusTag` and the new key `app011j.match.unanswered` in all three catalogs: en-CA `Answer below`, zh-TW `\u8acb\u5728\u4e0b\u65b9\u56de\u7b54`, zh-CN `\u8bf7\u5728\u4e0b\u65b9\u56de\u7b54`. The escapes keep this file in English; write the characters in the catalogs. The list stays above the questions, so "below" is correct.
- For each question show the file's account and connection label, and two radio buttons with neither selected: "Yes, the same account" (the existing candidate) and "No, add it as a new account" (the proposed one). Helper text: "If you have more than one account of this type, check the number."
- "Check this file" is enabled when every question is answered. It sends one `Decide`, then the page waits again. The page never sends decisions without this click. On a retryable failure read the set; when its revision has not changed, offer the same body again.
- `tooMany` and `ambiguous` show the refusal panel and never send `Decide`.
- To change an answer after that, the user cancels and uploads again. Say so next to the button.

**Step 2, review (`READY` or `CONFLICT`).** Show nothing as final until the last page has arrived.

- Supported: a table of `newEntries` in the shared `DataTable` with the columns account, what, quantity, value (`nativeAmount`; "Unknown" for a position without a value, "Not applicable" for an activity), date and status. Above it, the counts: new entries, new supporting entries ("dates and account lists") and entries already saved. List the accounts and securities added as new, and the diagnostics as warnings with one text per code (`market_math`, `unrealized_math`, `nonpositive_cost_quantity`, `wallet_balance_unverified`, `wallet_fees_unknown`, `observed_order_rows`; a general text for others). With no `append` at all, say that everything in the file is already saved. "Continue" goes to step 3.
- Refused: a panel titled "This file cannot be imported yet", the reasons, the affected counts per kind of data and "Nothing from this file was saved." Next step: "Keep using your existing application for this file", with the button "Cancel import". There is no "Continue".

**Step 3.** Show source, file name when it is still in memory, and the counts. Buttons: "Save import" and "Back to review".

- Build `{operation_id, preview_digest}` once per preview, on the first click, from the page object that `reviewResult` accepted, and keep it.
- When `retryable(error)` is true or the code is `import_commit_uncertain`, show "We could not tell whether this was saved" with "Check again", which resends the same object. Hide cancel and "Back to review" meanwhile.
- On success, invalidate the keys that start with `["v2", me.user.id, me.portfolio.id, "analysis"]` and the history key, then navigate to `destination(roles)`. When `no_change` is true, stay and say that nothing changed, with a link to that page.
- When a reload finds the set `COMMITTED`, say that it was saved and link to `/app/total`.

**Upload again.** Used for `import_stale`, `import_expired`, `isExpired` and `REJECTED`. Say which one happened, that nothing was saved and that the file is not kept. The button cancels a set that is not final, ignores a failed cancel, clears `?set` and keeps the source selected.

**History.** Query key `["v2", userId, portfolioId, "imports"]`, newest first as the server returns it, with "Show more" for `next_cursor`. Columns: source (catalog name and connection label, or "Source no longer listed"), date and time from `created_at`, and outcome in words. An overdue set shows as expired. An unfinished set has "Continue" (sets `?set`) and "Cancel", which asks for confirmation in a dialog like the one in `sources.tsx`. Cancel sends the row's `revision`; on `import_stale` read the set again and show its state. If the answer is `COMMITTED`, say that it had already been saved. No file names or counts.

**Errors.** Never show a raw code.

| Code | Message and next step |
|---|---|
| `import_invalid`, `import_evidence_unsupported`, `invalid_input` | The source could not read this file as CSV in the expected format; choose another file |
| `import_limit` on create | Too many unfinished imports; cancel one in history |
| `import_limit` elsewhere | The file is over 10 MB or has more entries than one import allows; choose a smaller export |
| `import_busy`, `rate_limited`, `authentication_busy` | The server is busy or has had too many requests; wait a few minutes, then retry |
| `import_stale`, `import_expired`, `import_conflict`, `import_mapping_required` | The review is out of date or has expired; upload again |
| `source_unavailable`, `source_repreview_required` | The source was turned off or changed; link to `/app/sources` |
| `import_runner_unavailable`, `instance_not_ready`, `source_catalog_unavailable`, `import_cleanup_pending` | Imports are not available on this server now; retry later |
| `import_operation_conflict` | Read the set again and show its state |
| anything else | General failure; retry only when `retryable(error)` |

- `tooMany` has its own text: "This file has {count} accounts, securities and issuers. One import can hold 128." Next step: export fewer accounts, or keep using the existing application for this file.
- A member `error_code` uses the same table with `at: "member"`.
- 404 on the list means that the server has no import profile: say that imports are not available on this server.

### Tests

Name the acceptance ID in each test. The browser spec uses a stateful fake of the routes, like `v2-sources.spec.ts`.

| AC | Case | Expected |
|---|---|---|
| 01 | One enabled source, a CSV with 1 investment account and 3 positions, confirm; the same with a crypto and a funding account | `Create` has 1 member; Decide has version 2, 4 mappings and 4 `new_entities`; URL `/app/investments`, then `/app/crypto`; no snapshot, timestamp or portfolio field exists |
| 02 | 3 positions, one with `market_value: null`; one BTC purchase with legs `-500` CAD and `0.01000000` BTC; one deposit with empty `legs` and a `cash_flow` of `500.00` CAD in | 3 position rows, one with "Unknown"; the purchase shows `-500 CAD` and `0.01000000 BTC`; the deposit shows `500.00 CAD` and "money in"; new accounts and securities are named |
| 03 | Every fact `duplicate`; receipt `no_change: true` | "Everything in this file is already saved"; after confirmation "nothing changed" and no navigation |
| 04 | 2 accounts with 1 existing candidate each and 2 securities with 1 each | 2 questions with no radio checked; the button is disabled after 1 answer; Decide has 4 existing mappings and no `new_entities`; confirm opens `/app/investments` |
| 04 | Markers in the same flow, before "Check this file": no answer; "Yes" for account 1; "No" for account 1; "Yes" for account 1 again. Repeat the unanswered state in zh-TW and zh-CN | Both accounts show "Answer below" and neither shows "Already saved" or "Will be added as new", while both securities show "Already saved"; account 1 then shows "Already saved", "Will be added as new" and "Already saved" in turn, while account 2 keeps "Answer below"; each locale shows its text from step 2; 0 `Decide` requests so far |
| 05 | An account with 2 existing candidates; separately 2 accounts with the same existing target | The refusal panel; no radio buttons; 0 `Decide` requests |
| 06 | One case each: `parent` on membership with an `absent_account`; `parent` on coverage; `authority` on a snapshot with children; `identity` and `unsupported` on a record; `competing_streams`; an invented row type and an invented action in a `READY` page with `can_confirm: true` | Reasons `missingAccount` and `accountList`; `orders`; `older`; `changed`; `otherSource`; `unknown` or `changed`. "Nothing from this file was saved"; no "Continue"; 0 confirm requests |
| 07 | Confirm answers 409 `import_stale`; separately 409 `import_expired`; an overdue `READY` set | A different reason for stale and expired; "Upload again"; no navigation; no second confirm request |
| 08 | The fake saves the import and drops the answer; the user presses "Check again" | 2 confirm requests with identical bodies; 1 import saved; the analysis page opens |
| 09 | `.pdf`; 0 bytes; 10,485,761 bytes; 10,485,760 bytes; member `import_invalid`; 129 and 128 entities; `import_busy` on preview page 2; `import_limit` on create | No request for the first three; the fourth is sent; 129 is refused without `Decide` and 128 is sent; the preview continues without losing page 1; each message has its own next step |
| 10 | 2 committed sets and 1 running set | Step 1 has `aria-current="step"`; 3 rows with different visible text; cancel sends the row's revision and the row becomes "Cancelled" |
| 11 | 2 installed sources, 1 enabled; then none | Only that one is offered; the link goes to `/app/sources` both times |
| 12 | 3 locales, light and dark, 375 px and 1024 px, steps 1 to 3 and the refusal panel | No axe violations; the notice is visible; one `h1`; the flow works by keyboard; no horizontal page scroll; polling does not move focus |

- Unit tests cover every function in `imports-model.ts`: `importStep` for each state, `isExpired` one millisecond before and exactly at the limit, `matchPlan` in its order of checks, `buildDecisions` with existing and proposed targets, `reviewResult` for each condition, and `destination` for each mix of roles.
- Browser: a lost upload answer is followed by a set read and no second upload; a reload with `?set` in `READY` shows the review again; a reload after a saved import shows that it was saved.

### Do not touch

Python, SQL, contracts, the V1 import page, the analysis pages, `importableSources()`, `retryable()` and other tickets. Do not send `authorities`, `parents` or `closures`.

### Stop and ask if

- A route, field or error on `main` differs from this plan.
- A shipped source gives a first import that `reviewResult` refuses.
- Meeting a criterion would need a backend change or a change to a gated section.

## Plan

- [x] 1. `imports-model.ts` with unit tests, `upload`, the exports from `sources.tsx`, the route and the shell fakes.
- [x] 2. Step 1, waiting and re-upload (cases 09 and 11).
- [x] 3. Step 2 with matching, review and refusal (cases 02 to 06).
- [x] 4. Step 3 and "Upload again" (cases 01, 07 and 08), then history (case 10).
- [x] 5. Three locales, accessibility and layout (case 12), docs, and synthetic screenshots for the pull request. No README image shows this page.
- [x] 6. Plan amendment, round 1: the "Answer below" marker for an account whose question is not answered yet, in three locales, with the second case 04 test (finding 6 of the review on pull request #265).

## Decisions needed

None open. On 2026-12-31 the owner approved option (a) of items 1 to 3 together with Gate A, and later that day option (a) of item 4 during the build. The text above already follows these answers.

1. **Two accounts of the same type.** Answered: (a), refuse. After the first import, a user with two accounts of one type, for example two non-registered accounts, cannot import again until IMP-143 and APP-011D.
   - (a) Recommended: refuse. A wrong choice is saved without any warning and puts holdings in the wrong account.
   - (b) Ask which is which. The saved accounts look the same on screen, so the user would have to guess.
2. **One possible account.** Answered: (a), ask every time. The page asks "is this the same account?" at every later import, once per account.
   - (a) Recommended: ask. With a second connection, a wrong automatic match would replace another account's holdings.
   - (b) Match automatically. Saves clicks, but carries that risk.
3. **`depends_on` of APP-011D.** Answered: (a), confirmed. This branch adds APP-011J to it, because the full page builds on this one. A change to an approved ticket's dependencies needs the owner's confirmation.
   - (a) Recommended: confirm.
   - (b) Leave it out. The two tickets could then be claimed in the wrong order.
4. **Marker of an account whose question is not answered yet** (plan gap, round 1; finding 6 of the independent review on pull request #265). Answered: (a). The Build plan marked every account "Already saved" or "Will be added as new" and did not say what an unanswered account shows. The page showed "Will be added as new" with no radio button selected, which looks like a preselected answer.
   - (a) Recommended: show the neutral marker "Answer below" until the user chooses, then "Already saved" or "Will be added as new". It costs one more text in each of the three languages.
   - (b) Keep the current marker.

## Handoff

- State: Repair round 3 is complete on PR #265. The independent QA and PM review of `45aaedd` posted https://github.com/gh-slee/kurafolio/pull/265#issuecomment-8267230080 (all 12 acceptance criteria passed; 5 medium and 6 low findings; finding 12 from the orchestrator). The fresh-context independent re-review of `1d6b2daa` by opencode/opus-5.6 passed the round 1 repairs and all 12 acceptance criteria and raised N1 to N4. The fresh-context independent re-review of `8e95a7cf` by opencode/opus-5.6 approved round 2 with no blocking finding (N1, N2 and N4 resolved; N3 resolved for history Continue but reachable through browser Back) and raised regressions R1 to R3 plus E1 to E4. Round 1 findings 1 to 12 were fixed in `c5fcaaa` and `d69629c`; round 2 findings N1 to N4 and the saved-read invalidation note were fixed in `82f5a59`; round 3 findings R1 to R3 and E1 to E4 plus the saved-read analysis-refresh test gap were fixed in `6343010`, with tests that failed first. Full checks on the final code passed: build, 128 unit tests, 221 browser tests (221 passed in 9.7m), `check:source`, `format:check`, `check_language.py` (753 files), `tickets.py check` (209 tickets), `check_publication.py --worktree` and `--staged` (959 files), `spec APP-011J --base origin/main` (matches, gated sections unchanged), and `check_pr_image.py` on the final commit. Screenshots were regenerated in round 1; `private/publication/pr-body.md` includes all earlier findings and R1 to R3 and E1 to E4 dispositions. Round 3 has not been independently re-reviewed yet.
- Next step: push the branch with owner approval; the orchestrator starts the independent re-review of round 3 in a fresh session; the owner reviews and merges PR #265.
- Verify: `npm --prefix frontend run build`; `npm --prefix frontend test`; `npm --prefix frontend run check:source`; `npm --prefix frontend run format:check`; `KURAFOLIO_E2E_PORT=50600 npm --prefix frontend run test:e2e`; `python3 scripts/check_language.py`; `python3 scripts/tickets.py check`; `python3 scripts/check_publication.py --worktree`; `python3 scripts/check_publication.py --staged`; `python3 scripts/tickets.py spec APP-011J --base origin/main`; `python scripts/check_pr_image.py`; `python scripts/check_pr_description.py --body-file private/publication/pr-body.md`.
- Gotchas: The browser suite needs a Python environment with the Web test dependencies in `KURAFOLIO_TEST_PYTHON`, local port binding, a headless browser, and `KURAFOLIO_E2E_PORT=50600` (claim `port_base`; isolation `wl-app-011j-c049`). The browser tests use a stateful synthetic API fake. The one-synthetic-file trial on a disposable V2 instance is NOT RUN: no disposable instance was provided and the shared Docker engine is in use by parallel work; ENG-023 covers the real upload path. The existing `v2-investments.spec.ts` preference-save assertion has been timing-sensitive across full runs, but the final round 3 full run passed 221/221.
- Open questions: Round 3 has not been independently re-reviewed yet; independent re-review is pending after push.

## Log

- 2026-12-31 opencode/opus-5.6: filed and planned from `main` at `ee23423` on branch `plan/app-011d-slim`, after the owner answered "yes" to the orchestrator's proposal for a smaller first import page. That answer covers the direction, not this text.
- 2026-12-31 opencode/opus-5.6: Gate A. The orchestrator asked the owner to approve the text at sha256:d9f420be77459b0614c3d01f73169bd6de17470c2ff074a32542af7d6ec47176, option (a) of Decisions needed 1 to 3, and publication of this plan. The owner answered: "approve but this session is for planning and orchestrating v2 progress only". Recorded `gate_approval`, `spec_approved` and `status: ready`. No gated text changed. The answer does not start a build in that session.
- 2026-12-31 opencode/opus-5.6: planning pull request opened: https://github.com/gh-slee/kurafolio/pull/262
- 2026-12-31 opencode/deepseek-flash: claimed in worktree `work/worktrees/app-011j` on branch `ticket/app-011j-add-a-first-v2-import-data-page-for-file`; completed Plan steps 1 to 4 (model, upload transport, route, UI for steps 1 to 3, history, locale keys, unit tests and browser spec).
- 2026-12-31 opencode/deepseek-flash: completed Plan step 5 (docs and synthetic screenshots), fixed lost-confirmation retry lock, and verified build, 126 unit tests, 184 browser tests, language, tickets, publication and spec checks. Ready to push; PR body at `private/publication/pr-body.md`. Independent QA pending; ticket not marked done because no PR URL exists yet.
- 2026-12-31 opencode/deepseek-flash: repair round 1 for PR #265 after independent QA/PM review by opencode/opus-5.6; set status `in_review`, pr URL and started findings 1 to 5 and 7 to 12 (finding 6 left pending owner answer).
- 2026-12-31 opencode/deepseek-flash: repair round 1 fixed findings 1 to 5 and 7 to 12 of PR #265 with failing tests first (14 new browser tests, 2 new unit tests and locale assertions); verified build, 128 unit tests, 41 `v2-import` browser tests, source and format checks. Finding 6 remains pending the owner answer.
- 2026-12-31 opencode/opus-5.6: Plan amendment (round 1). Question (finding 6 of the independent review on pull request #265): what marker does an account with an open question show before the user answers? Answer: option (a), a neutral "Answer below" marker until the user chooses. Basis: owner: "yes", in the orchestrator session, to the orchestrator's recommendation of (a) and its request to post the review comment; the orchestrator reads the answer as covering both. Changed Build plan (step 2 matching, Tests), Plan, Decisions needed and Handoff; set `status: in_progress`. No gated text changed.
- 2026-12-31 opencode/deepseek-flash: repair round 1 Plan step 6 built from the plan amendment: unanswered account marker `Answer below` in en-CA, zh-TW and zh-CN with the second case 04 browser test; test failed before the fix and passed after. Full repair checks pending.
- 2026-12-31 opencode/deepseek-flash: repair round 1 complete on PR #265, status `done`. Outcome: implementing model opencode/deepseek-flash; reviewing model opencode/opus-5.6 (independent QA and PM review of `45aaedd`, 5 medium and 6 low findings, finding 12 from the orchestrator); 1 repair round; what the spec or plan failed to say: which marker an unanswered account question shows before the user answers (resolved by Plan amendment round 1 and owner option (a), `Answer below`). The repairs have not been re-reviewed yet.
- 2026-12-31 opencode/deepseek-flash: started repair round 2 for PR #265 after independent re-review of `1d6b2daa` by opencode/opus-5.6 (all acceptance criteria passed; four low findings N1 to N4).
- 2026-12-31 opencode/deepseek-flash: repair round 2 complete on PR #265, status done. Outcome: implementing model opencode/deepseek-flash; reviewing model opencode/opus-5.6 (independent QA and PM review of `45aaedd`, independent re-review of `1d6b2daa` passed the round 1 repairs and all 12 acceptance criteria and raised N1 to N4); 2 repair rounds; what the spec or plan failed to say: which marker an unanswered account question shows before the user answers (resolved by Plan amendment round 1 and owner option (a), `Answer below`). Round 2 has not been independently re-reviewed yet.
- 2027-01-01 opencode/deepseek-flash: started repair round 3 for PR #265 after independent re-review of `8e95a7cf` by opencode/opus-5.6 (round 2 approved with no blocking finding; regressions R1 to R3 and earlier E1 to E4).
- 2027-01-01 opencode/deepseek-flash: repair round 3 complete on PR #265, status done. Outcome: implementing model opencode/deepseek-flash; reviewing model opencode/opus-5.6 (independent QA and PM review of `45aaedd`, independent re-review of `1d6b2daa` passed round 1 repairs and raised N1 to N4, independent re-review of `8e95a7cf` approved round 2 with no blocking finding and raised R1 to R3 and E1 to E4); 3 repair rounds; what the spec or plan failed to say: which marker an unanswered account question shows before the user answers (resolved by Plan amendment round 1 and owner option (a), `Answer below`; rounds 2 and 3 used existing texts and behaviour). Round 3 has not been independently re-reviewed yet.
