---
id: APP-011F
title: Add the V2 App Settings and Profile pages
priority: P0
status: done
type: feature
parent: APP-011
depends_on: [APP-011A, APP-011E]
resources: [frontend-settings-ui]
risk: medium
size: M
agent_tier: standard
gate: owner
gate_approval: "owner 2026-11-12, scope as written"
review: independent
branch: ticket/app-011f-add-the-v2-app-settings-and-profile-page
pr: https://github.com/gh-slee/kurafolio/pull/221
spec:
spec_approved: sha256:d5ad3972d46a3b9c06b503d92c39cfc5bd5ff9874c528b8a894de73dac3bed7d
updated: 2026-12-28
---

# APP-011F: Add the V2 App Settings and Profile pages

## Goal

Two of the eight approved destinations, App Settings and User Profile, have no ticket. A signed-in V2 user needs one place for personal preferences and password, and one for data and analysis settings with links to import history and operator guidance.

## Context

### Current behaviour

- The V2 shell exists (APP-011A, `frontend/src/v2/shell.tsx`, shared states in `frontend/src/v2/page-state.tsx`), with setup, login and invitations (APP-011B, `frontend/src/v2/auth-pages.tsx`, `invitations.tsx`). The V2 API client is `frontend/src/v2/api.ts`.
- The shipped Settings page (`frontend/src/App.tsx:589-715`) mixes report language, Bitcoin cost policy and password under a portfolio-scoped route. Its password form has one new-password field and ends with an unrelated sentence.
- V2 routes available: `GET /api/v2/me` (`web_v2/api.py:328`), `POST /api/v2/auth/password` (`:346`, new password at least 15 characters, `schemas.py:23`). Preferences arrive with APP-011E.

### Rechecked on `main` at `cd785aa` (2026-12-20, planner)

The lines above predate the merges below; where they differ, this section is current.

- Both dependencies are `done`: APP-011A (#48) and APP-011E (#134).
- `GET /api/v2/me` is at `src/kurafolio/web_v2/api.py:446-450` and returns
  `user.role` `instance_admin` or `member`. `POST /api/v2/auth/password` is at
  `:473-478` and answers 204 with a cleared session cookie.
- The password change revokes every session of the user, including the one that sent
  it (`src/kurafolio/persistence/identity_schema.py:333`). A wrong current password
  answers 401 `invalid_credentials` (`src/kurafolio/web_v2/auth.py:195-196`) and
  leaves the session valid. The V2 transport (`frontend/src/v2/api.ts:102-108`)
  treats every 401 on a signed-in path as a lost session and signs the user out, so
  today a mistyped current password would sign the user out.
- `GET`/`PUT /api/v2/me/preferences` exist only when the server runs the `ingestion`
  schema profile (`api.py:237-238`, `:452-459`); on the `identity` and `sources`
  profiles they answer 404 `not_found`. Shapes are in
  `src/kurafolio/web_v2/schemas.py:126-143`: `{locale, time_zone,
  reporting_currency, revision}` and `{locale, time_zone, reporting_currency,
  expected_revision}`. A stale revision answers 409 `revision_conflict`
  (`src/kurafolio/persistence/preferences_schema.py:129`); an unsupported value
  answers 422 `invalid_input`. Allowed values: locales `en-CA`, `zh-TW`, `zh-CN`
  (`src/kurafolio/web_v2/preferences.py:5`), the tzdata zone names without
  `Factory` (`preferences.py:10-23`) and twelve currencies
  (`src/kurafolio/market/currencies.py:3`). Defaults `en-CA`, `UTC`, `CAD` with
  revision 0.
- The frontend already reads preferences: `frontend/src/v2/preferences.ts`
  (`readPreferences`, `preferencesKey`, and `saveReportingCurrency`, which on a
  conflict silently retries against the latest revision) and
  `frontend/src/v2/analysis-page.tsx:41-83`. Only three currencies are analysis
  currencies (`frontend/src/v2/analysis-format.ts:4-9`).
- The V2 interface language lives only in `localStorage` key `kurafolio-v2-locale`
  (`frontend/src/v2/locale.ts`, `shell.tsx:536-555`); the sidebar `Language`
  select (`frontend/src/v2/language.tsx`) changes it on this browser only.
  Appearance is `lib/theme.tsx` (`useTheme`, key `kurafolio-theme`), and
  `ThemeProvider` already wraps the V2 shell (`frontend/src/main.tsx:113-115`).
- `/app/settings` renders the shell placeholder. `/app/profile` renders only the
  APP-011B `InvitationManager` for the instance admin and the placeholder for a
  member (`shell.tsx:288-326`). Browser tests in
  `frontend/tests/browser/v2-identity.spec.ts` use `/app/profile` for invitations.
- Client password rules mirror the server in `frontend/src/v2/identity.ts`
  (`passwordProblem`, `PASSWORD_MINIMUM` 15, `PASSWORD_MAXIMUM` 256), with messages
  `wlP0011b.password.*` (`auth-pages.tsx:276-281`). The note
  `wlP0011b.login.forgot` already says passwords are reset on the server.
- No V2 route or contract tells whether a legacy archive exists. RPT-020 (backlog,
  optional) adds the archive and says its page is "linked from App Settings".
- V2 pages link repository guidance with a GitHub `blob/main` URL
  (`frontend/src/v2/sources.tsx:42-43`, `CONTRIBUTION_GUIDE`). The V2 operator guidance is
  `docs/web-v2-identity.md` ("Operator setup", "Backups, restore and rollback").

## Requirements

### Expected behaviour

- Profile (`/app/profile`): username (read-only), interface language, time zone, default reporting currency, appearance, change password (current, new, repeat), and a short "Forgot your password?" note saying reset is a host operation.
- App Settings (`/app/settings`): reporting defaults, links to source connections, import history and the legacy archive when present; for the instance admin a clearly separated block linking to backup, restore and installation guidance. No second-portfolio control.
- Saving shows success in place; a stale revision reloads the values and says so.
- Loading keeps the page structure and never shows 0 before a response. Empty, partial, stale and error states each state what is missing and offer one next action.

### Scope

- In scope: the two pages, their forms, locale keys, browser tests.
- Out of scope: invitation management (APP-011B), source enablement (APP-011C), backup operations in the browser (OPS-105), a session list.

### Implementation notes

- Reuse `frontend/src/components/data-table.tsx`, `chart.tsx`, `ui/button.tsx`, `lib/format.ts`, `lib/i18n.tsx`, `lib/theme.tsx` and the tokens in `frontend/src/styles.css`. Read [DESIGN.md](../DESIGN.md), [PRODUCT.md](../PRODUCT.md) and [web-frontend.md](../docs/web-frontend.md).
- Browser tests intercept `/api/v2` with Playwright `page.route`, as `frontend/tests/browser/onboarding.spec.ts` does for `/api/v1`, until a synthetic V2 fixture exists.
- Add locale keys to all three catalogs in one block named for this ticket; rebase before the PR.
- Changing interface language applies at once and is saved; appearance stays in `localStorage` through `lib/theme.tsx`.
- Password rules must match the server: 15 to 256 characters.

## Acceptance criteria

- [ ] AC-APP-011F-01: Given a signed-in user, when they change language, time zone or currency and save, then a reload on a fresh browser profile shows the saved values.
- [ ] AC-APP-011F-02: Given two different new-password entries or fewer than 15 characters, then submit is blocked with a message linked to the field.
- [ ] AC-APP-011F-03: Given a successful password change, then the user is told other sessions were ended.
- [ ] AC-APP-011F-04: Given a member account, then the operator block is absent; given the instance admin, it is present and contains links only.
- [ ] AC-APP-011F-05: Given the preferences request fails, then the form keeps the entered values and offers retry.
- [ ] AC-APP-011F-06: Keyboard reachable with visible focus, one `h1`, labelled controls, chart data available as a table, no colour-only meaning; en-CA, zh-TW, zh-CN; light and dark; 375 px and 1024 px.

### Tests

- Browser spec `frontend/tests/browser/v2-settings.spec.ts` against mocked `/api/v2`.
- Unit test for password validation.

## Build plan

- Based on: `main` at `cd785aa` (2026-12-20). See Context, "Rechecked on `main`".
- Owner decisions: on 2026-12-20, in the orchestrator session, the owner chose
  option (a) for each of Decisions needed 1-4. On 2026-12-28, in the orchestrator
  session, the owner decided item 5 (step 7.2, "Edit after a failed save"). This
  plan follows those answers; they are decided and not open to the builder.
- Planner choices inside the approved scope (not gated), each following merged code:
  - Profile keeps the APP-011B invitation manager as its last section for the
    instance admin, so `/app/profile` keeps today's admin content
    (`shell.tsx:292-297`).
  - A successful password change ends the current session too (server,
    `identity_schema.py:333`). The page sends the user to sign-in with a notice that
    every session, including this one, was signed out. No logout request is sent.
  - A wrong current password is a form answer, not a lost session (step 4).
  - Preferences that answer 404 (non-`ingestion` server profile) are "not available
    on this server"; the rest of both pages still works.
  - The legacy archive link is not shown: no contract tells whether an archive
    exists, and RPT-020 adds that link when it adds the archive.
  - Time zones come from the browser list plus `UTC` and the saved value. The server
    stays the authority; a 422 is shown as a form message.
  - A page save never resends after a stale revision. It reloads the values and says
    so (Requirements). The analysis toolbar's `saveReportingCurrency` keeps its
    behaviour.
  - No page has a chart, so AC-06's "chart data as a table" does not apply. Say so in
    the test comment and in the PR.
  - No README screenshot shows these pages; none needs a refresh. Do not add one.
- Order: shared modules (steps 1-5), shell (6), Profile (7), App Settings (8), styles
  and locale keys (9-10), tests. One pull request.

### Files

1. `frontend/src/v2/preferences.ts` (change). Keep every existing export unchanged.
   - `export const DISPLAY_CURRENCIES = ["CAD", "USD", "TWD", "EUR", "GBP", "JPY",
     "AUD", "CHF", "HKD", "SGD", "CNY", "KRW"] as const;` with a comment that it mirrors
     `src/kurafolio/market/currencies.py:3` in the same order.
   - `export type PreferenceValues = Pick<Preferences, "locale" | "time_zone" |
     "reporting_currency">;`
   - `export async function writePreferences(current: Preferences, values:
     PreferenceValues, io = { read: readPreferences, put: (body) =>
     mutate<Preferences>("/me/preferences", body, "PUT") }): Promise<{ kind: "saved";
     value: Preferences } | { kind: "conflict"; latest: Preferences }>`. It sends
     `{ ...values, expected_revision: current.revision }`. On `V2Error` 409
     `revision_conflict` it calls `io.read()` once and returns `conflict`; it never
     resends. Every other error is thrown unchanged.
   - `export function timeZoneOptions(saved?: string): string[]`: the names from
     `Intl.supportedValuesOf("timeZone")` when the function exists (else none), plus
     `"UTC"` and `saved`, without duplicates, `"UTC"` first and the rest sorted by
     code unit.
2. `frontend/src/v2/use-preferences.ts` (new).
   - `usePreferences(userId: string)`: `useQuery({ queryKey: preferencesKey(userId),
     queryFn: ({ signal }) => readPreferences(signal), retry: false })`, the same key
     and options as `analysis-page.tsx:42-46`, so pages share one cache entry.
   - `useSavePreferences(userId: string)`: a `useMutation` whose `mutationFn` is
     `({ current, values }) => writePreferences(current, values)`. On `saved` it sets
     the query data to `value`; on `conflict` to `latest`. It returns the result to
     the caller.
3. `frontend/src/v2/identity.ts` (change).
   - `export type CurrentPasswordProblem = "required" | "long" | "invalid";` and
     `currentPasswordProblem(value)`: empty is `required`; NUL or a lone surrogate is
     `invalid`; more than 256 code points is `long` (server `CurrentPassword`,
     `schemas.py:27`).
   - `export function changePasswordProblems(current, next, repeat): { current?:
     CurrentPasswordProblem; next?: PasswordProblem; repeat?: "mismatch" }`. `next`
     uses `passwordProblem(next)`; `repeat` is `mismatch` only when `next` is valid
     and `repeat !== next`, as `auth-pages.tsx:446-452` does.
4. `frontend/src/v2/api.ts` (change). In `transport`'s 401 branch (`:102-108`), a 401
   whose code is `invalid_credentials` on path `/auth/password` neither clears the
   transport nor dispatches `UNAUTHORIZED_EVENT`, and keeps `csrf`. Hold the pair in
   one constant with a comment citing `auth.py:195-196` (the session is still valid).
   Change nothing else in the transport.
5. `frontend/src/v2/auth-pages.tsx` (change). Export the existing `Field` (`:88`) and
   `Alert` (`:116`) unchanged. Add `"passwordChanged"` to `LoginNotice` and to
   `notices` with `wlP0011f.notice.passwordChanged`, shown like `signedOut`.
6. `frontend/src/v2/shell.tsx` (change).
   - Routes: `/app/profile` renders `<ProfilePage key={me.user.id} me={me}
     onPasswordChanged={onPasswordChanged} />` for every role; `/app/settings` renders
     `<AppSettingsPage key={me.user.id} me={me} />`. Other routes are unchanged.
   - `ShellLayout` gets the prop `onPasswordChanged: () => void`. `V2Routes` passes
     `passwordChanged`: `await forget(); setNotice("passwordChanged");
     setSession({ state: "signed-out" }); navigate("/login", { replace: true });`,
     batched as `signOut` is (`:441-453`).
   - Owner decision 3 (a), 2026-12-20: `ShellLayout` calls `usePreferences(me.user.id)`. The first time
     data arrives in a mounted layout, if `data.locale` differs from the current
     locale, call `setLocale(data.locale)` (this also remembers it in
     `localStorage`). On error or 404 keep the local language and show nothing in
     the shell.
   - Owner decision 3 (a), 2026-12-20: the signed-in sidebar and menu `Language` save the choice:
     `Language` gets an optional `onChange?: (locale: Locale) => void`, called after
     `setLocale`. The shell's handler runs `useSavePreferences` with the cached data's
     time zone and currency. On `conflict` it saves once more against `latest` with
     only the locale changed, as `saveReportingCurrency` does for currency
     (`preferences.ts:37-65`). On failure, or when preferences are unavailable, the
     choice applies on this browser only, and a `role="status"` line under the select
     says `wlP0011f.language.localOnly`. Signed-out pages keep today's local-only
     `Language`.
7. `frontend/src/v2/profile.tsx` (new): `ProfilePage({ me, onPasswordChanged })`. One
   `<h1 tabIndex={-1}>` with `t("wlP0011a.profile")` (the shell focuses it). Sections,
   each with an `h2` and `aria-labelledby`:
   1. Account: a `<dl>` with the username (`me.user.username`), read-only text, not
      an input.
   2. Preferences: one `<form>` with three labelled `<select>`s: interface language
      (the three native names `language.tsx` uses), time zone (`timeZoneOptions`),
      reporting currency (`DISPLAY_CURRENCIES`, each labelled with the code and
      `Intl.DisplayNames(locale, { type: "currency" })`, falling back to the code).
      Owner decision 2 (a), 2026-12-20: changing the language calls `setLocale` at once and saves at
      once with the saved time zone and currency (from the query data, not unsaved
      edits). Unsaved time zone and currency edits stay in the form. The Save button
      sends all three with the latest known revision.
      - Loading: the form keeps its layout; selects are disabled and empty, and a
        `role="status"` line says `wlP0011f.preferences.loading`. Never a number.
      - Read error: `wlP0011f.preferences.unavailable` (404) or
        `wlP0011f.preferences.loadFailed` (other), each with one Retry button that
        refetches.
      - Saved: `role="status"` `wlP0011f.preferences.saved` in place; focus stays.
      - Conflict: the form takes `latest` (and `setLocale(latest.locale)`), and a
        `role="alert"` says `wlP0011f.preferences.conflict`.
      - 422 `invalid_input`: `role="alert"` `wlP0011f.preferences.invalid`, values
        kept.
      - Any other failure (AC-05): values kept, `role="alert"`
        `wlP0011f.preferences.saveFailed` and one "Try again" button that resubmits
        the same values.
      - Edit after a failed save (owner decision 5, 2026-12-28): the first change to
        the time zone or currency select while "Try again" is shown removes that
        button, whether the failed save came from Save or from a language change.
        Choosing the old value again does not bring it back. The edit sends no
        request. The `saveFailed` alert stays, unchanged and still mounted, until the
        next save starts, as the other V2 form alerts do (`auth-pages.tsx`
        `setFailure(null)` on submit); its text stays true and Save is the next
        action. Save sends the current language, time zone and currency with the
        latest known revision. While "Try again" is shown it still resubmits exactly
        the failed values. No new locale key.
      - Revision 0: a note `wlP0011f.preferences.defaults` says these are the defaults
        and nothing is saved yet.
   3. Appearance: a labelled select with `system`, `light` and `dark` through
      `useTheme().setTheme`, reusing keys `appearance`, `themeSystem`, `themeLight`,
      `themeDark` (`en-CA.json:381-384`). It applies at once, sends no request, and a
      hint `wlP0011f.appearance.hint` says it is kept in this browser.
   4. Password: a `<form noValidate>` with `Field`s current (`autoComplete=
      "current-password"`), new and repeat (`"new-password"`), and the hint
      `wlP0011f.password.rule` on new. Submit runs `changePasswordProblems`; on any
      problem it sends nothing, sets each field's error, and focuses the first
      invalid field. Messages: `wlP0011b.password.short|long|invalid|mismatch` and
      `wlP0011f.password.current.required|long|invalid`. Then
      `mutate("/auth/password", { current_password, new_password })`. On 204 clear
      the three fields and call `onPasswordChanged()`. On 401 `invalid_credentials`
      set `wlP0011f.password.current.wrong` on the current field and focus it; on
      429 `rate_limited` show `wlP0011b.rateLimited`; otherwise `wlP0011b.failed`.
      Below the form, show `wlP0011b.login.forgot`.
   5. Invitations, instance admin only: `<InvitationManager userId={me.user.id} />`,
      unchanged.
8. `frontend/src/v2/app-settings.tsx` (new): `AppSettingsPage({ me })`. One `h1`
   with `t("wlP0011a.settings")`. Sections:
   1. Reporting defaults (owner decision 1 (a), 2026-12-20): a `<dl>` with reporting currency and time
      zone from `usePreferences`, and a link `wlP0011f.settings.editInProfile` to
      `/app/profile`. Loading shows `wlP0011f.preferences.loading` in each value;
      errors and revision 0 use the same messages and Retry as Profile.
   2. Your data: a list of `Link`s with one-line descriptions: source connections
      (`/app/sources`) and import history (`/app/import`). No legacy archive link
      (see the planner choices). No portfolio control.
   3. Server administration, only when `me.user.role === "instance_admin"`: a visibly
      separate `<section>` (border and its own `h2`
      `wlP0011f.settings.operator.title`), a line `wlP0011f.settings.operator.intro`
      saying these tasks run on the server, not in the browser, and external links
      only, in the `sources.tsx:281-285` style (`target="_blank"`,
      `rel="noreferrer"`, `ExternalLink` icon, `wlP0011c.newTab` screen-reader text).
      Targets (owner decision 4 (a), 2026-12-20) are constants built on
      `https://github.com/gh-slee/kurafolio/blob/main/docs/`:
      `web-v2-identity.md#operator-setup` (installation),
      `web-v2-identity.md#backups-restore-and-rollback` (backup and restore) and
      `web-v2-imports.md#explicit-0004-installation` (data service upgrades and
      backups). No button, input or form in this section.
9. `frontend/src/v2/settings.css` (new), imported by both pages: layout, the
   operator section's separation, `dl` rows and status lines, using the tokens in
   `frontend/src/styles.css`. Import `identity.css` for `Field`. No new colour
   tokens; every state has text, never colour alone. Wraps cleanly at 375 px.
10. `frontend/src/locales/en-CA.json`, `zh-TW.json`, `zh-CN.json`: one contiguous
    block of `wlP0011f.*` keys after the last `wlP0011` key in each, the same keys in
    all three. At least: `notice.passwordChanged` ("Your password was changed. All
    your sessions, including this one and any other devices, were signed out. Sign
    in with your new password."), `language.localOnly`, `preferences.title`,
    `preferences.timeZone`, `preferences.currency`, `preferences.save`,
    `preferences.loading`, `preferences.unavailable`, `preferences.loadFailed`,
    `preferences.saved`, `preferences.languageSaved`, `preferences.conflict`,
    `preferences.invalid`, `preferences.saveFailed`, `preferences.defaults`,
    `account.title`, `account.username`, `appearance.hint`, `password.title`,
    `password.current`, `password.new`, `password.repeat`, `password.rule`
    ("15 to 256 characters."), `password.submit`, `password.current.required`,
    `password.current.long`, `password.current.invalid`, `password.current.wrong`,
    `settings.reporting.title`, `settings.editInProfile`, `settings.data.title`,
    `settings.sources`, `settings.imports`, `settings.operator.title`,
    `settings.operator.intro`, `settings.operator.install`,
    `settings.operator.backup`, `settings.operator.dataService`.
11. `frontend/src/v2/language.tsx` (change): the optional `onChange` of step 6.

### Interfaces (merged, do not change)

- `GET /api/v2/me/preferences` → `{ locale, time_zone, reporting_currency,
  revision }`; `PUT` body `{ locale, time_zone, reporting_currency,
  expected_revision }` → the same shape with `revision + 1`. 409
  `revision_conflict`, 422 `invalid_input`, 404 `not_found` off the `ingestion`
  profile.
- `POST /api/v2/auth/password` body `{ current_password, new_password }` → 204 and a
  cleared cookie (`schemas.py:75-77`, `api.py:473-478`). The transport already
  drops the CSRF token after it (`api.ts` `cookieResets`).
- `GET /api/v2/me` → `user.role` `"instance_admin" | "member"`.

### Tests

Unit tests, `frontend/tests/v2-settings.test.ts` (new) and
`frontend/tests/transport.test.ts` (change):

| AC | Case | Expected |
|---|---|---|
| 02 | `changePasswordProblems("x", "a".repeat(15), "b".repeat(15))` | `{ repeat: "mismatch" }` |
| 02 | `changePasswordProblems("x", "a".repeat(14), "a".repeat(14))` | `{ next: "short" }`, no `repeat` |
| 02 | `changePasswordProblems("", "a".repeat(15), "a".repeat(15))` | `{ current: "required" }` |
| 02 | `currentPasswordProblem("a".repeat(257))`, `("a\0")` | `long`, `invalid` |
| 05 | `writePreferences` when `put` rejects with `V2Error(500, "internal_error")` | rejects with that error; `read` not called |
| (stale revision) | `writePreferences` when `put` rejects with 409 `revision_conflict` | `{ kind: "conflict", latest }`; `put` called once |
| 01 | `DISPLAY_CURRENCIES` | the twelve codes in the server's order |
| 01 | `timeZoneOptions("Etc/GMT+5")` | starts with `"UTC"`, includes `"Etc/GMT+5"`, no duplicates |
| 02 | transport: 401 `invalid_credentials` from `/auth/password` | `V2Error` thrown; no `UNAUTHORIZED_EVENT`; next mutation reuses the CSRF token |
| 02 | transport: 401 `authentication_required` from `/auth/password` | `UNAUTHORIZED_EVENT` dispatched (unchanged) |

Browser tests, `frontend/tests/browser/v2-settings.spec.ts` (new). Mock `/api/v2`
with `page.route` as `v2-identity.spec.ts:62-200` does; keep the fake state in a
test-scope object so a second browser context sees saved values. Copy
`expectAccessible` from `v2-identity.spec.ts:230-244`. Synthetic users
`example-member` and `example-admin` only.

| AC | Case | Expected |
|---|---|---|
| 01 | Member saves zh-TW, `America/Toronto` and `EUR` on Profile; then a new `browser.newContext()` signs in and opens `/app/profile` | PUT body carries `expected_revision: 0`; the new context shows the zh-TW interface and the three saved values |
| 01 | Language change alone on Profile | interface switches before the response; one PUT with the saved zone and currency; `preferences.languageSaved` shown |
| 02 | New and repeat differ | no POST to `/auth/password`; repeat field `aria-invalid="true"` and `aria-describedby` names the message's id; focus on repeat |
| 02 | New password of 14 characters | same, on the new field, message `wlP0011b.password.short` text |
| 02 | Server answers 401 `invalid_credentials` | still on `/app/profile`, signed in; current field shows the wrong-password message |
| 03 | Successful change | URL `/login`; the notice text says other sessions were signed out; three fields were cleared |
| 04 | Member opens `/app/settings` | no "Server administration" region |
| 04 | Admin opens `/app/settings` | region present; 3 links with the three constant `href`s; 0 `button, input, select, textarea, form` inside |
| 05 | PUT answers 500 | alert shown; selects keep the entered values; "Try again" sends the same body and then shows saved |
| 05 | Save with `America/Toronto` and `EUR` answers 500, then the user changes one select; run once for time zone and once for currency | "Try again" is gone, the `saveFailed` alert stays, still one PUT; Save then sends a second PUT with the edited value, the other entered value and `expected_revision: 0`; saved is shown, the alert is gone and the select keeps the edited value |
| 05 | A language change to zh-TW answers 500, then the user changes the time zone | "Try again" is gone, the alert stays, still one PUT; Save sends `zh-TW`, the new time zone and the saved currency, then shows saved |
| (stale revision) | PUT answers 409, GET then returns revision 3 values | form shows the revision 3 values and the conflict alert |
| (loading) | GET held until released | page `h1` and section headings visible, `role="status"` loading text, no text matching `^0$` in either page |
| (unavailable) | GET answers 404 | unavailable message and Retry; password form still submits |
| 06 | Both pages × en-CA, zh-TW, zh-CN × light and dark (`emulateMedia`) × 375 and 1024 px | `expectAccessible` passes (one `h1`, axe clean, no horizontal overflow) |
| 06 | Keyboard | Tab from the `h1` reaches every control in order; each focused control has a visible outline (non-`none` computed `outline-style` or a box-shadow) |

Existing tests: run `v2-shell.spec.ts` and `v2-identity.spec.ts` unchanged. The
identity mock answers 404 for `/me/preferences`, so Profile shows the unavailable
state there and the invitation tests must still pass. If one fails only because a
label is now ambiguous, scope that test's locator to the invitations section and
explain it in the PR.

### Do not touch

- Any Python file, API route, schema, migration or OpenAPI document.
- `saveReportingCurrency`, `analysisCurrency` and the analysis toolbar behaviour.
- `invitations.tsx` behaviour, the shipped Settings page (`frontend/src/App.tsx`)
  and its locale keys.
- No new persistent browser storage beyond `kurafolio-v2-locale` and
  `kurafolio-theme`; never store preferences, usernames or passwords in browser
  storage.
- No session list, source enablement, backup operation or second-portfolio control.

### Stop and ask if

- A merged interface differs from Context or Interfaces above (route, field name,
  error code or status).
- The password change must not end the current session, or the server answers
  anything other than 204 on success.
- A test needs a real instance, a real account or data beyond the synthetic mocks.
- `Intl.supportedValuesOf` is missing in the supported browsers, or a zone the
  browser lists is refused by the server in a test.


## Plan

- [x] Shared modules: preferences writer and options, `use-preferences.ts`, password
      checks, transport answer for a wrong current password, login notice (steps 1-5),
      with their unit tests.
- [x] Shell wiring: both routes, password-changed sign-out, server language at
      sign-in and the saving sidebar language (step 6, step 11).
- [x] Profile page with all states (step 7).
- [x] App Settings page with the operator section (step 8).
- [x] Styles and the `wlP0011f` locale block in all three catalogs (steps 9-10).
- [x] Browser spec `v2-settings.spec.ts`; run the existing V2 browser specs. No README
      screenshot is affected.
- [x] Withdraw "Try again" after a time zone or currency edit (step 7.2, "Edit after a
      failed save"), with its two AC-05 browser test rows.

## Decisions needed

All five are resolved. On 2026-12-20, in the orchestrator session, the owner chose
the recommended option (a) for each of items 1-4. On 2026-12-28, in the orchestrator
session, the owner chose the recommended option (a) for item 5. The Build plan
follows these answers.

1. **What "reporting defaults" on App Settings holds.** Resolved 2026-12-20 by the owner in the orchestrator session: (a). The only server-stored
   reporting values are the reporting currency and time zone, which Profile already
   edits. No V2 contract has report language or a Bitcoin cost policy.
   - (a) Show the current reporting currency and time zone read-only, with a link to
     change them in Profile. One edit place; no new contract. **Recommended; chosen by the owner.**
   - (b) Make the currency and time zone editable on both pages through the same
     request. More convenient, but two forms for one value and two conflict paths.
   - (c) Leave the section out until a V2 contract adds data settings. Smallest, but
     drops a listed item.
   Scope: (a) and (c) as planned; (b) adds a second form and tests.
2. **When a language change on Profile is saved.** Resolved 2026-12-20 by the owner in the orchestrator session: (a). Requirements say the language
   "applies at once and is saved"; AC-01 says "change ... and save".
   - (a) The language applies at once and saves at once on its own; the Save button
     saves the time zone and currency. What the user sees is always what is stored.
     **Recommended; chosen by the owner.**
   - (b) The language applies at once as a preview and is stored only with the Save
     button. One save action, but leaving the page unsaved leaves this browser in a
     language that is not saved.
   Scope: same size either way.
3. **How the saved language reaches other screens.** Resolved 2026-12-20 by the owner in the orchestrator session: (a). The V2 language is stored in this
   browser only (`kurafolio-v2-locale`), and the sidebar switcher changes only that.
   The owner decided on 2026-11-12 (APP-011E) that the server stores the language "so
   a second device behaves the same".
   - (a) After sign-in the shell applies the saved language; the signed-in sidebar
     switcher also saves it. **Recommended; chosen by the owner.** It changes APP-011A shell behaviour and
     `language.tsx`.
   - (b) Apply the saved language at sign-in; the sidebar stays browser-only, so a
     sidebar change is lost at the next sign-in.
   - (c) Profile shows the saved value but the shell never applies it. Smallest, but a
     second device does not behave the same.
4. **Where the operator links point.** Resolved 2026-12-20 by the owner in the orchestrator session: (a). No single V2 operator guide exists, and the
   instance serves no documentation.
   - (a) Three links to the repository's GitHub `main` documents, as the Plugin Store
     already does (`sources.tsx:42-43`): `web-v2-identity.md#operator-setup`,
     `web-v2-identity.md#backups-restore-and-rollback` and
     `web-v2-imports.md#explicit-0004-installation`. **Recommended; chosen by the owner.**
   - (b) One link to a new operator guide page, filed as a docs follow-up first.
     Cleaner for operators, but this ticket waits for it.
   - (c) Plain text naming the documents, no links. Works offline; one more step for
     the admin.
5. **What "Try again" does after a later edit.** Resolved 2026-12-28 by the owner in
   the orchestrator session: (a). Raised by the independent review of repair round 4
   (finding Q3, Low). Step 7.2 said "Try again" resubmits the same values but was
   silent on a time zone or currency edit made after the failure. The retry sent the
   old values, discarded the newer edit and said "Preferences saved."
   - (a) Once the user changes the time zone or currency, "Try again" disappears and
     Save sends the current values. A retry still only resubmits the same values.
     **Recommended; chosen by the owner.**
   - (b) "Try again" sends the current values instead of the failed ones.
   - (c) Leave it as it is and file a follow-up ticket.

## Handoff

- State: Review repair round 5 complete and independently reviewed at `4e87948` with no blocking finding; status `done`, `pr: https://github.com/gh-slee/kurafolio/pull/221`. Q1, Q2 and Q3 resolved; AC-APP-011F-01..06 pass; plan amendment round 1 is planning-only and implemented as written; merge clean. R1 remains an open Low known limitation, from code reading and not run: after a failed Profile save, a sidebar language change leaves an outdated "Try again" (`profile.tsx:417-435`, `shell.tsx:176-211`), so retrying can hit the normal conflict message, or, if the sidebar save also failed, store the earlier language. It awaits the owner's decision to accept it or file a follow-up and is not accepted here. R2 (Info): this Handoff and the PR body record the round 5 review, new head and new image evidence. R3 (Info): locale keys `wlP0011f.settings.sources` and `wlP0011f.settings.imports` are unused; kept because the Build plan lists them. Optional focus refinements (return focus to the password field where Enter was pressed after a 500/429, or add a 401-then-500 test) were not taken. Awaiting owner-approved push and PR body update; no push or PR action taken here.
- Next step: Owner approves push of `ticket/app-011f-add-the-v2-app-settings-and-profile-page` and the PR body update in `work/app-011f-pr-body.md`; the post-commit image check receipt is under `work/pr-images/`.
- Verify: review at `4e87948` ran `spec`, `pr-check`, `tickets.py check`, PR body structure check, `npm --prefix frontend run build`, unit 99/99, `check:source`, `format:check`, and 57/57 browser tests (v2-settings, v2-shell, v2-identity), plus five focus/retry tests repeated 8 times (40/40); Q1 CPU-throttling measurement NOT RUN (reviewer probe not permitted), full browser suite, Python suite, publication guards and new image build NOT RUN by the reviewer. Round 5 full checks on the merged tree at `b8d3658`: frontend build PASS, unit 99 tests, check:source 82 files/0 violations, format:check PASS, full browser suite 157 tests (including 33 `v2-settings.spec.ts`), check_language 720 files/0 violations, publication worktree/staged/all-history 0 violations (919 files each, 434 commits), tickets check 194 tickets/0 errors, spec matches with gated sections unchanged. Frontend suites were not rerun after the round 5 review because only `tickets/APP-011F.md` changes in this final commit. Final ticket-only commit checks: `tickets.py check`, `spec --base origin/main`, `pr-check` (PASS after this commit), `check_language.py`, `check_publication.py --worktree`/`--staged`/`--all-history` and `check_pr_image.py` with its receipt under `work/pr-images/`. Full Python suite not run because this ticket changes no Python files. Browser runs need `KURAFOLIO_TEST_PYTHON` pointing at the repository `.venv/bin/python`.
- Gotchas: Q1/Q2: `useFocusReturn(busy, preferred)` clears the preferred target on settle and only restores focus when `document.activeElement` is body or null, so a 401 focuses the current-password field when focus dropped but leaves Appearance focused when the user moved there. The two AC-06 browser tests are deterministic against round 4 code: the 401 repeat test runs rAF callbacks as microtasks, and the moved-focus test waits 150 ms; both failed on round 4 code. Q3: both time zone and currency `onChange` handlers call `setRetry(null)` without touching `alertKey`; new AC-05 tests cover Save failure for both fields and language-save failure. P1 pending-save disable and focus capture stay. P2: 500/429 failures return focus to Update password; 401 uses the preferred current-password target. Earlier round fixes remain: L1, N1, O1, O2 with focusable headings, sidebar pre-read choice, destination names/hint, zh session wording, admin/error/375 px keyboard coverage, I1 answer and I2 reload test. Earlier test-only deviations remain the scoped invitation alert locator in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`. No legacy archive link and no README screenshot refresh, per the Build plan.
- Open questions: R1 (Low, not blocking): owner to accept the sidebar language after a failed Profile save leaving an outdated "Try again" as a known limitation or file a follow-up; not accepted. Decisions needed 1-4 were resolved by the owner on 2026-12-20 (option (a) each) and implemented; item 5 was resolved by the owner on 2026-12-28 (option (a)) and implemented in round 5; the spec and gated sections were not changed.

## Log

- 2026-11-10 planner: created from the UI/UX feature inventory (tickets/UX_FEATURE_INVENTORY.md).
- 2026-11-12 planner: owner approved Gate A on 2026-11-12 and released the ticket (status ready).
- 2026-11-18 claude-code/opus-5.5: ENG-113 migrated this ticket to the spec format without changing any wording: moved "Expected behaviour", "Scope" and "Implementation notes" from Context into Requirements and numbered the acceptance criteria AC-APP-011F-01 to 06. Spec hash sha256:d5ad3972d46a3b9c06b503d92c39cfc5bd5ff9874c528b8a894de73dac3bed7d, awaiting the owner's confirmation.
- 2026-11-18 claude-code/opus-5.5: the owner confirmed the migrated text of this ticket in conversation with "Confirm all 29", the batch listed in ENG-113 decision 3; `spec_approved` records sha256:d5ad3972d46a3b9c06b503d92c39cfc5bd5ff9874c528b8a894de73dac3bed7d.
- 2026-12-20 opencode/opus-5.5: wrote the first Build plan from `main` at `cd785aa`, added a rechecked Context section and recorded Decisions needed 1-4 for the owner. Gated sections unchanged.
- 2026-12-20 opencode/opus-5.5: recorded the owner's answers to Decisions needed 1-4, given in the orchestrator session on 2026-12-20: option (a) for each (read-only reporting defaults with a Profile link; the language applies and saves at once; the shell applies the saved language and the signed-in sidebar saves it; three GitHub `blob/main` operator doc links). Build plan and Handoff updated to match. Gated sections unchanged.
- 2026-12-20 opencode/opus-5.5: plan PR https://github.com/gh-slee/kurafolio/pull/218 opened from `plan/APP-011F` with the owner's approval.
- 2026-12-21 opencode/deepseek-flash: claimed APP-011F after plan PR #218 merged; started Build plan steps 1-5 (shared modules and unit tests).
- 2026-12-21 opencode/deepseek-flash: build complete. Steps 1-11, locale blocks, styles and tests done; frontend build, 95 unit tests, check:source, format check and all 137 browser tests pass. Implemented by opencode/deepseek-flash; independent review NOT RUN (orchestrator starts the reviewer after PR creation); 0 review repair rounds so far. No spec or Build plan behaviour gap found; test-only deviations are the scoped invitation alert in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`. PR pending owner-approved publication.
- 2026-12-21 opencode/opus-5.5: independent review of PR #221 at 0a94b87: AC-APP-011F-01..06 pass; 1 Medium (empty pr:, pr-check fails), 5 Low (language save race on Profile, sidebar choice reverted while the first read is pending, import/sources link wording, zh "window" wording, AC-06 admin/error-state test gaps), 2 Info; unit 95/95, check:source, format, tsc, language check and 40/40 browser tests (v2-settings, v2-shell, v2-identity) pass; full browser suite, Python suite and PR image check not run.
- 2026-12-21 opencode/deepseek-flash: done. Pull request https://github.com/gh-slee/kurafolio/pull/221. Outcome: implemented by opencode/deepseek-flash, reviewed by opencode/opus-5.5, 1 review repair round; M1 fixed (pr URL set and pr-check passes), L1-L5 fixed (language select and Save disabled while a save is pending, sidebar choice kept before first read, destination names and truthful hint, zh session wording, admin/error/375 px keyboard tests), I1 answered (Retry kept on 404 because the Build plan requires one Retry button for both read errors), I2 fixed with a reload test. No spec or Build plan behaviour gap found; first-build test-only deviations are the scoped invitation alert locator in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`.
- 2026-12-22 opencode/opus-5.5: independent re-review of PR #221 repair round at c82e4b5: M1 and L1-L5 resolved, I1 answered, I2 resolved; AC-APP-011F-01..06 pass; 1 new Low (N1: focus drops to body when the Profile language select is disabled during a save); spec matches, pr-check, unit 95/95, check:source and 44/44 browser tests (v2-settings, v2-shell, v2-identity) pass; full browser suite, Python suite and PR image check not run.
- 2026-12-22 opencode/deepseek-flash: done. Pull request https://github.com/gh-slee/kurafolio/pull/221. Outcome: implemented by opencode/deepseek-flash, reviewed by opencode/opus-5.5, 2 review repair rounds; round 2 fixed N1 (focus returns to the Profile language select after a pending save finishes, keeping the pending-save disable that prevents stale-revision double saves; keyboard browser test asserts one save with expected_revision 0 and focus restoration); M1, L1-L5, I1 and I2 remain resolved/answered. No spec or Build plan behaviour gap found; first-build test-only deviations remain the scoped invitation alert locator in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`.
- 2026-12-23 opencode/opus-5.5: independent check of PR #221 repair round 2 at 498e13d: N1 resolved, L1 holds; AC-APP-011F-01..06 pass; 1 new Low (O1: Save button disabled during pending save drops keyboard focus to body, from code reading, not run in a browser) and 1 Info (O2: Retry unmount drops focus, predates this round); spec matches, pr-check, build, unit 95/95, check:source, format and 27/27 browser tests (v2-settings, v2-shell) pass; full browser suite, Python suite, PR image check and CI not checked.
- 2026-12-23 opencode/deepseek-flash: done. Pull request https://github.com/gh-slee/kurafolio/pull/221. Outcome: implemented by opencode/deepseek-flash, reviewed by opencode/opus-5.5, 3 review repair rounds; round 3 fixed O1 and O2 with one shared focus-return hook restoring Save/language/Retry focus and falling back to focusable section headings when the starting control unmounts; M1, L1-L5, N1, I1 and I2 remain resolved/answered. No spec or Build plan behaviour gap found; first-build test-only deviations remain the scoped invitation alert locator in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`.
- 2026-12-28 opencode/deepseek-flash: took over the stale opencode/deepseek-flash claim (last heartbeat 2026-12-23) with no process writing in the worktree; review repair round 4 in progress (P1 pending-save disabling for time zone and currency with focus retention, P2 keyboard focus after a failed password submit, P3 PR body and Handoff refresh).
- 2026-12-28 opencode/opus-5.6: independent review of PR #221 repair round 3 at 28fe4db: O1 and O2 resolved, AC-APP-011F-01..06 pass; 1 new Low P1 (time zone and currency stay editable while a preferences save is pending and a successful save overwrites the draft; pending language save focus handling), 1 new Low P2 (pressing Enter on Update password disables the focused button and a 500 or 429 answer leaves focus on body) and 1 Info P3 (PR body and Handoff still say round 3 is unpushed and say "both" repair rounds); full browser suite, Python suite and PR image check not run.
- 2026-12-28 opencode/deepseek-flash: done. Pull request https://github.com/gh-slee/kurafolio/pull/221. Outcome: implemented by opencode/deepseek-flash, reviewed by opencode/opus-5.5 and opencode/opus-5.6, 4 review repair rounds; round 4 fixed P1 (time zone and currency disabled while a preferences save is pending, focus restored to the select the user was on without taking focus from another focused control, unsaved edits kept across a language save) and P2 (failed password submit returns focus to the submit button while 401 still focuses the current-password field), added held-PUT and 500/429 browser tests, and refreshed the PR body and Handoff; round 4 has not yet had independent review; M1, L1-L5, N1, O1, O2, I1, I2 and P3 remain resolved/answered. No spec or Build plan behaviour gap found; first-build test-only deviations remain the scoped invitation alert locator in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`.
- 2026-12-28 opencode/opus-5.6: Plan amendment (round 1), class `owner`. Question (independent review of repair round 4, finding Q3, Low): what "Try again" does when the time zone or currency is edited after a failed preferences save. Basis: owner: chose the option "Withdraw Try again after an edit (Recommended)" in the orchestrator session on 2026-12-28 (translated from Chinese), described as: once the user changes the time zone or currency, "Try again" disappears and Save sends the current values; a retry still only resubmits the same values. The failure alert stays until the next save, following the merged V2 form alerts (`frontend/src/v2/auth-pages.tsx`). Amended Build plan step 7.2 and its AC-05 test rows, the Plan, Decisions needed item 5 and the Handoff; status set to `in_progress`. Gated sections unchanged; no code changed.
- 2026-12-28 opencode/opus-5.6: independent review of PR #221 repair round 4 at a9588b7: P1 and P3 resolved, P2 resolved for 500 and 429, AC-APP-011F-01..06 pass; 3 new Low: Q1 (401 invalid_credentials focus can land on Update password instead of the current-password field because the animation frame races React re-enabling the field; 7 of 40 runs at 6x CPU throttling), Q2 (with the password request held and focus moved to Appearance, a 401 pulls focus to the current-password field), Q3 (Try again discards edits made after a failed save, answered by Build plan amendment round 1); full browser suite, Python suite and PR image check not run.
- 2026-12-28 opencode/deepseek-flash: done. Pull request https://github.com/gh-slee/kurafolio/pull/221. Outcome: implemented by opencode/deepseek-flash, reviewed by opencode/opus-5.5 and opencode/opus-5.6, 5 review repair rounds; round 5 fixed Q1 (one focus mechanism with a preferred 401 target set before the pending state ends; current-password field focused when focus dropped to body, no animation frame), Q2 (401 moves focus only when it dropped to body, not from Appearance) and Q3 (first time zone or currency edit after a failed save withdraws Try again while the alert stays; Save sends the edited values; the Build plan was silent on edits after a failed save, answered by plan amendment round 1), with browser tests including deterministic 401 focus coverage; round 5 has not yet had independent review; M1, L1-L5, N1, O1, O2, I1, I2, P1, P2 and P3 remain resolved/answered. No other spec or Build plan behaviour gap found; first-build test-only deviations remain the scoped invitation alert locator in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`.
- 2026-12-28 opencode/opus-5.6: independent review of PR #221 repair round 5 at 4e87948: no blocking finding; Q1, Q2 and Q3 resolved; AC-APP-011F-01..06 pass; plan amendment round 1 planning-only and implemented as written; merge clean; spec, pr-check, tickets check, PR body structure check, build, unit 99/99, check:source, format:check and 57/57 browser tests (v2-settings, v2-shell, v2-identity) pass, plus five focus/retry tests repeated 8 times (40/40); Q1 measurement under CPU throttling NOT RUN (reviewer probe not permitted), full browser suite, Python suite, publication guards and new image build NOT RUN. 1 open Low R1 (after a failed Profile save, a sidebar language change leaves an outdated "Try again"; code reading, not run): known limitation awaiting the owner's decision to accept it or file a follow-up, not accepted. 2 Info: R2 refresh the PR body with this result, new head and image evidence; R3 locale keys wlP0011f.settings.sources and wlP0011f.settings.imports are unused, kept because the Build plan lists them. Optional focus refinements (return focus to the password field where Enter was pressed after a 500/429; add a 401-then-500 test) not taken.
- 2026-12-28 opencode/deepseek-flash: done. Pull request https://github.com/gh-slee/kurafolio/pull/221. Outcome: implemented by opencode/deepseek-flash, reviewed by opencode/opus-5.5 and opencode/opus-5.6, 5 review repair rounds; round 5 review found no blocking finding, Q1, Q2 and Q3 resolved, AC-APP-011F-01..06 pass, plan amendment planning-only and implemented as written, merge clean; the Build plan was silent on edits after a failed save, answered by plan amendment round 1; R1 remains an open Low known limitation awaiting the owner's decision to accept it or file a follow-up and is not accepted here; R3 answer is that the unused keys wlP0011f.settings.sources and wlP0011f.settings.imports stay because the Build plan lists them; optional focus refinements not taken; M1, L1-L5, N1, O1, O2, I1, I2, P1, P2, P3, Q1, Q2 and Q3 remain resolved/answered. No other spec or Build plan behaviour gap found; first-build test-only deviations remain the scoped invitation alert locator in `v2-identity.spec.ts` and the stateful preference PUT plus reload wait in `v2-shell.spec.ts`.
