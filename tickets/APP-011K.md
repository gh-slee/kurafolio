---
id: APP-011K
title: Keep late answers on the V2 Import Data page with the import they belong to
priority: P2
status: ready
type: bug
parent: APP-011
depends_on: [APP-011J]
resources: [frontend-imports-ui]
risk: low
size: M
agent_tier: standard
gate: owner
gate_approval: "owner 2026-12-31, \"go rec\", covering the Goal, Requirements and Acceptance criteria at the hash in spec_approved, with Decisions needed 1 (a) and 2 (a), the proposed fields and the build order, in the orchestrator session"
review: independent
branch:
pr:
spec:
spec_approved: sha256:900fe48af529293c21117a219b33f92bc5cdf4210e34c4c89b8cf4b58168ed52
updated: 2026-12-31
---

# APP-011K: Keep late answers on the V2 Import Data page with the import they belong to

## Goal

A user can leave the Import Data page, go back, or open another import while the server is still answering. When they return, the page shows what is known about each import and lets them continue. A late answer never moves them to another page, changes the import they are looking at, or hides that the result of an earlier save is unknown.

## Context

### Where the findings come from

The last independent review of [APP-011J](APP-011J.md) (pull request https://github.com/gh-slee/kurafolio/pull/265, reviewed at `654caa29`) left six low findings. The owner agreed on 2026-12-31 to file them as one follow-up. None of them risks wrong money, lost saved data or leaked data.

Line numbers are in `frontend/src/v2/imports.tsx` at `654caa29`. That commit is on the pull request branch, not on `main`, so the lines may move.

| Finding | What happens | Cause | Evidence |
|---|---|---|---|
| L1 | After leaving the page during a pending or unknown confirmation, a later save of the same import is sent as a new request. | The kept requests live in a component ref (222) and go away with the page. | Reproduced |
| L2 | A confirmation of import A is unknown and "Check again" is pending. The user opens import B, then a definite refusal such as 429 arrives for A. The page forgets that A is unknown. | The branch for an import that is not open deletes the entry without looking at `wasUncertain` (841-851). | Reproduced |
| L3 | The user goes Back from B to A. A late answer for B arrives while A is loading. It can open another page, or mark A as out of date; "Upload again" then cancels A. | `isCurrentFlow` (237-242) compares with the last loaded import, which is still B, and not with the `set` parameter. | Reproduced |
| L4 | The user opens A, clicks Import Data, submits a file and presses Back before the create request answers. Step 1 then keeps a disabled "Loading…" button until a reload. | `creating` is not reset when the import in the address changes (388) or when the late answer is ignored (687, 700). | Reproduced |
| L5 | "Import cancelled." stays on screen after the user opens another import from history. | The notice set at 344 is not cleared. | Reproduced |
| L6 | The user opens the same import again during its confirmation. A late "nothing changed" answer is not shown. | The result is drawn only in step 3, and reopening returns to step 2 (260-286, 1130). | Code reading |

"Reproduced" means in a browser against a synthetic API, by the reviewer. For L1, L2 and L6 the reviewer read in the SQL that the server returns the original receipt for an import that is already committed, so the import should be saved once. This was not run on PostgreSQL.

### Found by reading the same code while filing

Not reproduced; the builder's first tests should show whether they happen.

- Same cause as L3: while A loads after Back, the page still draws B (1056 checks only whether any import is loaded). A late upload answer for B uses the same check (619, 627), and "Try again" after a failed read has no check at all (709-747).
- Same cause as L4: when the user leaves the page before the create request answers, the code goes on to change the `set` parameter (685-697). That can bring the user back to the import page.

### Related tickets

- [APP-011D](APP-011D.md) extends the same page and holds the same resource, so the two cannot be built at the same time. It needs a plan from merged code either way. Building this ticket first means that plan starts from corrected behaviour.
- [IMP-105](IMP-105.md) and [IMP-106](IMP-106.md) concern the V1 import page. No ticket on `main` and no open pull request other than #265 covers these findings.

## Requirements

### Expected behaviour

- **Leaving during a confirmation.** When the user leaves the import page while a confirmation is pending or its result is unknown, and comes back in the same tab, the page still knows that confirmation. In step 3 of that import it shows "Saving…" or "We could not tell whether this was saved", as if the user had stayed. Any further attempt sends the identical request.
- **Unknown stays unknown.** A refusal that arrives while another import is open does not end an unknown result. When the user opens the first import again, its current state on the server is shown first. If it is neither saved nor ended, step 3 still says that the result is unknown, names the reason of the refusal, and offers "Check again" with the identical request.
- **One import at a time.** The import in the address is the only one the page shows and acts on. While it loads, the page shows that it is loading and offers no action on the import opened before.
- **Late answers.** A late answer to any request for another import does not open a page, change the address, or change what is shown or offered for the open import. This also holds after the user has left the import page.
- **Leaving step 1.** When the user leaves step 1 before the create request answers, the file is not sent and the new import is not opened. Step 1 is ready to use when they return, without a reload. If the server created the import, history lists it after the answer arrives, and the user can cancel it there.
- **Notices.** "Import cancelled." disappears when the user opens another import or submits a new file. "This import is no longer available." still shows when an unknown import returns the user to step 1.
- **Nothing changed.** When the user opens the same import again during its confirmation, a late "nothing changed" answer is shown with the link to the analysis page, and "Save import" is no longer offered.

### Rules

- The kept confirmation request stays in memory only. It is never written to browser storage or the address, and it is removed at sign-out. It is never used for another user or portfolio.
- A confirmation that is still pending is never sent a second time by leaving, returning or reopening.
- A successful confirmation still refreshes the analysis pages and history, wherever the user is.
- All behaviour approved in APP-011J stays as it is, including the identical request after a lost answer.
- The page uses its existing texts in en-CA, zh-TW and zh-CN.

### Scope

- In scope: the V2 import page, its tests, and its section in `docs/web-frontend.md` where the behaviour changes.
- Out of scope: keeping a request across a reload, a closed tab or a second tab; telling "nothing changed" apart from "saved" when the answer arrived while the import was not open; cancelling an import automatically when the user leaves step 1; any backend, API or contract change; the rest of APP-011D; the V1 import page.

## Acceptance criteria

All data is synthetic. "A" and "B" are two unfinished imports of the same user.

- [ ] AC-APP-011K-01: Given a confirmation of A whose result is unknown, when the user opens another page of the application, returns and opens A again, then step 3 says that the result is unknown, and "Check again" sends a request identical to the first one. The import is saved once.
- [ ] AC-APP-011K-02: Given a confirmation of A that is still pending, when the user leaves the import page, returns and opens A before the answer arrives, then step 3 shows "Saving…" and no second request is sent. When the answer arrives, the page shows its result as if the user had stayed.
- [ ] AC-APP-011K-03: Given a kept confirmation request, then browser storage and the address do not contain it, and after sign-out and a new sign-in in the same tab it is not used.
- [ ] AC-APP-011K-04: Given an unknown result for A and a pending "Check again", when the user opens B and a 429 then arrives for A, then B is unchanged. When the user opens A again and it is still unsaved, step 3 says that the result is unknown, names the reason, and "Check again" sends the identical request. If the server reports A as saved, the page says that it was saved.
- [ ] AC-APP-011K-05: Given a pending confirmation of B, when the user goes Back to A and B's answer arrives while A is still loading, then the page stays on A, shows A's review once it has loaded, and sends no cancellation. This holds for a saved answer, a "nothing changed" answer and an out-of-date answer.
- [ ] AC-APP-011K-06: Given the user goes Back from B to A, then until A has loaded the page shows that it is loading and offers no action on B. A late upload answer or import read for B does not change what is shown for A.
- [ ] AC-APP-011K-07: Given a file submitted in step 1, when the user presses Back to A before the create request answers and then returns to step 1, then they can choose and upload a file without a reload, both before and after the late answer. The late answer opens nothing and sends no file, and history then lists the created import with "Cancel".
- [ ] AC-APP-011K-08: Given a file submitted in step 1, when the user opens another page of the application before the create request answers, then the late answer leaves them on that page, does not change the address and sends no file.
- [ ] AC-APP-011K-09: Given the notice "Import cancelled.", when the user opens another import from history, goes to another import with browser Back, or submits a new file, then the notice is gone. An unknown import in the address still returns to step 1 with "This import is no longer available."
- [ ] AC-APP-011K-10: Given a pending confirmation of A, when the user opens A again from history and the answer is "nothing changed", then the page says so with the link to the analysis page, and "Save import" is not offered.
- [ ] AC-APP-011K-11: The browser and unit tests of APP-011J pass with their expectations unchanged.

## Plan

- [x] Owner answers Decisions needed and gives Gate A.
- [ ] APP-011J merges.
- [ ] A planner rechecks the findings against the merged page and writes the Build plan.
- [ ] Browser tests for each criterion, run first on the unchanged page to record which ones fail.
- [ ] Fix, checks, independent review and pull request.

## Decisions needed

None open. On 2026-12-31 the owner answered "go rec": option (a) for items 1 and 2, and Gate A for item 3. The gated text above is written for these answers. The questions are kept as the record.

1. **Must a kept confirmation survive a reload?**
   - (a) Recommended: no, keep it in memory for the open tab. After a reload the page reads the import from the server, as it does today. If the import was saved, the page says so; otherwise a new save is a new request, and the server should still save the import once.
   - (b) Yes, keep the request ID and the review digest in session storage. This covers reloads, but adds browser storage that must be cleared at sign-out.
   - **Resolved (owner, 2026-12-31):** (a), memory only.
2. **What happens to an import that was created after the user left step 1?**
   - (a) Recommended: keep it in history, where the user can cancel it. It counts towards the limit of unfinished imports until it is cancelled or expires after 24 hours.
   - (b) Cancel it automatically. History stays cleaner, but the page then sends a cancellation the user did not ask for, and that request can fail as well.
   - **Resolved (owner, 2026-12-31):** (a), keep it in history.
3. **Gate A** on the Goal, Requirements and Acceptance criteria, with these proposed fields. **Resolved (owner, 2026-12-31):** approved at the hash in `spec_approved`, with these fields and this order:
   - `priority: P2`. All six findings are low and need an unusual order of steps. P2 matches APP-112, a similar finding.
   - `risk: low`. Only the frontend changes, and nothing is saved without a confirmation. The server, not this page, prevents a second save.
   - `agent_tier: standard`. The fixes depend on the order of requests and answers, so the plan needs exact cases.
   - `review: independent`. Three review rounds on APP-011J found errors of this kind that the builder's own tests had missed.
   - Order: build it after APP-011J and before APP-011D. `depends_on` of APP-011D stays as it is.

## Handoff

- State: `ready`, Gate A given on 2026-12-31. No Build plan and no code, so it cannot be built yet.
- Next step: after APP-011J merges, a planner writes the Build plan from `main`.
- Verify: `python3 scripts/tickets.py check` and `python3 scripts/tickets.py spec APP-011K`.
- Gotchas:
  - Clearing every notice when the address changes would also remove "This import is no longer available." (328-334), which AC-09 keeps.
  - After a create request the page already holds the new import before the address changes (`skipReadRef`). A change for AC-06 must not read it twice or lose the chosen file.
  - History calls `onSetUpdated` for the loaded import (1446). It needs the same check as the other late answers.
  - "Import cancelled." comes from two places: the page (344) and the history section's own notice after a cancel there. AC-09 covers both.
- Open questions: none.

## Log

- 2026-12-31 opencode/opus-5.6: filed on branch `plan/app-011k-import-page-followups` from `main` at `fa3b988`, after the owner agreed in the orchestrator session to file the low findings of the APP-011J review as a follow-up. Checked L1 to L6 against the code at `654caa29` by reading; nothing was run. The owner has not given Gate A.
- 2026-12-31 opencode/opus-5.6: recorded Gate A, given in the orchestrator session. The orchestrator asked for decisions 1 and 2, each with (a) recommended, and for Gate A on `sha256:900fe48af529293c21117a219b33f92bc5cdf4210e34c4c89b8cf4b58168ed52` with the proposed fields, the build order and permission to open a pull request. It said that following every recommendation means "1a 2a, approved, open the PR". The owner's whole reply: "go rec". The orchestrator reads it as 1 (a), 2 (a), Gate A on that exact hash, and approval to open the pull request. The gated text did not change. Status `backlog` to `ready`; still no Build plan.
