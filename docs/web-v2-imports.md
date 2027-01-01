# V2 CSV ingestion

The explicit `ingestion` profile serves authenticated import control and history
routes on PostgreSQL `0012_market_fx`. Completing an import also needs
instance activation, the upload handoff and the dedicated worker. This profile
does not provide a new browser import workflow. Use
the existing [daily source workflow](source-projections.md#default-daily-workflow)
for tracking and reports. Existing Web/CLI workspaces remain on SQLite.

## Current building blocks

- [Evidence admission](../src/kurafolio/ingestion/codec.py) checks bounded
  canonical JSON, closed fields, exact decimal tokens, source times, whole
  satoshis, local references, cash-flow shape and required unsupported-data
  reasons. Unknown fees and absent membership stay null. A selected coverage
  interval must contain its snapshot date, including a complete empty snapshot.
  Exact date-only or legacy assertions can agree within supplied evidence without
  granting authority to install a current snapshot head. Head ordering still
  requires comparable source times, including the first head.
- [Parser2 discovery](../src/kurafolio/ingestion/discovery.py) validates the
  frozen parser output against raw bytes, caller context, installation and reviewed
  wrapper profile. Its projection retains essential typed evidence and excludes
  arbitrary row archives. It does not execute a plugin or accept financial facts.
- Native discovery uses the frozen domain validator in a caller-owned ephemeral
  namespace, then converts identifiers to local references. It retains issuers,
  instrument identifiers, source dates and actual lifecycle sidecars. Its retained
  identity-policy token comes from the exact reviewed wrapper profile; parser2
  retains source-supplied prose. A profile-verification helper rejects a changed
  native token even when its stage hash is valid. Live admission and preparation
  still need the unfinished service integration; this helper grants no authority.
  Frozen-valid legacy timestamps retain their original token, unspecified
  precision and archive pointer; they are not promoted to precise instants.
- [Mapping and reconciliation](../src/kurafolio/ingestion/reconciliation.py)
  distinguish exact source identity, financial meaning, corrections and historical
  snapshots. Financial digests exclude archive pointers at declared lineage
  locations while preserving time tokens and economic-reference revisions. Equal
  amounts or file hashes do not establish a duplicate trade.
- [Review validation](../src/kurafolio/ingestion/approval.py) requires exact
  admitted stage bytes, checks the disclosed evidence and target bodies, and binds
  the complete READY review to its Plan. Recomputed hashes alone cannot establish
  truthful disclosure. Current database authority must still be checked at commit.
- [Transport helpers](../src/kurafolio/ingestion/runner_client.py) check bounded
  frames and exact TLS peer identity. A peer certificate carries exactly one URI
  SAN, `urn:wealth-ledger:instance:<instance id>:peer:<api|worker|launcher>`; it
  keeps the project's former name so certificates already issued stay valid. The [raw receiver](../src/kurafolio/web_v2/imports.py)
  enforces Content-Length and receive deadlines without a body spool. It must be
  called only after authentication, CSRF and shared database capacity admission.
- [Dedicated import worker](../src/kurafolio/ingestion/worker.py) claims one bound
  upload at a time, starts the parser child through the launcher protocol, admits
  its canonical evidence and finishes the attempt with a launcher cleanup proof.
  It renews its lease on a fixed cadence and waits for the proof before `finish`,
  within the member's 120-second raw deadline. Its cleanup loop claims terminal
  sets and sends at most twelve journal proofs, one attempt per claim, using a
  fresh token and no renewal. Its prepare loop claims one prepare lease at a time
  with a fresh token and claim ID, reads the basis (`read_plan_basis_v1`, eight
  resources in fixed order and pages of at most 50 rows), builds the review with
  the pure builder, checks it with `approval.validate_review_bundle` and publishes
  it with `prepare_preview_v1`. That lease is never renewed; with less than five
  seconds left the worker sends nothing more, and a later claim starts again from
  the basis. It has exactly eight database calls
  (`claim_member_v1`, `renew_member_v1`, `admit_stage_v1`, `finish_member_v1`,
  `claim_plan_v1`, `cleanup_set_v1`, `read_plan_basis_v1` and `prepare_preview_v1`).
  Its journal holds
  one create-only record per owned attempt, so a crash cannot silently relaunch
  the same bytes; prepare writes nothing to it. A rejected member rejects its
  whole set. A slot without a
  launcher proof stays held until the set ends and cleanup runs. A set whose
  members all normalize, and a set whose user has answered the review's questions,
  now reach a preview without a human step. A set's supported size is 1,000 rows
  (`records` plus `coverage` plus `snapshots`, plus one row when `membership` is
  non-null) and 64 snapshots. A larger set is refused at stage admission with
  `import_limit` (413 in the import error map), shown on the member result: the
  member ends `rejected`, the set is rejected and the user starts a new import
  with a smaller file. Every `import_limit` refusal at admission ends the member
  `rejected` and stores no stage. A set the worker cannot prepare waits
  until the user cancels it or it expires; the worker logs a fixed code on each
  attempt (the builder's or the check's error code, with the function name, request
  ID and set ID, and never basis or bundle content) and the set is claimed again
  each time its lease lapses. A worker crash leaves the member
  `receiving` or `normalizing`; the next `claim_plan_v1` sweep turns a lapsed
  attempt into `reupload_required`, while cancel or expiry remains the set-level
  recovery. The process commands, secret files and containment evidence are in
  [web-v2-import-worker.md](web-v2-import-worker.md).
- [Storage fragments](../src/kurafolio/persistence/ingestion_schema.py) define
  the closed table inventory, scoped foreign keys, canonical-byte checks and
  forced-RLS policies. Separate append-only and outbox trigger fragments reject
  accepted-record changes and malformed or inconsistent event envelopes. The
  checked effects function must still prove actual references and changed facts.
  A private user-guard fragment reuses existing identity clock/session/credential
  rules and checks the explicit schema, initialized marker, realm and catalog
  before returning an authenticated scope. Import routes call it through the
  closed SQL gateway functions.
  A schema-owned SQL renderer also checks closed Minimal structure, decimal and
  time envelopes, typed selectors and support flags. It is an expression builder,
  not the complete Minimal validator: local graph, whole-satoshi, financial and
  current source/profile checks still need the checked entry point. It installs
  no database function or grant and cannot make an import ready.
  Integer enum choices reject decimal scale, and ordinary text checks reject
  exactly the C0 controls while preserving permitted DEL/C1 characters. The
  byte entry point must still compare canonical input bytes: parsed
  JSONB alone loses original exponent and negative-zero spellings.
  The declared `_validate_minimal_v1(bytea)` helper now renders that byte entry
  point, including pre-parse depth/size bounds, canonical bytes, exact schema
  error classes, local references, whole-satoshi quantities, cash-flow and
  snapshot semantics. It returns the retained evidence without changing its
  values, including canonical legacy ISO timestamps with second or microsecond
  timezone offsets. No application profile installs or calls it yet. Session, lease,
  selected-profile and accepted-reference authority remain separate requirements
  for the unfinished admission and preparation functions.
  The declared `_validate_plan_v1(uuid,uuid,uuid,bytea)` renderer binds canonical
  Plan bytes to stored member pins, stages, complete decisions and scoped entity
  versions. It recomputes financial material, including snapshot children, and
  checks local parent, authority and head references. READY preparation can pin
  exactly the next revision while an existing READY Plan pins the current one;
  this read-only check does not advance state.
  The `_references_v1(uuid,uuid,uuid)` renderer reads a stored preview and checks
  scoped accepted references against permanent input and Plan bytes. It compares
  full source keys and financial content, checks duplicate/correction lineage,
  resolves economic links, rejects parent and mirror cycles, and checks current
  head targets. Same-set duplicate evidence may reference a new revision already
  declared by that Plan. Duplicate and correction effects retain the economic
  group proven by their target or parent. A host correction decision cannot
  deactivate a chain as a void; void requires explicit source evidence. A same-set
  correction path may advance one final head from its locked accepted ancestor.
  Competing activity connections with overlapping mapped coverage require an
  explicit authority choice. A historical snapshot choice covers its declared
  position and coverage children, without granting current-head authority.
  These checks remain development fragments awaiting
  independent acceptance and integration with authenticated lock ordering, source
  authority and the complete head/effects guards.
  A private `_replay_v1` fragment checks the current initialized incarnation and
  restore epoch, then looks up the exact scope/realm/operation namespace. A known
  kind and request digest recover the original canonical result; changed content
  conflicts, and a missing receipt returns no outcome. It reads no mutable source
  or preview rows and writes no facts, counters or audit records. Callers must
  authenticate and derive scope first; this helper is not a login or history route.
  The `_transition_v1` trigger guard rejects control-row states that no checked
  function may produce. Sets follow the declared state graph, advance their
  revision once for decisions, cancellation, READY preparation and acceptance,
  and can only become EXPIRED once the database clock reaches expiry. Terminal
  sets change only their cleanup progress. Members keep their pinned selection
  and source generations, follow their already locked set into terminal states,
  and need a fence step before raw bindings are replaced. Leases reject stale
  fences, disabled workers, work after the deadline and offers longer than the
  declared limits. Stages, decisions and previews are append-only and can be
  deleted only after terminal state or purge time. A preview pins the current set
  revision, decision revision and root generations, and carries a Plan only when
  READY. Quota windows reset only after 300 seconds, and held counts never reset
  with a window. Readiness cannot keep a changed catalog or profile, and worker
  credential epochs only increase.
  The `_head_v1` trigger guard keeps heads on authoritative revisions. An
  activity head targets an activity record, is inactive exactly for a void, moves
  only down its explicit correction chain from an active head, and cannot share
  any revision of its chain (parent, descendant or sibling) with another group's
  head or follow a parent cycle. Indexes on revision parents and head targets
  keep this check limited to the affected chain. A snapshot head
  recomputes its key from the closed canonical instrument scope and account, and
  names only existing scoped instruments. A newer complete observation replaces
  the complete base, a partial one keeps it, and the head cannot move back onto
  an ancestor. Observation order, source authority and economic group binding
  remain `_references_v1` checks; neither guard authenticates a caller.
  The `_effects_v1(tenant, portfolio, preview, receipt)` renderer is the single
  accepted write. It revalidates the stored Plan, then copies the exact Plan and
  any new input bytes, and inserts proposed entities from the same body fragment
  that Plan validation hashed. It also writes new source revisions, lineage for
  every planned fact, mappings, authority links, head compare-and-set updates,
  generation counters, one audit row and at most one outbox event. A mapping is
  identified by its connection and closed source identity, and a changed target
  appends a revision. A free-text instrument descriptor is evidence, not identity. An authority decision appends a revision to the latest link
  for the same pair. The caller still authenticates, locks, recovers an existing
  receipt, runs `_references_v1`, inserts the receipt with the returned counts
  and changes set and member state. Opt-in PostgreSQL tests accept a base Plan
  and then each branch, authority-only and snapshot-history vector through this
  function, comparing exact row counts, lineage claims, heads, generations and
  events with the literal fixtures. They do not cover the caller-owned receipt
  row, concurrent acceptance or restore.
  The declared gateway function `accept_preview_v1` takes only `operation_id`,
  `preview_id` and `preview_digest`. It authenticates through `_guard_user_v1`,
  then returns an exact earlier receipt before any mutable check. A reused
  operation ID with a different request returns `import_operation_conflict`. It
  then locks source lifecycle rows before the ingestion root, set and preview. It
  marks a set expired once the database clock reaches expiry. It requires a
  READY set at the previewed revision and the exact Plan digest. It rechecks each
  member's pinned connection, enablement, catalog availability and wrapper
  profile, then runs `_references_v1` and `_effects_v1`. Finally it stores the
  canonical receipt, commits the set and its members, and cancels any live
  leases. Failures return a fixed code and roll back every financial effect of
  the call. Only an expired set keeps its EXPIRED fencing, which accepts nothing.
  The receipt is checked again after the set lock wait, the session is rechecked
  at the database clock, and deferred references are proven before success is
  returned. Lock-timeout, deadlock and serialization errors reach the caller's
  retry loop instead of becoming an internal error.
  Opt-in PostgreSQL tests cover commit, exact replay, a reused operation, a new
  operation on a committed set, expiry, source and wrapper changes, request
  shape and a revoked session. Grants and the HTTP route are still pending.
  The private `_quota_v1(tenant, portfolio, bucket, count, bytes)` helper is the
  shared PostgreSQL admission and release point. It locks the instance bucket row
  before the scoped user row. `read` and `control` count one attempt against 300s
  windows of 60/600 and 30/300 (user/instance). `raw` +1 counts one attempt
  (10/60) and takes one concurrent slot (1/4); −1 releases the slot only.
  `storage` ±1 reserves or releases one outstanding set (8/64) with its bytes
  (128 MiB/1 GiB, at most 16 MiB per call). Only the attempt count resets with a
  window. A release without a matching reservation fails, so nothing is released
  twice. Rate and slot exhaustion return `import_busy`; storage exhaustion returns
  `import_limit`.
  The private `_purge_v1(tenant, portfolio, set)` helper cleans one terminal set.
  It takes the storage quota rows before the set, refuses while a non-cleanup
  lease is still offered or active, and deletes only that set's stages,
  decisions and previews. It also clears member context bytes. After it proves those rows are gone, it
  releases the set's storage reservation once and marks cleanup complete; a
  repeated call changes nothing. Sets, members, leases, receipts and accepted
  evidence stay. Opt-in PostgreSQL tests cover window reset, user and shared
  instance bounds across portfolios, double release, purge ordering and fail-closed
  rollback. `cleanup_set_v1` is the only caller of `_purge_v1`.
  The declared gateway function `cancel_set_v1` takes only `operation_id`,
  `set_id` and `expected_set_revision`. It authenticates through
  `_guard_user_v1` and returns an exact earlier CANCEL receipt before any mutable
  check; a reused operation ID with a different request returns
  `import_operation_conflict`. It locks the ingestion root, set, members and
  leases in the same order as acceptance. A set that acceptance already committed
  is returned unchanged with its acceptance receipt ID. Expiry still wins and
  fences the set. Otherwise, at the expected revision, the set becomes CANCELLED
  with one revision and one control-generation step, member attempts and live
  leases are fenced, cleanup is marked pending, and one CANCEL receipt and one
  CANCELLED audit row hold the resulting set view. Accepted facts, mappings and
  quotas are untouched; storage is released later by cleanup. Opt-in PostgreSQL
  tests run it under the real transition guard, including cancel-then-confirm
  and confirm-then-cancel orders inside one transaction. They do not race two
  connections. No HTTP route calls it yet.
  The declared gateway function `decide_set_v1` takes `set_id` and one complete
  `Decisions` object. SQL checks that object against the closed codec schema,
  including its 128-entry bounds; references are proven later during
  preparation and acceptance. It follows the same receipt-first replay, lock order,
  session recheck and expiry rule as cancel. It accepts only a NEEDS_MAPPING,
  CONFLICT or READY set at the revision in the request. Retained transient bytes
  (contexts, stages, decisions and previews) plus the new document must fit the
  set's fixed reservation, otherwise it returns `import_limit` without writing.
  On success the set becomes RECONCILING with one revision and one control
  generation step, the next decision revision is appended, live prepare leases are
  cancelled, and one DECISIONS receipt and DECIDED audit row are stored. An earlier
  READY preview can then no longer be confirmed.
  `read_set_v1` and `read_receipt_v1` acquire the authentication locks before
  reading one ID in the caller's scope. The lookup takes no set or receipt row
  lock and makes no writes. A set is reported in its stored state.
  An ACCEPT receipt is returned exactly as stored. A control receipt (CANCEL or
  DECISIONS) is rebuilt as the history DTO from its row and audit entry with zero
  fact counts. Receipts from earlier restore realms stay readable but grant
  nothing. The SQL fragment `admit_rate_v1` authenticates the live principal and
  admits one attempt to the `read` or `control` bucket. The future HTTP gateway
  must commit admission in its own short transaction before decoding the request
  body or invoking a read, create, decide, cancel or confirm call. A later
  refusal or rollback then leaves the admitted attempt counted. An exhausted
  bucket returns `import_busy`. The `0004` provider will grant execution to the
  identity/source gateway.
  [Page cursors](../src/kurafolio/ingestion/cursors.py) follow the declared
  token format: canonical cursor JSON and an HMAC-SHA256 over those exact bytes,
  each unpadded base64url and joined by a dot, at most 1,024 characters. The key
  is derived from the instance secret for the `wealth-ledger/ingestion-cursor-v1`
  purpose. The API checks the MAC in constant time before decoding, then rejects
  noncanonical JSON, open payloads and alternative base64 spellings. A cursor is
  signed, not encrypted, and holds only opaque IDs, a fixed filter, a position and
  an expiry. The database never holds the key.
  `read_sets_v1` and `read_preview_v1` take that already-verified payload and
  recheck it against live authentication before using its position. The checks
  cover user, portfolio, the SHA-256 realm digest of the guard's canonical realm,
  filter, resource, revision, review digest and expiry. A cursor expires no later
  than the session's absolute or 30-minute idle limit; for previews it also expires
  no later than the set and preview. `read_sets_v1` lists set views newest first
  in pages of 1 to 50 with an optional exact state filter. `read_preview_v1` pages
  the stored review document's rows. It stops before 50 rows or 4 MiB of canonical
  row bytes and never splits a row. A review with no rows has an empty first page
  and no next cursor; a cursor at or past the last row returns `import_stale`.
  It reports `can_confirm` only for the current
  READY revision with a complete Plan before expiry. A later set revision leaves an
  old preview readable but not confirmable. Both return the unsigned next-page
  payload for the API to sign. The import list and preview routes sign those
  payloads with a dedicated derived key and verify incoming cursors before reads.
  The private `_guard_worker_v1(worker, token, request)` helper is the first
  check of every SQL worker function. Worker identity is the actual database login:
  the registry row named by the worker UUID must belong to `session_user` and be
  enabled. The request's credential epoch must equal the registry's, and its
  realm digest must equal the current realm digest. The installed profile version
  and both instance readiness markers are checked first. The UUID, token and
  request fields are assertions, never scope authority. The helper returns the
  SHA-256 of the token's 32 decoded bytes for the caller's lease check. It
  needs no user session, so cleanup can run after the originating session
  ends. Every SQL worker function calls it first.
  The declared gateway function `create_set_v1` takes only an `operation_id` and
  one to four member selections. Each selection names a connection, installation,
  format version and an optional declared size of at most 10 MiB; no financial
  value is accepted. It follows the same receipt-first replay as cancel, locks the
  source lifecycle rows, reserves one set's fixed 16 MiB storage capacity through
  `_quota_v1`, then locks the ingestion root and checks the receipt again. Each
  member must use an enabled file-import connection and enabled source on the
  same installation, ACTIVE catalog availability and exactly one reviewed wrapper
  profile for that installation and format. Any failure returns a fixed code and
  rolls back the reservation and every row. On success the database builds each
  member's child context itself, following the owner's Option A decision. The
  context carries a fresh job ID, member ID, fence 1, the wrapper profile and image
  digests, and an evidence time from the database clock in whole UTC seconds. A
  parser-v2 profile gets a fresh source reference; a native discovery profile gets
  a fresh ephemeral namespace, never real tenant, portfolio or connection IDs. The
  set starts RECEIVING with a 24-hour expiry, its members start `waiting` with
  their source pins recorded, and one CREATE receipt and CREATED audit row hold
  the set view.
  `reserve_member_v1` opens and binds one raw upload attempt without ever
  receiving raw content. `reserve` needs a RECEIVING set at the expected revision,
  rechecks the member's creation-time pins (a changed generation returns
  `import_stale`), counts one raw attempt and takes the user's one concurrent raw
  slot. It needs exactly one enabled worker. The member becomes `receiving` with a
  120-second raw deadline, a re-upload advances the fence and clears old raw
  fields, and an unbound 30-second offer lease is created that no worker can
  claim. `bind` accepts the SHA-256, length and handoff-token digest once, from the
  same session, before the deadline and offer expiry. It extends the offer by up
  to 60 seconds within the raw deadline. It returns the handoff metadata and,
  under `context_unpadded_base64`, the member's stored context bytes as unpadded
  standard base64 without line breaks. Both are for the trusted API only and never
  belong in a public response. The upload route adds its own
  plaintext token, decodes the context for the worker frame and removes that key
  before it validates `Handoff`. Opt-in PostgreSQL tests cover
  replay, a reused operation, quota exhaustion, each unavailable-source case, the
  native namespace, cancel-then-purge release, reservation rollback on every
  refusal, missing or ambiguous workers, re-upload fencing and the returned context
  bytes at 1 byte and 1 MiB. The upload route calls `reserve_member_v1` before
  pulling raw bytes, then calls it again to bind the received file.
  The SQL worker functions `claim_member_v1` and `renew_member_v1` handle normalize
  leases; the prepare and cleanup kinds return `import_invalid` here. Both take no bytes and call `_guard_worker_v1` first.
  Scope comes only from the stored set row, and locks follow the reserve order.
  The lease must be the member's one live normalize lease at the requested fence,
  name the calling worker and match the handoff-token digest
  (`authentication_required` otherwise). The set must still be RECEIVING and
  unexpired, and the member's creation-time pins are rechecked. As r7 requires,
  the session that reserved the attempt must still be live, with the same user
  and credential version (`session_changed` otherwise), and no lease runs past
  the member's 120-second raw deadline (`import_reupload_required` once it
  passes). `claim` also needs
  the bound raw digest, the member's context digest and the context's job ID. It
  moves the member to `normalizing` and the lease to `active`, storing the claim
  request ID and digest. Repeating that exact claim returns `already_claimed`;
  another request ID returns `import_conflict`. `renew` extends an active lease,
  never shortening it, and stores its acknowledgement so that a repeated request
  gets the same bytes back. Lease deadlines are whole seconds, 30 seconds ahead
  and never past set expiry. Every acknowledgement carries a `source_fingerprint`:
  the SHA-256 of the canonical Plan `pinned_sources` entries for the set's
  members in member-ID order. Opt-in PostgreSQL tests cover claim, lost
  acknowledgements, renew replay and every refusal leaving the offer unchanged.
  `admit_stage_v1` uses the same lease checks on an active lease and is the only
  worker function so far that takes bytes: the child's canonical minimal evidence.
  The bytes must match the request's length and stage digest, and the request's
  raw digest must be the member's. A stage with the same digest already stored for
  the member returns `already_admitted` without parsing again. A different stage
  stored since this attempt's offer returns `import_conflict`, so each raw attempt
  admits at most one stage. Otherwise `_validate_minimal_v1` checks the document.
  Its provenance must name the member's raw digest, installation, wrapper profile
  and format, the request's discovery digest, and the context's image digest,
  evidence reference, evidence time and parser API; any difference returns
  `import_invalid`. The stage must also fit the set's reservation with the other
  retained transient bytes (`import_limit` otherwise). It is then stored until set
  expiry. The member stays `normalizing` with no stage digest until a finish call
  admits it. Opt-in PostgreSQL tests cover parser and native evidence, replay, a
  second stage, each provenance mismatch and the reservation bound, with nothing
  stored on refusal. The dedicated import worker calls it with the child's canonical evidence.
  `finish_member_v1` ends an active normalize lease with one outcome and up to
  three launcher cleanup proofs for the same job and fence. A lost acknowledgement
  is answered from the finished lease's stored result; any other request on it
  returns `import_stale`. `stage_admitted` needs no error code, the uploader's
  live session, valid source pins and exactly one stage stored during this attempt. The member becomes `admitted`
  with that stage digest, and when every member is admitted the set moves to
  NORMALIZING for preparation. `reupload_required` and `rejected` need an error
  code from the public member result list, and neither depends on the source
  still being available. A re-upload request makes the member `reupload_required`;
  the next reserve starts fence 2 and clears the error code. Following the owner's
  decision, `rejected` rejects the whole set: it becomes REJECTED with cleanup
  pending, every member is rejected, the finishing member keeps the error code and
  other live leases are cancelled. No receipt is written because no user operation
  is involved. Also by owner decision, the user's raw slot is released only when
  at least one proof was sent and every proof says `absent` or `not_created`.
  Otherwise the acknowledgement says `cleanup_complete: false` and the slot stays
  held for a later cleanup call. Proofs are checked for shape and stored on the
  attempt's lease. Each normalize lease records whether its attempt still holds
  the raw slot that reserve took (`raw_slot`), so a slot is released at most once
  by finish or cleanup, never by both. Opt-in PostgreSQL tests cover each outcome,
  replay, slot release and retention, a two-member set and every refusal
  leaving the attempt unchanged. The dedicated import worker calls it once per normalize attempt with the launcher's cleanup proof.
  `claim_plan_v1` and `cleanup_set_v1` give terminal sets back their capacity
  after the originating session has ended. `claim_plan_v1` with
  `work_kind: cleanup` takes a worker-generated token (the worker must not reuse
  one; the database does not check) and picks the oldest set that is terminal
  with cleanup `pending` or `failed`, has no live cleanup lease and is not waiting
  out a backoff. By owner decision, a set that has had n cleanup leases waits
  30 seconds × 2^(n−1), capped at 15 minutes, from the creation of its latest
  cleanup lease on the database clock. Every earlier cleanup lease counts,
  including expired and cancelled ones. A waiting set never blocks a newer one,
  and when only waiting sets remain the claim returns `no_work`. A set past its
  expiry is first expired under its lock, exactly as a user call would expire it.
  A set whose root another call holds is skipped rather than waited for, and the
  trigger refuses a second live cleanup lease for one set. The claim stores the token's digest on a 30-second cleanup
  lease. Following the owner's decisions, the lease carries a fixed cleanup
  session marker instead of a user session, its fence is 1 plus the set's earlier
  cleanup leases, and its acknowledgement's `source_fingerprint` is the set's
  creation request digest. Repeating the same claim request returns
  `already_claimed`; a claim request ID the worker already used for other work
  returns `import_conflict`; with nothing eligible the result is `no_work`. A
  lapsed cleanup lease is closed as expired before the set is handed out again.
  Cleanup leases last 30 seconds and cannot be renewed yet.
  `cleanup_set_v1` takes the lease's job ID and fence, the same token, and up to
  twelve proofs. Each proof must name a normalize attempt of this set that was
  bound to a handoff token, at most three times. A proof's `checked_at` must be a
  UTC Instant whose fraction matches its `fractional_digits`; finish checks the
  same shape. A restore or new incarnation since the claim makes the lease
  stale. It locks the raw and storage quota
  rows before the set. Every raw slot still held by a fenced attempt is then
  handled once. Cleanup can release a never-bound attempt or a finished native
  pre-launch refusal without a proof once the 120-second deadline from reserve
  has passed and the API can no longer hold the raw buffer. A bound attempt
  otherwise needs at least one matching proof, and every matching proof must
  say `absent` or `not_created`. Cleanup stores those proofs on the attempt.
  When no slot is left held, `_purge_v1` removes transient rows and releases the storage
  reservation (`purged`). Otherwise, by owner decision, the proofs are kept, the
  set stays `failed` with its storage held, and a later claim retries it once
  its backoff has passed (`cleanup_pending`). The finished lease stores its
  acknowledgement for replay.
  Both functions refuse to run outside READ COMMITTED, which their lock
  rechecks rely on. The lease trigger enforces the same rules: a slot moves only from `held` to
  `released`, a recorded proof is never removed, and a closed attempt can change
  nothing else. Opt-in PostgreSQL tests cover cancel during reception, cancel
  before claim, expiry before claim, a slot already released by finish, pending
  and failed proofs, oldest-first selection, backoff, replay and every refusal
  leaving the lease and slot unchanged. The dedicated import worker's cleanup loop calls them; its normalize path calls `claim_member_v1`, `renew_member_v1`, `admit_stage_v1` and `finish_member_v1`. Its prepare step calls the `prepare` branch of `claim_plan_v1`, then `read_plan_basis_v1` and `prepare_preview_v1`.
  Every `claim_plan_v1` call that passes the worker guard and the READ COMMITTED
  check first sweeps up to eight normalize attempts whose lease and 120-second
  raw deadline have both passed, oldest lease deadline first. The set must be
  live and before its expiry. Each swept member becomes `reupload_required` with
  `import_reupload_required`, its lease becomes `expired`, and any stage that
  attempt stored is deleted so the same file can be uploaded again. The set and
  its revision, other members and accepted data stay unchanged. These changes
  stand whatever the claim then answers, including a refusal. The sweep runs
  inside `claim_plan_v1`, so it needs a running worker; the worker's cleanup loop
  calls it for cleanup claims.
  A never-bound attempt's raw slot returns once 120 seconds have passed since
  reserve. Cleanup can release a finished native pre-launch refusal at the same
  deadline. A swept bound attempt has no proof, so its slot stays held and
  the user's next reserve returns `import_busy` until `cleanup_set_v1` proves
  the slot after cancel or expiry. The planned late-proof release (IMP-007Q) can free it sooner
  only from the worker process that still holds the attempt's handoff token.
  After a worker restart, that slot returns only at set cleanup. Opt-in PostgreSQL
  tests cover the sweep's bound, fencing, slot handling, races and stage guard.
  The `prepare` branch of `claim_plan_v1` verifies the session that completed
  the last admitted upload or submitted the current decision. It also checks
  every admitted stage and its source pins. It records the set revision and
  accepted, mapping and control generations on the lease. Claim replay returns
  the same job while the lease, session and generations remain current.
  The checked `read_plan_basis_v1` fragment pages admitted inputs and scoped
  accepted evidence under the live prepare lease. Its private `decisions`
  resource returns a header with the stored digest and ordered typed items
  so a worker can reconstruct the current decisions. The `context` resource
  returns one row with the Plan scope, set expiry and ordered member source
  pins. The worker can compare the pins' canonical digest with the prepare
  claim fingerprint. Each `authorities` row includes the latest accepted link
  ID and revision alongside the decision and evidence references. Page reads
  retain no lease result. The `prepare_preview_v1` fragment checks the review
  against the admitted stages, live pins and prior authority choices. A READY
  preview requires explicit Decisions, even when every existing mapping can
  be reused. Initial preparation presents a NEEDS_MAPPING or CONFLICT review
  without an executable Plan. After the user confirms the decisions, the READY
  preview passes the existing Plan and accepted-reference checks. The function
  stores the immutable preview and returns the saved result on a
  valid retry. IMP-007F wires these private calls into the worker, and
  IMP-007D verifies the installed functions and grants.

In the `0010` scale render, `read_plan_basis_v1` returns one `holdings_account`
row per selected account in `heads` instead of one `holdings_head` row per
holdings head. An account is selected when at least one of its current heads has
a connection pinned by the set or when a stored decision mapping targets its ID.
The row carries the selected head's account version, label and snapshot time,
`head_count` and `position_count`, `connection_id` (or null when the account's
heads span connections), up to 64 sorted head pins (empty above 64), and `closed`
and `closing_time`. Each revision row carries the required boolean `tip`; a key's
chain may omit middle revisions unless a decision, head, authority or economic
claim names them. The `0007` to `0009` renders keep the `closures` profile and
full chains. The `0010` SQL is frozen with the `scale` profile, so changing `live`
does not change the merged `0010` render.

The `0011_competing_streams` contract amendment `competing-streams-v1` extends the
`live` profile only. In the existing `heads` resource it adds two closed `BasisRow`
kinds: `accepted_stream` (`revision_id`, `connection_id`, `account_id`,
`activity_kind`, `source_kind`, `window_group`) and `accepted_window`
(`window_group`, `local_id`, `account_id`, `coverage_kind`, `instrument_scope`,
`time`). It also adds the closed `PreviewRow` kind `competing_streams` allowed only
in CONFLICT reviews: `ordinal`, `pair_count`, and one to 128 sorted `pairs`
(`member_id`, `local_id`, `accepted_revision_id`, `connection_id`, `account_id`).
`window_group` is the SHA-256 of canonical `version: 1` plan and member. The
`r7`, `closures` and `scale` profiles refuse all three kinds.

The pure builder in `src/kurafolio/ingestion/review_bundle.py` turns one prepare
lease's basis pages into a `ReviewBundle`, using only admitted stages, stored
decisions and accepted revisions, heads and links. It produces NEEDS_MAPPING with
every eligible existing candidate and one proposed candidate per entity, CONFLICT
with a `required_decision` for each blocked fact and no Plan, or READY with the
complete Plan. It never chooses a mapping or authority for the user or generates
IDs; the caller supplies IDs. Amounts are copied unchanged, and contributions,
wallet balances and zero holdings are never inferred. Fixed error codes refuse an
untrusted basis or a bundle over 16 MiB. When an incoming activity overlaps an
active accepted activity from another connection on the same mapped account and
kind, the builder shows CONFLICT with `required_decision: 'authority'` and one
`competing_streams` row. The row names the competing accepted revisions (up to
128 sorted pairs) and the total `pair_count`; with more than 128 unresolved pairs,
one decision request cannot resolve the set, so the user can import a file with a
shorter period or cancel it. A chosen `independent` or `authority` decision, or an
existing satisfying link, makes the pair READY. A `mirror` decision satisfies the
pair, but its review stays CONFLICT with `required_decision: 'unsupported'` until
IMP-007Y.
The worker's prepare step calls the builder.

## Explicit 0004 installation

For API readiness on a `0004` target, `verify_runtime_inventory` checks the exact
installed inventory through the runtime role's own login with its existing rights.
It only reads; `verify_inventory` remains an operator check requiring database
CREATE. `/readyz` on the `ingestion` profile calls the runtime verifier. It never
calls the operator verifier or the predecessor source-profile verifier.

The operator command installs the schema on a verified PostgreSQL 18
`0003_source_lifecycle` instance with completed identity setup. Use a synthetic
instance and separate operator, financial reader, identity/source gateway and
ingestion worker roles. The source catalog and identity key must match the
initialized instance.

```sh
python -m kurafolio.web_v2 operator migrate-ingestion \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker
```

The command verifies inherited and new definitions, applies the profile's
read-only financial grants and checked function grants, and commits only after
the installed inventory matches. It leaves ingestion inactive pending runtime
profile and launcher readiness. Existing 0001–0003 clients refuse the newer
revision. The migration has no destructive downgrade.

## Explicit 0005 invitation status

Revision `0005_invite_status` adds one gateway function, `wl_identity.invite_status_v1(text)`, and re-guards the 28 functions that
check the revision. `0005` adds no table, column, constraint, index, policy, type or
trigger, so the structure digests of `0004` still apply. Run the operator order for
an ingestion instance as follows: `migrate-ingestion`, then `migrate-invite-status`,
then `migrate-preferences`, `migrate-account-closures`, `migrate-bounded-validators`,
`migrate-market`, `migrate-import-scale`, `migrate-competing-streams`,
`migrate-market-fx` and `serve --schema-profile ingestion --market-role <market role>`.
The `ingestion` runtime profile serves only `0012_market_fx`. An older
database is refused at startup, and so are the operator `setup`, `invite`,
`account` and `identity status` commands with `--schema-profile ingestion`.

```sh
python -m kurafolio.web_v2 operator migrate-invite-status \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker
```

The command takes the same arguments as `migrate-ingestion`, runs in one operator
transaction on a verified, initialized `0004` instance, prints
`{"schema_revision": "0005_invite_status", "functions": 69, "ready": ...}` and has no
downgrade. A second run on `0005` only verifies. `migrate-ingestion` stops at `0004`
and answers `schema_unsupported` on a `0005` database. `0005` is not applied to
`identity` or `sources` instances. Take `backup-ingestion` first; to go back, restore
that `0004` backup into a new empty database.

`backup-ingestion` and `restore-ingestion` accept `0004` through `0012`.
The manifest `revision` selects the profile (`functions` is `68`, `69`, `71`, `71`, `71`,
`71`, `71`, `71` and `71` for `0004` through `0012`, respectively). Other revisions return
`restore_required`. Earlier manifests verify unchanged, and a restore returns the
revision the backup recorded.

## Explicit 0006 user preferences

Revision `0006_user_preferences` adds one table,
`wl_identity.user_preferences` (one row per user, no row-level security and no grant
to any role), and two gateway functions, `read_preferences_v1(text, bigint)` and
`write_preferences_v1(text, bigint, bigint, text, text, text)`. Both find the user from
the session digest only; no argument names a user. `0006` re-guards the 29 functions
that check the revision (the 28 of `0005` and `invite_status_v1`). The profile checks the
installed revision and inventory at startup and refuses databases older than `0012`; a
catalog whose revision row disagrees with the function bodies answers
`instance_not_ready`. The
operator order for an ingestion instance is `migrate-ingestion`, `migrate-invite-status`,
`migrate-preferences`, `migrate-account-closures`, `migrate-bounded-validators`,
`migrate-market`, `migrate-import-scale`, `migrate-competing-streams`,
`migrate-market-fx`, then `serve --schema-profile ingestion --market-role <market role>`.

```sh
python -m kurafolio.web_v2 operator migrate-preferences \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker
```

The command takes the same arguments as `migrate-invite-status`, runs in one operator
transaction on a verified, initialized `0005` instance, prints
`{"schema_revision": "0006_user_preferences", "functions": 71, "ready": ...}` and has no
downgrade. A second run on `0006` only verifies; `migrate-ingestion` and
`migrate-invite-status` answer `schema_unsupported` on a `0006` database, and
`migrate-preferences` answers it on `0002` to `0004`. `0006` is not applied to
`identity` or `sources` instances. The inventory freezes the structure digests of the
PG18 synthetic installation and the constraint and column hashes of the new table.
Take `backup-ingestion` first; to go back, restore that `0005` backup into a new empty
database, which loses preferences saved after the backup. A `0006` backup keeps the
preference rows and revisions; a restore still revokes sessions, invitations and
setup codes. The contract is in [web-v2-identity.md](web-v2-identity.md#user-preferences).

## Explicit 0007 account closures

Run `migrate-account-closures` after `migrate-preferences` and before
`migrate-bounded-validators`:

```sh
python -m kurafolio.web_v2 operator migrate-account-closures \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker
```

On a verified, initialized `0006` instance, the command installs the new table and
functions in one transaction. It moves 31 revision checks to `0007` and returns
`{"schema_revision": "0007_account_closures", "functions": 71, "ready": ...}` without
activating ingestion. A second run only verifies the installation. The financial
reader can select closure facts in its own tenant and portfolio. The gateway and
worker have no direct access to the table.

Take a `0006` backup before upgrading. There is no downgrade; to roll back, restore
that backup to a new empty database. Closures recorded after the backup are not
in that database. A `0007` backup records the closure table's row count and digest
alongside the existing relation evidence, and its restore verifies the same rows.

### Absent accounts: keep, or mark closed?

Once mappings are complete, a holdings import asks about an account if all of its
current holdings heads came from one connection, the set has holdings coverage
from that connection, no member covers the account, and at least one of its heads
is not closed. Coverage of any status counts, even from another connection in the
same set. Activity-only imports do not ask this question. A review still waiting
for mappings shows neither closure questions nor closure refusals.

An `absent_account` row shows the account label, snapshot time, number of heads and
total positions in their scopes. The label, account version and original snapshot
time come from the head whose revision was accepted most recently; ties use the
greater revision UUID, then the greater head key. The row lists the heads and
their revisions in key order, up to 64 heads. Above that limit it still shows
the counts, but offers only keep and does not list the pins.

The count uses positions referenced by each head's current accepted snapshot.
Each position must map to that account and match the head's stored scope: all
instruments, the specified instrument category, or one of the specified instrument
IDs. Counts are summed across heads; they are not a count of distinct instruments
across the account.

Keep is the default and adds no fact or generation change. A decision for an
account that is not absent, or a close decision above the head limit, produces a
`closure_refused` row and prevents confirmation. Changing a decision makes the
earlier preview stale.

On confirmation, close appends one `wl_ingestion.account_closures` fact per account
with all its current head pins and the evidence time of the newest holdings member
from its connection. An evidence-time tie uses the greater member UUID. The fact
retains the original time token and leaves earlier snapshots, revisions, lineage
and positions intact. It supplies no price, proceeds or cash movement.

A later accepted observation can reopen an account by advancing a named head or
creating a new head. It must have evidence newer than the latest active closing
time across the account's current heads, including when the new observation
uses a different scope. A head still pointing to a named revision stays closed.
An account with any reopened head can be asked about again.

Under rule 9, re-uploading an older holdings file after an account was marked
closed currently yields a `CONFLICT` review with an `unsupported` snapshot,
even if the file is an exact duplicate or the historical snapshot would change
nothing. The SQL guard skips those facts; the review intentionally remains
stricter for now. IMP-118 tracks allowing these no-change re-uploads to pass.

The live `account-closures-v1` contract overlays `Decisions`, `Plan`, `BasisRow`
and `PreviewRow` and adds `ClosureDecision`, `HeadPin` and `PlanClosure`.
`definition(..., profile="live")` sees the overlay; the default `r7` profile
retains its previous definitions. Runtime `BasisCursor`, `BasisPage`, `BasisRow`
and `ReadBasisRequest` already extend the frozen bundle with the private
`decisions` and `context` resources described above. The overlay builds on those
runtime definitions. The frozen r7 bundle stays unchanged.

Version 2 decisions can include keep or close answers. A plan stays version 1
unless it closes at least one account, in which case version 2 pins the closure
facts. A closure increments `accepted_generation` once for the set. The unchanged
`facts.accepted.v1` event includes each closure pin in `changed_head_keys`; prepare
refuses plans that would put more than 40,000 keys in that list. Replaying the same
confirmation changes nothing.

## Explicit 0008 bounded validators

Run `migrate-bounded-validators` after `migrate-account-closures` and before
starting the `ingestion` profile:

```sh
python -m kurafolio.web_v2 operator migrate-bounded-validators \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker
```

On a verified, initialized `0007` database, the command replaces the two validator
bodies and moves 31 revision checks to `0008` in one transaction. It returns
`{"schema_revision": "0008_bounded_validators", "functions": 71, "ready": ...}`.
Active ingestion stays ready; the command does not activate an inactive instance.
A second run verifies the installed catalog.

Backup and restore accept `0008` through `0012` and continue to verify `0007` backups.
There is no downgrade. Take a `0007` backup before upgrading; to roll back,
restore that backup to a new empty database.

## Explicit 0009 market prices

Run `migrate-market` after `migrate-bounded-validators` and before starting the
`ingestion` profile:

```sh
python -m kurafolio.web_v2 operator migrate-market \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker --market-role market_refresher
```

The command requires a distinct market login role: LOGIN, no superuser, no
BYPASSRLS, no CREATEDB/CREATEROLE, no role membership. On a verified, initialized
`0008` database it adds schema `wl_market` with `quotes`, `checks`, `split_flags`
and `runner`, seven market functions, the public market read policy and grants,
moves the 31 inherited revision checks to `0009`, and returns
`{"schema_revision": "0009_market_prices", "functions": 71, "ready": ...}` in one
transaction. The runtime role reads the four tables and calls `request_refresh_v1`;
the market role reads them and calls the other six functions; the gateway and
worker have no access to `wl_market`. No login role can insert, update or delete a
market row directly.

`backup-ingestion` and `restore-ingestion` take `--market-role` at `0009` through
`0012` and refuse it for earlier revisions. The manifest carries the `wl_market`
relation evidence and the frozen market structure digest; restore verifies them
and returns the revision the backup recorded. `activate-ingestion` and `serve`
require `--market-role`. There is no downgrade: take a `0008` backup first; to
roll back, restore it into a new empty database and lose market quotes written
after the backup (they are refetched).

## Explicit 0010 import scale

Run `migrate-import-scale` after `migrate-market` and before `activate-ingestion`
or `serve`:

```sh
python -m kurafolio.web_v2 operator migrate-import-scale \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker --market-role market_refresher
```

The command requires the four distinct login roles and the same catalog, key and
initialized-instance checks as `migrate-market`. On a verified, initialized
`0009_market_prices` database it adds owner-only immutable lookup tables
`wl_ingestion.revision_bookings` and `wl_ingestion.head_effects`, replaces the
eight `0010` function bodies, advances the 31 inherited and seven market
revision-check literals to `0010_import_scale`, and returns
`{"schema_revision": "0010_import_scale", "functions": 71, "refused_stages": 0,
"refused_accepted_inputs": 0, "ready": ...}` in one transaction. It validates
every stored accepted input and every open set's stored stage once with the
`0010` validator; a refusal aborts the transaction with
`migration_target_invalid` and the refused counts, leaving `0009` and every row
unchanged. An accepted input above the supported size also aborts the upgrade
with `migration_target_invalid`. Accepted history is append-only, so the operator
has no supported fix: nothing is changed and the instance stays on
`0009_market_prices`. Open imports above the supported size can be cancelled
before upgrading; accepted inputs cannot be cancelled or removed. The
upgrade fills `revision_bookings` from the accepted plans in plan order, one row
per source revision with account and instrument targets, and `head_effects` for
every Plan head; it checks them against the stored plans and every current
snapshot head, then advances `control_generation` once for each portfolio with a
non-terminal set. A preview prepared before the upgrade is stale: confirmation
returns `import_stale` and the worker reports `no_work`; submit the same
decisions again with a new operation ID and the current set revision, or cancel
the set. A second run only verifies. There is no downgrade: take a `0009` backup
first; restore it to a new empty database to roll back. `backup-ingestion` and
`restore-ingestion` accept `0004` through `0012` and require `--market-role` at
`0009` through `0012`. The `0010` restore profile verifies the new lookup tables'
relation evidence and the frozen structure digest.

## Explicit 0011 competing streams

Run `migrate-competing-streams` after `migrate-import-scale` and before
`activate-ingestion` or `serve`:

```sh
python -m kurafolio.web_v2 operator migrate-competing-streams \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker --market-role market_refresher
```

The command takes the same four distinct login roles, catalog, and initialized-instance
checks as `migrate-import-scale`. On a verified, initialized `0010_import_scale`
database it replaces only `read_plan_basis_v1` and `prepare_preview_v1`, advances
the revision literal in the 38 guarded functions (31 inherited and seven market
functions) to `0011_competing_streams`, leaves all tables, columns, constraints,
indexes, policies, triggers and grants unchanged, and returns
`{"schema_revision": "0011_competing_streams", "functions": 71,
"refused_stages": 0, "refused_accepted_inputs": 0, "stale_plans": 0,
"expired_plans": 0, "validated_plans": ..., "ready": ...}` in one transaction. It
validates every stored accepted input, every non-terminal set stage, and every stored
Plan that can still be confirmed with the unchanged `0010` validators. Refused
accepted inputs or stages abort with `migration_target_invalid` and their counts;
a confirmable Plan that otherwise fails validation also aborts with
`migration_target_invalid`, and its `refused_stages` and `refused_accepted_inputs`
detail can both be `0` because those counts cover only refused inputs and stages,
not Plans; an `import_stale` Plan is counted as `stale_plans` and left untouched;
an expired current READY Plan is counted as `expired_plans`. It never moves a generation
counter, so accepted rows, stored previews, Plans and links keep their bytes and an
open READY preview can still be confirmed. A set previously refused by the database
check is prepared again on its next claim and becomes CONFLICT with the authority
choice. The operator output gives counts only, never document contents. A second
run only verifies. There is no downgrade: take a `0010` backup before upgrading and
restore it into a new empty database to roll back; imports accepted after the
backup are not in it. `backup-ingestion` and `restore-ingestion` accept `0004`
through `0012`, require `--market-role` at `0009` through `0012`, and the `0011`
restore profile verifies the unchanged `0010` structure digest plus the `0011`
function inventory. The `0011` worker and API understand the two new basis rows;
an older worker cannot read them and an older image refuses the new revision.

## Explicit 0012 market FX

Run `migrate-market-fx` after `migrate-competing-streams` and before serving or
activating on the current profile:

```sh
python -m kurafolio.web_v2 operator migrate-market-fx \
  --secret-file operator.conninfo --key-file identity.key \
  --source-catalog-file source-catalog.json \
  --runtime-role financial_reader --identity-role identity_gateway \
  --worker-role ingestion_worker --market-role market_refresher
```

On a verified, initialized `0011_competing_streams` database it adds
`wl_market.fx_rates` and `wl_market.fx_checks`, the guarded
`wl_market.record_fx_v1` function, advances the 39 revision guards from
`0011_competing_streams` to `0012_market_fx`, and returns
`{"schema_revision": "0012_market_fx", "functions": 71, "refused_stages": ...,
"refused_accepted_inputs": ..., "stale_plans": ..., "expired_plans": ...,
"validated_plans": ..., "ready": ...}` in one transaction. It performs no import
validator change, but the serving revision changes, so it validates stored
accepted inputs, non-terminal set stages and every confirmable stored Plan once
with the unchanged `0011` validators, following Decisions needed item 9 (a). A
refusal aborts with `migration_target_invalid`, rolls back both FX tables and the
guards, and leaves the database on `0011_competing_streams`; the operator output
contains the code and counts only. An expired or `import_stale` Plan is counted
and left as it is. The migration moves no generation counter, so stored documents
keep their bytes and an open READY preview can still be confirmed. An active
instance stays active; an instance never activated still needs
`activate-ingestion`. A second run only verifies. Take a `0011` backup before
upgrading; there is no downgrade. Restore that backup into a new empty database
and run the previous image to roll back. `backup-ingestion` and
`restore-ingestion` accept `0004` through `0012`, require `--market-role` at
`0009` through `0012`, and the `0012` restore profile additionally verifies
`wl_market.fx_rates` and `wl_market.fx_checks` row evidence.

When more than 128 pairs are unresolved, the review shows the real `pair_count`
and the first 128 pairs. Import a file with a shorter period or cancel the set to
proceed.

Long accepted histories can also exceed the 60-second prepare lease (55 seconds
after the 5-second margin). With 50 incoming activities on a second connection
and non-overlapping accepted history on the first, 500 accepted activities finish
on both `0010_import_scale` and `0011_competing_streams` (median total 4.8 s and
8.6 s); 1,000 and 2,000 give up with `lease_margin` on both revisions (at 2,000,
median total 61.3 s on `0011_competing_streams` and 60.5 s on
`0010_import_scale`, with 30.8 s of basis reads on the branch and 0.1 s on main).
Re-importing the exact same 50 accepted activities through their original
connection (a new set and a new file whose unused CSV column differs, so every
record is a duplicate) while another connection holds matching active activities
now completes at 500, 2,000 (non-overlapping and overlapping) and 5,000 heads
with 50 duplicate rows and no stream row, using the same 9 basis calls as
`0010_import_scale`. Across the three alternating rounds with fresh databases,
median totals at 500, 2,000 and 5,000 heads were 1.38 s, 1.30 s and 1.34 s on
`0010_import_scale`, and 1.45 s, 1.37 s and 1.42 s on `0011_competing_streams`
(overlapping 2,000 heads: 1.37 s and 1.42 s). One new activity of the account
and kind brings the full stream read back; with 500 accepted activities on
another connection in the measured set-up, an import of 50 known and 1 new
activity gives up on both `0010_import_scale` and `0011_competing_streams`. The
long non-overlapping history limit remains and is not fixed by this revision.

## Verify a synthetic 0004 backup and restore

Use PostgreSQL 18 `pg_dump` and `pg_restore` on PATH and explicit operator
connection files. Create a new private directory with mode 0700 and a physical
path without symlinks. Run `backup-ingestion` with the same role arguments
as `migrate-ingestion`, plus `--secret-file` for the source and
`--backup-directory` for that directory. The command writes `ingestion.dump`
and `manifest.json`. Retain the returned `manifest_sha256` separately from both
files. The archive and manifest describe the same database snapshot.

Run `restore-ingestion` with the same role names, the target operator's
`--secret-file`, the `--backup-directory`, and `--manifest-sha256` from the
separately retained receipt. Use an independently empty UTF-8 PostgreSQL 18
database owned by the operator. Revoke `CONNECT` and `TEMPORARY` from
`PUBLIC` and remove application `CREATE` privileges before running the command.
Only the operator and trusted cluster administrators may have access, and no
other session may be connected. Server processes without a session user, such
as autovacuum workers, do not count. Every other client session counts,
including another session from the operator, as do replication connections and
background workers. The role names referenced by restored RLS policies must
match the source.

The command verifies the archive before loading it, checks accepted records
and installed definitions, and rotates the realm. Old sessions and leases lose
authority. The restore removes transient review payloads and preserves held
raw reservations pending launcher cleanup. Both readiness flags stay off and
the connection fence remains in place. If finalization fails or is interrupted,
retain the target under isolation. Use `--resume-loaded` with the original
receipt to retry verification and finalization after a completed archive load.
If the target cannot be verified, start with a different empty database.

The restore commits the loaded, rotated and quarantined data in one transaction
and checks it again in a second transaction. The `restore_required` error alone
does not tell you whether quarantine committed. Check the target's database
comment for the restore marker. If the marker is still set, use
`--resume-loaded` with the original receipt after resolving the refusal.

A refusal after quarantine commits leaves the restored schemas present, the
marker cleared, and both readiness flags off. If the restored schemas are
present and there is no restore marker, neither `restore-ingestion` nor
`--resume-loaded` will accept that target again. Keep it isolated, end any
session that connected, and restore the same backup with the same receipt
into a new empty database. Drop the refused target after any inspection. Do
not serve or activate it.

The verified snapshot excludes subsequent accepted writes. This workflow is for
synthetic database acceptance. Application artifacts and production restore
remain separate.

## Authenticated import control and history

Start the API with the existing explicit connection, key, catalog and origin files,
plus `--schema-profile ingestion --worker-role <worker role> --market-role <market role>`. The worker and market roles are
required for this profile and refused on `identity` or `sources`. The gateway and
runtime roles come from their separate connection logins. Startup verifies the
exact installed inventory and all four roles (gateway, runtime, worker and market)
without operator privileges.

An unactivated `ingestion` instance can pass `/readyz`: readiness checks the schema,
grants, identity realm and catalog. Import routes return `instance_not_ready` (503)
until the operator runs [`activate-ingestion`](web-v2-import-worker.md#activate-an-instance).
Completing an import also needs the
dedicated worker and the separately configured upload route below. The JSON
routes do not start a parser or launch work themselves. The source routes are
also available on `ingestion`.

All eight routes require an authenticated session; unsafe methods require the
existing Origin and CSRF checks. JSON control bodies keep the 16,384-byte limit,
except `PUT /api/v2/import-sets/{set}/decisions`, which accepts up to 524,288
bytes. Every JSON body has a 10-second receive deadline. On `identity` and
`sources` these routes return 404 without reading a body or accessing the
database. The binary upload route is also exclusive to `ingestion`.

| Method and path | Request | Success body / status |
|---|---|---|
| `POST /api/v2/import-sets` | Create | SetResult / 201 |
| `GET /api/v2/import-sets` | Signed cursor, limit 1 to 50, optional state filter | SetList / 200 |
| `GET /api/v2/import-sets/{set}` | None | SetResult / 200 |
| `PUT /api/v2/import-sets/{set}/decisions` | Decide | SetResult / 202 |
| `GET /api/v2/import-previews/{preview}` | Signed cursor, limit 1 to 50 | PreviewPage / 200 |
| `POST /api/v2/import-previews/{preview}/confirm` | Confirm | Receipt / 200 |
| `POST /api/v2/import-sets/{set}/cancel` | Cancel | SetResult / 200 |
| `GET /api/v2/import-receipts/{receipt}` | None | Receipt / 200 |

The OpenAPI document at `/api/v2/openapi.json` exposes the frozen request and
response schemas. Decimal and counter values remain strings. Confirm accepts only
an operation ID and the digest of the preview shown to the user. Create, decisions,
confirm and cancel replay the first answer for an identical operation ID and body;
a different body with that operation ID is `import_operation_conflict`.

List and preview reads accept signed cursors and at most 50 whole rows per page.
Preview responses are flat `PreviewPage` objects with `next_cursor`; neither the
internal `page` wrapper nor the unsigned `next` payload is exposed. A malformed SQL
response is a generic `internal_error` (500), with no partial response or source
content. Cursors remain bound to the user, portfolio, realm, filter and resource.

`import_busy` (429) on these eight routes means the user's read bucket (60 calls in
300 seconds), control bucket (30 calls in 300 seconds), or the instance-wide bucket
is exhausted. Wait and retry. SQL admits the attempt before the JSON body is read
and commits that count separately, so later refusal does not refund the attempt.
There is no second Python rate limiter for import requests.

Errors use the existing generic `Error` envelope with a fixed code and message.
No file content, path, connection string or parser diagnostics reach responses or
logs. The frozen import error-status map is:

| Code | HTTP status |
|---|---|
| `authentication_required` | 401 |
| `credentials_changed` | 409 |
| `import_busy` | 429 |
| `import_cleanup_pending` | 503 |
| `import_commit_uncertain` | 503 |
| `import_conflict` | 409 |
| `import_evidence_unsupported` | 422 |
| `import_expired` | 409 |
| `import_invalid` | 422 |
| `import_limit` | 413 |
| `import_mapping_required` | 409 |
| `import_operation_conflict` | 409 |
| `import_reupload_required` | 409 |
| `import_runner_unavailable` | 503 |
| `import_stale` | 409 |
| `instance_not_ready` | 503 |
| `internal_error` | 500 |
| `invalid_headers` | 400 |
| `invalid_input` | 422 |
| `invalid_length` | 400 |
| `length_required` | 411 |
| `not_found` | 404 |
| `rate_limited` | 429 |
| `request_timeout` | 408 |
| `session_changed` | 409 |
| `unsupported_media_type` | 415 |

`length_required` applies to binary uploads; these JSON routes do not return it.

## Upload a member file

Use `PUT /api/v2/import-sets/{set}/members/{member}/raw` to send one CSV as
`application/octet-stream`. Send exactly one `Content-Length` from 1 to 10,485,760
bytes, with no query parameters, multipart, `Content-Encoding`,
`Transfer-Encoding` or `Expect`. Reception allows 30 seconds total from API
entry and at most 5 seconds without progress. A successful handoff returns
202 with a `SetResult`. Poll `GET /api/v2/import-sets/{set}` for progress.

The API checks the route, method and headers first, then the origin, session
and CSRF token. It reads the current set revision and reserves the member
through PostgreSQL before pulling any body bytes. A refusal at any of these
checks does not read the body. An upload that fails during reception does not
send partial bytes to the worker.

| Code | HTTP status |
|---|---|
| `invalid_host`, `invalid_headers`, `invalid_length` | 400 |
| `authentication_required` | 401 |
| `origin_rejected`, `csrf_rejected` | 403 |
| `not_found` | 404 |
| `method_not_allowed` | 405 |
| `request_timeout` | 408 |
| `credentials_changed`, `session_changed`, `source_unavailable` | 409 |
| `import_conflict`, `import_expired`, `import_reupload_required`, `import_stale` | 409 |
| `length_required` | 411 |
| `import_limit` | 413 |
| `unsupported_media_type` | 415 |
| `invalid_input`, `import_invalid` | 422 |
| `authentication_busy`, `import_busy` | 429 |
| `internal_error` | 500 |
| `import_commit_uncertain`, `import_runner_unavailable`, `instance_not_ready`, `source_catalog_unavailable` | 503 |

`authentication_busy` (429) means the API is already serving eight requests at
once; retry shortly. It is separate from `import_busy`, which uses the same
generic message for both causes:

- Raw rate window used up: 10 upload attempts by the user or 60 across the
  instance in 300 seconds. Wait for the rate window to pass, then retry.
- Raw slot held: the user's one upload slot is occupied, either by an upload
  in progress or by an earlier attempt whose release was not proved. An
  attempt that failed before bind frees its slot about 120 seconds after it
  started, once the worker sweeps it. An attempt that failed after bind because
  the handoff was lost holds its slot until the set is cancelled or expires and
  cleanup runs. Poll the set. If the slot stays held, cancel that set or wait for
  expiry and cleanup, then start a new set. The held slot affects every upload
  by that user. The same code also covers the instance's four shared raw slots
  filling up; if your set isn't holding a slot, wait and try again. IMP-007Q is
  planned to free proved slots sooner.

After any 5xx response or `import_reupload_required`, read the set before
sending another upload. A member still `receiving` can return `import_conflict`
until the sweep marks it `reupload_required`, or `import_busy` while the raw
slot is held. A failed response does not prove the worker lacks the file.

An upload that finishes near the 30-second reception limit can still receive
`409 import_reupload_required` at bind: the reservation's offer expires 30
seconds after reserve, and it must still be live when bind checks it. Read
the set and retry after the worker's sweep marks the member `reupload_required`
and releases the unbound slot.

After bind, the 20-second handoff budget starts when the API begins connecting
to the worker. The connection and TLS handshake can each take at most 5 seconds
of that budget. The API sends the frame in chunks of at most 64 KiB. It gives up
if a chunk does not finish within 5 seconds or the budget runs out. After
sending the frame, the API waits for the worker's answer for the rest of the
budget. The worker answers only after claiming the member, so claim time counts
against the same budget. A 10 MiB file (10,485,760 bytes) needs a link of at
least about 4.2 Mbit/s between the API and worker, or about 4.6 Mbit/s with the
largest member context and metadata. Both figures exclude TCP and TLS overhead
and the time needed for the worker to claim the member.

If the API returns `503 import_runner_unavailable` after the upload completed,
the worker may already own the file. Before uploading again, poll
`GET /api/v2/import-sets/{set}`. If the member moves to `normalizing`, the
worker took it; keep polling. If the member stays `receiving`, the worker has
not taken it. The worker's sweep marks it `reupload_required` after the
120-second raw deadline, but the raw slot stays held. To free it,
cancel the set or wait for it to expire and for cleanup to finish, then start
a new set (see "Raw slot held" above).

To enable handoff, give `serve` all six flags on `--schema-profile ingestion`:

| Flag | Value |
|---|---|
| `--handoff-url` | Worker address as `https://host:port`, with an explicit port and no path, query or fragment. |
| `--handoff-peer-dns` | The exact DNS name on the worker certificate, used for TLS even if the URL uses an IP address. |
| `--handoff-instance-id` | Canonical UUID of the shared instance. |
| `--handoff-ca-file` | CA certificate file used to verify the worker. |
| `--handoff-cert-file` | API client certificate file. |
| `--handoff-key-file` | API client private key file, owned by the API process user with no group or other permissions. |

Issue the API certificate with exactly one DNS name matching the worker's
`api_tls.peer_dns` and one URI, `urn:wealth-ledger:instance:<instance_id>:peer:api`.
Sign it with the CA the worker trusts. Without the six flags, authorized uploads
return `import_runner_unavailable` before reservation or body read. The instance
must also be [activated](web-v2-import-worker.md#activate-an-instance).

## Remaining acceptance

Activation does not finalize a restore, rotate credentials or deactivate an
instance. Native discovery in the contained parser child (IMP-007Z) remains
unfinished. End-to-end acceptance must exercise atomic
effects, replay, shared capacity, races, cleanup, effective Linux containment
and receipt history after authorized activation. The [IMP-007G results](#independent-acceptance-results-imp-007g)
record 20 PASS, 11 FAIL and 5 NOT RUN cases: booking, two-connection authority and
restore-finalization branches include FAILs, A07-08 is NOT RUN for its
unproducible genuine-SHA-256-collision input under the owner-approved exception,
the contained launcher passed on native Linux `amd64` in CI (PR #229 runs
51646321678 and 51646315006 on `0b001eb`; five containment tests in each) and on
Docker Desktop Apple Silicon, while native Linux `arm64` (no runner; IMP-127) and
Windows rows remain NOT RUN, and the booking FAILs (A07-01, A07-06, A07-07, A07-09)
and races-and-faults FAILs (A07-20 distinct-operation race, A07-21, A07-25 and
A07-35) block OPS-015; there is no isolation-group FAIL, but the A07-26 containment
row is NOT RUN because native Linux `arm64` has no runner (IMP-127) and the
worst-branch rule applies, so isolation is not fully proven for OPS-015 under the
r7 mandatory-groups rule.

The new backend does not yet calculate portfolio balances, quotes or reports.
Frontend delivery, report parity and existing-workspace adoption are separate
stages. No current code automatically switches a legacy workspace or rewrites its
financial history.

## Developer checks

Run from the repository root in a supported environment with the locked Web test
dependencies:

```bash
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_ingestion_*.py' -v
PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_postgres_migration.py' -v
```

These focused checks include synthetic evidence and review tampering, parser2
examples, exact native activity/metadata/snapshot vectors, profile-token and
lifecycle negatives, framed bytes, raw ASGI messages and disposable local TLS certificates.
By default, the storage test above checks generated structure without installing a database.
They do not certify authenticated routes, a complete PostgreSQL migration or
Linux child containment. The dedicated import worker runs parser2 members only:
a member whose context is `native_discovery_v1` is finished `rejected` with
`import_evidence_unsupported` before any container starts, and its received
bytes are dropped. Native discovery in the child is IMP-007Z. Real database and
container checks must use disposable synthetic resources and report their own
executed evidence.

An optional storage-fragment check starts its own PostgreSQL 18 Linux container,
with no network or published port, a temporary private bootstrap secret and
bounded memory/tmpfs resources. The exact image referenced by
`IngestionAppendOnlyPostgresTests.IMAGE` in the test module must already be cached;
the test uses `--pull never`. It verifies nonce ownership before removing only
its own container.

```bash
KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -p 'test_postgres_migration.py' -v
```

CI runs this check in the `postgres-ingestion` job on every push and pull request,
after pulling that exact image, and fails if any of its tests is skipped. See
[gated CI suites](development.md#gated-ci-suites-and-the-skip-guard).

This command tests append-only records, immutable event envelopes, closed/rehashed
event mutations, byte/depth limits and exact canonical Unicode/large-array bytes.
It also evaluates generated shape/scalar predicates against literal evidence and
hostile values. Deliberate graph and sub-satoshi controls pass that partial
predicate, demonstrating why it cannot be used as complete stage admission.
Separate checks invoke the declared byte helper itself, where those invalid
references and sub-satoshi quantities reject. They cover literal round trips,
canonical encoding, damaged/oversized inputs, error classes, cash-flow uncertainty,
unknown-date evidence and a denied public EXECUTE grant. These are helper checks,
not an authenticated or committable import.
Plan and reference tests additionally exercise all fixed Plan vectors, scoped
existing entity targets, exact preparation revisions, rehashed substitutions,
missing/duplicated facts, source pins, accepted-input/Plan retention, duplicates,
corrections, same-set references, head comparison and mirror cycles. Synthetic
previews and deferred parent rows isolate these helpers; they do not establish
review disclosure, a live source/lease, complete stream-authority checks or a
committable import. Developer self-tests do not establish independent acceptance.

Transition and head guard checks install both triggers inside a rolled-back
transaction over seeded synthetic rows, including already expired sets and
leases. They cover allowed and skipped state steps, revision counts, fences,
raw rebinding, preview pins, purge timing, quota windows, readiness, worker
epochs, activity chain forks and cycles, and snapshot key, scope, base and order
rules. They do not prove that the checked functions take the declared locks.

The fragment inserts explicitly roll back while deferred parent references are
incomplete. They do not prove a committable import, live authorization, complete
profile migration, transaction atomicity or restore. The opt-in flag enables tests
only; it cannot enable the application ingestion profile.

User-guard checks likewise construct and roll back synthetic readiness/identity
markers to isolate the helper. They exercise stale sessions, credential/realm
changes, initialization and catalog failures. Constructed markers do not establish
an initialized predecessor, a valid full-profile upgrade, effective application
role privileges or an end-to-end authenticated import.

See [source lifecycle](web-v2-sources.md), [parser SDK](parser-sdk.md) and
[development validation](development.md) for the preceding contracts and workflow.

## Reading accepted facts: the positions calculation

The internal `kurafolio.projection` service calculates positions from accepted
0004 facts. The ingestion profile exposes its [read-only analysis routes](web-v2-analysis.md)
with public Bitcoin and FX references and source-reported security values. There
is no analysis page yet. The SQLite projection and saved-report readers are unchanged.

`read_accepted_state(connection, context)` takes an already scoped SQLAlchemy
connection in a `REPEATABLE READ READ ONLY` transaction. The caller sets the tenant
and portfolio context. The reader uses `SELECT` only, checks the schema revision
and instance readiness, and neither opens nor finishes a transaction. It resolves
entities through the mappings pinned in the first accepting plan, reads current
activity and holdings heads, and fails without a partial state if a reference or
head is inconsistent. It needs only the existing financial reader grants.

A newer holdings head replaces the positions for its covered account and scope,
including when declared coverage is partial: an omitted position is treated as
sold. An account absent from that newer file retains its own head. Partial heads
add `missing_from_newer_snapshot_is_sold` as an assumption. This implements the
owner-approved ANL-008 rule; the stored complete-base and uncertainty markers are
retained by ingestion and are not changed by this reader.

The reader applies stored account closures from revision `0007_account_closures`
onward. A holdings head is closed when a closure for its account names the head
and the snapshot revision it still points at; the head contributes no position,
observation, assumption or gap. A pin to an older revision is the normal reopened
case: a newer accepted file that advances the pinned head, or creates another
head for the same account with a different scope, counts as usual, while a
pinned head still at its closed snapshot stays out. A closure is not a sale and
adds no proceeds, cash or price.

Every pin in a stored closure, active or inactive, must match a
`(key_digest, revision_id)` pair that an accepted plan wrote as a `snapshot`
head. A missing revision fails with `projection_reference_missing`; an unknown
key, another account's key, another account's snapshot, a non-snapshot record
or a snapshot for another scope fails with `projection_head_inconsistent`. The
read returns no partial state.

`AcceptedState.closed_accounts` lists each closed account with its decoded closing
time and sorted head keys. `Calculation.closed_accounts` exposes the account ID,
label, source closing-time token and head keys for each non-funding account. When
closures overlap, the closure chosen per head is the most recently created one
(`created_at`, then `id`, both descending) with an active pin to that head; the
account then shows the candidate with the greatest `closed_at`, with ties going
to the most recently created closure. The account version, label and closing time
all come from that closure. Funding accounts are not listed. Activity purchases
and sales are unaffected by a closure. Price refresh may still fetch prices for a
closed account because its listing query reads holdings heads directly; that
adds requests without changing a total. Databases before `0007_account_closures`
do not query the closure table.

`calculate(state, inputs)` is pure. It reads no files or report artifacts and
fetches, writes and logs no financial values. Securities, cash and crypto remain
separate classes, and Total includes each projected position once. Securities use
a matching supplied quote, or their dated source-reported market value when no
quote is supplied. An unresolved corporate action blocks that security's value.
Observed broker cash is valued at par; funding flows do not establish cash.
Holdings with non-empty unsupported reasons keep their accepted quantity and
class, but securities, cash and investment-account crypto remain unvalued with
`valuation_not_implemented`. They add no quote or FX gap. Cash cost stays
not applicable; security and crypto source costs remain available where provided.
Their class and Total complete totals stay unknown, and an unvalued BTC or LBTC
holding makes `btc_equivalent_quantity` unknown rather than netting down tracked
acquisitions. Crypto-account balance observations and funding heads keep their
exclusions. Supported zero cash, including negative-zero tokens, remains known zero at par.
The guard uses unsupported reasons, including when such a reason appears on a
positive holding.

Crypto activity groups count supported completed purchases minus sales on the
same canonical account and instrument. Mirror, void, pending and cancelled facts
are excluded. Transfers and balance observations on crypto accounts add nothing.
BTC and Liquid LBTC count 1:1 as BTC-equivalent, while broker-held coins remain
Crypto. Purchase spending stays the cost after a sale; gain is then unavailable
with `sales_counted`. Sales exceeding purchases leave quantity and value unknown.

When purchases are exactly offset by sales and no coin quote is supplied, the
tracked quantity and every report-currency value are known zero. Native `value`,
`value_basis` and `value_as_of` stay null because no native currency is established.
This case needs neither a quote nor FX and adds no quote or FX gap. With a quote,
a zero follows ordinary FX conversion. A broker crypto holdings row is outside
this tracked-zero exception and still needs a quote.

Amounts remain `Decimal`; `to_document` emits decimal strings without display
rounding. Each class and Total expose `known_subtotal` and nullable
`complete_total` per report currency. A complete total means every tracked position
has a value in that currency; source membership may still be unknown. Unknown
cost, gain, quote or FX never becomes zero. A tracked zero without a quote adds
nothing to `native_known` and is excluded from `unknown_value_count`.
`calculation_id` binds tenant, portfolio, accepted/mapping generations and all
valuation inputs through canonical bytes and SHA-256. Nothing is persisted.

The closed gap codes are `value_unavailable`, `quote_unavailable`,
`quote_currency_mismatch`, `fx_unavailable`, `valuation_not_implemented`,
`unsupported_position`, `corporate_action_unresolved`, `cost_unavailable`,
`cost_currency_mixed`, `sales_exceed_purchases` and `sale_shape_unsupported`.
Assumption and position codes are `acquisitions_assumed_held`, `sales_counted`,
`valued_as_btc_equivalent`, `crypto_fees_not_deducted`, `source_reported_value` and
`missing_from_newer_snapshot_is_sold`.

The reader raises `ProjectionUnavailable` with one fixed code:
`projection_snapshot_required`, `projection_scope_mismatch`,
`projection_schema_unsupported`, `restore_required`, `projection_reference_missing`
or `projection_head_inconsistent`. Errors contain no SQL or row values. Supported
schema revisions are explicit in `projection.accepted.SUPPORTED_REVISIONS`; a
default-suite test requires later migrations to preserve or deliberately revisit
this read contract.

Literal calculation oracles and failure cases are in
[`test_projection_positions.py`](../tests/test_projection_positions.py).
[`test_projection_accepted_postgres.py`](../tests/test_projection_accepted_postgres.py)
runs against an isolated migrated PostgreSQL instance when
`KURAFOLIO_INGESTION_TEST=1`. These are developer tests; independent review remains
a separate acceptance step. No browser import, parser sale support or deployment
is established by this internal service.

## Independent acceptance results (IMP-007G)

This section records acceptance tests written by a session independent of
IMP-007A–F, U, S and V; independent review is recorded separately and is not
represented by these results. Synthetic fixtures only; no host paths, user names or
account labels.

### Environment and commands

- `origin/main` base at repair evidence: `0c4228847c75b92faab67f7e1ad96d6a9243d8b3` (repair branch); merged `origin/main` `7d12dbd45574a149591c2f20c4e56998a15574d4` on 2026-12-24 (AGENTS.md, docs/agent-development.md, .claude/.opencode agent files, tests/test_agent_definitions.py, tests/test_setup_opencode.py and ticket/documentation files tickets/README.md, tickets/ENG-131.md and tickets/ENG-132.md; no src/ file changed), then merged `origin/main` `265f9e68e67c701c0ddc7403731397aa66ecfa58` (MKT-009B, #223) on 2026-12-24 adding `0009_market_prices`, `wl_market` and the market role, followed by `8102258` (ENG-132) and `9886af2` (plan IMP-007X tickets only); conflicts kept MKT-009B revisions/market role plus the reviewed A07-34 changes.
- Branch HEAD before this record: `1f96c26e1afa7c25036ca15b4c249f4c12a6d9a8` (pre-merge docs/ticket head) merged with `origin/main` `9886af2` (after `265f9e6` and `8102258`); final branch head is the commit containing this record.
- Local evidence host: macOS `arm64` (Darwin), Python `3.12.2`, Docker engine `29.6.1` (`linux/arm64`, Docker Desktop Apple Silicon).
- PostgreSQL image: `postgres@sha256:edb0c08dc33befd0262ab3b5cf1c4f3f8cfd8b09e88c05b45adee29d6761ddb6`.
- Container child candidate image (Docker Desktop row): `sha256:ef4965a1ebd819d0c5d4d354ec64b3a5caae6134bff3e78a720313a773aebd94` (built from the earlier source context digest `6644bfa578d3acf3bd41a7a5eba11facdcebfdd2050c186d1f1f0208b38f9534`; no child image rebuild was needed for this repair branch, which changes tests/docs/tickets only).
- r7 index SHA-256: `75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7`.
- `tests/fixtures/ingestion/oracle.json` SHA-256: `fc17e154d628cb9edd1110b5811c93b0828287e1c86fb4fe40d340a3b2a8f9a5`.
- Core suite, web venv (`PYTHONPATH=src .venv/bin/python -m unittest discover -s tests`): 2084 tests, 510 skipped, 0 failed, 0 errors (OK; 946.568 s).
- Core-only dependency check (`PYTHONPATH=src .venv-core/bin/python -m unittest discover -s tests`, `requirements.lock` only): 2046 tests, 749 skipped, 0 failed, 0 errors (OK; 484.997 s); IMP-007G pg/http modules import with 72+16 skipped, no import errors.
- IMP-007G core subset (`--pattern 'test_imp007g_*.py'`): 102 tests, 93 skipped (gated files), 9 passed, 0 failed (OK; 0.347 s).
- PostgreSQL (`KURAFOLIO_INGESTION_TEST=1 KURAFOLIO_TEST_ISOLATION=wl-imp-007g-c919 KURAFOLIO_TEST_PORT=26900 KURAFOLIO_PORT_BASE=26900 PYTHONPATH=src .venv/bin/python scripts/run_gated_tests.py --expect-skipped 0 -- discover -s tests -p 'test_imp007g_pg.py'`): 72 run, 0 skipped, 0 failed, 0 errors, 14 expected failures (OK; 1043.552 s).
- HTTP (`... -p 'test_imp007g_http.py'`): 16 run, 0 skipped, 0 failed, 0 errors, 3 expected failures (OK; 455.561 s).
- Containment on Docker Desktop Apple Silicon (`KURAFOLIO_LAUNCHER_TEST=1 KURAFOLIO_LAUNCHER_CHILD_IMAGE=sha256:ef4965a1ebd819d0c5d4d354ec64b3a5caae6134bff3e78a720313a773aebd94 KURAFOLIO_TEST_ISOLATION=wl-imp-007g-c919 PYTHONPATH=src .venv/bin/python scripts/run_gated_tests.py --expect-skipped 0 -- discover -s tests -p 'test_imp007g_containment.py'`): 5 run, 0 skipped, 0 failed, 0 errors (OK; 37.103 s).
- Repair notes: at the earlier repair main served `0008_bounded_validators`; test provisioning runs `migrate_bounded_validators` after `migrate_account_closures`, and after merging `origin/main` `265f9e6` it runs `migrate_market` with the market role and serves `0009_market_prices`. Restore expectations and relation evidence use `0009_market_prices`; every activation/inventory/role probe includes the market role. A07-33 exact `wl_ingestion` inventory delta is unchanged because 0009 adds the separate `wl_market` schema; main's exact test adds the market role to all role privilege loops and checks market has no `wl_ingestion` privileges. All six A07-34 post-load refusal branches are FAIL IMP-140 as recorded below; `postgres-closures` push-only `RssAnon` failure and pre-existing `parser-sdk-packages` red were not changed (not this ticket).
- Checks: `check_language.py`, `check_publication.py --worktree`, `tickets.py check` and `check_pr_image.py`: check_language.py passed (violations empty), check_publication.py --worktree passed, tickets.py check 187 tickets 0 errors, spec MATCHES approved with gated sections unchanged; check_pr_image.py passed on the final clean commit (image ID, context and receipt recorded in the PR description).
- Resume re-check (2026-12-24, after merging `origin/main` `7d12dbd`): core-only `.venv-core` (`requirements.lock`, no fastapi/sqlalchemy/psycopg) imported `test_imp007g_pg`/`test_imp007g_http` and ran the IMP-007G subset (102 tests, 93 skipped, 9 passed); web-venv oracle 8/8 and compat 1/1 passed; focused gated A07-33 catalog/roles/faults and A07-34 IMP-140 expectedFailure + defect twin passed (5 tests, 1 expected failure; 38.744 s); `check_language.py`, `check_publication.py --worktree`, `tickets.py check` (188 tickets, 0 errors) and spec MATCHES approved with gated sections unchanged.
- Remote CI on PR #229 at `0b001eb01d1f1a2694f151e0f127088f0bfe07be` (pull_request run 51646321678 job 159641151025, push run 51646315006 job 159641231967): `python-312-linux` PASS (2085 tests, 530 skipped, 1118.006 s); `imp-007g-acceptance` PASS with pg 72 run/0 skipped/0 failed/0 errors/14 expected failures (1535.903 s), http 16/0/0/0/3 expected failures (665.039 s), and native Linux `amd64` containment 5 run/0 skipped/0 failed/0 errors in both runs (PR 41.879 s, child image `sha256:60234d26d44ac6b60b12bebb2cb4c077a7ab367be7ae024a5df969c365389417`; push 37.271 s, child image `sha256:79639c63b25bb3635c269e4f999956a33e9e39be144a1cac447598521ef72699`), covering `test_a07_26_contained_child_log_has_no_financial_bytes`, `test_a07_29_effective_denials_and_missing_control`, `test_a07_30_measured_limits_descendants_and_cancel`, `test_a07_30_output_limit_races_child_exit` and `test_a07_31_peer_launch_replay_and_journal`; all other jobs PASS except `parser-sdk-packages` FAILURE pre-existing on main and tracked by ENG-132.
- Remote CI on PR #229 at `1f96c26e1afa7c25036ca15b4c249f4c12a6d9a8` (pull_request run 51682946786 job 159762771262, push run 51682938567 job 159762636085): `imp-007g-acceptance` PASS with all steps 0 skipped/0 failed/0 errors — pull_request: pg 72 run/14 expected failures (1859.142 s), http 16 run/3 expected failures (778.506 s), native Linux `amd64` containment 5 run (39.934 s); push: pg 72 run/14 expected failures (1552.419 s), http 16 run/3 expected failures (655.041 s), native Linux `amd64` containment 5 run (41.000 s); `python-312-linux` succeeded; `parser-sdk-packages` failed in both runs with the ENG-132 signature.
- Review-repair local verification (2026-12-24, pre-merge test code at `1f96c26`): changed A07-34 gated tests 3 run/0 skipped/0 failed/0 errors/1 expected failure (55.626 s); full gated `test_imp007g_pg.py` 72 run/0 skipped/0 failed/0 errors/14 expected failures (1218.309 s); core-only `.venv-core` and web-venv IMP-007G ungated subsets each 102 tests/93 skipped/9 passed; `tickets.py check` 188 tickets/0 errors, `tickets.py pr-check --branch ticket/imp-007g-ci-repair` passed at final `done` state, `tickets.py spec IMP-007G --base origin/main` MATCHES approved with gated sections unchanged, `check_language.py` and `check_publication.py --worktree` passed, and `check_pr_image.py` passed on the final clean commit (image details recorded in PR #229 body).
- Merged-base local verification (2026-12-25, final merged code): changed A07-34 gated tests 3 run/0 skipped/0 failed/0 errors/1 expected failure (46.552 s); full gated `test_imp007g_pg.py` 72 run/0 skipped/0 failed/0 errors/14 expected failures (1153.262 s); full gated `test_imp007g_http.py` 16 run/0 skipped/0 failed/0 errors/3 expected failures (472.708 s); gated containment on Docker Desktop Apple Silicon 5 run/0 skipped/0 failed/0 errors (36.689 s; candidate image `sha256:28ccb0fb853d22967befc4a0f0df0b9b15e3e9c4f196716cacb471b9b05780e4`); ungated IMP-007G subset core-only `16 tests/7 skipped/9 passed` and web venv `102 tests/93 skipped/9 passed`; full web-venv core suite 2145 tests/541 skipped/0 failed/0 errors (875.793 s); `tickets.py check` 189 tickets/0 errors, `tickets.py pr-check --branch ticket/imp-007g-ci-repair` passed, `tickets.py spec IMP-007G --base origin/main` MATCHES approved with gated sections unchanged, `check_language.py`/`check_publication.py --worktree`/`git diff --check` passed, and `check_pr_image.py` passed on the final clean commit (image details in PR #229 body).

- IMP-133 supplement verification (2026-12-28, base `origin/main` `1be2164f6b6f7f483c5dfd29c39f71dc71fd4aaf`): fast `PYTHONPATH=src:tests .venv/bin/python -m unittest test_imp007g_oracle test_publication -v` 86 tests, 0 skipped, 0 failed (oracle 11, including the three AC-IMP-133 cases); focused disposable PostgreSQL (isolation `wl-imp-133-f9f6`, port base `44900`) 3 run, 0 skipped, 0 failed (31.179 s) with observed Part 1 and Part 2 rows matching the combined-sets section; full gated `test_imp007g_pg.py` via `scripts/run_gated_tests.py --expect-skipped 0` 72 run, 0 skipped, 0 failed, 13 expected failures (1555.285 s); full web-venv core suite `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v` 2194 tests, 560 skipped, 0 failed, 0 errors (831.353 s); `check_language.py` 721 files 0 violations, `check_publication.py --worktree` 914 files 0 violations, `tickets.py spec IMP-133 --base origin/main` MATCHES with gated sections unchanged, `tickets.py check` 194 tickets 0 errors, and `git diff --check` empty.

### Product results

Verdicts follow Decisions needed item 1 (a): a product response other than the
approved expected value, including a known missing feature, is `FAIL`; `NOT RUN` is
used only where the environment is missing. A case with several branches takes the
worst branch verdict (`FAIL` over `NOT RUN` over `PASS`). Table summary:
20 PASS, 11 FAIL, 5 NOT RUN.

| Case | Result | Test / observed |
|---|---|---|
| A07-01 | FAIL | Parser2 first use, public Wealthsimple/Bull examples, native SQL admission and catalog-file worker PASS (`test_a07_01_parser2_first_use_books_expected_counts`, `test_a07_01_public_examples_book_expected_counts`, `test_a07_01_native_first_use_sql_admission_books_expected_counts`, `test_a07_01_catalog_file_worker_admits_public_example`). Public examples assert observed WS positions `6`, Bull eligible_BUYs `2`, `NEEDS_MAPPING`→`READY`, and no invented BTC/valuation row (zero WS crypto instruments, zero Bull snapshot revisions/heads). Fifth-member refusal PASS via plain `test_a07_01_fifth_member_refused_with_delta_zero` (observed 422 `import_invalid`, delta zero). Part 1 mixed set and Part 2 four-member cap set PASS through `test_a07_01_combined_mixed_and_four_member_sets_imp_133` with the approved supplement at `docs/specs/imp-007-r7-catalog-identity/README.md`: `synthetic.qa.snapshot` gives the snapshot importer its own plugin identity, all four installations are ACTIVE and enabled, and both parts book the expected inserted rows and generation deltas. The permanent regression test `test_a07_01_two_active_installations_of_one_plugin_refused` keeps catalog v1's one-ACTIVE-installation rule for the two sealed `synthetic.qa` descriptors. Part 2's four-member input composition is planner-authored (Build plan Amendment 3), not an r7-frozen vector. Native upload branch FAIL (IMP-125, IMP-007Z; HTTP 202 then observed member state `rejected`, error `import_evidence_unsupported`). |
| A07-02 | PASS | `test_a07_02_exact_replay_books_nothing` patches the real parser/worker paths (`discovery.admit_parser2`, `source_v2.decode_batch`, `ImportWorker.handoff`/`_run_child`) with zero parser calls, asserts original response bytes, `COMMITTED` set state and row-for-row financial prestate unchanged; `test_a07_02_new_duplicate_only_books_one_receipt_no_facts` asserts one receipt/audit, zero accepted-financial/generation deltas, one permanent accepted input/plan and three lineage rows, zero outbox, response `kind=ACCEPT`, `no_change=true`, `new_facts=0`, `duplicates=3`, O07-03 active head target `trade-x-r1` and `COMMITTED` state. Replay after source disable is covered by `test_a07_16_re_enable_accept_and_historical_replay` with row prestate; same-operation retry after preview expiry is covered by `test_a07_21_lost_commit_ack_retry_returns_original_bytes` with row prestate. |
| A07-03 | PASS | `test_a07_03_overlap_books_x_y_z_once` passes the matrix sequential two-set action with mappings established first on the same connection by a prior accepted set with the same source keys: heads x/y/z once with targets `x-r1`/`y-r1`/`z-r1`, future quantity `0.03500000`, responses `4/0` then `1/3`, and each confirm has ACCEPT receipt/audit/accepted-generation/outbox deltas 1 with mapping-generation delta 0. O07-01 single two-member set `[[x,y],[y,z]]` with the same pre-mapped setup reaches READY and confirms 200 COMMITTED with exact deltas `(1,1,1,1,0)` and unique active heads `x-r1`/`y-r1`/`z-r1`; the same-connection non-overlap control `[x],[z]` with identical setup also confirms with heads `x-r1`/`z-r1` and mapping delta 0. This uses the owner's 2026-12-22 pre-map setup decision (recorded in IMP-007G Log/Handoff, translated from Traditional Chinese); the tenth-round IMP-137 defect was setup-dependent and is withdrawn. Contradiction recorded: O07-01/O07-04 expect `mapping_generation` delta 0 while `fixture-appendix.md:11` and `expected-first-use.json` say first-use parser2 ACCEPT inserts 4 mappings and advances `mapping_generation` 0->1; planning ticket IMP-134 records this tension. |
| A07-04 | PASS | `test_a07_04_equal_time_quantity_distinct_ids_books_two` establishes mappings first on the same connection via a prior accepted set with the same source keys (owner 2026-12-22 pre-map decision recorded in IMP-007G Log/Handoff, translated from Traditional Chinese): first confirm of x/y has O07-04 deltas accept_receipts 1, accept_audits 1, accepted_generation 1, financial_outbox 1, mapping_generation 0, two active heads `x-r1`/`y-r1`, two record source revisions counted directly with keys `x-r1`/`y-r1`, and observed future quantity `0.02000000`; duplicate-only reimport adds no fact/head/generation/outbox row and only its permanent input/plan/lineage/receipt evidence (accounted explicitly). Same mapping-generation contradiction as A07-03 is recorded in IMP-134. |
| A07-05 | PASS | `test_a07_05_missing_id_twins_conflict_with_zero_effect`: after NEEDS_MAPPING and proposed decision, prepare reaches CONFLICT with two record conflict facts `required_decision=identity`, plan None and row-for-row financial prestate unchanged (`assert_financial_prestate`). The O07-05 `reason` literal `identity_ambiguous` maps to product `required_decision=identity` for each record conflict. |
| A07-06 | FAIL | Main T1 complete/T2 complete and fresh empty-complete branches PASS with observed latest/base `s2`, items `{A: 7}` and `{}`, and zero stored exact-zero rows under `collection='records'` (regex on quantity token); C1-C4 SQL-level branches PASS with observed latest/base and items and T1 `all` head retained (`test_a07_06_complete_scope_t1_then_t2_and_empty`, `test_a07_06_category_and_explicit_complete_scopes_c1_to_c4`). C1-C4 upload branches FAIL (IMP-125, IMP-007Z; HTTP 202 then `rejected`/`import_evidence_unsupported`, plain defect test); their expectedFailure test continues after admission through prepare and confirm with a T1 baseline and asserts the same expected('A07-06', branch) latest/base/items/T1-all/zero-row literals as the SQL branch. C1-C4 are planner-authored inputs (Amendment 3), not r7-frozen vectors. |
| A07-07 | FAIL | Main partial/empty partial branches PASS with observed latest `s2`, base `s1`, B current null, B last seen `5`, no zero rows; V1/V2 SQL branches PASS with all-domain complete base `s1` retained head `('s1','s1')`, both scoped partial heads present with null base (`heads[partial] is None`), receipts `(1,1)`, B current observed null, B last seen `5` read from the all-domain base records in the database, and zero stored exact-zero rows; V3-V5 SQL overlap FAIL (IMP-131; observed HTTP 200 and READY/COMMITTED instead of CONFLICT); V1-V5 upload branches FAIL (IMP-125, IMP-007Z), and their expectedFailure test continues after admission through prepare and confirm for both members asserting the same expected('A07-07', variant) book/conflict literals as the SQL branch. V1-V5 are planner-authored inputs (Amendments 1-2). Spec-level tension noted per owner F10 decision (translated from Traditional Chinese: "(a) Note the contradiction in the results table and open a planning ticket (Recommended)"): Amendment 1 expects V1 category `SECURITY` partial on the same connection as T1 `all` to coexist, while V5 `{A}` then `{A,B}` on the same connection expects CONFLICT under `reconciliation.md:51` (see `:37` and `:50`); planning ticket IMP-134 asks the planner to resolve the all/category/explicit overlap rule. Verdicts are unchanged. |
| A07-08 | NOT RUN | `test_a07_08_ordering_older_equal_time_and_correction`: older history, equal UTC offset instant conflict, same-time unlinked conflict, explicit parent correction with prior retained; fork (second child of one parent) through import decisions refuses `CONFLICT` with plan None and Δ0. `test_a07_08_invalid_parents_reject_with_zero_effect`: missing parent gives `RECONCILING` + `code=import_invalid`; foreign parent (a real revision from a second tenant/portfolio) gives `RECONCILING` + `code=import_invalid`; remove and wrong-claim parents give `CONFLICT`, plan None, Δ0. Source-claim cycles run through public import: two activity corrections with mutual `identity.parent` claims and a self-claiming correction give review `CONFLICT`/plan None/Δ0 with specific reason `required_decision=parent` on both record facts; two snapshot coverage revisions with mutual `coverage[].parent` claims give prepare refusal `code=import_conflict`/Δ0; non-cyclic coverage parent claims (holding and cash-flow chains seeded as c1, then c2 corrections with explicit parent decisions) are accepted. `coverage-parent-cases.json` literals exercised: two distinct `source_key` chains (`record_kind` included) observed and `expected_distinct_chains` 2; missing `record_kind` parent rejects at Minimal boundary `import_invalid`; wrong `record_kind` parent against accepted basis refuses `CONFLICT`/plan None/Δ0. `snapshot-seed-t2-plan.json` and `snapshot-historical-t1-plan.json` literals exercised through the snapshot-history-effects sequence: seed fact action sequence and complete snapshot head, then four historical actions with empty heads and exact first/second inserted-row deltas (product allocates random IDs, so frozen fixed-ID head key digest is not compared). The `same_hash_unequal_preimage` branch is NOT RUN: it requires a genuine SHA-256 collision that cannot be produced; owner decision (2026-12-21, orchestrator session, translated from Traditional Chinese): "(a) Record it as NOT RUN (the input cannot be produced) (Recommended)" — the single owner-approved exception to Decisions needed item 1(a). Under the worst-branch rule the row verdict is NOT RUN (all executable branches PASS; no FAIL branch). `test_a07_08_corrupt_source_key_refused_and_unique_revision_guard` keeps a disclosed test-only corrupt accepted row and duplicate insert to pin what it actually observes: a stored `source_key` disagreeing with its retained selector is refused by basis re-derivation, and `source_revision_uq` refuses a same-hash same-revision insert; it is not evidence for `sql-appendix.md:17` collision semantics. No trigger disable or private `_verify_history` stand-in is used. |
| A07-09 | FAIL | Independent and unresolved branches PASS (`test_a07_09_independent_two_connections`; `test_a07_09_unresolved_two_connections_imp_129` now observes a CONFLICT review with `required_decision: 'authority'` and zero accepted effect, and `test_ac_imp_007x_02_base_conflict_and_independent_accept` confirms the READY choice through the real worker and API; the IMP-129 defect test was deleted by IMP-007X). Mirror remains FAIL (IMP-128, IMP-007Y; plain defect test pins observed review state `CONFLICT` with fact action `conflict`/`required_decision: unsupported`, no confirm response). |
| A07-10 | PASS | `test_a07_10_distinct_instruments_by_market_currency_and_network`: four distinct instrument IDs, four mapping rows, four instruments and four archived records (no ticker/network merge); O07-21 literals pinned. |
| A07-11 | PASS | `test_a07_11_transfer_balance_funding_fees_and_void_chain` and `test_a07_11_eligibility_trades_transfer_funding_and_fees` assert eligible source IDs `x`/`y` and independently `x`/`y`/`z` (not only counts), transfer/funding/balance diagnostics, fee flags retained with cost `700.00` (not `702.00`), fee `2.00`, one eligible BUY, internal cash link source_id `purchase-x` asserted on both the purchase record and funding `cash_leg_of`, four records only, the O07-13 pending/completed/void chain per-step eligible/head/history/active observations via product rows (`x-r1` pending false, `x-r2` completed true, `x-r3` void inactive false with histories `[x-r1]`, `[x-r1,x-r2]`, `[x-r1,x-r2,x-r3]`), unlinked cancel CONFLICT with row-for-row prestate and zero O07-13 deltas, and the four O07-22 negative cases (unclassified/external/wrong-kind cash link `import_invalid`; internal foreign scope CONFLICT before READY; all with row-for-row prestate). |
| A07-12 | PASS | `test_a07_12_precision_null_zero_one_sat_subsat_and_lifecycle`, `test_a07_12_signed_security_and_date_time_precision`, and `test_a07_12_precision_and_tokens_survive_restore` cover null/zero cost, one sat (`0.00000001`), exact lifecycle, signed security, date-only and legacy-unspecified time; signed-security, date-only and legacy branches assert HTTP 200 and exact typed tokens; O07-10 equal-instant offsets compare equal and date-only versus instant raises `import_conflict` (`incomparable_without_explicit_policy`) with date token preserved (no invented midnight); sub-sat is driven through product `admit_stage_v1` with the same raw input and unvalidated canonical-stage path as a one-sat positive control with identical payin: one-sat admitted/stored, sub-sat refused `WorkerCallError import_invalid` before stage with row-for-row prestate; restore preserves exact typed record bytes, nullness, zero cost and one-sat precision plus accepted input/plan bytes. |
| A07-13 | PASS | `test_a07_13_dependency_free_accepts_facts_only`: AST check confirms ingestion acceptance modules import no FX/prices/reporting/combined module, call-site patches block render/FX/quote during ACCEPT, PULL_API enable observed `409 source_capability_unavailable`, unknown plugin connection `404 not_found`, unknown format and unsupported wrapper-profile/installation variants observed `409 source_unavailable`; row-for-row financial prestate is captured before PULL_API/unknown-plugin and asserted unchanged after each refusal and the format/profile refusals. |
| A07-14 | PASS | `test_a07_14_post_delete_remap_changes_plan_without_child`: after raw release on the retained stage (baseline mappings established by an accepted empty-record set), two decisions run on the same retained stage: proposed targets -> READY Plan P1, then existing baseline targets -> READY Plan P2; P2 review/plan digest and bytes differ from P1, both plans match `review_digest`/`plan_digest`/stored plan bytes, stage count/digest remains unchanged across both, normalize lease is `raw_slot=released` and member raw_bytes equals raw length, prepare patches launcher/child and `legacy_bridge_v1.recover_legacy_v1` with zero child/launcher/recover calls across both prepares, frozen legacy bridge SHA-256 pin and transport bridge call confirmed, ingestion modules contain no `recover_legacy_v1` path; raw canary absent from every durable text/jsonb/bytea column and pg_dump. `test_a07_14_reparse_needs_new_upload_and_old_preview_is_stale`: alias update `422 invalid_input`, same-set re-upload `import_stale`, ready parser-version activation change `invalid_config`, changed-format new set `409 source_unavailable`, all with row-for-row prestate; context-time substitution (one second different from bound parser context) refused product-side `import_invalid` with no stage and prestate; old-context preview immutable and raw-release slots asserted; observed product has no context-mutation path, so real reparse/time/version change requires new set/new raw upload. The remap raw-canary scan checks every durable text/jsonb/bytea row and pg_dump for this synthetic test only; it is a limited absent-check and does not scan WAL/logs/surfaces; A07-26 covers the real worker path and full durable/surface scans. |
| A07-15 | PASS | `test_a07_15_tampered_boundary_rejected_with_zero_effect`: changed context digest refused `import_stale`, tampered preview digest HTTP 409 `import_stale`, caller financial JSON HTTP 422 `import_invalid` with no value echo, all with row-for-row financial prestate; `test_a07_15_extended_boundary_tampering_books_nothing`: raw/context digest mismatches refused at claim, and at admission `stage_digest != sha(stage_bytes)`, `payload_bytes` boundary `length-1` and `length+1` (header boundary), and discovery digest mismatch each independently refused `WorkerCallError import_invalid` with no stage row and row-for-row prestate; ordinal (`local_id=2`), local-reference and external-reference mutations driven through product `admit_stage_v1` without client validation each refused `WorkerCallError import_invalid` with no stage row and row-for-row prestate; caller financial JSON/closed body no echo and prestate. |
| A07-16 | FAIL | Expected-only `test_a07_16_disabled_source_makes_preview_stale_imp_130` FAIL (IMP-130; plain defect test pins observed 409 `source_unavailable` instead of approved `import_stale`, Δ0); historical replay after re-enable/accept/disable PASS (`test_a07_16_re_enable_accept_and_historical_replay`). IMP-130 records possible specification tension with `protocol-appendix.md:11` (identity/source guard precedence) for planner/owner clarification. |
| A07-17 | PASS | `test_a07_17_generation_change_between_preview_and_lock_is_stale`: distinct product actions for accepted_generation, mapping_generation (new account key existing targets), control_generation (cancel another set), decision_revision (decide pending set) and authority each verify the roots/decision change then refuse the old READY preview `import_stale` with row-for-row post-change prestate; `old_plan_recomputed` is asserted false by unchanged old preview id/review_digest/plan_digest/plan_bytes and unchanged preview count plus an error-only stale response. Held-lock branch starts confirm first, observes its `pg_stat_activity` lock wait, runs product `accept_preview_v1` bump in the blocker transaction, keeps the target blocked until post-bump row/count baseline is read, releases and asserts `import_stale` with unchanged old preview bytes/count and row-for-row prestate. |
| A07-18 | FAIL | Credential disable through product operator function `set_user_enabled_v1`, credential (password) change through `/api/v2/auth/password`, real logout denial, expiry equality and +1 µs after expiry refusal PASS (pinned observed 409 `import_expired`; disable/password-change/logout denial pinned observed 401 `authentication_required` with r7 closed-union notes; using disposable product-clock injection) (`test_a07_18_credential_disable_denies_without_private_body`); denial bodies carry only `error` code and no private payload, with unchanged financial prestate. Restore-after-wait branch FAIL (IMP-126, IMP-109, expected-only `test_a07_18_restore_after_wait_imp_126` first proves a real confirm lock wait via another connection/process with waiting count >= 1, then invokes the finalize step that raises the clear missing `IMP-109` command; the blocked POST asserts denial without private body and unchanged restored accepted tables/roots; plain defect test pins `create_app` startup `instance_not_ready` with no private body). |
| A07-19 | PASS | `test_a07_19_two_users_same_ids_isolated`: both users are created through product invite/register/source routes with their own connections and import the same trade.csv source IDs (`trade-x`/`r1`); each tenant has its own record revision, active head, four mappings and disjoint target IDs, and each runtime-role view returns exactly its own revisions/heads/mappings/receipts. Foreign set/preview/receipt GETs 404 `not_found` in both directions, handoff-config raw PUTs 404 `not_found` with zero reads/zero handoff in `test_a07_19_isolation_with_handoff_ownership`, and both are repeated after a savepoint rollback and a failed transaction; pooled no-scope selects pin SQLSTATE `42501` and rollback fault `22012`. `test_a07_19_foreign_mapping_target_same_nondisclosing_async`: for account and instrument mapping targets, B decisions with A's real accepted target ID and with a random UUID produce identical HTTP 202/RECONCILING revision 2/no-error responses, identical deltas (one DECISIONS receipt, one DECIDED audit, control_generation +1, accepted/mapping generations 0, zero authority links), then identical worker prepare to NEEDS_MAPPING with no plan and review/required-decision bodies equal after normalizing IDs/timestamps; no mapping row references A's entity outside A's scope; accepted financial tables remain row-for-row unchanged excluding the r7-specified DECISIONS receipt/DECIDED audit/control metadata. This matches protocol-appendix.md:15, ingestion-api.md RECONCILING/immutable decisions revision, sql-appendix.md:23/41/72 and contract-appendix.md:41 at prepare; a receive-time validation reading of contract-appendix.md:41 would be a planner question, not an isolation FAIL. IMP-139 withdrawn. |
| A07-20 | FAIL | `test_a07_20_conflicting_confirms_cancel_commit_and_stale_worker` PASS branches: 20 same-operation and 20 cancel-vs-commit separate-process races, each proven to overlap by `pg_stat_activity` lock waits on the set row; identical receipt bytes for same operation; explicit loser code `import_stale` for cancel-first; deterministic cancel-first/commit-first orders on fresh instances; stale duplicate worker lease denied `import_stale` and no prepare on terminal set. `test_a07_20_two_ready_sets_same_facts_race` PASS repeated 20× with lock-overlap barrier: two different READY sets/plans over the same source facts produce one explicit loser with pinned code `import_stale`, one receipt/outbox/accepted-generation delta and one COMMITTED set. Distinct-operation concurrent confirm branch FAIL (IMP-132; expected-only `test_a07_20_distinct_operation_concurrent_confirm_imp_132` repeated 20×; plain defect test `test_defect_a07_20_distinct_operation_race_observed_imp_132` repeated 20× pins observed both processes `ok:true` with original receipt and one effect instead of one explicit loser). |
| A07-21 | FAIL | `test_a07_21_lost_commit_ack_retry_returns_original_bytes` PASS for dropped client acknowledgement after gateway commit, new-session retry, changed payload `import_operation_conflict`, fresh GET, product-driven mapping change (new connection plus authority through `accept_set`), expiry equality retry, and disabled-source replay; retry bodies equal stored receipt `result_bytes` and all deltas stay 0. Restore branches FAIL (IMP-126, IMP-109; expected-only `test_a07_21_restore_retry_receipt_imp_126` and `test_a07_21_restore_old_realm_post_no_effect_imp_126` invoke the finalize step and then assert restored ready/fresh access and old-realm POST denial with zero effect; plain defect test pins observed `instance_not_ready` and missing finalize command). |
| A07-22 | PASS | `test_a07_22_rollback_fault_after_each_booked_statement`: AFTER INSERT OR UPDATE statement triggers on accepted_inputs, accepted_plans, source_revisions, activity_heads, mappings, lineage, receipts, audit, outbox, roots, wl_pg.accounts, wl_pg.instruments, snapshot_heads and authority_links; product returns `import_invalid`, sequence firing count increments once, exact row-for-row prestate restored (first branch prestate `accepted_generation=4`; after dropping triggers the same review confirms once, generation becomes 5 and active head is `trade-x-r1`), structure digest checked in both branches, success after dropping triggers; a separate issuer-acceptance branch installs the fault trigger on `wl_pg.issuers`, asserts `import_invalid`/one firing/row prestate/structure digest, and confirms one issuer row after dropping the trigger. |
| A07-23 | PASS | `test_a07_23_retry_deadline_and_counter_overflow`: 40001 twice and 40P01 once succeed; 3 failures stop at 3 attempts and deadline case bounded at <=3 attempts/<20 s (r7 `protocol-appendix.md:59` allows the closed union `internal_error` or `instance_not_ready`; tests pin the observed `IdentityError` `instance_not_ready`); real confirm path proven to use the product 20 s deadline budget by recording `deadline - monotonic()` at the product call (observed >18.5 s; `api.py:313-323` source_deadline = entered + 20, and the upload call path at `api.py:638` also uses + 20), while the short-deadline branch exercises the product 0.05 s boundary; held-set-lock branch hits the product 2 s lock timeout (observed >=1.8 and <5.0 s, pinned observed `instance_not_ready`) with row-for-row prestate; counters are placed at int8 maximum before the final prepare so the READY preview pins all three maxima, confirm refuses with closed code (`import_invalid` observed 422) and Δ0 with generations and member/lease fences unchanged at maximum; a max-1 fence control at the same expiry instant refuses `import_expired` (attributing the max-fence `import_invalid` to overflow); a member fence at maximum also refuses cancellation with closed code (`import_invalid` observed 422) and no state change. Replica is used only to place int8-maximum counters/fences and to craft corrupt restore archives. |
| A07-24 | PASS | `test_a07_24_atomic_set_last_member_failure_books_nothing`: O07-16 prestate `accepted_generation=4`/active head `x-r1`; unresolved last-member ambiguity reaches NEEDS_MAPPING then CONFLICT with logged `code=conflict`, plan None and row-for-row prestate, generation/head unchanged; rejected last member rejects the whole set with no preview/ACCEPT effect and row prestate; connection context change between members refuses last member `import_stale`, leaves set RECEIVING/member waiting/no preview/prestate; READY two-member preview starts confirm first, observes its lock wait, disables then enables the last member connection through product `update_source_connection_v1` (disable+enable increments connection generation), releases and refuses `409 import_stale` with row prestate; smaller mixed duplicate+new set books one receipt/audit/outbox/+1 accepted generation/one source revision. |
| A07-25 | FAIL | `test_a07_25_lifecycle_faults_and_terminal_fences` covers fault-table rows 1-6 and terminal fences: expired unproven raw `reupload_required` no stage/prestate; pre-create/start failure no child create/start, member `reupload_required`/`import_runner_unavailable`, no stage/ACCEPT/prestate; launcher exact instance+nonce reconciliation removes only exact owned child and never adopts unrelated; result-before-admit crash leaves no durable discovery/raw/stage/ACCEPT, sweep sets `reupload_required`; repeated `admit_stage_v1` is idempotent (`already_admitted` same digest, one stage) and restart prepares without parser; proven-stage recovery within TTL, raw slot released, after-TTL expiry `import_expired`/prestate/cleanup purges stage+preview and new set upload works; lease expiry/fence old-publish refusal; cancelled terminal set no revival. Fault-table rows 7->A07-22, 8->A07-21, 9->A07-35, 10->A07-30, 11->A07-36 are cross-referenced there. FAIL under IMP-138: after pre-create/start fault and result-before-admit sweep, the finished/swept attempt retains `raw_slot=held` and same-set raw retry reserve returns HTTP 429 `import_busy`; the added lease-expiry/raw-deadline observation branch confirms the slot remains `held` after lease expiry (lease `active`, member `normalizing`, reserve 429) and after raw deadline sweep (lease `expired`, member `reupload_required`/`import_reupload_required`, reserve 429), with unchanged financial prestate. The owner decided 2026-12-22 (recorded in IMP-007G Log/Handoff, translated from Traditional Chinese) to keep FAIL and accept this as an owner-approved deviation from Amendment 4; expectedFailure `test_a07_25_precreate_retry_with_raw_imp_138` expects fence-2 reserve+new-raw bind, plain defect test pins observed held slot/429. O07-17 boundary expiry is covered by A07-18 1 µs-before unexpired, equality expired, +1 µs expired and raw deadline equality expired. |
| A07-26 | NOT RUN | Durable/surface scans PASS in PostgreSQL test `test_a07_26_no_forbidden_canary_in_tables_and_allowed_typed_values`: raw Bull CSV driven through the product worker path with canaries in ignored MESSAGE/ORDER_NUMBER/ADDRESS/TRANSACTION_ID fields; scans all text/jsonb/bytea columns, pg_dump output, copied pg_wal archive, captured API/worker logs, raw backup archive, pg_restore backup view, and live responses/ack before and after cleanup; allowed typed markers retained with positive control `0.004` found (literal or bytea hex form) in pg_dump, WAL archive and backup restore view; typed values retained. Contained child log probe `test_a07_26_contained_child_log_has_no_financial_bytes` PASS on native Linux `amd64` in CI on `0b001eb` (pull_request job 159641151025, push job 159641231967) and on Docker Desktop Apple Silicon; native Linux `arm64` has no runner (IMP-127) and Windows is unsupported, so the worst-branch platform verdict is `NOT RUN`. This NOT RUN containment row (native Linux `arm64` no runner) leaves isolation not fully proven for OPS-015 under the r7 `acceptance.md` mandatory-groups rule. |
| A07-27 | PASS | `test_a07_27_guessed_handles_and_paths_do_not_leak`: guessed/cross-job handles 404 `not_found` with zero body reads and no handle/path reflection; percent-encoded `..%2F` traversal 404 `not_found` zero reads; unknown field and Docker-flag field HTTP 422 `import_invalid` with no echo; path-like alias HTTP 409 `source_context_incompatible` with no reflection; symlink `display_label` pinned HTTP 201 verbatim without target reflection; row-for-row financial prestate unchanged and no arbitrary read. |
| A07-28 | PASS | `test_a07_28_upload_framing_thresholds`: missing CL 411 `length_required`; duplicate CL, CL+TE, extra body beyond CL and short body 400 `invalid_length`; gzip/Expect/content type 415 `unsupported_media_type`; raw +1 413 `import_limit`; timeout 408 `request_timeout`; invalid UTF-8 and duplicate JSON keys 422 `invalid_input`; duplicate host/origin/CSRF/cookie headers 400 `invalid_headers`; raw 10485759 and 10485760 accepted/chunked, 10485761 refused; declared_bytes 10485759/10485760 accepted 201, 10485761 refused 422 `import_invalid`; payload 4194303/4194304 accepted and 4194305 refused `import_limit` before decode; LaunchResult header limit: a valid canonical 4095/4096-byte header cannot be built because all LaunchResult/ChildResult fields are fixed width (canonical header 770 bytes); the tested `child=False` unpack path shares `MAX_CHILD_HEADER` with child stdout, padded noncanonical 4095/4096-byte headers fail `import_invalid` at decode, and a 4097-byte declared header fails `import_limit` before decode; JSON control limit 16383/16384 accepted 201 with one body read, 16385 refused 413 `body_too_large` with zero body reads. Total 30 s receive deadline (`protocol-appendix.md:9`; `api.py:56` `UPLOAD_TOTAL_SECONDS`): eight drip chunks advancing 4 s under the 5 s idle limit through product clock injection past 30 s return 408 `request_timeout` with 8 reads, nothing handed off (`seen == []`), 0 stages and unchanged financial prestate; 16 KiB handoff header frame (`protocol-appendix.md:31`, `:33`): a valid `pack_input`/`unpack_input` Handoff frame round-trips (canonical fixed-width header 739 bytes), padded 16383/16384-byte headers fail `import_invalid` at decode, and 16385-byte declared header fails `import_limit` before decode. Control duplicates map to duplicate authority headers 400 `invalid_headers` and invalid UTF-8/duplicate JSON keys 422 `invalid_input` (`contract-appendix.md:7`, `protocol-appendix.md:9`). `test_a07_30_output_limit_races_child_exit` adds the real containment output-limit racing child exit branch (outcome `output_limit`, overflow true, no decoded payload). |
| A07-29 | NOT RUN | Docker Desktop Apple Silicon: `test_a07_29_effective_denials_and_missing_control` PASS (effective profile/environment, network/filesystem/socket/readonly denials, API/worker no Docker socket, missing control `native_readiness_failed`; effective environment compared to fixed eight-variable literal). Native Linux `amd64` PASS in CI on `0b001eb` (pull_request job 159641151025, push job 159641231967); native Linux `arm64` has no runner (IMP-127) and Windows is unsupported, so worst-branch verdict is `NOT RUN`. |
| A07-30 | NOT RUN | Docker Desktop Apple Silicon: `test_a07_30_measured_limits_descendants_and_cancel` PASS (CPU/memory/PIDs/stdout/stderr/wall limits, stderr 65536 literal, descendant cleanup, exact engine-id cancel without touching unrelated child), and `test_a07_30_output_limit_races_child_exit` PASS (real child emits oversized stdout and exits; outcome `output_limit`, overflow true, output None); failed-cleanup quota retention and release covered in `test_a07_36_failed_cleanup_keeps_quota`. Native Linux `amd64` PASS for both tests in CI on `0b001eb` (pull_request job 159641151025, push job 159641231967); native Linux `arm64` has no runner (IMP-127) and Windows is unsupported, so worst-branch verdict is `NOT RUN`. |
| A07-31 | NOT RUN | Docker Desktop Apple Silicon: `test_a07_31_peer_launch_replay_and_journal` PASS for independent probes of exact peer DNS/role mTLS plus real TLS handshake rejection, wrong context/raw/instance/epoch/image/profile/format bindings, arbitrary fields/labels/flags, absent registry image no pull/build, same job/fence/nonce replay, changed nonce conflict, substituted output refusal, wrong control handle/job/member denials, and journal free of canary/raw/financial bytes. Native Linux `amd64` PASS in CI on `0b001eb` (pull_request job 159641151025, push job 159641231967); native Linux `arm64` has no runner (IMP-127) and Windows is unsupported, so worst-branch verdict is `NOT RUN`. |
| A07-32 | PASS | `test_a07_32_frozen_providers_domain_parser_transport_unchanged` asserts declared literal SHA-256 pins for frozen sources (migration providers 0001-0003, domain canonical/validation/legacy_bridge v1, transport_v1, parser source modules), with pin provenance noted as files last changed in `0c88800` (2026-11-11); legacy archive and reserve predecessor SHA-256 pins; Settings default profile is `identity` with no source catalog (no automatic ingestion enable). Core suite counts/unchanged existing tests recorded; narrowed wording avoids equal-skips claim. |
| A07-33 | PASS | `test_a07_33_catalog_grants_rls_and_policies_match_inventory` loads `docs/specs/imp-007-r7/sql-inventory.json` and requires an exact expected delta, treating child-ticket inventory deltas as declared per the owner decision of 2026-12-22 (orchestrator session, translated from Traditional Chinese; recorded in IMP-007G Log/Handoff): "(a) Treat them as declared and switch to an exact comparison (Recommended)", following r7 README.md:65-73. Actual equals the r7 inventory plus exactly: function `admit_rate_v1` (gateway EXECUTE, arguments `text,uuid,bigint,jsonb,text,text`; IMP-007J Gate A 2026-11-10), table `account_closures` (runtime SELECT, 0007 `closure_migration.py:18`; IMP-007T), and eight columns on existing tables with no app-role grants: `sets.prepare_session_digest` and `sets.prepare_credential_version` (IMP-007L Gate A 2026-11-12 r7-A1), `leases.raw_slot` and `leases.cleanup_proof_bytes` (IMP-007C), and `leases.prepare_set_revision`, `leases.prepare_accepted_generation`, `leases.prepare_mapping_generation`, `leases.prepare_control_generation` (IMP-007L Gate A 2026-11-12 r7-A1); nothing else extra and nothing missing. Every actual table, column and function is checked for runtime/gateway/worker/market: runtime SELECT only on the 13 reader tables (12 r7 sql-appendix reader tables plus `account_closures`) and no other table/column privilege; gateway/worker/market no table/column privilege; the eight declared extra columns have no app-role grants; `has_function_privilege` grants EXECUTE only to gateway for `identity_source_gateway` functions (including `admit_rate_v1`) and worker for `ingestion_worker_only` functions, with no `wl_ingestion` function EXECUTE for market; `relrowsecurity`/`relforcerowsecurity` match `ENABLED_AND_FORCED`/`NO_APP_RAW_ACCESS`; policy names match inventory (`account_closures` `runtime_scope`/`operator_scope`); PUBLIC table/function ACLs are zero. It also asserts no `wl_ingestion` relations of relkind v/m/S/p/f and no user-defined types beyond table row types and their arrays, matching r7 empty `new_views`/`new_sequences`/`new_types_or_enums`. Accepted limitation: triggers, indexes/unique constraints, foreign keys and value constraints are not compared exactly. Re-checked against merged main revision `0009_market_prices` (MKT-009B): 0009 adds the separate `wl_market` schema (four tables and seven functions) outside the `wl_ingestion` exact inventory comparison, so the declared `wl_ingestion` delta is unchanged; main's exact test keeps the same comparison and adds the market role to every role privilege loop, asserting market has no `wl_ingestion` table, column or function privilege. `test_a07_33_role_grants_no_direct_financial_write` keeps real behavioral SQL INSERT/UPDATE/DELETE/column/DML/DDL (table/function/schema) and forbidden EXECUTE probes as runtime/gateway/worker/market, each refused SQLSTATE `42501`; reader own-scope SELECT reads receipts, foreign-context SELECT reads zero for runtime and is refused 42501 for gateway/worker/market; grant/owner/search_path/FK/policy/function-volatility/real-provider-body/role-attribute drifts each refused by operator/runtime inventory and activation (activation `migration_role_required` for owner and role-attribute drifts, else `migration_target_invalid`), drift remains with no repair/ready stamp and readiness fails, then passes after reversal. `test_a07_33_migration_faults_roll_back_cleanly` keeps predecessor rollback/0004 rerun checks and adds the operator migration branch over a drifted 0003 predecessor: `migrate_ingestion` refuses `migration_target_invalid` without installing 0004, then cleanly installs 0004 after reverting the drift. |
| A07-34 | FAIL | `test_a07_34_restore_into_two_empty_targets_quarantined` PASS for two-target restore with distinct realms, READY preview/stage/session invalidation, exact accepted input/plan bytes, source-vs-both-target roots generations, receipts `result_bytes`, activity/snapshot heads and lineage compared equal, six barrier faults with quarantine/resume behavior, and startup refusal on quarantined targets. Every refusal case runs with the product's wrapped `pg_restore`/`pg_dump` tools in `PATH` (and post-load branches assert the wrapper's `pg_restore` was invoked) so a missing host binary cannot pass as a refusal. Refusal cases assert code `restore_required` with an absent or non-ready target for corrupt/missing archives, wrong receipt, newer schema, nonempty/unrevoked targets; barrier behavior: first five faults (`after_archive_load`, `after_restore_verification`, `after_restore_epoch`, `after_identity_invalidation`, `before_restore_commit`) resume to quarantine, while `before_final_verification` leaves both ready flags false/no grants and a subsequent `resume=True` refuses `restore_required`. Six post-load refusal branches FAIL under IMP-140: `foreign_manifest` (changed incarnation), `dangling_relation` (changed relation evidence), `dangling_head_archive`, `dangling_parent_archive`, `dangling_receipt_archive` and `uninitialized_source_archive` (four archives dumped from a target with both live ready flags set true and matching manifest relation evidence). All six raise `restore_required` after archive load but leave both ready flags `(True, True)` in `wl_pg.instance_state` and `wl_ingestion.instance_state` instead of expected `(False, False)`; runtime/gateway/worker `CONNECT` stays false and no live application access exists. ExpectedFailure `test_a07_34_postload_refusal_leaves_target_not_ready_imp_140` and plain defect twin `test_defect_imp_140_postload_refusal_ready_flags_observed` record all six branches separately with per-branch subTests. Nonempty target uses a revoked empty database plus one table; `unrevoked_empty_target` is the label and its refusal code is `restore_required`; only the exact missing `wl_pg.instance_state` relation error is tolerated for fresh uninitialized targets. Immediate after-barrier not-ready FAIL (IMP-136: expected both ready flags false at all six barriers; observed both `true` at the first five, both `false` at `before_final_verification`; effective observations show runtime/gateway/worker CONNECT and `wl_ingestion` USAGE false at all six, and real `create_app` returns `instance_not_ready` stage `create_app` at all six; expectedFailure plus plain defect test pin it). Ready-last branch FAIL (IMP-126, IMP-109; expected-only `test_a07_34_ready_last_after_restore_imp_126` invokes finalize then activate and asserts ready/workers; plain defect test pins observed startup `instance_not_ready` and argparse stderr `invalid choice: 'finalize-ingestion-restore'`). |
| A07-35 | FAIL | Authentication/FX/quote/render absence during ACCEPT, read-only event, duplicate delivery, SQL INSERT/UPDATE/DELETE refusals for all three roles, static no-render-import check and exact same-operation retry PASS (`test_a07_35_outbox_acceptance_preserved_and_no_redelivery_authority`); r7 A07-35 matrix literals themselves pass. B5 new-operation-on-same-preview branch FAIL under IMP-132: plain defect test pins observed 200 with original receipt bytes and outbox still 1 instead of refusal required by `failure-restore.md:11` and `protocol-appendix.md:13` (expectedFailure pins single expected refusal status 409; r7 closed 409/422 union noted). Dispatch and consumer retry are outside 007 (`protocol-appendix.md:51`); the double is read-only and grants no delivery authority. |
| A07-36 | PASS | `test_a07_36_shared_bounds_and_code_only_errors` (read rate 60/busy, per-user 8-set cap, code-only error DTO, preview/receipt DTO decimal and counter strings with no floats, three locale catalogs, worker-restart cleanup quota release), `test_a07_36_two_api_processes_share_quotas` (two real API processes, 20 rounds), `test_a07_36_rate_sharing_two_api_processes` (same user 60 reads split across both processes then both ports return 429 `import_busy`), `test_a07_36_instance_raw_four_across_portfolios` (20 rounds, 4×202/2×429, instance raw lease count 4), `test_a07_36_instance_sets_64_across_portfolios` (64 admitted/65th 413 `import_limit`), `test_a07_36_same_user_raw_parallel_is_one` (20 rounds, 1×202/1×429, user raw lease 1), `test_a07_36_failed_cleanup_keeps_quota` (quota retained then released after clock expiry), rate-reset preserves live storage quota `(1,16777216)`; O07-20 literals satisfied 20×. |

#### A07-01 combined sets

Part 1 is the two-member mixed set built from the frozen `minimal-parser2` and
`snapshot-t2-complete-minimal` fixtures; Part 2 is the planner-authored four-member
cap set (Build plan Amendment 3) using the same two mixed-set fixtures, public
Wealthsimple and Bull CSVs, each on its own connection. Both parts PASS through
`test_a07_01_combined_mixed_and_four_member_sets_imp_133`, which uses the real source
migration, activation, HTTP source/connection routes, import-set creation, worker
`_prepare_once` and HTTP confirm route, with these test-only steps: parser v2 and
snapshot members (in both parts) go through `stage_member`, which admits
already-normalized `Minimal` fixtures through the gateway `reserve_member_v1` helper
and worker SQL functions (`claim_member_v1`, `admit_stage_v1`, `finish_member_v1`)
rather than raw upload normalization; Part 2's Wealthsimple and Bull members go
through the real worker normalize path in `ingest_raw_parsed` with the test
`_InProcessLauncher` and `_Inline` executor rather than a separate child process or
container. Preview rows are read directly from `wl_ingestion.previews`; mapping
decisions call the gateway `decide_set_v1` function; confirmed sets go through the
HTTP confirm route. The approved supplement
`docs/specs/imp-007-r7-catalog-identity/README.md` replaces
only the snapshot importer's `plugin_id` (`synthetic.qa.snapshot`), its
`installation_id` and its `profile_digest`, scoped to catalogs that hold both
synthetic importers (A07-01 Part 1 and Part 2). `provider_id` stays `synthetic.qa`
for both importers; the parser v2 descriptor and profile stay sealed, and every other
case keeps the sealed snapshot descriptor. The sealed r7 bundle, its
`mixed-set-plan.json` and dependent digests remain byte and codec vectors for the
sealed identity. Part 1's booking is compared against the inserted rows and
generation deltas of `mixed-set-expected.json`. Part 2's booking is compared against
the four-member counts derived by `_first_use('four')` in
`tests/test_imp007g_support.py`, pinned by
`test_o4_a07_01_first_use_and_combined_counts`; it is planner-authored and does not
use `mixed-set-expected.json`. Neither comparison uses sealed plan or receipt digests
for the supplemented identity. Observed Part 1 rows: accepted_inputs 2, accepted_plans 1, activity_heads
1, snapshot_heads 1, foundation_accounts 3, foundation_instruments 4,
foundation_issuers 0, mappings 7, lineage 6, source_revisions 6, authority_links 0,
receipts 1, audit 1, outbox 1, accepted_generation_delta 1, mapping_generation_delta
1. Observed Part 2 rows: accepted_inputs 4, accepted_plans 1, activity_heads 4,
snapshot_heads 4, foundation_accounts 8, foundation_instruments 12,
foundation_issuers 0, mappings 20, lineage 23, source_revisions 23, authority_links
0, receipts 1, audit 1, outbox 1, accepted_generation_delta 1,
mapping_generation_delta 1. Part 1 and Part 2 each check four ACTIVE availability
entries and ENABLED `FILE_IMPORT` capabilities with one connection each. A separate
test, `test_a07_01_fifth_member_refused_with_delta_zero`, sends the fifth member and
observes 422 `import_invalid` with no financial row change;
`test_a07_01_two_active_installations_of_one_plugin_refused` confirms catalog v1
still refuses the two sealed `synthetic.qa` descriptors with
`source_context_invalid` and writes no source row. Part 2's four-member composition
is planner-authored (Build plan Amendment 3), not an r7-frozen vector.

#### A07-06 variants

C1 through C4 SQL-level branches PASS, recorded planner-authored (Build plan
Amendment 3); upload branches FAIL under IMP-125 (IMP-007Z) with observed HTTP 202
then member `rejected`/`import_evidence_unsupported`. For each copy the published
all-scope CSV bytes and the test-only typed category or explicit scope do not match.

#### A07-07 variants

| Variant | Upload / SQL-level result | Input provenance |
|---|---|---|
| V1 | FAIL / PASS | Planner-authored inputs (Build plan Amendments 1 and 2), not r7-frozen vectors. Published all-scope CSV bytes and test-only category scope do not match. SQL asserts all-domain complete base s1 retained head, partial heads with null base, receipts (1,1), B current observed null, B last seen 5 from the all-domain base records in the database, and zero exact-zero rows. |
| V2 | FAIL / PASS | Planner-authored inputs (Build plan Amendments 1 and 2), not r7-frozen vectors. Published all-scope CSV bytes and test-only explicit scope do not match. SQL asserts all-domain complete base s1 retained head, partial heads with null base, receipts (1,1), B current observed null, B last seen 5 from the all-domain base records in the database, and zero exact-zero rows. |
| V3 | FAIL / FAIL (IMP-131) | Planner-authored inputs (Build plan Amendments 1 and 2), not r7-frozen vectors. Published all-scope CSV bytes and test-only explicit scope do not match. SQL branch observed HTTP 200 READY/COMMITTED instead of CONFLICT. |
| V4 | FAIL / FAIL (IMP-131) | Planner-authored inputs (Build plan Amendments 1 and 2), not r7-frozen vectors. Published all-scope CSV bytes and test-only category/explicit scope do not match. SQL branch observed HTTP 200 READY/COMMITTED instead of CONFLICT. |
| V5 | FAIL / FAIL (IMP-131) | Planner-authored inputs (Build plan Amendments 1 and 2), not r7-frozen vectors. Published all-scope CSV bytes and test-only explicit scope do not match. SQL branch observed HTTP 200 READY/COMMITTED instead of CONFLICT. |

For every A07-07 V1 to V5 row the raw CSV bytes are the published all-scope
snapshot CSV while the typed scope is the variant's category or explicit scope,
so raw and typed scope do not match; these are test-only planner-authored inputs,
not r7-frozen vectors.

#### A07-26 containment, A07-29, A07-30 and A07-31 platform results

| Platform | A07-26 containment | A07-29 | A07-30 | A07-31 | Reason |
|---|---|---|---|---|---|
| Native Linux `amd64` | PASS | PASS | PASS | PASS | CI on `0b001eb`: pull_request job 159641151025 (5 tests, 41.879 s; child image `sha256:60234d26d44ac6b60b12bebb2cb4c077a7ab367be7ae024a5df969c365389417`) and push job 159641231967 (5 tests, 37.271 s; child image `sha256:79639c63b25bb3635c269e4f999956a33e9e39be144a1cac447598521ef72699`) |
| Docker Desktop on Apple Silicon | PASS | PASS | PASS | PASS | Real contained launcher run on this host |
| Native Linux `arm64` | NOT RUN | NOT RUN | NOT RUN | NOT RUN | No runner; follow-up IMP-127 |
| Native Windows containers | NOT RUN | NOT RUN | NOT RUN | NOT RUN | Unsupported by r7 |

Worst-branch verdicts for the containment cases remain `NOT RUN` because native Linux
`arm64` has no runner (IMP-127) and Windows is unsupported, even though native Linux
`amd64` passed all five containment tests in CI on `0b001eb` (pull_request run
51646321678 job 159641151025, push run 51646315006 job 159641231967) and Docker
Desktop Apple Silicon passed. Docker Desktop evidence is recorded separately and never
relabeled as native Linux.

#### Method deviations and test-only setup recorded

- Provisioning uses direct SQL migrations and `activate_ingestion()` in disposable
  databases instead of `ActivationPostgresTests.provision()`/`run_cli()`, so that
  the r7 fixture descriptors, isolated wrappers and combined catalog identities can
  be inspected directly; all resources are nonce-named and disposable. Single-family
  provisioning now calls product `migrate_sources(..., catalog, proofs=...)` with
  the declared single-family catalog (the same migration path as the combined
  provisioning). Single-family and combined provision forge the private `_PROOF_SEAL`
  `ContentProof` with zero file digest/count to bypass product
  `verify_installation` content binding; this is test-only fixture setup because
  the descriptor artifact/image hashes are synthetic and no matching image
  exists. A07-31 image binding is covered separately by the containment tests.
  Provisioning no longer inserts `wl_sources.installations` or updates
  `wl_sources.catalog_state` directly.
  Remaining direct writes in test provisioning are disclosed individually:
  `INSERT INTO wl_pg.tenant_roots`, `INSERT INTO wl_pg.portfolios`,
  `INSERT INTO wl_identity.users` and `UPDATE wl_identity.instance_auth_state`
  (bootstrap_closed/admin_user_id) in `provision` and `provision_combined`, plus
  the same four writes in the A07-08 foreign-tenant helper. Product-registered
  A07-36 members use the public invite/register/source routes instead of these
  direct writes.
- A07-22 fault objects are test-only objects in `public` (outside every inventoried
  schema) and use AFTER INSERT OR UPDATE statement triggers plus a sequence firing
  counter. The product function catches the injected fault and returns closed
  `import_invalid`; its statement subtransaction rolls back and the gateway
  transaction commits no financial effect; the later clean confirm commits once.
- A07-18, A07-25 and A07-36 use a disposable-database product-clock injection
  (`wl_identity._clock_timestamp_v1`) to test exact expiry/deadline/backoff
  boundaries; after restoring the original function the test re-checks
  `snapshot_structure_digest()`. No guard is bypassed. `session_replication_role=replica`
  is used only for documented int8-maximum counter/fence placement in A07-23 and
  to mutate a restored disposable work database when crafting the real dangling
  head/parent/receipt and uninitialized-source restore archives; the archive
  manifest relation evidence is then regenerated from that mutated work database.
- A07-18 credential disable is driven through the product operator function
  `set_user_enabled_v1` and password change through the real
  `/api/v2/auth/password` route; A07-17 and A07-21 generation changes are driven
  through product accept/authority flows; neither uses a direct roots/users UPDATE.
- A07-12 sub-sat refusal is exercised through product `admit_stage_v1`: the test
  canonical-encodes both one-sat and sub-sat Minimals without client-side
  `codec.validate`, using the same raw input; one-sat is stored and sub-sat is
  refused by the product SQL minimal validator with `import_invalid` before any
  stage row or accepted effect.
- `restored_target_response` treats a create-time `instance_not_ready` from
  `create_app` as an observed refusal result `(None, {'error': ..., 'stage': 'create_app'})`
  rather than raising; this is the observation mode for quarantined targets and
  keeps the refusal code pinned in tests.
- A07-08 source-claim cycles are driven through public `accept_set` without
  trigger disabling or private verifier calls: two incoming activity corrections
  with mutual `identity.parent` claims and a self-claiming correction give
  `CONFLICT`, and two snapshot coverage revisions with mutual `coverage[].parent`
  claims give `RECONCILING` with `import_conflict`; all keep Δ0.
  `same_hash_unequal_preimage` is NOT RUN because a genuine SHA-256 collision cannot
  be produced; owner decision (2026-12-21, orchestrator session, translated from
  Traditional Chinese): "(a) Record it as NOT RUN (the input cannot be produced)
  (Recommended)" is the single owner-approved exception to Decisions needed item
  1(a). `test_a07_08_corrupt_source_key_refused_and_unique_revision_guard` uses
  disclosed test-only pre-state rows in the disposable DB after the preview is
  READY (an accepted_plans copy, a source_revisions row whose stored `source_key`
  disagrees with its retained selector, and a lineage row) and a duplicate insert to
  pin only what it observes: basis re-derivation refuses the corrupt stored
  `source_key` and `source_revision_uq` refuses a same-hash same-revision insert. It
  is not evidence for `sql-appendix.md:17` collision semantics and the r7
  review-outcome `CONFLICT` literal is not observed. No trigger disable or private
  verifier call is used.
- A07-03/A07-04 use a prior accepted set with the same source keys and no record
  facts (`membership=None`, empty records/coverage/snapshots) on the same
  connection to establish mappings first, so mapping_generation delta 0 is
  meaningful; this follows the owner's 2026-12-22 pre-map decision (IMP-007G
  Log/Handoff) and records the O07-01/O07-04 mapping_generation-0 contradiction
  with `fixture-appendix.md:11`/`expected-first-use.json` in IMP-134. A07-13 chain
  eligibility is derived from observed product head/record fields (active, kind,
  status, positive whole-sat quantity) and compared to O07-13 expected steps.
  A07-04 also counts the two record facts directly by source revision key. A07-13
  captures prestate before PULL_API/unknown-plugin refusals and asserts it after
  each refusal.
- A07-36's two-process quota race runs 20 rounds against the same two API processes
  (10-thread barrier race per round), resetting quotas after each round through the
  product gateway `cancel_set_v1` plus the real cleanup worker. To stay within the
  product's 30/300 s per-user control rate while exercising 20 rounds, rounds rotate
  through seven product-registered member portfolios (three rounds per user for
  the first six, two for the last). A07-36 instance raw 4 and sets 64 branches are
  driven through two-process HTTP uploads/creates across 5 and 9 product-registered
  portfolios without direct tenant inserts or private quota calls; the only
  non-HTTP account creation is the product operator `issue_invite_v1` function
  followed by the real register/login/source routes (one login per member).
  The O07-20 different-user and same-user raw races each run 20 rounds with a
  fresh disposable instance and two API processes per round (each round drops its
  synthetic database); the test HandoffServer holds accepted uploads at the
  handoff gate until all six/two barrier attempts have been observed, so raw
  slots cannot be reused before the loser attempts; no worker child is launched.
- A07-32 hashes declared frozen source files against literal SHA-256 pins and drops
  file-existence tautologies; the results row is narrowed to observed core-suite
  counts (including 91 gated IMP-007G skips and unchanged existing test files)
  instead of claiming an unrun main-vs-branch skip comparison.
- A07-34 barrier-fault ready flags and effective readiness are observed through the
  public restore function plus role privilege queries and the real `create_app`
  path, and pinned by IMP-136 tests; the first five barriers resume to quarantine,
  while `before_final_verification` commits quarantine and clears the restore marker
  so a later `resume=True` returns `restore_required`. The immediate-not-ready
  expectation is a separate FAIL branch.
- A07-34 runs every refusal case with the wrapped `pg_restore`/`pg_dump` tools in
  `PATH` (and asserts the wrapper's `pg_restore` invocation for the post-load
  branches) so a missing host binary cannot pass as a real refusal. All six
  post-load branches are FAIL under IMP-140: `foreign_manifest`, `dangling_relation`,
  `dangling_head_archive`, `dangling_parent_archive`, `dangling_receipt_archive` and
  `uninitialized_source_archive`. The four corrupt archives are dumped from a working
  target whose live ready flags are set true and whose manifest relation evidence
  matches the dump; all six load the archive and raise `restore_required` but leave
  both instance-state ready flags `(True, True)` instead of the expected
  `(False, False)`. Runtime/gateway/worker `CONNECT` stays false throughout. Each
  branch is separately evidenced by subTests in the expectedFailure and plain defect
  twin. Other refusal branches and barrier behavior are unchanged; no new failures
  were exposed beyond IMP-140.
- A07-23 places accepted/mapping/control counters at int8 maximum after mapping
  decisions and before the final prepare so the READY preview pins the maxima; it
  also places member/lease fences at maximum for confirm and cancellation checks.
  The confirm deadline branch records the actual product deadline budget for the
  real confirm route (20 s literal), separately from the direct 0.05 s boundary
  call and the held-lock 2 s lock-timeout branch.
- A07-07 V1/V2 verifies the all-domain complete base and reads B last seen from the
  all-domain base records in the database; scoped partial heads are explicitly
  checked for a null base and current B is read from product rows. Zero-row checks
  match the exact quantity token `^0(\\.0+)?$` rather than a prefix.
- The containment child image `sha256:ef4965...` and the final `check_pr_image.py`
  candidate use the same source context digest (`6644bfa...`), since this branch
  changes no `src/` file; the final image ID and receipt are in the PR description.
- A07-26 copies the live `pg_wal` directory inside the owned synthetic container
  before tarring to avoid changed-during-read warnings; pg_dump is scanned as text
  and a backup is scanned both raw and via its `pg_restore` view. Positive control
  `0.004` (literal or bytea hex form) must be found in pg_dump, WAL archive and
  backup restore view, and live API/ack responses are scanned before and after
  cleanup.
- A07-25 fault-table row simulations use the real worker, launcher journal and
  fake/second launcher engines with test-only injected start failure and simulated
  crash exit (SystemExit) before stage admission; no product guard is bypassed.
  Held raw slot after finish without proof is recorded as the known IMP-138
  (IMP-007Q-related) limitation and owner-approved deviation from Amendment 4;
  the lease-expiry/raw-deadline observation branch pins that the slot remains
  `held` and retry reserve returns 429 after both boundaries. Row 2/4 observed
  retry refusal is pinned in the row and defect test.
- A07-17 and A07-24 held-wait branches hold `wl_identity.instance_auth_state` in a
  disposable blocker transaction, start the real gateway waiter and observe its
  `pg_stat_activity` lock wait, then execute product SQL (`accept_preview_v1` or
  `wl_sources.update_source_connection_v1`) inside that blocker transaction; A07-17
  also uses a second set-row blocker to read the committed post-bump prestate.
  No direct roots UPDATE is used and the A07-24 last-member connection is toggled
  disable then enable through the product source function.
- A07-33 drift cases temporarily alter one schema/function owner, search_path, FK,
  policy name, function volatility, real `_quota_v1` provider body or runtime role
  attribute in the disposable database and revert it; each drift is checked through
  real operator/runtime inventory, activation and readiness. The migration branch
  also drifts a 0003 predecessor function and proves `migrate_ingestion` refuses
  without installing 0004, then succeeds after reversal. The role SQL probes are
  behavioral spot checks; `test_a07_33_catalog_grants_rls_and_policies_match_inventory`
  compares the served schema exactly against the r7 `sql-inventory.json` plus the
  declared child-ticket deltas, per the owner decision of 2026-12-22 (orchestrator
  session, translated from Traditional Chinese; recorded in IMP-007G Log/Handoff):
  function `admit_rate_v1` (gateway EXECUTE, IMP-007J), table `account_closures`
  (runtime SELECT, IMP-007T), and eight columns with no app-role grants:
  `sets.prepare_session_digest` and `sets.prepare_credential_version` (IMP-007L),
  `leases.raw_slot` and `leases.cleanup_proof_bytes` (IMP-007C), and
  `leases.prepare_set_revision`, `leases.prepare_accepted_generation`,
  `leases.prepare_mapping_generation`, `leases.prepare_control_generation`
  (IMP-007L); nothing else extra and nothing missing. Every actual table, column
  and function is privilege-checked, runtime SELECT covers 13 reader tables
  including `account_closures`, and the eight extra columns have no app-role grants.
  It also asserts no `wl_ingestion` relations of relkind v/m/S/p/f and no
  user-defined types beyond table row types and their arrays (r7 `new_views`,
  `new_sequences` and `new_types_or_enums` are empty). MKT-009B `0009_market_prices`
  adds `wl_market` outside the `wl_ingestion` inventory scope; main's exact test is
  kept with the market role added to the role loops, asserting no `wl_ingestion`
  privilege for market. Accepted limitation: triggers, indexes/unique constraints,
  foreign keys and value constraints are not compared exactly.
- A07-14 checks the frozen legacy bridge SHA-256 pin and transport_v1 bridge call,
  and confirms ingestion modules have no `recover_legacy_v1` path or durable raw,
  with a one-second context-time substitution refused by `admit_stage_v1`. The
  retained-stage remap uses two decisions on the same stage (proposed targets P1,
  then existing baseline targets P2) with baseline mappings from an accepted
  empty-record set, asserting P2 differs from P1 and stage unchanged. The remap
  raw-canary scan is limited to durable text/jsonb/bytea columns and pg_dump in
  this synthetic test; A07-26 covers the full worker durable/surface scan path.
- A07-19 creates user B through the product invite/register/source routes with
  its own connection and imports the same trade.csv source IDs as A; both tenants
  have separate revisions/heads/mappings and exact runtime-role scoped views.
  Foreign set/preview/receipt/raw checks are repeated after savepoint rollback and
  failed transaction with SQLSTATE pins `22012`/`42501`. The foreign-target test
  compares A's real account/instrument target IDs with a random UUID: both follow
  the r7 async decisions path (202 RECONCILING, control_generation +1, one
  DECISIONS receipt/audit, accepted/mapping generations 0, identical normalized
  NEEDS_MAPPING review/body), leave no mapping row referencing A's entity and
  leave accepted financial tables row-for-row unchanged excluding DECISIONS
  control metadata. IMP-139 was withdrawn. A07-02 patches the real parser/worker
  entry points without triggering them and asserts row-for-row prestate plus
  COMMITTED state; A07-28 adds declared_bytes, control JSON boundary, canonical
  LaunchResult header boundary, total 30 s receive-deadline clock-injection
  boundary, 16 KiB handoff header frame boundary and real containment
  output-limit racing-exit pins (recording the fixed-width LaunchResult header
  limitation); A07-32 notes the pin provenance commit/date. A07-27 and A07-28
  tests are in the HTTP acceptance file, and the A07-30 racing-exit branch is in
  the containment file.
- A07-22 statement triggers are set with `remaining=1` for each fault attempt, so
  the trigger faults only the first matching statement for that table (later
  statements in the same attempted acceptance would proceed); the test asserts one
  firing, exact rollback prestate, unchanged structure digest and clean recovery
  after triggers are dropped.
- A07-20 and other historical tests keep their original scope; no runtime or
  protocol behavior is changed by these tests.
- O4 transcription note: for A07-13 to A07-36, the qualitative matrix literals in
  the oracle/support helper are transcribed from the same frozen r7 matrix/oracle
  and checked only as transcription consistency (oracle-vs-oracle), not as
  independent derivation. Product verdicts above assert observed product values
  directly.
- Tests require `KURAFOLIO_TEST_ISOLATION` and `KURAFOLIO_TEST_PORT` (or
  `KURAFOLIO_PORT_BASE`) when gated; CI uses `wl-imp-007g-ci` and port base `27800`.
  CI adds the separate `imp-007g-acceptance` job for the three IMP-007G gated
  steps; the existing `postgres-ingestion` and `launcher-readiness` jobs are
  unchanged from the base.

#### PASS-row r7 literal audit

All 20 current PASS rows were re-audited against `acceptance.md`,
`fixtures/case-matrix.json` and `oracle.json`. Each literal below cites the exact
assertion line(s) in the final branch code (`pg.py` = `tests/test_imp007g_pg.py`,
`http.py` = `tests/test_imp007g_http.py`, `compat.py` =
`tests/test_imp007g_compat.py`). A07-10, A07-11 and A07-12 compare observed
product values against `expected(...)` from the independent support module
`tests/test_imp007g_support.py`. The latest round adds the A07-33 empty-relation
and user-type assertions (N1 fixed) and records the exact-comparison limitation
for triggers/indexes/constraints (N2 accepted); A07-19 remains PASS with
IMP-139 withdrawn; A07-25 remains FAIL under the owner-approved Amendment 4
deviation and A07-08 remains the documented owner-approved NOT RUN exception.
Summary: rows audited 20 current PASS rows; A07-33 row updated for N1/N2; line
citations refreshed in all rows; verdict changed 0 (A07-25 remains FAIL).

| Case | r7 literals / branches and exact assertion lines |
|---|---|
| A07-02 | Exact replay: 200/response bytes `pg.py:1748-1749`, actual parser-path patches `1740-1743` with zero calls `1750`, COMMITTED `1752`, row-for-row prestate `1755`. New duplicate-only: ACCEPT receipt/audit `1854-1855`, zero generation/outbox/financial rows `1856-1859`, permanent input/plan/receipt/lineage `1860-1863`, response kind/no_change/new_facts `1864-1865`, duplicates 3 `1866`, O07-03 head `trade-x-r1` `1872`, COMMITTED `1874`. Source-disable replay original bytes/prestate `3353-3354`; expiry retry original bytes/zero new effect `3979-3982`, `3986-3989`, `4015-4016`, `4021-4022`, `4034-4036`. |
| A07-03 | Sequential pre-mapped `[x,y]` then `[y,z]`: confirm 200 `pg.py:1893`, deltas `(1,1,1,1,0)` `1895-1898`, second confirm 200 `1904`, deltas `(1,1,1,1,0)` `1906-1909`, source IDs x/y/z `1920`, head targets x-r1/y-r1/z-r1 `1921`, active 3 `1922`, BUY 3 `1923`, y count 1 `1924`, responses 4/0 `1925-1926` and 1/3 `1927-1928`, future `0.03500000` `1935`. O07-01 single two-member set pre-mapped: READY/plan `1955-1956`, confirm 200 `1960`, deltas `(1,1,1,1,0)` `1962-1965`, COMMITTED `1967-1969`, targets x-r1/y-r1/z-r1 `1976`, future `0.03500000` `1979`; non-overlap control `[x],[z]` READY/plan `2001-2002`, confirm 200 `2005`, deltas `(1,1,1,1,0)` `2007-2010`, COMMITTED `2012-2014`, targets x-r1/z-r1 `2021`. Owner pre-map setup and IMP-134 mapping contradiction recorded in results row. |
| A07-04 | Pre-mapped READY/plan `pg.py:2034-2036`; first confirm 200 `2039`, O07-04 deltas `(1,1,1,1,0)` `2041-2044`, active heads 2 `2045`, head targets x-r1/y-r1 `2054-2055`, direct record fact count 2 and keys x-r1/y-r1 `2056-2059`, future `0.02000000` `2061`; duplicate-only reimport zero fact/head/generation/outbox deltas `2071-2076`, permanent input/plan/receipt/audit/lineage evidence `2078-2079`, heads remain two `2081`. Mapping contradiction in IMP-134. |
| A07-05 | CONFLICT `pg.py:2239`, plan None `2238`, O07-05 two record conflicts with `required_decision=identity` `2243-2244`, exact row prestate `2245`; O07-05 reason `identity_ambiguous` maps to product `required_decision=identity`. |
| A07-10 | O07-21 four distinct instrument mappings `pg.py:2659-2660`, four instruments `2661`, four archived records `2662`, HTTP 200 `2650`. |
| A07-11 | Base eligible IDs x/y `pg.py:2787`, base future `0.03000000` `2789`, extra eligible IDs x/y/z `2804`, extra future `2806`; mixed O07-22 eligible purchase-x `5914-5915`, retained cost `700.00` not `702.00` `5916-5917`, fee `2.00` and both flags true `5918-5920`, purchase source_id `purchase-x` `5921`, TRANSFER/FUNDING kinds `5922-5923`, internal `cash_leg_of` source_id `purchase-x` `5924`, balance quantity `0.03000000` `5926`, four records/no extra contribution `5927-5928`; O07-13 pending x-r1 eligible false/head/history `5968-5972`, completed x-r2 true `5988-5992`, void x-r3 inactive false with history x-r1/x-r2/x-r3 `6012-6017`; unlinked cancel CONFLICT/plan None `6037-6039`, O07-13 deltas `6041-6047`, row prestate `6048`; four O07-22 negatives import_invalid/prestate/no stage `6071-6078`, internal foreign scope CONFLICT/prestate `6089-6092`. |
| A07-12 | Null cost/fees and exact lifecycle `pg.py:2823-2826`, zero cost preserved `2843`, one sat `2842`; positive control stored `0.00000001` `2862`; sub-sat import_invalid/prestate/no stage `2873-2879`; signed security `-3.2500` unsupported preserved `6112-6113`; date-only tokens `6132-6134`; O07-10 equal-offset instant `6141`, incomparable date/instant `import_conflict` `6143-6145`, no invented midnight token `6146`; legacy token `6167-6168`; restore accepted input/plan bytes `2934-2935`, exact typed bytes `2938-2940`, null/zero/one-sat literals `2943-2946`. |
| A07-13 | AST no FX/prices/reporting/combined import `pg.py:7564-7565`, call-site patches `7566-7568`, supported facts accepted `7571-7572`, PULL_API `409 source_capability_unavailable` `7581-7582`, unknown plugin `404 not_found` `7590-7591`, unknown format `409 source_unavailable` `7597-7598`, unsupported profile `409 source_unavailable` `7603-7604`, row prestate `7605`. Prestate captured before PULL_API/unknown-plugin `pg.py:7574-7575` and asserted after each refusal `7583`, `7592`, and after format/profile refusals `7605`. |
| A07-14 | Two decisions on retained stage after raw release: baseline mappings from accepted empty-record set `pg.py:2954-2962`, raw-release/slot proof `2978-2980`, frozen bridge SHA-256 `3010-3012`, transport bridge call `3013-3014`, no recover_legacy_v1 `3015-3017`; P1 proposed decision READY/plan `3022-3028`, preview/plan digest and stored plan hash `3031-3039`, stage unchanged `3037`; P2 existing decision READY/plan `3040-3046`, preview/plan digest and bytes differ from P1 `3053-3055`, stage unchanged `3056-3057`, existing mappings `3058-3059`, zero child/launcher calls `3060`; canary absent durable columns `3094`, pg_dump absent `3098-3099`. Context-change paths: alias 422/prestate `3136-3137`, same-set reupload import_stale/prestate `3145-3146`, parser version invalid_config/prestate `3164-3165`, changed format 409/prestate `3170-3172`, time-context substitution import_invalid/prestate/no stage `3212-3222`, old preview immutable `3233`, raw length `3234`, normalize raw slot released `3235`; shared O07-14 typed null/zero lifecycle and canary absence also pinned by `pg.py:2823-2826`, `2843`, `2943-2946`, `5521-5677` and restore `pg.py:2881-2947`. Raw-canary scan is limited to durable text/jsonb/bytea columns and pg_dump in this synthetic test; A07-26 covers the worker path and full durable/surface scan. |
| A07-15 | Changed context digest import_stale/prestate `pg.py:3285-3288`; tampered preview 409 import_stale/prestate `3296-3298`; caller financial JSON 422 import_invalid/no echo/prestate `3304-3307`; extended raw/context digest claim import_stale `6195-6199`, `6201-6205`; stage_digest and payload_bytes ±1 boundary plus discovery admit tamper import_invalid/prestate/no stage `6234-6240`; ordinal/local/external mutations import_invalid/prestate/no stage `6257-6264`; closed body 422/no echo/prestate `6271-6273`; cross-scope references via A07-19 foreign handles and A07-08 foreign-parent CONFLICT. |
| A07-17 | Distinct actions: accepted generation `pg.py:3430-3431`, mapping generation `3433`, control generation `3435-3436`, decision revision `3438-3439`, authority link `3441`; old preview row/count captured `3443-3447`; old READY preview 409 import_stale `3451-3452`, error-only response `3453`, old preview unchanged/count unchanged/digest match `3460-3462`, row prestate `3463`. Held-wait: observed lock wait before bump `3513`, product bump accepted `3526`, wait after bump `3541`, release/waiter finished `3548`, import_stale `3552-3553`, old preview unchanged `3560-3562`, row prestate `3563`. |
| A07-19 | Foreign/missing mapping target async path: helper `pg.py:3613-3622`; control metadata counts/generations `3626-3639`; accepted financial snapshot excluding DECISIONS receipt/DECIDED audit/control metadata `3641-3657`, `3666-3667`, `3686-3687`, unchanged flags `3696-3697`; decision HTTP 202/RECONCILING revision 2 identities `3660-3671`; prepare NEEDS_MAPPING/no plan `3676-3685`; foreign mapping refs `3689-3693`; deltas `3702-3709`; ID/timestamp normalization `3895-3908`; account and instrument both compared equal to r7 expected `(202, no error, RECONCILING/2, NEEDS_MAPPING, prepared, NEEDS_MAPPING, 0, 0, 1, 1, 1, 0, 0, 0, 0, True, True, 0)` `3911-3933`, normalized review/body equality `3934-3936`, target ID not echoed and review present `3937-3939`; isolation coverage: two-user product imports/tenant rows/runtime views `pg.py:3746-3824`, foreign GET/raw 404/no reflection `pg.py:3843-3851` and `http.py:775-794`, repeated after savepoint rollback/failed transaction with SQLSTATE 22012/42501 `pg.py:3865-3888` and `http.py:808-833`, zero reads/zero handoff/prestate `http.py:837-838`; test entries `pg.py:3735` and `http.py:732`. |
| A07-22 | O07-16 prestate accepted_generation=4 `pg.py:6643`; each fault returns import_invalid `6658-6659`, firing once `6660`, exact row prestate `6661`; structure digest `6667`; clean confirm receipt/generation 5 `6672-6673` with active head `trade-x-r1` `6680`; snapshot branch import_invalid/firing/prestate/digest `6693-6699` and snapshot head `6702`; authority branch import_invalid/firing/prestate/digest `6736-6742` and authority link `6745-6746`. Issuer branch fault trigger on wl_pg.issuers `pg.py:6765-6776` with accept import_invalid/fired/prestate `6770-6773` and one issuer row after recovery `6780-6781`. |
| A07-23 | Retry 40001 twice/40P01 once success and attempt counts `pg.py:6806-6817`; terminal failures closed observed `instance_not_ready` `6812`, `6831`, `6874`; deadline <20 s/attempt <=3/prestate `6808-6835`; real confirm deadline budget 20 s `6853-6856`; held-lock 2 s timeout bound `6868-6877`; int8-max preview counters `6928`, confirm 422 import_invalid/prestate `6931-6934`, generations/fences unchanged `6940-6941`; max-1 control `6952-6964`; max-fence expiry control `6980-6983`; max fences confirm/cancel import_invalid/prestate/no state change `6998-7008`, `7020-7030`. |
| A07-24 | O07-16 generation 4 `pg.py:4143`; NEEDS_MAPPING/plan None `4138-4139`; conflict logged `4146`, CONFLICT/plan None `4148-4149`, state/head x-r1 `4151-4161`, prestate `4162`; rejected last member ack/set+members REJECTED/no preview/no work/prestate `4197-4207`; stale stage last member import_stale/RECEIVING/waiting/no preview/prestate `4221-4233`; held-confirm waiter-first wait `4304`, product disable+enable source updates `4319`, import_stale `4328-4329`, prestate `4330`; mixed duplicate+new receipt/audit/generation/source revision/outbox `4365-4373`. |
| A07-27 | Guessed/cross-job handles 404 not_found/zero reads/no reflection `http.py:857-862`; `..%2F` traversal 404/zero reads/no id/handoff empty `868-872`; unknown field 422 import_invalid/no path `877-879`; Docker flags 422 import_invalid/no socket echo `884-887`; path alias 409 source_context_incompatible/no reflection `894-896`; symlink display_label 201 verbatim/no target reflection `901`, `907-909`; row prestate `910`. |
| A07-28 | Missing CL 411 length_required `http.py:450`; duplicate CL 400 invalid_length `452-453`; CL+TE 400 `456-457` and gzip/Expect 415 `458-461` via `471`; raw +1 413 import_limit `480-481`; extra body 400 `486`, short body 400 `487`, timeout 408 `488-490` via `500`; invalid UTF-8 and duplicate JSON keys 422 invalid_input `555-563`; duplicate host/origin/CSRF/cookie 400 invalid_headers `564-573`; declared_bytes -1/equal 201 and +1 422 import_invalid `576-590`; raw 3 bytes 202 `596-597`, raw -1 10485759 accepted `600-605`, equal 10485760 chunked accepted `608-615`; payload 4194303/4194304 accepted `630-631`, 4194305 refused import_limit before decode `636-642`. LaunchResult canonical header <=4096 (fixed-width fields cannot form valid canonical 4095/4096) pack/unpack `http.py:651-653`, padded 4095/4096 import_invalid and 4097 import_limit `659-661`; control JSON 16383/16384 accepted 201/read1 `679-685`, 16385 413 body_too_large/read0 `695`; real containment output race `test_a07_30_output_limit_races_child_exit` outcome output_limit/overflow true/output None. Total 30 s receive deadline fake-clock drip: 408 request_timeout/8 reads/seen empty/0 stages/prestate `http.py:501-526`; below-deadline control 7 chunks/+28 s 202/7 reads/one handoff/raw x7 `http.py:527-545`; 16 KiB handoff header frame valid round-trip and fixed-width canonical header `http.py:713-718`, padded 16383/16384 import_invalid `720-728`, 16385 import_limit before decode `729-731`. |
| A07-32 | Bundle 20 hashes `compat.py:41`; frozen source literal pins `46`; legacy archive SHA pins `48-49`; reserve predecessor pin `51`; no automatic new profile enable (Settings defaults identity/source_catalog None) `57-58`; pin provenance comment lines 11-13 (files last changed in `0c88800`, 2026-11-11). |
| A07-33 | Real SQL behavioral probes DML/column/DDL refusals 42501 per role `pg.py:4424`; forbidden EXECUTE 42501 per role `4432`; reader foreign-context receipts count 0 `4444`; gateway/worker/market foreign-context direct select 42501 `4449`; reader own-context receipts >=1 `4458-4459`; provider drift assertion `4478`; drift cases grant/owner/search_path/FK/policy/function_volatility/provider_body/role_attribute `4480-4497`: operator inventory refusal expected codes `4510-4512`, runtime inventory refusal `4516-4518`, activation refusal expected codes `4523-4536`, drift remains with inventory/readiness failure `4539-4541`, clean recovery after reversal `4547-4548`; migration faults rollback to 0003 `4745-4746` and clean rerun schema_revision 0004 `4751`; drifted 0003 predecessor refusal migration_target_invalid/remains 0003 `4761-4768` and clean 0004 after revert `4776`. Exact declared delta: reader tables 13 `pg.py:4554-4557`; declared extras columns/functions `4558-4566`; account_closures columns `4567-4570`; actual tables equal r7 plus account_closures `4578`; no relkind v/m/S/p/f relations `4579-4583`; no user-defined types beyond table row types/arrays `4584-4594`; RLS/policies per actual table `4610-4614`; columns equal r7 plus declared extras `4621`; every actual table/column runtime/gateway/worker/market privileges `4623-4641`; eight extra columns no app-role column/table grants `4643-4659`; zero PUBLIC table ACL `4665`; functions equal r7 plus admit_rate_v1 arguments `4669-4677`; every actual function EXECUTE grant `4679-4691`; zero PUBLIC function ACL `4698`. Accepted limitation N2: triggers, indexes/unique constraints, foreign keys and value constraints are not compared exactly. |
| A07-36 | Read rate 60 then 429 import_busy `http.py:1340-1343`; per-user 8-set cap 413 import_limit and row prestate `1349-1352`; code-only error DTO/no float/no path `1355-1358`; worker restart cleanup storage quota release `1365-1381`; preview/receipt DTO decimal/counter strings and no floats `1388-1414`; three locale catalogs `1423-1435`; two-process 10-thread quota races 8/2 outcomes and held storage `1151-1155`; instance raw 4 (4×202/2×429 import_busy) `1214-1221`; sets 64 `1247-1250`; same-user raw 1 (202/429 import_busy) `1305-1312`; rate sharing two processes 60 reads then both 429 `1325-1333`; failed cleanup quota accepted 200 `pg.py:7503`, storage quota `(1,16777216)` `7508`, rate reset keeps quota `7513-7518`, failing cleanup import_invalid `7523-7525`, cleanup incomplete/quota retained `7533-7534`, quota released `7544`. |
### OPS-015 statement and findings

Booking cases A07-01 to A07-14 include FAILs at A07-01, A07-06, A07-07 and A07-09;
tampering/staleness cases A07-15 to A07-18 include FAILs at A07-16 and A07-18;
races-and-faults cases A07-20 to A07-25 and A07-35 include FAILs at A07-20
(distinct-operation race), A07-21, A07-25 and A07-35; compatibility and restore cases
A07-32/A07-34 include FAIL at A07-34. A07-08 is NOT RUN solely because its
`same_hash_unequal_preimage` branch requires a genuine SHA-256 collision; owner
decision (2026-12-21, orchestrator session, translated from Traditional Chinese):
"(a) Record it as NOT RUN (the input cannot be produced) (Recommended)" is the
single owner-approved exception to Decisions needed item 1(a), and OPS-015's
blocking status is unchanged in substance because booking already has FAILs. The
booking FAILs (A07-01, A07-06, A07-07, A07-09), the races-and-faults FAILs
(A07-21, A07-25 and A07-35, plus A07-20) block OPS-015. There is no isolation-group
FAIL (A07-19, A07-27 and A07-33 PASS), but the A07-26 containment row is NOT RUN
because native Linux `arm64` has no runner (IMP-127) and the worst-branch rule
applies (native Linux `amd64` passed in CI on `0b001eb`, and Docker Desktop Apple
Silicon passed), so isolation is not fully proven for OPS-015 under the r7
`acceptance.md` mandatory-groups rule.
Findings are filed as IMP-133 (r7 combined catalog/plugin identity specification
conflict, resolved by the approved supplement at
`docs/specs/imp-007-r7-catalog-identity/README.md`; A07-01 stays FAIL only because of
its native upload branch under IMP-125 and IMP-007Z), IMP-131 (overlap scopes; spec-level
overlap tension recorded for planning ticket IMP-134), IMP-125 (native upload,
IMP-007Z), IMP-126 (restore finalize, IMP-109), IMP-128 (mirror, IMP-007Y), IMP-129
(competing streams; fixed by IMP-007X so unresolved streams no longer fail while
mirror still does), IMP-130 (disabled source code with possible
protocol-appendix:11 precedence tension), IMP-132 (new confirm operation on a
committed preview, including A07-20 distinct-operation race, with recorded
protocol-appendix:13 duplicate-facts interpretation tension), IMP-134 (planning
ticket for the A07-07 all/category/explicit overlap rule and the A07-03/A07-04
mapping_generation contradiction with fixture-appendix.md:11/expected-first-use.json),
IMP-136 (restore barrier fault leaves the first five barriers' ready flags true;
effective grants and create_app remain denied as recorded), IMP-140 (post-load
restore refusal leaves both ready flags true for the six A07-34 branches: foreign
manifest, altered relation evidence, dangling head, dangling parent, dangling
receipt and uninitialized source; same archive-load-before-verification mechanism
as IMP-136, one combined fix could cover both; CONNECT remains false), and IMP-138
(A07-25 held raw slot blocks raw retry after pre-create/result-before-admit faults,
owner approved keeping FAIL as a deviation from Amendment 4; IMP-137 was withdrawn
after A07-03 passed under the owner pre-map setup; IMP-139 was withdrawn after
A07-19 passed under the r7 async decisions path). IMP-127 is the arm64 CI follow-up
and now lists A07-26 containment and A07-31 too.
