---
id: APP-011D
title: Add V2 import upload, review and history UI
priority: P0
status: ready
type: feature
parent: APP-011
depends_on: [APP-011A, IMP-007E, IMP-007U, IMP-007T, IMP-117, IMP-119]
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
updated: 2026-12-24
---

# APP-011D: Add V2 import upload, review and history UI

## Goal

Upload, reconciled preview, decisions, confirmation and import history on the V2 import routes. A user picks an enabled source, uploads a file, reviews what will change, confirms, and lands on their analysis, without choosing a snapshot kind, typing timestamps or creating a portfolio.

## Context

### Current behaviour

- No V2 page exists. The shipped UI talks only to `/api/v1` (`frontend/src/lib/api.ts`).
- Routes come from IMP-007E and the upload route from IMP-007U (both merged). IMP-119 lets the decisions route accept a request as large as the `Decisions` contract allows. Backend status and the meaning of preview, decision and confirmation: [web-v2-imports.md](../docs/web-v2-imports.md).
- The shipped import page is `frontend/src/components/imports.tsx` (1,071 lines). Observed on the synthetic fixture on 2026-11-10: step 3 is marked current on arrival (`:170-176`), two near-identical introductions (`:393-394`), timestamps typed with a UTC offset (`:507,521`), "Snapshot kind" and "reference JSON" fields, and history rows that show only a job type and time (`:1040-1060`).
- Its confirmation dialog (`:996-1030`) and its rule that unsent input survives errors are worth keeping.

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

## Plan

- [ ] Source and file step.
- [ ] Review with conflicts and decisions.
- [ ] Confirm, stale handling and navigation.
- [ ] History and cancel.
- [ ] Browser tests and screenshots.

## Handoff

- State: Not started, no Build plan. Gate A is recorded. APP-011A, IMP-007E, IMP-007U and IMP-007T are done; waits on IMP-117 and IMP-119.
- Next step: A planner writes the Build plan from the merged import routes.
- Verify: `npm --prefix frontend run build`; `npm --prefix frontend test`; `npm --prefix frontend run check:source`; `npm --prefix frontend run test:e2e`
- Gotchas: The browser suite needs local port binding and a headless browser. If your sandbox has neither (see ENG-102), say so here and leave browser criteria unchecked.
- Open questions: None.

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
