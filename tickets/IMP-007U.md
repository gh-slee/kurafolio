---
id: IMP-007U
title: Add the authenticated V2 upload route
priority: P0
status: done
type: feature
parent: IMP-007
depends_on: [IMP-007E, IMP-007O]
resources: [v2-import-routes, identity-api]
risk: high
size: M
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q31)"
review: independent
branch: ticket/imp-007u-add-the-authenticated-v2-upload-route
pr: https://github.com/gh-slee/kurafolio/pull/154
spec: docs/specs/imp-007-r7/spec.md
spec_approved: sha256:7c71ffd934cd5c7ea24177c16d437fd19beec5b34b22bd55c5c1cf8acd958e90
updated: 2026-12-06
---

# IMP-007U: Add the authenticated V2 upload route

## Goal

Let a signed-in user upload one CSV for a member of an import set through `PUT /api/v2/import-sets/{set}/members/{member}/raw` on the `ingestion` profile. The route refuses a request before it reads any body byte, receives the file within the r7 size and time bounds, and hands the bytes to the import worker with a one-use token; the client then polls the set. This route moved out of IMP-007E on 2026-11-20.

## Context

- Filed on 2026-11-20 when the owner moved the upload route out of IMP-007E (plan pull request #87). The earlier upload design, IMP-007E's Build plan Part E, is in that pull request at commit `95762ce`; the planner of this ticket checks it against the merged IMP-007E and IMP-007O code before reusing it.
- Acceptance IDs moved from IMP-007E: AC-IMP-007U-04 was AC-IMP-007E-04, AC-IMP-007U-05 was AC-IMP-007E-06 and AC-IMP-007U-06 was AC-IMP-007E-08 (widened to the token and the context). AC-IMP-007U-01, -02, -03, -07 and -08 apply IMP-007E's AC-01, -02, -03, -05 and -09 to this route.
- Findings from `main` at `d902717` (carried from the IMP-007E plan):
  - The worker frame (`POST /internal/v1/handoffs` in [protocol-appendix.md](../docs/specs/imp-007-r7/protocol-appendix.md)) carries the `Handoff` metadata, then the member's context bytes, then the raw bytes, and `runner_client.pack_input(..., schema='Handoff')` checks all three. The bind step of `reserve_member_v1` returns only the context digest and length; IMP-007O adds the bytes under a private key.
  - `reserve_member_v1` with `action: reserve` requires `expected_set_revision`, but the frozen request is `RAW_BINARY` and `query_semantics` gives it no query keys. The owner chose the answer in Requirements (IMP-007E D3, option (a)).
  - For unsafe methods, `Boundary.request` reads and parses a JSON body before the route runs (`web_v2/api.py:252-283`) and answers an octet-stream body with 415. The upload route needs its own Boundary branch.
  - `web_v2/imports.py` already has `upload_length` and the bounded reader `receive_raw`.
  - A worker checks a hand-off token as `sha256(bytes.fromhex(token))` in hex (`ingestion_schema.py:4660`).
  - The hand-off settings (worker URL and DNS name, instance ID, and the API's TLS files, with the client certificate URI `urn:wealth-ledger:instance:<instance_id>:peer:api`) and their `serve` flags are this ticket's. IMP-007E adds only `--worker-role`.
  - The IMP-007F plan (PR #86) answers a hand-off with 202 and a `HandoffAck`, or with status `contracts.ERROR_STATUS[code]` and the body `{"code": <code>}`.
- Rechecked by the planner on `main` at `1e954d9` (2026-12-03). The Build plan below uses these facts, not the `d902717` ones where they differ:
  - Dependencies: IMP-007E (#115), IMP-007O (#103) and IMP-007F (#116) are `done` and merged. The Requirements line "Until IMP-007F merges, test against a fake worker endpoint" is gated text and stays; the plan still uses a scripted worker endpoint for the answer cases and adds one real-PostgreSQL case that calls the real `claim_member_v1` with the token the route sends. IMP-007Q (late-proof release) and IMP-007S (instance activation) are still `ready`, so the docs describe today's slot behaviour and the tests activate the synthetic instance the way `tests/test_postgres_import_routes.py` already does.
  - The JSON body read in `Boundary.request` is now `web_v2/api.py:290-323`. For an unsafe import request, `Boundary` also calls `auth.imports.admit(principal, 'control')` (`:279`) before that read. The raw route is not in `IMPORT_DYNAMIC` (`:43-49`), so it is 404 on every profile today, and `create_app` drops the `RAW_BINARY` route before `install_import_openapi` (`:536`).
  - `request.state.source_deadline` is `entered + 20` seconds (`:289`). A bind after up to 30 seconds of reception cannot use it.
  - The bind result carries the context bytes under `context_unpadded_base64` (`ingestion_schema.py:2794`, IMP-007O), standard base64 alphabet, no padding, no line breaks. The bind keys besides it are exactly the 12 `Handoff` keys other than `handoff_token` (`BIND_KEYS` in `tests/test_postgres_migration.py:29`). The reserve keys are `action`, `set_id`, `member_id`, `lease_id`, `fence`, `raw_deadline` and `offer_expires_at` (`RESERVE_KEYS`, `:31`).
  - The token digest the worker functions compare is `encode(sha256(decode(p_token,'hex')),'hex')` (`ingestion_schema.py:4797`), the same rule as before.
  - `reserve` opens an unbound offer that expires 30 seconds after reserve; `bind` must come before that and before the 120-second raw deadline, from the same session, and extends the offer to at most 60 seconds (`ingestion_schema.py:2742-2790`). Every refusal of `reserve_member_v1` rolls back its quota change.
  - Slot release on `main`: the sweep inside `claim_plan_v1` (run by a live worker) moves a member whose lease and raw deadline have passed to `reupload_required`. It releases the raw slot only for an attempt that was never bound, 120 seconds after reserve (`ingestion_schema.py:3343-3367`). A bound attempt that the worker never finished keeps the slot until `cleanup_set_v1` after cancel or expiry. No gateway function lets the API mark a member `reupload_required` itself. The r7 line "Before handing off, disconnect discards raw and marks member REUPLOAD_REQUIRED" ([ingestion-api.md](../docs/specs/imp-007-r7/ingestion-api.md)) is met by that sweep at the raw deadline, not by an API call.
  - The merged worker (`ingestion/handoff_server.py`, `ingestion/worker.py:240-326`) answers 202 with a `HandoffAck` whose outcome is `owned`, `already_owned` or `reupload_required` (it never sends `stage_already_admitted`, which the DTO still allows). Refusals are `{"code": c}` with status `ERROR_STATUS.get(c, 422)`, so codes outside the map (`source_unavailable`, `lease_margin`) arrive as 422. It also sends 500 `internal_error`, 404 and 405 for other paths and methods, 401 `authentication_required` and 409 codes from `claim_member_v1`, and 429 `import_busy` when its own eight attempt slots are full. A failed TLS handshake or peer check closes the connection with no response.
  - `PeerTLS.context()` turns on host name checking for a client, so the API must give `peer_dns` as the TLS server name even when the URL host is an address. `tests/test_ingestion_worker.py` has `make_peers`, `native_context`, `parser2_context` and `handoff_metadata` helpers, and `HandoffServer` takes any handler, so it serves as the scripted worker.
- `import_busy` on an upload: `reserve_member_v1` answers it both for an exhausted raw rate window (10 reservations in 300 seconds) and for the user's one held raw slot. With the SQL on `main`, a slot whose release could not be proved is freed only when its set ends. The owner chose IMP-007Q (late-proof release) for that on 2026-11-20; until it lands, the docs describe today's behaviour.
- `resources` holds `identity-api` because the route edits `web_v2/api.py`, `config.py` and `__main__.py`, the files IMP-007E, APP-011I and APP-011E also change.

## Requirements

- Frozen r7 contract bundle, the contract approved as "IMP-007 spec r7": [docs/specs/imp-007-r7/](../docs/specs/imp-007-r7/README.md) (index sha256:75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7; the index lists the SHA-256 of each file), notably [spec.md](../docs/specs/imp-007-r7/spec.md), [sql-appendix.md](../docs/specs/imp-007-r7/sql-appendix.md), [sql-inventory.json](../docs/specs/imp-007-r7/sql-inventory.json), [contract-appendix.md](../docs/specs/imp-007-r7/contract-appendix.md) and [acceptance.md](../docs/specs/imp-007-r7/acceptance.md).
- Real-PostgreSQL tests need the explicit isolated environment; a skipped test is not acceptance. Use the claim's `isolation_id` and `port_base`.

### What to build

One route, under the ingestion profile only. On an `identity` or `sources` instance it does not exist (404), as the source routes behave today in `web_v2/api.py`.

| Route | Purpose | Answer |
|---|---|---|
| `PUT /api/v2/import-sets/{set}/members/{member}/raw` | Upload one CSV as `application/octet-stream` | 202 after bounded reception and hand-off to the worker; the client then polls the set |

Rules that reviewers will check:

- Order of checks on upload: route, method and headers first; then session, origin and CSRF; then the database reservation (`reserve_member_v1`); only then read the body. Never read a body for a request that will be refused.
- Upload body: exactly one `Content-Length`, 1 to 10,485,760 bytes; no multipart, `Content-Encoding` or `Transfer-Encoding`; 30 seconds total and 5 seconds idle. Missing length is 411, both length and chunked is 400, an encoding is 415, too large is 413. `web_v2/imports.py` (`receive_raw`) already implements the bounded reader; call it, do not write another.
- The route reads the set's current `revision` with `read_set_v1` right before `reserve_member_v1` (`action: reserve`) and passes it as `expected_set_revision`. The wire contract does not change: the request stays `RAW_BINARY` with no query keys.
- The hand-off of received bytes to the worker uses the one-use token from `reserve_member_v1` and the client in `src/kurafolio/ingestion/runner_client.py`. Until IMP-007F merges, test against a fake worker endpoint; the route's contract does not change when the real worker arrives.
- The frame's context bytes come from the bind result of `reserve_member_v1` as IMP-007O changes it. The API removes that private key before it validates the `Handoff` metadata.
- Errors carry a code only, with the status `wire-contracts.json` gives it. No file content, path, connection string, parser message, hand-off token or member context reaches a response or a log line.
- `import_busy` (429) has two causes on this route: the user's raw rate window is used up, or the user's one raw slot is held. The route sends the one code with the existing generic message and never picks a message per cause. `docs/web-v2-imports.md` lists both causes and what the client does for each.
- Rate limits are admitted inside the SQL functions (the raw bucket inside `reserve_member_v1`). Do not add a second limiter in Python.
- The exact DTOs and the status code for each error are in [wire-contracts.json](../docs/specs/imp-007-r7/wire-contracts.json) in the r7 bundle, and the route in [ingestion-api.md](../docs/specs/imp-007-r7/ingestion-api.md). Do not invent field names, because APP-011D builds its page on them.

## Acceptance criteria

- [ ] AC-IMP-007U-01: The route exists on the ingestion profile, appears in `/api/v2/openapi.json` with an `application/octet-stream` request body and its `SetResult` response, and is absent on the `identity` and `sources` profiles.
- [ ] AC-IMP-007U-02: The route calls only r7 SQL functions; it writes no table directly.
- [ ] AC-IMP-007U-03: Unauthenticated, cross-tenant and stale-set uploads are refused.
- [ ] AC-IMP-007U-04: Upload size/time bounds and raw-byte retention follow r7.
- [ ] AC-IMP-007U-05: A refused upload (no session, wrong origin, missing CSRF token, no reservation) is answered without reading the body; a test proves it with a body that would fail if read.
- [ ] AC-IMP-007U-06: No response or log line in the test run contains bytes of an uploaded file, the hand-off token or the member context.
- [ ] AC-IMP-007U-07: HTTP tests cover the route, each refusal and each hand-off answer of the worker.
- [ ] AC-IMP-007U-08: `docs/web-v2-imports.md` lists the upload route, its error codes, the hand-off settings the operator supplies, and both causes of `import_busy` with the client's action for each.

## Build plan

- Based on: `main` at `1e954d9` (after IMP-007V, #136).
- Tier: `frontier`, `risk: high`, `review: independent`. The reviewer model's fresh-context QA review and a second Architect review are required before the owner's review (tickets/README.md, "Reviews").
- One pull request. No SQL, migration, provider, DTO or wire change.

### Before you claim

1. `git fetch origin`, then `python3 scripts/tickets.py spec IMP-007U`. It must report `MATCHES` with `spec_approved` sha256:7c71ffd934cd5c7ea24177c16d437fd19beec5b34b22bd55c5c1cf8acd958e90. If it reports `CHANGED`, do not build; tell the owner.
2. Check what moved since `1e954d9`: `git log 1e954d9..origin/main -- src/kurafolio/web_v2 src/kurafolio/ingestion/handoff_server.py src/kurafolio/ingestion/worker.py src/kurafolio/ingestion/runner_client.py src/kurafolio/persistence/ingestion_schema.py src/kurafolio/persistence/ingestion_store.py`. Line numbers below are from `1e954d9`; re-find them by name. Stop and ask if the bind or reserve result keys, the worker's hand-off answers or `Boundary`'s import branch changed in substance (for example IMP-007Q changing `worker.py` hand-off code).

### Design choices made in this plan

These are planner choices inside the approved text. A reviewer checks them; they need no owner decision.

1. **Hand-off settings are optional, all or none.** `ingestion` already serves reads, decisions, analysis and preferences without a worker, and about 20 test sites and the serve examples in `docs/web-v2-analysis.md` build `ingestion` settings without hand-off values. Without the six hand-off flags the upload route still exists (AC-01) and answers 503 `import_runner_unavailable` after the session, origin and CSRF checks, before any SQL call and without reading the body. Giving some but not all six flags, or any of them on `identity` or `sources`, refuses startup.
2. **No rate admission call on the upload.** `Boundary` skips `auth.imports.admit` for this route. The raw bucket inside `reserve_member_v1` is the only limiter (Requirements: no second limiter). `read_set_v1` before reserve is not charged to the read bucket. A refused reserve rolls back its raw count, so refused uploads are bounded by `Boundary`'s 8-request limit and the session checks, not by a rate window; that is the tradeoff of skipping `admit`.
3. **Fresh deadlines.** Each SQL call and the hand-off get their own 20-second monotonic deadline, taken right before the call. Reception keeps the 30-second total measured from `Boundary` entry.
4. **Worker `import_busy` becomes 503 `import_runner_unavailable`.** The worker's own slot limit is not one of the two documented `import_busy` causes, and a retry would not help: after bind the user's raw slot stays held. Only the codes in the pass-through set below keep their status.
5. **TLS server name is `peer_dns`.** The API connects to the URL's host and port, wraps the socket with `server_hostname=peer_dns`, then runs `PeerTLS.verify_peer` before it sends the request line.
6. **No new log line.** Neither the route nor the hand-off client logs anything. AC-06 then rests on the existing handlers.

### Files

- `src/kurafolio/web_v2/config.py`:
  - New frozen, slotted dataclass `HandoffSettings` (fields below).
  - `Settings` gains `handoff: HandoffSettings | None = field(default=None, kw_only=True, repr=False)`. `__post_init__` refuses a non-`None` `handoff` unless `schema_profile == 'ingestion'` and refuses any value that is not a `HandoffSettings`. `from_files(..., handoff=None)` passes it through.
- `src/kurafolio/web_v2/__main__.py`: six `serve` flags, `--handoff-url`, `--handoff-peer-dns`, `--handoff-instance-id`, `--handoff-ca-file`, `--handoff-cert-file` and `--handoff-key-file` (the last three `type=Path`). If any is given, all six are required and `--schema-profile ingestion` is required; otherwise `arguments.error(...)`, as `--no-reference-fetch` does today. Build `HandoffSettings` and pass it to `Settings.from_files`.
- `src/kurafolio/web_v2/handoff.py` (new): the hand-off client `post_handoff`.
- `src/kurafolio/web_v2/api.py`: the raw path in `IMPORT_DYNAMIC`, the upload branch in `Boundary.request`, the upload route in `create_app`, and the raw route in the OpenAPI install.
- `src/kurafolio/web_v2/schemas.py`: `import_openapi_extra` gets a `RAW_BINARY` branch.
- `tests/test_web_v2_import_upload.py` (new): database-free tests. The name matches the CI step that runs `test_web_v2_import*.py`.
- `tests/test_postgres_import_routes.py`: new gated methods in `ImportRoutesPostgresTests`; `setUpClass` gives the worker role a password so one test can call `claim_member_v1`.
- `tests/test_web_v2_imports.py`: two IMP-007E assertions that pin the raw route as 404 change (below). Nothing else in that file changes.
- `.github/workflows/ci.yml`: the `postgres` job's `--expect-skipped 181` becomes `181 + N`, where N is the number of new gated test methods you add to `tests/test_postgres_import_routes.py`. Update the count only; the `postgres-ingestion` step for that file keeps `--expect-skipped 0`.
- `docs/web-v2-imports.md`, `docs/capability-status.md`: Part F.
- `tickets/IMP-007U.md`: status, Handoff, Log.

### Part A: hand-off settings

```python
@dataclass(frozen=True, slots=True)
class HandoffSettings:
    url: str            # https://host:port, explicit port, no user, path, query or fragment
    peer_dns: str       # the worker certificate's single DNS name
    instance_id: str    # canonical UUID, codec.validate(value, 'UUID')
    ca_file: Path = field(repr=False)
    cert_file: Path = field(repr=False)
    key_file: Path = field(repr=False)

    @property
    def host(self) -> str: ...      # urlsplit(url).hostname
    @property
    def port(self) -> int: ...      # urlsplit(url).port
    def peer_tls(self) -> PeerTLS:  # runner_client.PeerTLS(ca_file, cert_file, key_file, peer_dns, instance_id, 'worker')
```

- `__post_init__` validates, and raises `ValueError('Invalid explicit identity configuration')` with no detail on any failure:
  - `url`: `str`; `urlsplit` scheme exactly `https`; a host name; an explicit port from 1 to 65535; no user name, password, query or fragment; path empty; no whitespace or control characters.
  - `peer_dns`: the worker configuration's rule, `[A-Za-z0-9][A-Za-z0-9.-]{0,252}` (`ingestion/worker_config.py:128`).
  - `instance_id`: `codec.validate(value, 'UUID')` returns it unchanged (canonical lower case, non-nil).
  - The three paths are `Path` values, and `self.peer_tls().context()` succeeds once. That call loads the CA and the key pair and checks the key file (regular, owned by the process user, no group or other bits, one link).
- Import `PeerTLS` and `codec` inside the method bodies, as `Settings` imports `validate_catalog`, so `--help` still needs no extras.

### Part B: the hand-off client (`web_v2/handoff.py`)

```python
CONNECT_SECONDS = 5.0
TOTAL_SECONDS = 20.0
MAX_RESPONSE = 16384
PASS_THROUGH = frozenset({'import_reupload_required', 'import_expired', 'import_stale',
                          'session_changed', 'credentials_changed'})

def post_handoff(settings: HandoffSettings, metadata: dict, frame: bytes) -> dict:
    """Send one frame; return the validated HandoffAck or raise RequestError/IdentityError."""
```

- One attempt. Never retry, never reconnect, never resend.
- Connection: `socket.create_connection((settings.host, settings.port), timeout=CONNECT_SECONDS)`, then `tls.context().wrap_socket(sock, server_hostname=settings.peer_dns)`, then `tls.verify_peer(wrapped)`, all before any request byte. Use `http.client.HTTPConnection` with `connect` overridden to install that verified socket, or write the request yourself; either way the request is:
  - `POST /internal/v1/handoffs HTTP/1.1`
  - headers `Host: <peer_dns>`, `Content-Type: application/octet-stream` and `Content-Length: <len(frame)>`, and no `Transfer-Encoding`, `Content-Encoding` or `Expect` (the worker refuses them with 400).
  - the frame as the whole body.
- Time: before each blocking step set the socket timeout to `min(CONNECT_SECONDS, remaining)`, where `remaining` counts down from `TOTAL_SECONDS`; a step with no time left, or any timeout, is a failure.
- Response: require one `Content-Length` of at most `MAX_RESPONSE`; read at most `MAX_RESPONSE + 1` bytes; the body must be exactly that length.
- Mapping (independent of the worker code; the merged worker is only the source of the shapes):

  | Worker answer | API result |
  |---|---|
  | 202, body decodes with `codec.decode(body, 'HandoffAck', limit=MAX_RESPONSE)`, `job_id`, `member_id` and `fence` equal `metadata`'s, outcome `owned`, `already_owned` or `stage_already_admitted` | return the ack (success) |
  | 202, same checks, outcome `reupload_required` | `RequestError('import_reupload_required', 409)` |
  | 202 with any other body, or an ack for another job, member or fence | 503 `import_runner_unavailable` |
  | Not 202; body is a JSON object with exactly one key `code` (parse with `json.loads` and `api.unique_object`), `code` in `PASS_THROUGH`, and the status equals `ERROR_STATUS[code]` | `session_changed` and `credentials_changed` as `IdentityError(code)`, the others as `RequestError(code, ERROR_STATUS[code])` |
  | Every other answer: 400, 401, 404, 405, 408, 411, 413, 422 (`import_invalid`, `source_unavailable`, `lease_margin`), 429 `import_busy`, 500, 503, a pass-through code with the wrong status, extra keys, non-JSON, too long, no length | 503 `import_runner_unavailable` |
  | Connect refused, TLS failure, `verify_peer` failure, timeout, connection closed without a response | 503 `import_runner_unavailable` |

- Catch only `OSError`, `ssl.SSLError`, `http.client.HTTPException`, `ValueError`, `IngestionError` and `TimeoutError` and turn them into 503 `import_runner_unavailable` with `from None`. Close the socket in `finally`.
- The client never includes the frame, the token, the context or any worker body in an exception, log line or return value.

### Part C: `Boundary` upload branch (`web_v2/api.py`)

- Add `UPLOAD = re.compile(r'/api/v2/import-sets/[^/]+/members/[^/]+/raw\Z')` and the entry `(UPLOAD, ('PUT',))` to `IMPORT_DYNAMIC`. It is then found only when `schema_profile == 'ingestion'`; `identity` and `sources` keep 404 without reading a body or calling `Auth`.
- `upload_request = import_request and UPLOAD.fullmatch(path) is not None`.
- Order for an upload request (the Requirements order):
  1. The existing host, duplicate-header, `Content-Length` syntax and cookie checks (`:165-183`), route lookup, then 405 with `Allow: PUT` for another method.
  2. `imports.upload_length(scope['headers'])`, right after the method check. Map `IngestionError` to `RequestError(code, ERROR_STATUS[code])`: `length_required` 411, `invalid_length` 400, `invalid_headers` 400, `import_limit` 413, `unsupported_media_type` 415 (also for a missing or second `Content-Type`, `Content-Encoding`, `Transfer-Encoding` and `Expect`).
  3. The existing origin check, session resolve and CSRF check, unchanged.
  4. The query must be empty (existing `allowed = set()` gives 422 `invalid_input`). Do **not** call `self.auth.imports.admit` for the upload.
  5. Put `entered=entered` and `upload_request=True` into `scope['state']`, skip the whole JSON block (`:290-323`) and call `self.app` with the original `receive`, which nobody has called.
- Every other route keeps its exact behaviour, including `admit` and the JSON read.

### Part D: the upload route (`web_v2/api.py`, inside the `ingestion` block of `create_app`)

```python
RAW = '/api/v2/import-sets/{set}/members/{member}/raw'
UPLOAD_TOTAL_SECONDS = 30.0   # module constants; tests patch them lower, a test pins them
UPLOAD_IDLE_SECONDS = 5.0

@app.put(RAW, status_code=202, responses=errors | {411: {'model': s.Error}},
         openapi_extra=extra('PUT', RAW))
async def import_upload(set: str, member: str, request: Request): ...
```

- `async def` is required because `receive_raw` awaits the ASGI `receive`. Run every `auth.imports.call` and `post_handoff` through `asyncio.to_thread`. Do not declare a body parameter, call `request.body()`, `request.form()` or `request.stream()`, or add a dependency that does.
- Steps, in order:
  1. `set_id, member_id = checked_uuid(set), checked_uuid(member)` (422 `invalid_input`).
  2. `settings.handoff is None`: `RequestError('import_runner_unavailable', 503)`.
  3. `current = read_set_v1({'set_id': set_id})`, validated with `codec.validate(value, 'SetResult')` (500 `internal_error` if it fails, as `imported` does).
  4. `reserve = reserve_member_v1({'action': 'reserve', 'set_id': set_id, 'member_id': member_id, 'expected_set_revision': current['revision']})`. Check `set(reserve) == RESERVE_KEYS`, `reserve['action'] == 'reserve'` and equal `set_id` and `member_id`; otherwise 500 `internal_error`. A refusal returns here; `receive` is never called.
  5. `raw = await receive_raw(request.receive, request.scope['headers'], entered=request.state.entered, total_seconds=UPLOAD_TOTAL_SECONDS, idle_seconds=UPLOAD_IDLE_SECONDS)`. Pass the original byte header pairs, not a decoded dict. Map `IngestionError` as in Part C (`request_timeout` 408, `invalid_length` 400); a code outside `ERROR_STATUS` is 500 `internal_error`.
  6. `raw_sha256 = hashlib.sha256(raw).hexdigest()`; `token = secrets.token_bytes(32).hex()`; `token_digest = hashlib.sha256(bytes.fromhex(token)).hexdigest()`.
  7. `bound = reserve_member_v1({'action': 'bind', 'set_id': set_id, 'member_id': member_id, 'fence': reserve['fence'], 'raw_sha256': raw_sha256, 'raw_bytes': len(raw), 'handoff_token_digest': token_digest})`. `raw_bytes` is a JSON number; `fence` and the revision are strings.
  8. `encoded = bound.pop('context_unpadded_base64')`. Accept only `re.fullmatch(r'[A-Za-z0-9+/]+', encoded)` with `len(encoded) % 4 != 1`, then `context = base64.b64decode(encoded + '=' * (-len(encoded) % 4), validate=True)`. Require `set(bound)` to be the 12 `Handoff` keys other than `handoff_token`, and `set_id`, `member_id`, `fence`, `raw_sha256` and `raw_bytes` equal to what was sent. Any failure is 500 `internal_error`. The private key is gone before step 9.
  9. `metadata = bound | {'handoff_token': token}`; `frame = runner_client.pack_input(metadata, context, raw, schema='Handoff')`. `pack_input` validates `Handoff` and checks both lengths and hashes; `IngestionError` is 500 `internal_error`.
  10. `await asyncio.to_thread(post_handoff, settings.handoff, metadata, frame)`. Its errors pass through unchanged.
  11. In a `finally` around steps 5 to 10: `del` the local names that hold `raw`, `frame`, `context`, `encoded`, `token` and `metadata` (and any `bytearray` you create, after `.clear()`).
  12. `result = read_set_v1({'set_id': set_id})`, validated as `SetResult`, returned with status 202. If this read fails after a successful hand-off, return its error; the bytes are already with the worker and the docs tell the client to poll.
- Each SQL call gets `deadline=time.monotonic() + 20` taken right before it (design choice 3). Never use `request.state.source_deadline` here.
- Keep the 8-request `Boundary` limit unchanged. An upload holds one of those slots for up to 30 seconds of reception plus the hand-off.
- `RESERVE_KEYS` and the 12 bind keys are module constants in `api.py`, written from `wire-contracts.json` (`Handoff`) and the reserve result, not imported from tests.

### Part E: OpenAPI

- Pass every route in `contracts.ROUTES`, the raw one included, to `install_import_openapi` and to the `contracts` lookup that `extra` uses. `install_import_openapi` already skips names that start with `RAW_`.
- In `schemas.import_openapi_extra`, when `route['request'] == 'RAW_BINARY'`, add `result['requestBody'] = {'required': True, 'content': {'application/octet-stream': {'schema': {'type': 'string', 'format': 'binary'}}}}`. The success response stays the existing `SetResult` reference under `'202'`.

### Part F: documentation

- `docs/web-v2-imports.md`:
  - New section `## Upload a member file`, after "Authenticated import control and history":
    - `PUT /api/v2/import-sets/{set}/members/{member}/raw`, `application/octet-stream`, one `Content-Length` from 1 to 10,485,760, 30 seconds total and 5 seconds idle, no multipart, `Content-Encoding`, `Transfer-Encoding` or `Expect`; 202 with `SetResult`, then the client polls `GET /api/v2/import-sets/{set}`.
    - The check order, and that a refused request is answered without reading the body.
    - A table of the codes this route returns with their status: `authentication_required`, `origin_rejected`, `csrf_rejected`, `invalid_headers`, `invalid_length`, `length_required`, `unsupported_media_type`, `import_limit`, `request_timeout`, `invalid_input`, `not_found`, `import_busy`, `import_stale`, `import_expired`, `import_conflict`, `import_reupload_required`, `import_runner_unavailable`, `import_commit_uncertain`, `session_changed`, `credentials_changed`, `instance_not_ready`, `internal_error`, plus `invalid_host` (400), `method_not_allowed` (405) and `authentication_busy` (429) from `Boundary`, `import_invalid` (422) and `source_unavailable` (409) from the `reserve_member_v1` allow-list, and `source_catalog_unavailable` (503) from `_guard_user_v1`. Treat this list as the minimum: before writing the table, re-derive it from `Boundary`, the `reserve_member_v1` and `read_set_v1` code lists, the user guard (`identity_schema.check_user`, `check_session`) and Part B, and add any code found there.
    - One sentence that `authentication_busy` (429) is a different code: the API is serving its maximum of eight requests at once; retry shortly. It is not one of the `import_busy` causes.
    - The six `serve` flags, what each holds, and the certificate the operator issues to the API: one DNS name, equal to the worker configuration's `api_tls.peer_dns`, and one URI, `urn:wealth-ledger:instance:<instance_id>:peer:api`, signed by the CA the worker trusts. Without the flags the route answers `import_runner_unavailable`.
    - `import_busy` (429), one code and the generic message, two causes, each a bullet starting with these exact words, which the AC-08 test looks for:
      - "Raw rate window used up:" 10 upload attempts by the user in 300 seconds (or 60 for the instance). Wait for the window to pass, then retry.
      - "Raw slot held:" the user's one upload slot is held, by an upload still in progress or by an earlier attempt whose release was not proved. Today, an attempt that failed before bind returns its slot about 120 seconds after it started, once the worker's sweep runs; an attempt that failed after bind (the hand-off was lost) keeps the slot until its set is cancelled or expires and cleanup runs. The client polls the set; if the slot is still held, the user cancels that set or waits for it to expire, then starts a new set. This holds every upload of that user. Say that IMP-007Q is planned to free a proved slot sooner, without describing how.
    - After any 5xx or `import_reupload_required`, the client reads the set before it uploads again; a member still `receiving` answers a new upload with `import_conflict` until the sweep marks it `reupload_required` (or with `import_busy` while the slot is held).
  - Replace "No upload route or raw transport calls them yet" (`:318`), "The planned upload route (IMP-007U) adds its own..." (`:312`), "The raw upload route remains 404 on every profile until IMP-007U implements it" (`:620-621`), "`length_required` is reserved for IMP-007U" (`:685`) and the IMP-007U item of "Remaining acceptance" (`:689`) with the current behaviour. Instance activation (IMP-007S) is still needed before an upload succeeds on a real instance.
- `docs/capability-status.md:63`: the upload route is implemented; remove it from the remaining stages.
- Keep `scripts/check_language.py` and the publication checks passing. Quote no non-English strings.

### Tests

Tests that need no database go in `tests/test_web_v2_import_upload.py`. Under `discover -s tests` the `tests` directory is on `sys.path`, so import `make_peers`, `native_context`, `INSTANCE` from `test_ingestion_worker` and `FakeAuth`, `ID`, `SET` from `test_web_v2_imports`; import only those names so their test classes are not collected twice.

- Scripted worker: the merged `HandoffServer` on `127.0.0.1:0` with the `worker` certificate, `PeerTLS(..., peer_dns=<api dns>, peer_role='api')` and a handler you script per test. For answers the merged server cannot send (wrong length, oversize, non-JSON, extra keys, no `Content-Length`), add a small threaded TLS server in the test module that does the same handshake and `verify_peer`, then writes fixed bytes.
- `HandoffSettings` in tests: `url='https://127.0.0.1:<port>'`, `peer_dns` the worker's DNS name, `instance_id=INSTANCE`, and the `api` certificate files.
- `FakeAuth` extension: answer `read_set_v1` with `SET`, `reserve_member_v1` `reserve` with the seven reserve keys, and `bind` with the 12 bind keys built from `native_context(job, member)` (so `HandoffServer`'s `unpack_input` accepts it) plus `context_unpadded_base64`. Record every call and payload.
- Raw ASGI helper: drive `app` with a `receive` that either raises `AssertionError('body read')` or yields scripted `http.request` messages, and collect `send` messages.

Real-PostgreSQL tests go in `ImportRoutesPostgresTests` (`tests/test_postgres_import_routes.py`), gated on `KURAFOLIO_INGESTION_TEST=1`, using its existing synthetic activation, `create_set` and `login_client`. Change `setUpClass` to `CREATE ROLE ... LOGIN PASSWORD 'example-worker-only'` and record the `workers` row ID in `setUp`. Build `Settings` with a `HandoffSettings` that points at a `HandoffServer` started in the test.

Every test names its AC ID in its name or docstring. The tests bind loopback ports; if the environment refuses that, report it rather than skipping.

| AC | Case | Expected |
|---|---|---|
| 01 | `GET /api/v2/openapi.json` on `ingestion` | `paths[RAW]['put']['requestBody']` equals the Part E dict; `responses['202']` content schema is `{'$ref': '#/components/schemas/SetResult'}`; `components.schemas.SetResult` equals the rewritten `wire-contracts.json` definition |
| 01 | `PUT RAW` on `identity` and `sources`, with valid headers and a `receive` that raises | 404 `not_found`; `FakeAuth.calls == []`; `RAW` absent from OpenAPI |
| 01 | `POST`, `GET`, `DELETE` on `RAW` on `ingestion` | 405 `method_not_allowed`, `Allow: PUT`, body not read |
| 01 | Update IMP-007E `test_ac_01_unregistered_profiles_upload_and_source_routes` | On `ingestion` the raw `PUT` with `content=b'ignored'` and no content type is 415 `unsupported_media_type` with no `Auth` call; `identity` and `sources` stay 404 |
| 01 | Update IMP-007E `test_ac_05_admission_and_404_never_read_body` | The raw path with `POST` is 405, not 404; body still not read |
| 02 | Successful upload through `FakeAuth` | Calls are exactly `resolve`, then `read_set_v1`, `reserve_member_v1` (reserve), `reserve_member_v1` (bind), `read_set_v1`; no `admit`, no `budget`; every name is in `ingestion_schema.GATEWAY` |
| 02 | Static | `api.py`, `handoff.py` and `ingestion_store.py` contain no `INSERT `, `UPDATE `, `DELETE ` or `TRUNCATE ` (extend the existing check to `handoff.py`) |
| 03 | No cookie | 401 `authentication_required`, body not read |
| 03 | Real PG: user B uploads to user A's set and member | 404 `not_found`; A's set revision, member state, fence and `raw_digest` unchanged; no lease row added |
| 03 | Real PG: upload to a cancelled set | 409 `import_stale`; body not read; member unchanged |
| 03 | `FakeAuth` reserve answers `import_stale` / `import_expired` / `import_conflict` | 409 with that code; body not read; no bind call |
| 03 | Real PG: credential version bumped after login | Same status and code as `GET /api/v2/sources` gives that client in the same test |
| 04 | `Content-Length: 10485761` | 413 `import_limit`; body not read; no `Auth` call at all (refused before the session check) |
| 04 | No `Content-Length` / `Content-Length: 0` / two lengths / length with `Transfer-Encoding: chunked` | 411 `length_required` / 400 `invalid_length` / 400 `invalid_length` / 400 `invalid_length`; body not read |
| 04 | `Content-Encoding: gzip` / `Content-Type: multipart/form-data; boundary=x` / no `Content-Type` / `Expect: 100-continue` | 415 `unsupported_media_type`; body not read |
| 04 | Body shorter than its length, then end of stream / one byte longer | 400 `invalid_length`; no bind call |
| 04 | Patched `UPLOAD_IDLE_SECONDS = 0.2`, a pause of 0.5 s between chunks / patched `UPLOAD_TOTAL_SECONDS = 0.5`, chunks every 0.1 s for 1 s | 408 `request_timeout`; no bind call |
| 04 | Constants | `UPLOAD_TOTAL_SECONDS == 30.0`, `UPLOAD_IDLE_SECONDS == 5.0`, `handoff.TOTAL_SECONDS == 20.0`, `handoff.MAX_RESPONSE == 16384` |
| 04 | Real PG: exactly 10,485,760 bytes, scripted worker answers `owned` | 202 `SetResult`; the worker received exactly those bytes once, with `raw_bytes == 10485760` and `raw_sha256` equal to an independently computed hash |
| 04 | Real PG: after one successful and one failed (short body) upload of a marker body | The owner connection finds the marker (as text and as bytes) in no `text`, `jsonb` (as text) or `bytea` column of `wl_ingestion`, `wl_sources`, `wl_identity` or `wl_pg`; `members.raw_digest` holds only the hash |
| 04 | Patch `starlette.requests.Request.body`, `.form` and `.stream` to raise | A successful upload still answers 202 (no framework spooling) |
| 05 | Raw ASGI with a `receive` that raises: no cookie; wrong `Origin`; no `X-CSRF-Token`; hand-off settings absent; `read_set_v1` refuses `not_found`; reserve refuses `import_busy` | 401 / 403 `origin_rejected` / 403 `csrf_rejected` / 503 `import_runner_unavailable` / 404 / 429; `receive` never called; no bind call |
| 06 | A `logging.Handler` at `DEBUG` on the root logger and on `uvicorn`, `fastapi`, `starlette` and `kurafolio` for the whole module; a marker body of 4,096 random printable bytes; run a success and each failure kind | The marker, its hex, its base64, the token (taken from the scripted worker's handler), the context bytes and `context_unpadded_base64` appear in no record's `getMessage()`, `exc_text` or `args`, and in no response body or header |
| 07 | Scripted worker `owned` / `already_owned` / `stage_already_admitted` | 202 `SetResult`; worker handler called once |
| 07 | Scripted worker `reupload_required` | 409 `import_reupload_required` |
| 07 | Scripted worker raises `IngestionError(c)` for each `c` in `PASS_THROUGH` | Status `ERROR_STATUS[c]`, code `c` |
| 07 | Scripted worker raises `IngestionError('import_busy')` (429), `'import_invalid'` (422), `'source_unavailable'` (422), `'import_runner_unavailable'` (503), `'authentication_required'` (401), `'not_found'` (404); handler raises `RuntimeError` (500) | 503 `import_runner_unavailable` |
| 07 | Ack for another `fence` / another `job_id` | 503 `import_runner_unavailable` |
| 07 | Raw TLS server: 409 `{"code": "import_stale"}` with status 503; `{"code": "import_stale", "x": 1}`; non-JSON; 202 `{}`; 200 with a valid ack; body of 16,385 bytes; no `Content-Length` | 503 `import_runner_unavailable` each |
| 07 | Nothing listening on the port / server uses the `intruder` certificate / handler sleeps past patched `handoff.TOTAL_SECONDS = 0.5` | 503 `import_runner_unavailable`; for the intruder, the handler is never called |
| 07 | Real PG, end to end: the scripted handler calls the real `claim_member_v1` through `WorkerSQL` with the worker role, building the request as `worker.py:273-282` does, with the received token | Claim outcome `claimed`; the lease's `token_digest` equals `sha256(bytes.fromhex(token))`; the received context equals `members.context_bytes`; API answers 202 |
| 07 | Real PG, `import_busy` by rate: owner connection sets the user's `raw` quota row to `used_count = 10` in the current window (insert the row first if it does not exist; if a trigger refuses the update, use `session_replication_role = replica` for that statement as the IMP-007O tests do) | 429; body is exactly `{"error": {"code": "import_busy", "message": "Request could not be completed.", "request_id": <32 hex>}}`; body not read; member still `waiting` |
| 07 | Real PG, `import_busy` by slot: first upload succeeds (scripted `owned`), second upload to a member of another set | 429 with the same exact envelope as the rate case (code `import_busy`, the en-CA generic message, a 32-hex `request_id`); body not read |
| 08 | Docs test | `docs/web-v2-imports.md` contains `PUT /api/v2/import-sets/{set}/members/{member}/raw`, each code in the Part F table, each of the six flag names, `urn:wealth-ledger:instance:<instance_id>:peer:api`, "Raw rate window used up:" and "Raw slot held:" |

Independent expected values, from [ingestion-api.md](../docs/specs/imp-007-r7/ingestion-api.md), [protocol-appendix.md](../docs/specs/imp-007-r7/protocol-appendix.md) and [wire-contracts.json](../docs/specs/imp-007-r7/wire-contracts.json), not from the code under test:

- Body: 1 to 10,485,760 bytes; 10,485,761 is 413 `import_limit`; 30 seconds total, 5 seconds idle.
- Status: `length_required` 411; `invalid_length` and `invalid_headers` 400; `unsupported_media_type` 415; `request_timeout` 408; `import_busy` 429; `import_stale`, `import_expired`, `import_conflict`, `import_reupload_required`, `session_changed` and `credentials_changed` 409; `import_runner_unavailable`, `import_commit_uncertain` and `instance_not_ready` 503; `not_found` 404; success 202 with `SetResult`.
- Raw rate: 10 attempts per user and 60 per instance in 300 seconds; one concurrent raw slot per user, four per instance.
- Token: 32 random bytes as 64 lower-case hex characters; its digest is SHA-256 of the 32 bytes, not of the hex text.
- Frame: 4-byte big-endian header length (at most 16,384), canonical `Handoff` JSON, context bytes, raw bytes, nothing after.

Negative cases the reviewer will look for:

- No `admit_rate_v1` call on an upload, refused or not.
- No body byte read before reserve succeeds, including on a 405, a 404 profile and every header refusal.
- The `context_unpadded_base64` key never reaches `codec.validate(..., 'Handoff')`, a response or a log.
- A worker answer outside the mapping table never becomes a 2xx and never forwards worker text.
- `session_changed` and `credentials_changed` from the worker do not clear the cookie or change the session; they report the code only.

Verify:

- `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_web_v2_import*.py' -v`
- `KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src .venv/bin/python scripts/run_gated_tests.py --expect-skipped 0 -- discover -s tests -p 'test_postgres_import_routes.py'` in the claim's isolated environment (`KURAFOLIO_TEST_ISOLATION`, `KURAFOLIO_TEST_PORT` from the claim's `isolation_id` and `port_base`).
- The full unit suite, `scripts/check_language.py`, `scripts/check_publication.py --worktree` and `python scripts/check_pr_image.py`.

### Rollback

- Code only: reverting the pull request removes the route and the flags and restores today's 404. No SQL, migration or stored format changes, so a revert leaves no database change behind.
- An operator can turn uploads off without a revert by starting `serve` without the six flags; the route then answers `import_runner_unavailable`.
- Attempts a revert interrupts are handled by the SQL already on `main`: the worker's sweep marks their members `reupload_required`, and set cleanup releases held slots.

### Do not touch

- `src/kurafolio/persistence/` (schema, migrations, providers, `ingestion_store.py`), `docs/specs/imp-007-r7/` and `tests/fixtures/ingestion/oracle.json`: no SQL, inventory or contract change.
- `src/kurafolio/ingestion/` (`handoff_server.py`, `worker.py`, `runner_client.py`, `contracts.py`, `codec.py`) and `web_v2/imports.py`: call them, do not change them.
- The behaviour, budgets and error codes of every other route and profile, including the JSON body limit and the control and read admission of the eight IMP-007E routes.
- The non-English strings in `error_response`: do not copy them into tests or docs.
- `tickets/ROADMAP.md` and other tickets' files.

### Stop and ask if

- `spec IMP-007U` does not report `MATCHES`.
- A requirement seems to need a SQL change, a new gateway function (for example to mark a member `reupload_required` from the API), a new route, error code or DTO field, or a change in `ingestion/`.
- The reserve or bind result keys on `main` differ from the ones listed in Context, or `read_set_v1` or `reserve_member_v1` changes the set `revision` while the set is `RECEIVING`.
- The merged worker's hand-off answers differ from the shapes in Context (for example after IMP-007Q).
- FastAPI or Starlette reads or spools the request body before the route runs, or the upload seems to need a change to the 8-request `Boundary` limit.
- The synthetic activation in `tests/test_postgres_import_routes.py` no longer works because IMP-007S changed the activation tables, or a real-PostgreSQL test cannot run in the isolated environment. A skipped test is not acceptance.

## Plan

- [x] Part A: `HandoffSettings`, `Settings.handoff` and the six `serve` flags, with config tests.
- [x] Part B: `web_v2/handoff.py` and its tests against `HandoffServer` and the raw TLS server.
- [x] Parts C to E: `Boundary` upload branch, the upload route and OpenAPI, with the database-free tests and the two IMP-007E test updates.
- [x] Real-PostgreSQL tests in `tests/test_postgres_import_routes.py`, the CI skip count, then Part F docs and the docs test.

## Decisions needed

- Gate A: the owner approves the Goal, Requirements and Acceptance criteria above, or asks for changes. **Resolved 2026-11-21.** Asked "Gate A, tickets whose text is unchanged since filing (full text on PR #95's branch). Which do you approve exactly as written?" with this ticket listed at sha256:7c71ffd934cd5c7ea24177c16d437fd19beec5b34b22bd55c5c1cf8acd958e90, the owner selected "IMP-007O,IMP-007P,IMP-007U,IMP-007S" (Q31). `gate_approval` and `spec_approved` record it.
- Build plan (2026-12-03): no owner decision is open. The choices the plan makes inside the approved text are listed under "Design choices made in this plan" for the reviewer.

## Handoff

- State: [PR #154](https://github.com/gh-slee/kurafolio/pull/154) merged implementation head `cc72322` as `a439684` on `main`. Fresh-context QA and Architecture passed with findings on `de8d731`; QA rechecked `cc72322` and confirmed R1–R4 closed with no new findings. The five-second handoff step cap is unchanged; IMP-112 tracks the follow-up ([PR #155](https://github.com/gh-slee/kurafolio/pull/155)).
- Next step: Publish and merge the separate ticket-only completion record with owner approval. Keep the claim until the owner directs release. No implementation work is outstanding on IMP-007U.
- Verify: The implementation full suite completed 1,782 tests with no failures or errors and 373 opt-in skips; isolated PostgreSQL passed 17 tests without skips. The repair passed 31 focused import tests and four configuration tests without skips. For this completion record, verify the ticket, publication, and ticket-only candidate-image gate.
- Gotchas: The bind result's `context_bytes` key is the length; the bytes are under IMP-007O's private key, which must not reach `Handoff` validation.
- Open questions: None for IMP-007U.

## Log

- 2026-11-20 claude-code/opus-5.5: filed in plan pull request #87 from the owner's decision of 2026-11-20 on IMP-007E. The owner chose "Move upload out (Recommended)": "Upload route and its ACs move to a new ticket that depends on IMP-007O. IMP-007E (profile + 8 routes) can be built now and finishes sooner, unblocking APP-011I and APP-011E." The owner's "Accept both (Recommended)" for IMP-007E D3 (read the revision with `read_set_v1` before reserve, no wire change) and D5 (keep a single `import_busy` code and have the docs list both causes) is in Requirements. The context bytes come from IMP-007O ("New SQL ticket (Recommended)"). Status backlog; no Gate A yet.
- 2026-11-21 claude-code/opus-5.5: recorded Gate A in plan pull request #95. Asked "Gate A, tickets whose text is unchanged since filing (full text on PR #95's branch). Which do you approve exactly as written?" (Q31) with this ticket listed at sha256:7c71ffd934cd5c7ea24177c16d437fd19beec5b34b22bd55c5c1cf8acd958e90, the owner selected "IMP-007O,IMP-007P,IMP-007U,IMP-007S". `gate_approval` set to "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q31)"; `spec_approved` set to sha256:7c71ffd934cd5c7ea24177c16d437fd19beec5b34b22bd55c5c1cf8acd958e90, which `tickets.py spec` reports as the current hash; status backlog becomes ready. Decisions needed item resolved. No Build plan yet; the planner writes it in a later pull request.
- 2026-12-03 claude-code/opus-5.5: wrote the Build plan in plan pull request #140 from `main` at `1e954d9`, after IMP-007E (#115), IMP-007O (#103) and IMP-007F (#116) merged. Rechecked the earlier Part E design (PR #87, `95762ce`) against the merged code and recorded the differences in Context. Gated sections unchanged (`spec` reports MATCHES); no owner decision open. Status stays ready; a builder picks it up after the owner merges the plan.
- 2026-12-05 opencode/gpt-6.2-sol: claimed the build with isolated resources `wl-imp-007u-9f30`, port base `32800`.
- 2026-12-05 opencode/gpt-6.2-sol: added optional ingestion-only handoff settings and all-or-none CLI flags; confirmed the isolated PostgreSQL route baseline.
- 2026-12-05 opencode/gpt-6.2-sol: added the binary route, OpenAPI and bounded mTLS handoff; HTTP self-tests passed. Added seven gated PostgreSQL upload cases and adjusted the CI skip count.
- 2026-12-05 opencode/gpt-6.2-sol: isolated PostgreSQL passed 17 tests with no skips, including a real worker-role claim using the route's one-use token; completed the operator and client docs.
- 2026-12-05 opencode/gpt-6.2-sol: completed focused HTTP and PostgreSQL self-tests (30 and 17 passing respectively); final local gates precede any publication request.
- 2026-12-05 opencode/gpt-6.2-sol: confirmed the successful full suite (1,782 total, 373 opt-in skips), clean publication scan, and candidate image smoke checks; publication and independent review remain pending.
- 2026-12-05 opencode/gpt-6.2-sol: addressed R1–R4 in independent QA and Architecture repair round 1. Added direct settings refusal tests and documented the existing handoff cap, bind expiry and IMP-007Z. The owner deferred the 5-second cap behavior to a separate planner ticket.
- 2026-12-06 opencode/gpt-6.2-sol: recorded the independent QA and Architecture findings, repair dispositions, and QA recheck in [PR #154](https://github.com/gh-slee/kurafolio/pull/154#issuecomment-7470362386). The five-second handoff step cap remains unchanged; IMP-112 tracks the follow-up.
- 2026-12-06 opencode/gpt-6.2-sol: the owner merged PR #154 at `cc72322` as `a439684` on `main`. This ticket-only completion record records the review and merge without changing the implementation.
- 2026-12-06 opencode/gpt-6.2-sol: Outcome: implemented by opencode/gpt-6.2-sol and reviewed by opencode/opus-5.5 in fresh QA and Architecture sessions; one repair round. Independent QA confirmed R1–R4 closed with no new findings. No unresolved spec or Build plan gap; the documented timing limitation is deferred to IMP-112.
