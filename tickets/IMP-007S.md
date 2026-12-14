---
id: IMP-007S
title: Add an operator command that activates an ingestion instance
priority: P0
status: done
type: feature
parent: IMP-007
depends_on: [IMP-007E, IMP-007F, IMP-108]
resources: [ingestion-operator]
risk: critical
size: M
agent_tier: frontier
gate: owner
gate_approval: "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q31)"
review: independent
branch: ticket/imp-007s-add-an-operator-command-that-activates-a
pr: https://github.com/gh-slee/kurafolio/pull/176
spec: docs/specs/imp-007-r7/spec.md
spec_approved: sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31
updated: 2026-12-09
---

# IMP-007S: Add an operator command that activates an ingestion instance

## Goal

An instance migrated to the ingestion schema stays not ready. Nothing outside tests installs the wrapper catalog or the runtime profile digest, writes `wl_ingestion.instance_budgets`, registers the worker in `wl_ingestion.workers` or sets `wl_ingestion.instance_state.ready`, so every import call answers `instance_not_ready`. Add one operator command, for example `operator activate-ingestion`, that does all of it in the order r7 requires and sets `ready` last, so an operator can switch a real instance on without hand-written SQL.

## Context

- Filed on 2026-11-20 from the owner's answer to the activation question that the IMP-007E plan (PR #87, its D4) and the IMP-007F plan (PR #86, its D1) both raised.
- Findings from `main` at `d902717`:
  - `operator migrate-ingestion` (`src/kurafolio/web_v2/operator.py`, `persistence/ingestion_migration.py` `migrate_ingestion`) installs the schema and grants only and leaves `wl_ingestion.instance_state.ready` false.
  - `ingestion_migration.verify_inventory(conn, *, runtime_role, gateway_role, worker_role, quarantined=False)` checks the identity and source inventories and the `0004` structure digest.
  - `ingestion_restore` disables every worker row (`UPDATE wl_ingestion.workers SET enabled=false`), so a restored instance also needs this command before it serves imports.
  - The rate and capacity limits live in SQL (`QUOTA_LIMITS` in `ingestion_schema.py`); `instance_budgets` rows hold only counters and windows. `tests/test_postgres_migration.py` seeds `instance_state`, `instance_budgets` and `workers` through the owner connection today; that seeding is the only activation code in the repository.
- r7 rules this command follows: [sql-appendix.md](../docs/specs/imp-007-r7/sql-appendix.md) ("instance_state id=1, wrapper catalog bytes<=4194304 and exact digest, runtime profile digest valid; ready=true only after explicit inventory and native-control readiness. workers peer_identity<=256, role name trusted configured identifier, epoch>=1", and "Profile integration and readiness"), and [protocol-appendix.md](../docs/specs/imp-007-r7/protocol-appendix.md) ("Native controls and restart", including credential and CA rotation).
- It depends on IMP-007E (the runtime profile serves the instance it activates) and IMP-007F (the worker and the launcher that prove native-control readiness).
- Since 2026-11-29 it also depends on IMP-108, the launcher readiness probe and its receipt, which this command verifies (Decisions needed item 2, owner's answer). IMP-109 (finalize an ingestion restore) and IMP-110 (credential and CA rotation) are the follow-ups from item 3.
- `resources` holds a new `ingestion-operator` lock for `web_v2/operator.py` and the operator part of `web_v2/__main__.py`.

### Findings from `main` at `3ab27ab` (planning, 2026-11-29)

IMP-007E (#115) and IMP-007F (#116) are merged and `done`. What the merged code does today:

- After `migrate_ingestion` there is no `wl_ingestion.instance_state` row at all; `migrate_ingestion` reports `ready` false because the `SELECT` finds nothing. No migration seeds `instance_state`, `instance_budgets` or `workers`.
- `wl_ingestion._transition_v1` (`ingestion_schema.py`, `TRANSITION_DDL`) rules for the three tables:
  - `instance_state`: an `INSERT` with `ready = true` is rejected; `DELETE` is rejected; while `OLD.ready` and `NEW.ready` are both true, `wrapper_catalog_bytes`, `wrapper_catalog_digest` and `runtime_profile_digest` cannot change. While `ready` is false they can.
  - `instance_budgets`: an `INSERT` must have all counters 0 and `window_start` not after the database clock; counters never go down except the rate window reset. `_quota_v1` already inserts a missing bucket row the same way (`ON CONFLICT DO NOTHING`).
  - `workers`: no `DELETE`; `credential_epoch` never decreases; `login_role` or `peer_identity` may change only together with a higher `credential_epoch`.
- Table checks (`_value_rules`): `instance_state.id = 1`; `wrapper_catalog_bytes` is 1 to 4,194,304 bytes, equals `wl_ingestion._canonical_v1` of itself, and `wrapper_catalog_digest` is its SHA-256 hex. `workers.credential_epoch >= 1` and `length(peer_identity)` is 1 to 256. `instance_budgets.bucket` is one of `read`, `control`, `raw`, `storage`.
- `create_v1` picks, for each member, exactly one wrapper-catalog entry with the member's `installation_id` and `format_version`; zero or two matches answer `source_unavailable`. The worker and the launcher check the same `profile_digest` and `image_digest` against their own `profiles_file`, read by `ingestion.worker_config.read_profiles_file` (a JSON array of 1 to 64 full `WrapperProfile` objects, file at most 64 KiB; `codec.validate` rechecks each `profile_digest`).
- Nothing reads `runtime_profile_digest` or `workers.peer_identity` except the checks and the trigger above.
- `_guard_user_v1` and `_guard_worker_v1` answer `instance_not_ready` unless `wl_pg.instance_state.ready` and `wl_ingestion.instance_state.ready` are both true; the worker guard also requires `alembic_version` to be exactly `0004_ingestion`, `workers.login_role = session_user`, `enabled` and a `credential_epoch` matching `^[1-9][0-9]{0,17}$`.
- `ingestion_migration.verify_inventory` accepts only `alembic_version = ['0004_ingestion']`. No `0005` or `0006` migration is on `main`.
- `restore_ingestion` leaves a quarantined instance: `wl_pg.instance_state.ready` false, every worker disabled, no grants (`verify_grants(quarantined=True)` expects none) and the restored structure digest `EXPECTED_RESTORED_STRUCTURE_SHA256`. `verify_inventory(..., quarantined=False)` therefore refuses a restored instance, and there is no ingestion finalize-restore command that puts the grants back. This command may not add grants (Requirements).
- The launcher's only readiness surface is `python -m kurafolio.ingestion.launcher check --config <file>`. It creates a container from each pinned image, never starts it, prints its HostConfig as one JSON line per image and compares nothing. `docs/web-v2-import-worker.md` says those rows are configuration-only and are not counted as verified. The runtime probes exist only in the opt-in `tests/test_ingestion_containment.py`. The launcher's mTLS server accepts only the worker peer and has no readiness route. So no merged interface proves native-control readiness as r7 asks ("native denial/resource/descendant probes actually executed"; "Docker installed is insufficient"). Decisions needed item 2.

### Findings from `main` at `f226563` (plan amendment, 2026-12-08)

The builder stopped before claiming on the old Before you claim step 3, because `0005_invite_status` (APP-011I, #129) and `0006_user_preferences` (APP-011E, #134) are now on `main`. IMP-108 (#159) is merged and `done`. What the merged code does today:

- The migration chain is `0004_ingestion` → `0005_invite_status` → `0006_user_preferences` (`migrations/versions/0005_invite_status.py`, `0006_user_preferences.py`). Each step has its own operator command (`operator migrate-invite-status`, `operator migrate-preferences`), which takes the same flags as `migrate-ingestion`, requires the predecessor's inventory to pass, upgrades one revision and re-runs the grant matrix.
- The `ingestion` runtime profile now serves exactly one revision, `0006_user_preferences`. `persistence.context.Database(config, schema_mode='ingestion').revision` is `'0006_user_preferences'`. `web_v2.auth` readiness on the `ingestion` profile runs `preferences_migration.verify_runtime_inventory`, which refuses any other recorded revision with `schema_unsupported`, and `IdentityStore.status` refuses an `identity_status_v1` answer whose `schema_revision` differs from `Database.revision`. An instance at `0004_ingestion` or `0005_invite_status` therefore cannot serve the API on the `ingestion` profile, whatever its `wl_ingestion` rows say.
- Each revision has its own operator inventory with the same signature: `ingestion_migration.verify_inventory`, `invite_status_migration.verify_inventory` and `preferences_migration.verify_inventory`, each `(conn, *, runtime_role, gateway_role, worker_role, quarantined=False)`. Each first requires `alembic_version` to equal exactly its own revision (`schema_unsupported` otherwise), then checks structure, functions and grants (`migration_target_invalid` on a mismatch). Structure digests: `0004` and `0005` use `ingestion_migration.EXPECTED_STRUCTURE_SHA256` (`bfa65a66…`); `0006` uses `preferences_migration.EXPECTED_STRUCTURE_SHA256_0006` (`50972d58…`) and, for a restored instance, `EXPECTED_RESTORED_STRUCTURE_SHA256_0006` (`af2e3874…`). `ingestion_schema.REVISION` is still `'0004_ingestion'`; `invite_status_schema.REVISION` is `'0005_invite_status'` and `preferences_schema.REVISION` is `'0006_user_preferences'`.
- The worker guard follows the chain without any change here. `invite_status_schema.guard_replacements()` re-creates `wl_ingestion._guard_worker_v1` (and the other 27 revision-guarded functions) with `'0005_invite_status'` in place of `'0004_ingestion'`, and `preferences_schema.guard_replacements()` re-creates them with `'0006_user_preferences'`. On a `0006` database the installed `_guard_worker_v1` requires `alembic_version` to be exactly `0006_user_preferences`. The `'0004_ingestion'` literal in `ingestion_schema.worker_guard_ddl()` is the `0004` source text that the later migrations rewrite. This ticket therefore needs no SQL change for the worker guard, and none is planned.
- `tests/test_postgres_import_routes.py` `setUp` now runs `migrate_ingestion`, `migrate_invite_status` and `migrate_preferences`, so its instance is at `0006_user_preferences` before it seeds the three `wl_ingestion` tables by hand.
- `ingestion.runtime_profile` (IMP-108) provides `RUNTIME_PROFILE`, `runtime_profile_digest()` (`c145b9dd…`, unchanged), `CONTROLS` (18 names), `RECEIPT_MAX_AGE_SECONDS = 3600`, `RECEIPT_KEYS` and `read_receipt(path)`. `read_receipt` raises `ReceiptError` (a `ValueError`, message `invalid_receipt`) for any unreadable, non-canonical or malformed file. The receipt's `credential_epoch` is a decimal string matching `0|[1-9][0-9]{0,18}`, and `ok` must equal "every control `verified`".
- Which revisions activation accepts is Decisions needed item 6.

### Findings from `main` at `fd4261f` (lock order, 2026-12-08)

The builder (`opencode/gpt-6.2-sol`) claimed the ticket and stopped before writing code, on a lock-order problem in Transaction step 1 (Decisions needed item 7). The merged code confirms it:

- `source_migration._source_operator_lock(conn)` runs `_operator`, takes `pg_advisory_xact_lock(1950174004)`, then `SELECT id FROM wl_pg.instance_state WHERE id=1 FOR UPDATE` and `SELECT id FROM wl_identity.instance_auth_state WHERE id=1 FOR UPDATE`, each with `.one()`.
- `wl_pg.alembic_version` and `wl_pg.instance_state` exist from `0001_foundation` (`schema.py`, `migrations/versions/0001_foundation.py`); `wl_identity.instance_auth_state` is created by `0002_identity` (`identity_schema.TABLES`). On a valid `0001_foundation` database the old step 1 passes the `to_regclass('wl_pg.alembic_version')` check, then the lock helper fails with an undefined-table error, which the `SQLAlchemyError` mapping turns into `migration_target_invalid`. The plan expects `schema_unsupported` for any revision the profile does not serve.
- The merged migration commands already avoid this. `migrate_ingestion`, `migrate_invite_status` and `migrate_preferences` all run `_checked_roles`, then `pg_advisory_xact_lock(1950174004)`, then the `to_regclass` check, then read `wl_pg.alembic_version` and refuse an unexpected revision with `schema_unsupported`, and only then call `_source_operator_lock`. Every merged path that writes `wl_pg.alembic_version` (`migration.migrate`, `migrate_identity`, `migrate_sources`, the three ingestion-chain commands and `restore_ingestion`) takes the same advisory lock first, so a revision read while holding it cannot change before the transaction ends. Each revision's `verify_inventory` also re-reads `alembic_version` itself.
- The planner checked the rest of the Transaction for the same class of problem, an object read or locked before the revision check proves it exists. None was found. After the revision equals `0006_user_preferences`, every object later steps use exists: the `wl_identity` tables in the state query, `wl_sources.installations`, the three `wl_ingestion` tables and `wl_identity._clock_timestamp_v1()`. At `0002_identity` through `0005_invite_status`, `_source_operator_lock` succeeds and the revision check refuses with `schema_unsupported` in either order. Concurrent SQL calls cannot deadlock with activation either. The user guard (`ingestion_schema`, the rewritten identity `GUARD`) locks `wl_pg.instance_state` `FOR SHARE`, then `wl_ingestion.instance_state` `FOR SHARE`, then `wl_identity.instance_auth_state` `FOR UPDATE`; the worker guard locks `wl_pg.instance_state`, `wl_ingestion.instance_state` and `wl_ingestion.workers` `FOR SHARE`. Activation locks `wl_pg.instance_state` `FOR UPDATE`, then `instance_auth_state`, `wl_ingestion.instance_state`, `instance_budgets` and `workers`. The middle order differs from the user guard's, but every path takes `wl_pg.instance_state` first, and activation's `FOR UPDATE` conflicts with `FOR SHARE`, so a guard call waits on that first row (up to its `lock_timeout`) before it holds anything activation needs.

## Requirements

- Frozen r7 contract bundle, the contract approved as "IMP-007 spec r7": [docs/specs/imp-007-r7/](../docs/specs/imp-007-r7/README.md) (index sha256:75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7; the index lists the SHA-256 of each file), notably [spec.md](../docs/specs/imp-007-r7/spec.md), [sql-appendix.md](../docs/specs/imp-007-r7/sql-appendix.md), [sql-inventory.json](../docs/specs/imp-007-r7/sql-inventory.json), [contract-appendix.md](../docs/specs/imp-007-r7/contract-appendix.md) and [acceptance.md](../docs/specs/imp-007-r7/acceptance.md).
- Real-PostgreSQL tests need the explicit isolated environment; a skipped test is not acceptance.
- One operator command, run with the operator (owner) role after `operator migrate-ingestion`, does these steps in this order:
  1. Reads the instance's recorded schema revision and refuses an unmigrated database or a revision that the `ingestion` runtime profile does not serve. That revision is `0004_ingestion`, then `0005_invite_status` (APP-011I) and `0006_user_preferences` (APP-011E) as those tickets plan the chain `0004` → `0005` → `0006`. It runs that revision's inventory check and refuses on any mismatch, before it writes anything.
  2. Installs the wrapper catalog bytes, their exact digest and the runtime profile digest in `wl_ingestion.instance_state`, within the r7 bounds (catalog at most 4,194,304 bytes).
  3. Writes the `wl_ingestion.instance_budgets` rows for the `read`, `control`, `raw` and `storage` buckets.
  4. Inserts or enables the one worker row in `wl_ingestion.workers`, with the trusted configured role name, a peer identity of at most 256 characters and `credential_epoch` of at least 1.
  5. Sets `wl_ingestion.instance_state.ready` to true last, only after the inventory check and native-control readiness have passed.
- A run that fails at any step leaves `ready` false.
- The command adds no table, column, function or grant, and changes no SQL. There is no startup DDL: the API and the worker never activate an instance themselves.
- No catalog bytes, key, certificate, password or connection string reaches the command's output or a log line.
- Not in scope: the runtime profile (IMP-007E) and the worker and launcher (IMP-007F).

## Acceptance criteria

- [ ] AC-IMP-007S-01: On a synthetic instance migrated to the revision the `ingestion` runtime profile serves, the command leaves the wrapper catalog with its digest, the runtime profile digest, the four budget rows, one enabled worker row and `ready = true`, and an import route then answers with a code other than `instance_not_ready`.
- [ ] AC-IMP-007S-02: `ready` is written last; a test that makes each earlier step or check fail finds `ready` still false.
- [ ] AC-IMP-007S-03: The command refuses an unmigrated database, one whose recorded revision the `ingestion` runtime profile does not serve, and one whose inventory does not match its recorded revision, and writes nothing to any of them.
- [ ] AC-IMP-007S-04: The command changes no SQL object; the inventory checked by `tests/test_postgres_migration.py` is unchanged.
- [ ] AC-IMP-007S-05: No catalog bytes, key, certificate or password appears in the command's output or in any log record of the test run.
- [ ] AC-IMP-007S-06: Opt-in real-PostgreSQL tests cover AC-01 to AC-03.
- [ ] AC-IMP-007S-07: The operator documentation describes the command, its inputs and the order of its steps.

## Build plan

- Based on: `main` at `3ab27ab` (IMP-007E #115 and IMP-007F #116 merged), amended on 2026-11-29 for the owner's answers to Decisions needed items 1, 2, 3 and 5 (option (a) each), and amended again on 2026-12-08 from `main` at `f226563` after `0005_invite_status`, `0006_user_preferences` and IMP-108 merged (Context, "Findings from `main` at `f226563`").
- Tier: `frontier`, `risk: critical`, `review: independent`. The reviewer model's fresh-context QA and Architect review run before the owner's review.
- Decisions needed item 6 is resolved with option (a) (owner, 2026-12-08): activation accepts only the revision the `ingestion` runtime profile serves, which is `0006_user_preferences` on `f226563`.
- Amended on 2026-12-08 from `main` at `fd4261f` for the lock-order problem the builder found (Context, "Findings from `main` at `fd4261f`"). Decisions needed item 7 is resolved with option (a) (owner, 2026-12-08): Transaction step 1 checks the recorded revision under the advisory lock and before `_source_operator_lock`, the order the merged migration commands use. The AC-03 test rows, the negative cases and Stop and ask are written for it.

### Before you claim

1. `python3 scripts/tickets.py spec IMP-007S` reports MATCHES at sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31.
2. Decisions needed item 6 is resolved on `main` with option (a), and item 7 is resolved on `main` with the option Transaction step 1 is written for. A builder already holding the claim checks this before resuming.
3. IMP-108 is `done` on `main`, and `src/kurafolio/ingestion/runtime_profile.py` still provides `RUNTIME_PROFILE`, `runtime_profile_digest()`, `CONTROLS`, `RECEIPT_MAX_AGE_SECONDS`, `RECEIPT_KEYS` and `read_receipt(path)` as Context ("Findings from `main` at `f226563`") describes, with the receipt keys listed under Inputs step 6. `PYTHONPATH=src python3 -c "from kurafolio.ingestion import runtime_profile as r; print(r.runtime_profile_digest())"` prints `c145b9dd96ceb96f8fcdcc9ead48b7a08941e0bdca6267f302f2a263650e6bfb`. If any name, key or meaning differs, stop and ask the planner to amend this plan.
4. The served revision is still `0006_user_preferences`: `ls src/kurafolio/persistence/migrations/versions/` ends at `0006_user_preferences.py`, `preferences_schema.REVISION == '0006_user_preferences'`, and the `revisions` mapping in `persistence.context.Database.__init__` maps `'ingestion'` to `'0006_user_preferences'`. If a later revision has merged (IMP-007T plans one) or the mapping changed, stop and ask: Requirements step 1 names the chain only up to `0006`, and a later served revision needs changed gated text and a new Gate A.
5. `git log f226563..origin/main -- src/kurafolio/web_v2/operator.py src/kurafolio/web_v2/__main__.py src/kurafolio/web_v2/auth.py src/kurafolio/persistence/context.py src/kurafolio/persistence/ingestion_migration.py src/kurafolio/persistence/invite_status_migration.py src/kurafolio/persistence/preferences_migration.py src/kurafolio/persistence/ingestion_restore.py src/kurafolio/persistence/source_migration.py src/kurafolio/ingestion/runtime_profile.py src/kurafolio/ingestion/launcher.py src/kurafolio/ingestion/launcher_engine.py src/kurafolio/ingestion/worker_config.py src/kurafolio/ingestion/codec.py tests/test_postgres_import_routes.py`. If a function named under Interfaces changed, stop and ask.
6. `claim` takes the `ingestion-operator` lock. If a live claim holds it, stop.

### Files

- `src/kurafolio/ingestion/activation_inputs.py` (new, no database access): builds and checks every input before a connection opens. It holds `wrapper_catalog(profiles)`, `worker_peer_identity(instance_id)`, `check_worker(worker_id, credential_epoch)` and `check_receipt(receipt, *, instance_id, credential_epoch, image_digests)`. It imports `runtime_profile_digest`, `CONTROLS`, `RECEIPT_MAX_AGE_SECONDS` and `read_receipt` from IMP-108's `ingestion/runtime_profile.py` and defines none of them again.
- `src/kurafolio/persistence/ingestion_activation.py` (new): `activate_ingestion(...)`, the single transaction below.
- `src/kurafolio/web_v2/operator.py`: an `activate-ingestion` branch in `execute_command`, next to `migrate-ingestion`.
- `src/kurafolio/web_v2/__main__.py`: the subcommand, its arguments and one new refusal code in `permitted`.
- `tests/test_ingestion_activation.py` (new, not gated): pure input and CLI cases.
- `tests/test_postgres_ingestion_activation.py` (new, gated by `KURAFOLIO_INGESTION_TEST=1`): AC-01 to AC-05 on real PostgreSQL.
- `.github/workflows/ci.yml`: in `postgres-ingestion`, a step running the new PostgreSQL file with `--expect-skipped 0`; in the job that runs `discover -s tests -p 'test_postgres_*.py'` without the ingestion environment, raise `--expect-skipped` (188 on `f226563`) by the number of new gated test methods.
- `docs/web-v2-import-worker.md`: a new "Activate an instance" section (AC-07) and the "Until it lands" bullet replaced. `docs/web-v2-imports.md` (lines near "until IMP-007S activates the instance" and the closing "instance activation (IMP-007S)" list) and `docs/capability-status.md` (the "instance activation (IMP-007S)" entry): say the command exists and what it still does not do.
- `tickets/IMP-007S.md`: status, Handoff, Log.

### Command

```bash
python -m kurafolio.web_v2 operator activate-ingestion \
  --secret-file <owner conninfo file> \
  --runtime-role <runtime login> --identity-role <gateway login> --worker-role <worker login> \
  --key-file <instance key file> \
  --wrapper-profiles-file <the profiles file the worker and launcher read> \
  --instance-id <instance UUID from the worker and launcher configuration> \
  --worker-id <worker UUID from the worker configuration> \
  --credential-epoch <the worker and launcher credential_epoch> \
  --native-readiness-file <receipt from launcher readiness, IMP-108>
```

In `__main__.parser()` add `'activate-ingestion'` to the `operator` list. It takes `--runtime-role`, `--identity-role` and `--key-file` (the `migrate-*` group), `--worker-role` (the `migrate-ingestion` group), and its own required `--wrapper-profiles-file` (Path), `--instance-id`, `--worker-id`, `--credential-epoch` and `--native-readiness-file` (Path). It takes no `--source-catalog-file`. Add `native_readiness_failed` to `permitted` in `main`.

In `operator.execute_command`, open the database as `Database(PostgresConfig.from_secret_file(args.secret_file), schema_mode='ingestion')`, so that `database.revision` is the revision the `ingestion` runtime profile serves, and close it in a `finally` as the `migrate-*` branch does.

Success prints one JSON line with exactly these keys: `{"ready": true, "schema_revision": "0006_user_preferences", "wrapper_catalog_digest": <hex>, "runtime_profile_digest": <hex>, "profiles": <int>, "budget_buckets": 4, "worker_enabled": true, "changed": <bool>}`. Refusal prints `{"error": <code>}` to stderr and exits 2, through the existing handler. Nothing prints role names, the database name, the worker UUID, paths, catalog bytes or key material.

### Inputs (`activation_inputs.py`, before any database connection)

1. Wrapper catalog (item 1 (a)). `profiles = worker_config.read_profiles_file(path)`. Refuse `invalid_config` if two profiles share a `profile_digest`, or if two profiles share an `(installation_id, format_version)` pair (`create_v1` would then answer `source_unavailable` for that pair). Sort by `(installation_id, profile_digest)`. `catalog_bytes = codec.encode(profiles)`, `catalog_digest = codec.sha256(catalog_bytes)`. Assert `len(catalog_bytes) <= 4194304`; the 64 KiB file cap means this always holds.
2. Runtime profile digest (item 1 (a)): `runtime_profile.runtime_profile_digest()` from IMP-108. Its preimage, fixed in IMP-108's Requirements, is built from the launcher constants:
   `{"version": 1, "profile": list(launcher_engine.PROFILE), "environment": list(launcher_engine.ENVIRONMENT), "entry": list(launcher_engine.ENTRY), "limits": {"setup_seconds": SETUP_TIMEOUT, "execution_seconds": EXECUTION_LIMIT, "reap_seconds": REAP_TIMEOUT, "join_seconds": JOIN_TIMEOUT, "remove_seconds": REMOVE_TIMEOUT}}`, hashed with `codec.digest`.
   Nothing in SQL reads it. The docs say it records which child runtime profile the launcher probed.
3. Worker peer identity (item 5 (a)): `worker_peer_identity(instance_id) = 'urn:wealth-ledger:instance:' + instance_id + ':peer:worker'`, the URI SAN `PeerTLS.verify_peer` requires of the worker. `instance_id` passes `codec.validate(..., 'UUID')`.
4. Worker: `worker_id` passes `codec.validate(..., 'UUID')` and is not the nil UUID; `credential_epoch` matches `^[1-9][0-9]{0,17}$`, the worker guard's pattern, so `0` is refused even though `worker_config` accepts it. Either failure is `invalid_input`.
5. Key: `private_bytes(key_file, 32)`, length 32, then `hashlib.sha256(key).hexdigest()`, exactly as `migrate-ingestion` does.
6. Native readiness (item 2 (a)): `receipt = runtime_profile.read_receipt(path)` (IMP-108; it rejects a file that is not a closed, canonical receipt). The receipt keys, per IMP-108's draft, are `version` (1), `instance_id`, `credential_epoch`, `runtime_profile_digest`, `image_digests` (sorted hex), `engine` (`version`, `os`, `architecture`), `controls` (one entry per name in `CONTROLS`, each `verified` or `failed`), `checked_at` (an `Instant`) and `ok`. `check_receipt` then requires:
   - `ok` is true and every name in `CONTROLS` is `verified`;
   - `instance_id` equals `--instance-id`;
   - `credential_epoch` equals `--credential-epoch`;
   - `runtime_profile_digest` equals `runtime_profile_digest()`;
   - `image_digests` includes every `image_digest` in the catalog.

   A failed read (`ReceiptError` from `read_receipt`) or any mismatch is `native_readiness_failed`. The age check needs the database clock, so it runs in Transaction step 5.

### Transaction (`persistence/ingestion_activation.py`)

`activate_ingestion(database, *, runtime_role, gateway_role, worker_role, key_digest, catalog_bytes, catalog_digest, runtime_digest, installation_ids, worker_id, peer_identity, credential_epoch, readiness, fault=None) -> dict`

Everything runs in one `with database.engine.begin() as conn:`. A refusal or exception rolls all of it back, so a failed run leaves the instance as it was. On a fresh instance that means no `instance_state` row and `ready` not true. `SQLAlchemyError` becomes `PersistenceError('migration_target_invalid')`, as in `migrate_ingestion`. Call `fault(name)` after each named point, if given.

Module constant (Decisions needed item 6 (a)): `INVENTORIES = {preferences_schema.REVISION: preferences_migration.verify_inventory}`. It maps each revision activation accepts to that revision's operator inventory check. Under option (a) it has exactly one entry. Do not add `ingestion_migration.verify_inventory` or `invite_status_migration.verify_inventory` to it.

0. Before the transaction opens: `database.schema_mode` must be `'ingestion'`, otherwise `invalid_config` (a wiring error). `served = database.revision`. If `served not in INVENTORIES`, refuse `schema_unsupported`; this is how a future served revision that nobody has mapped fails safely.
1. Revision and inventory. Before any write, in this order (Decisions needed item 7, option (a); the same order `migrate_ingestion`, `migrate_invite_status` and `migrate_preferences` use):
   - `owner, _ = _checked_roles(conn, (runtime_role, gateway_role, worker_role))`.
   - `execute(conn, 'SELECT pg_catalog.pg_advisory_xact_lock(1950174004)')`. This lock needs no table, and every merged path that writes `wl_pg.alembic_version` takes it first, so the revision read next cannot change before commit.
   - If `wl_pg.alembic_version` is missing (`SELECT pg_catalog.to_regclass('wl_pg.alembic_version') IS NOT NULL`), refuse `schema_unsupported`.
   - The recorded revisions (`SELECT version_num FROM wl_pg.alembic_version`) must equal `[served]`; otherwise `schema_unsupported`. On `fd4261f` this refuses a database at `0001_foundation`, `0002_identity`, `0003_source_lifecycle`, `0004_ingestion` or `0005_invite_status`, and any unknown value.
   - Only then `_source_operator_lock(conn)`: it takes the same advisory lock again (a transaction-level advisory lock is re-entrant) and then `wl_pg.instance_state` and `wl_identity.instance_auth_state` `FOR UPDATE`, in the declared lock order. Do not add a separate revision re-read after it: the advisory lock already holds the revision fixed, and the inventory below re-reads `alembic_version` and refuses `schema_unsupported` on its own. On a database whose `alembic_version` claims `0006_user_preferences` but which lacks `wl_identity.instance_auth_state`, this lock fails with an undefined-table error, which the `SQLAlchemyError` mapping turns into `migration_target_invalid`: a recorded revision that its catalog does not match.
   - `INVENTORIES[served](conn, runtime_role=..., gateway_role=..., worker_role=...)`, with `quarantined=False`, raises `migration_target_invalid` on any structure, function or grant mismatch. That covers a restored, quarantined instance and a database whose `alembic_version` names a revision its catalog does not have.
   - Run the `migrate_ingestion` state query (`key_digest`, `wl_pg.instance_state.ready`, `bootstrap_closed AND admin user`). Not ready or not initialized is `restore_required`. A key digest that differs (`hmac.compare_digest`) is `invalid_config`.
   - Every catalog `installation_id` must exist in `wl_sources.installations`; otherwise `invalid_config`.
   - Then `fault('after_inventory')`.
2. Catalog and digests: `SELECT * FROM wl_ingestion.instance_state WHERE id=1 FOR UPDATE`.
   - No row: `INSERT ... VALUES(1, :bytes, :digest, :runtime, false)`.
   - Row with `ready = false`: `UPDATE` the three columns when any differs.
   - Row with `ready = true`: if any of the three differs, refuse `invalid_config` (item 3). Identical values write nothing.
   - Then `fault('after_catalog')`.
3. Budgets: for each of `read`, `control`, `raw`, `storage`, run `INSERT INTO wl_ingestion.instance_budgets(bucket,window_start,used_count,reserved_bytes,lease_count,outstanding_sets) VALUES(:bucket, pg_catalog.clock_timestamp(), 0, 0, 0, 0) ON CONFLICT (bucket) DO NOTHING`. Use the database clock, never a Python timestamp. Never update an existing row: its counters are live accounting. Then check that exactly those four buckets exist, then `fault('after_budgets')`.
4. Worker: `SELECT * FROM wl_ingestion.workers ORDER BY id FOR UPDATE`.
   - An enabled row with another `id`: refuse `invalid_config` (one worker).
   - A row with this `id` and the same `login_role`, `peer_identity` and `credential_epoch`: `UPDATE ... SET enabled=true WHERE id=:id AND NOT enabled`.
   - A row with this `id` and any different value: refuse `invalid_config`; rotation is not this command (item 3).
   - No row: `INSERT ... VALUES(:id, :worker_role, :peer, true, :epoch)`. `login_role` is the same `--worker-role` that `verify_inventory` just checked, because the worker guard compares it with `session_user`.
   - Then `fault('after_worker')`.
5. Native readiness (item 2 (a)): `n = SELECT wl_identity._clock_timestamp_v1()`. `checked_at` must be no more than `RECEIPT_MAX_AGE_SECONDS` before `n` (IMP-108 Decisions needed item 1) and no more than 60 s after it; otherwise `native_readiness_failed`. Then `fault('before_ready')`.
6. Ready last: `UPDATE wl_ingestion.instance_state SET ready=true WHERE id=1 AND NOT ready`. Re-read the row and check `ready`, the three values and `sha256(bytes) == digest`. `changed` is true when any statement in steps 2 to 6 wrote a row. Then `fault('before_commit')`.

The function returns the success keys listed under Command; `execute_command` adds nothing.

### Interfaces (merged code)

- `ingestion_migration._checked_roles(conn, roles, *, owner=None) -> (owner, quoted_roles)`; `ingestion_migration._structure_digest(conn, runtime_role, restored=False)`.
- `preferences_migration.verify_inventory(conn, *, runtime_role, gateway_role, worker_role, quarantined=False)`; `preferences_migration.EXPECTED_STRUCTURE_SHA256_0006 == '50972d584b42d49ea08acdc3b8f05b5979280fe12bcf690fb5760e99b4f1e5ee'`. The `0004` and `0005` inventories (`ingestion_migration.verify_inventory`, `invite_status_migration.verify_inventory`) have the same signature and are not called under item 6 (a).
- `preferences_schema.REVISION == '0006_user_preferences'`; `invite_status_schema.REVISION == '0005_invite_status'`; `ingestion_schema.REVISION == '0004_ingestion'` (the first revision of the chain, not the served one: do not use it in activation).
- `source_migration._source_operator_lock(conn)`; `persistence.context.execute(conn, sql, **params)`; `persistence.context.Database(config, *, schema_mode)`, with `.schema_mode` and `.revision` (`'0006_user_preferences'` for `schema_mode='ingestion'`) and `.close()`; `PostgresConfig.from_secret_file(path)`; `persistence.errors.PersistenceError(code)`.
- `ingestion_migration.migrate_ingestion`, `invite_status_migration.migrate_invite_status` and `preferences_migration.migrate_preferences`, each `(database, runtime_role, gateway_role, worker_role, key_digest, catalog, *, fault=None)`: the tests use them to build instances at each revision.
- `ingestion.worker_config.read_profiles_file(path) -> list[dict]` (raises `ConfigError`; map it to `invalid_config`).
- `ingestion.codec.encode(value) -> bytes`, `codec.sha256(bytes) -> str`, `codec.digest(value) -> str`, `codec.validate(value, schema)`.
- `ingestion.launcher_engine.PROFILE`, `ENVIRONMENT`, `ENTRY`, `SETUP_TIMEOUT`, `EXECUTION_LIMIT`, `REAP_TIMEOUT`, `JOIN_TIMEOUT`, `REMOVE_TIMEOUT`.
- `web_v2.config.private_bytes(path, maximum)`.
- From IMP-108 (merged in #159; Before you claim, step 3): `ingestion.runtime_profile.RUNTIME_PROFILE`, `runtime_profile_digest() -> str`, `CONTROLS: tuple[str, ...]` (18 names), `RECEIPT_MAX_AGE_SECONDS == 3600`, `RECEIPT_KEYS`, `read_receipt(path) -> dict` (raises `ReceiptError`).

### Expected values (computed on `3ab27ab`, rechecked on `f226563`, independent of the new code)

- Runtime profile digest: `c145b9dd96ceb96f8fcdcc9ead48b7a08941e0bdca6267f302f2a263650e6bfb`. The unit test writes the preimage as literals (the `PROFILE`, `ENVIRONMENT` and `ENTRY` strings and the limits 30, 10, 5, 2, 5) and hashes `json.dumps(value, sort_keys=True, separators=(',', ':'), ensure_ascii=False).encode()` with `hashlib`. A second assertion compares `runtime_profile_digest()` with it. If the launcher constants change before the build, stop and ask; do not update the literal to match.
- AC-01 profile, for the installation that `tests/test_postgres_import_routes.py` builds (`synthetic.qa`, installation `6f815567d19733df633930eb3859ed4d196a6c7752ae0962bc6ee44368a1e6af`): `{"version": 1, "installation_id": <that>, "image_digest": "b"*64, "wrapper_sha256": "3"*64, "distribution": "synthetic-import-tests", "entry_point": "kurafolio.source_builtin:registrations", "projection": "parser2-minimal-v1", "format_versions": ["synthetic-csv-v1"], "identity_policy": "snapshot_semantic"}`. Its `profile_digest` is `e061d39572c0e375371e91935a07635d5e9039463a82f0fe573ae04136d5884e`. The one-profile catalog is 556 bytes with SHA-256 `ad918b8dbf501bca55d10a195f4b05a1565930e12b6a0aea194b0103ab59a878`.
- `worker_peer_identity('70000000-0000-4000-8000-0000000000aa')` is `urn:wealth-ledger:instance:70000000-0000-4000-8000-0000000000aa:peer:worker` (75 characters).
- After activation: four `instance_budgets` rows (`control`, `raw`, `read`, `storage`), every counter 0; one `workers` row `(worker_id, 'synthetic_ingestion_worker', <peer>, true, 1)`.
- Served revision and inventory: `schema_revision` in the success output is `0006_user_preferences`; `wl_pg.alembic_version` holds exactly that one row before and after the command; the `0006` structure digest is `50972d584b42d49ea08acdc3b8f05b5979280fe12bcf690fb5760e99b4f1e5ee`. The 556-byte catalog, `ad918b8d…`, `e061d395…` and `c145b9dd…` were recomputed on `f226563` and are unchanged.

### Tests

`tests/test_postgres_ingestion_activation.py` copies the provisioning of `tests/test_postgres_import_routes.py` (`setUpClass`, and `setUp` up to and including `migrate_ingestion`, `migrate_invite_status`, `migrate_preferences` and the source installation and catalog rows), so a "fresh migrated instance" below is at `0006_user_preferences`. Split the migration calls into a helper that stops after a given revision, so the AC-03 cases can build instances at `0004_ingestion` and `0005_invite_status` the same way. It does not copy the hand-written `instance_state`, `workers` or `instance_budgets` inserts. It runs the command through `kurafolio.web_v2.__main__.main([...])`, with private files under the test's temporary directory: `migration.conninfo` as `--secret-file`, `identity.key` as `--key-file`, the AC-01 profile file and a synthetic receipt built with the keys in Inputs step 6, every `CONTROLS` name `verified`, `checked_at` taken from the database clock, encoded with `codec.encode` and written with mode 0600 so that `read_receipt` accepts it. Name the AC ID in each test method name.

In every negative case, every input except the one under test stays consistent with the others, so the refusal comes from the step the case targets. This matters most for the readiness evidence: it binds the instance ID, the epoch, the runtime profile digest and the catalog's image digests. A case that changes the epoch or the catalog therefore gets a readiness file written for that epoch or catalog, and a changed profile names an installation that exists in `wl_sources.installations`. Assert the refusal code each time, not only the exit status.

Create the FastAPI app and sign in before the command runs, and keep using the same client afterwards. `test_ac_02_inactive_readiness_and_outstanding_set_quota` shows that a live app follows changes to `instance_state.ready`. If the app cannot start or sign in on the unactivated instance, create it after activation, take the control reading by setting `ready` false through the owner connection as that test does, and say so in the PR.

| AC | Case | Expected |
|---|---|---|
| 01 | Before the command, enable the source capability and connection as the routes test does, then `POST /api/v2/import-sets` | `503`, `instance_not_ready` (control) |
| 01 | Run the command, then the same `POST` | exit 0; stdout keys exactly as listed under Command, `changed` true, digests as under Expected values; the `instance_state` row holds the 556 catalog bytes, `ad918b8d…`, `c145b9dd…` and `ready` true; the four budget rows; one enabled worker row; the `POST` answers `201` |
| 01 | Run the command a second time with the same inputs | exit 0, `changed` false; all three tables row-for-row equal to the first run |
| 02 | One run each with a `fault` that raises at `after_inventory`, `after_catalog`, `after_budgets`, `after_worker` and `before_ready`, calling `activate_ingestion` directly | exception; afterwards no `instance_state` row, no `workers` row, no `instance_budgets` row |
| 02 | `fault('before_ready')` that reads the three tables through the same connection, then raises | inside: `ready` is false while the catalog row, the four budget rows and the enabled worker row are present; after rollback: nothing is left |
| 02 | `fault('before_commit')` that reads `instance_state` through the same connection, then raises | inside: `ready` is true; after rollback: no `instance_state` row. With the row above, this shows `ready` is the last write |
| 02 | Failing checks on a fresh migrated instance, one run each: readiness with another `instance_id`; another `credential_epoch`; a `runtime_profile_digest` of `"0"*64`; image digests without `"b"*64`; one control `failed`; `ok` false; a receipt with an extra key; `checked_at` older than the limit; profile for an installation not in `wl_sources.installations`; two profiles with the same installation and format; `--credential-epoch 0`; `--worker-id` nil | exit 2 with `native_readiness_failed`, `invalid_config` or `invalid_input` as listed under Inputs and Transaction; no row in any of the three tables |
| 02 | On a fresh migrated instance, insert an enabled `workers` row with another UUID through the owner connection, then run | `invalid_config`; no `instance_state` row and no budget row; the inserted worker row unchanged |
| 02 | After a successful run (ready), run again with a different profile file (same installation, another `format_versions`, with a readiness file for that catalog); then with `--credential-epoch 2` and a readiness file for epoch 2 | `invalid_config` each, from Transaction steps 2 and 4; the row, catalog, digests and worker row are unchanged and `ready` stays true |
| 03 | Database migrated only to `0003_source_lifecycle` (`migrate_sources`, no `migrate_ingestion`) | exit 2, `schema_unsupported`; `alembic_version` still `0003_source_lifecycle`; schema `wl_ingestion` absent |
| 03 | Empty database with no `wl_pg.alembic_version` | `schema_unsupported`; no relation created |
| 03 | Database migrated only to `0001_foundation` (`migration.migrate(Database(<migration config>), runtime_role)`, default `schema_mode`) (item 7) | exit 2, `schema_unsupported`, not `migration_target_invalid`; `alembic_version` still `0001_foundation`; schemas `wl_identity` and `wl_ingestion` absent |
| 03 | Database migrated to `0002_identity` (`migrate_identity` on the `0001` database, `schema_mode='identity'`) | `schema_unsupported`; `alembic_version` still `0002_identity`; schema `wl_ingestion` absent |
| 03 | `0001_foundation` database whose `alembic_version` the owner set to `0006_user_preferences` (item 7) | `migration_target_invalid` (the identity lock finds no `wl_identity.instance_auth_state`); `alembic_version` still the value the test set; schemas `wl_identity` and `wl_ingestion` absent |
| 03 | Database migrated through `migrate_ingestion` only (a valid `0004_ingestion` instance), then separately through `migrate_invite_status` (a valid `0005_invite_status` instance) | `schema_unsupported` each; `alembic_version` unchanged; the three tables empty |
| 03 | `0006` database whose `alembic_version` the owner set to `0007_unknown` | `schema_unsupported`; the three tables empty |
| 03 | `0004` database (migrated through `migrate_ingestion` only) whose `alembic_version` the owner set to `0006_user_preferences` | `migration_target_invalid` from the `0006` inventory; the three tables empty |
| 03 | `0006` database with one extra grant (`GRANT SELECT ON wl_ingestion.workers TO <runtime_role>`), then separately one revoked worker `EXECUTE` | `migration_target_invalid` each; the three tables empty |
| 03 | `0006` database on which the owner ran `UPDATE wl_pg.instance_state SET ready=false WHERE id=1` (the update `restore_ingestion` makes; the inventory still passes because the structure digest covers the catalog, not row data) | `restore_required`; the three tables empty |
| 04 | After the AC-01 run, in a new transaction: `preferences_migration.verify_inventory(...)` and `ingestion_migration._structure_digest(conn, runtime_role)` | inventory passes; digest equals `preferences_migration.EXPECTED_STRUCTURE_SHA256_0006` (`50972d58…`) |
| 05 | Collect stdout, stderr and every log record (a root handler at `DEBUG`) across the AC-01 and AC-02 runs | none contains the catalog bytes (raw, hex or base64), the key bytes or their hex, the password in `migration.conninfo`, the conninfo string or any input path; refusals print only `{"error": code}` |
| 06 | CI | `postgres-ingestion` runs the new file with `--expect-skipped 0` |

`tests/test_ingestion_activation.py` (no database):

| AC | Case | Expected |
|---|---|---|
| 01 | `runtime_profile_digest()` and the literal preimage | both `c145b9dd…` |
| 03 | `sorted(ingestion_activation.INVENTORIES)`, and `Database(PostgresConfig('host=localhost port=5432 dbname=synthetic user=synthetic password=synthetic sslmode=disable'), schema_mode='ingestion').revision` (as `tests/test_web_v2_imports.py` builds one; no connection opens), closed afterwards | `['0006_user_preferences']`, and the revision is that one key |
| 03 | `activate_ingestion` given a `Database` built with the default `schema_mode` | `invalid_config`, before any connection opens |
| 01 | `wrapper_catalog` on the AC-01 profile, and on the same two-profile list in both file orders | 556 bytes, `ad918b8d…`; both orders give equal bytes |
| 02 | Duplicate `profile_digest`; duplicate `(installation_id, format_version)`; a profile whose `profile_digest` is altered; a 65,537-byte file; an empty list | `invalid_config` each |
| 02 | Readiness verifier: each mismatch listed in Inputs step 6 | `native_readiness_failed` each |
| 02 | `check_worker` with epoch `0`, `01`, 19 digits, nil UUID | `invalid_input` each |
| 05 | `parser().parse_args([... 'activate-ingestion' ...])` without each required flag | argparse error; `native_readiness_failed` is in `permitted` |
| 07 | `docs/web-v2-import-worker.md` names `operator activate-ingestion`, each flag under Command and the six steps in the Transaction order | present |

### Docs (AC-07)

`docs/web-v2-import-worker.md`, new section "Activate an instance", after "Secrets and configuration":

- Prerequisites: `migrate-identity`, `migrate-sources`, `migrate-ingestion`, `migrate-invite-status` and `migrate-preferences`, so the instance is at the revision the `ingestion` profile serves (`0006_user_preferences`), identity setup closed with an administrator, the source catalog applied, the launcher and worker configured, and a fresh receipt from `launcher readiness` (IMP-108).
- The command block and a table of inputs: where each value comes from (worker or launcher configuration, profiles file, readiness evidence). Say that the profiles file must be the one both services mount.
- The six steps in order with `ready` last, the success output and the refusal codes.
- Re-running with the same inputs changes nothing. A changed catalog, worker or epoch on a ready instance is refused.
- What it does not do: credential and CA rotation (IMP-110), restore finalization (IMP-109), deactivation (item 3).

Replace the "Until it lands" bullet with a link to the section. Update the two `docs/web-v2-imports.md` lines and the `docs/capability-status.md` entry to say activation exists and what it does not cover.

### Verify

- `PYTHONPATH=src .venv/bin/python -m unittest tests.test_ingestion_activation -v`
- `KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src .venv/bin/python -m unittest tests.test_postgres_ingestion_activation -v` (no skip)
- `KURAFOLIO_INGESTION_TEST=1 PYTHONPATH=src .venv/bin/python -m unittest tests.test_postgres_migration tests.test_invite_status_postgres tests.test_preferences_postgres tests.test_postgres_import_routes tests.test_postgres_worker -v` (unchanged, no skip)
- `PYTHONPATH=src .venv/bin/python -m unittest discover -s tests -v`
- `git diff --exit-code origin/main -- src/kurafolio/persistence/ingestion_schema.py src/kurafolio/persistence/ingestion_migration.py src/kurafolio/persistence/invite_status_schema.py src/kurafolio/persistence/invite_status_migration.py src/kurafolio/persistence/preferences_schema.py src/kurafolio/persistence/preferences_migration.py src/kurafolio/persistence/context.py src/kurafolio/persistence/ingestion_restore.py src/kurafolio/persistence/migrations/ src/kurafolio/persistence/schema.py src/kurafolio/persistence/identity_schema.py src/kurafolio/persistence/source_schema.py src/kurafolio/ingestion/ docs/specs/imp-007-r7/ tests/test_postgres_migration.py tests/test_invite_status_postgres.py tests/test_preferences_postgres.py`. The new `src/kurafolio/ingestion/activation_inputs.py` is the only path under `src/kurafolio/ingestion/` that may differ; check it with `git status`.
- `scripts/check_language.py`, `scripts/check_publication.py --worktree`, `python scripts/check_pr_image.py`.

### Rollback

Revert the commit. The change adds no table, column, function, grant or migration. On an instance it already activated, the rows it wrote are the ones the routes test seeds by hand today. Reverting the code leaves that instance active, and the merged API and worker keep working with it. Deactivation is not in scope.

### Negative cases the review should check

- No write happens before the revision, inventory, identity, key and installation checks pass.
- Transaction step 1 reads and checks the recorded revision under `pg_advisory_xact_lock(1950174004)` and before `_source_operator_lock`, so a valid database at any revision before `0006_user_preferences`, including `0001_foundation`, is refused with `schema_unsupported` rather than failing on a missing identity table (item 7). No object is read or locked before the revision check proves it exists.
- Only the revision `database.revision` names for the `ingestion` profile is accepted, and its own inventory runs; `ingestion_schema.REVISION` and the `0004` or `0005` inventories are not used to accept an instance.
- `ready` is the last write, and every refusal rolls back the whole transaction.
- An existing `instance_budgets` row is never updated or reset.
- No `workers` change other than an insert or setting `enabled` to true; no epoch, role or peer change.
- A ready instance's catalog and digests are never changed.
- A restored or quarantined instance is refused with `migration_target_invalid`, not partly activated.
- No secret, path, role name or catalog byte reaches stdout, stderr or a log record.
- No SQL text is built from input values; every value is a bound parameter.

### Do not touch

`src/kurafolio/persistence/ingestion_schema.py`, `ingestion_migration.py`, `invite_status_schema.py`, `invite_status_migration.py`, `preferences_schema.py`, `preferences_migration.py`, `context.py`, `ingestion_restore.py`, `source_migration.py`, `migration.py`, `schema.py`, `identity_schema.py`, `source_schema.py`, `src/kurafolio/persistence/migrations/`, every existing file under `src/kurafolio/ingestion/` (launcher, worker, runner, codec, contracts, `runtime_profile.py`), `src/kurafolio/web_v2/auth.py`, `docs/specs/imp-007-r7/`, `compose.ingestion.yaml`, `Dockerfile*`, `tests/test_postgres_migration.py`, `tests/test_invite_status_postgres.py`, `tests/test_preferences_postgres.py`, `tests/test_postgres_import_routes.py`, `tests/test_postgres_worker.py` and the gated sections of this ticket. In particular, no change to `_guard_worker_v1` or any other revision-guarded function: the `0005` and `0006` migrations already advance its revision literal.

### Stop and ask if

- IMP-108's merged receipt or `runtime_profile` module differs from Inputs step 6 or the Interfaces list.
- The SQL check rejects `codec.encode` bytes, or `verify_inventory` fails after a successful activation on a fresh synthetic instance.
- The AC-01 `POST` still answers `instance_not_ready` after activation, or answers something other than `201` for a reason outside activation.
- Any step seems to need a grant, a SQL change, a launcher or worker change, or a write to a table other than the three named here.
- A revision after `0006_user_preferences` has merged, or `Database(..., schema_mode='ingestion').revision` is no longer `0006_user_preferences` (Before you claim, step 4).
- On a fresh `0006` instance, the installed `wl_ingestion._guard_worker_v1` does not name `'0006_user_preferences'`, or a worker call after activation answers `instance_not_ready` for a revision reason. The plan relies on the `0006` migration having advanced that literal.
- The `0006` inventory (`preferences_migration.verify_inventory`) cannot run inside the activation transaction under the `ingestion` profile's `statement_timeout=5000` and `lock_timeout=2000`.
- Decisions needed item 7 is not resolved on `main`, or is resolved with an option other than the one Transaction step 1 is written for.
- `migration.migrate` with the default `schema_mode` does not leave a `0001_foundation` database for the AC-03 row, a merged path writes `wl_pg.alembic_version` without first taking advisory lock 1950174004, or any step after the revision check fails on a missing object at `0006_user_preferences`.

## Plan

- [x] Owner answered Decisions needed items 1, 2, 3 and 5 (2026-11-29); Build plan amended.
- [x] IMP-108 done; its interface checked against this plan (2026-12-08, `main` at `f226563`).
- [x] Build plan amended for the merged `0005_invite_status` and `0006_user_preferences` revisions (2026-12-08).
- [x] Owner answered Decisions needed item 6 with option (a) (2026-12-08).
- [x] Build plan amended for the lock-order problem (Decisions needed item 7), written for the recommended option (a) (2026-12-08).
- [x] Owner answered Decisions needed item 7 with option (a) (2026-12-08).
- [x] `activation_inputs.py`: catalog, peer identity, worker checks, `check_receipt` (using IMP-108's `runtime_profile`); unit tests.
- [x] `ingestion_activation.py`: the six-step transaction with `fault` hooks.
- [x] `operator.py` and `__main__.py`: subcommand, arguments, refusal code.
- [x] `tests/test_postgres_ingestion_activation.py`: AC-01 to AC-05; CI wiring (AC-06).
- [x] Docs (AC-07).

## Decisions needed

The planner wrote options for items 1 to 3 and added item 5 on 2026-11-29 from `main` at `3ab27ab` (see "Findings" under Context). The owner answered all four the same day. The planner added item 6 on 2026-12-08 from `main` at `f226563`; the owner answered it the same day with option (a). The builder raised item 7 on 2026-12-08 after claiming; the planner wrote its options from `main` at `fd4261f`, and the owner answered it the same day with option (a).

1. **Where the wrapper catalog bytes and the runtime profile digest come from.** `create_v1` picks the member's profile from the wrapper catalog, and the worker and launcher check that same `profile_digest` and `image_digest` against their own `profiles_file`. No merged code defines the runtime profile digest's preimage, and nothing reads it except the trigger.
   **Resolved 2026-11-29: option (a).** Asked "Do you accept the planner's recommended option (a) for items 1, 2, 3 and 5?", the owner answered "Accept all (a)". The catalog is the wrapper-profiles file the worker and launcher mount; the runtime profile digest is code-owned and defined once in IMP-108's `runtime_profile` module.
   - (a) **Recommended.** The catalog is the operator's wrapper-profiles file, the same file the worker and launcher mount. It is read with `read_profiles_file`, checked for duplicate `(installation_id, format_version)` pairs, sorted and stored as `codec.encode` bytes with their SHA-256. The runtime profile digest is code-owned: `codec.digest` over the launcher's `PROFILE`, `ENVIRONMENT`, `ENTRY` and time limits (`c145b9dd…` on `3ab27ab`). Under item 2 (a) or (c) the readiness evidence must report the same digest, which ties the stored value to what was checked.
   - (b) Both come from operator input: the profiles file, plus a `--runtime-profile-digest` hex value. Simple, but the command cannot check that the digest means anything.
   - (c) Both are reported by the launcher: the receipt under item 2 (a) carries the catalog digest and the runtime profile digest. The command still needs the catalog bytes from a file, so this adds a cross-check on top of (a) and is not a separate source. Choose it together with item 2 (a) if you want the receipt to name the catalog too.
2. **How the command proves native-control readiness.** r7 asks for effective controls inspected and denial, resource and descendant probes actually run on the engine before `ready`; "Docker installed is insufficient". On `main`, `launcher check` only prints the HostConfig of a container it never starts, and the docs say that is not verification. The real probes exist only in an opt-in test. The launcher has no readiness route, and its mTLS server accepts only the worker. This ticket's Requirements put the launcher out of scope.
   **Resolved 2026-11-29: option (a).** Asked "Do you accept the planner's recommended option (a) for items 1, 2, 3 and 5?", the owner answered "Accept all (a)". IMP-108 was filed for the launcher readiness probe and receipt, and `depends_on` now lists it; the owner's answer is the confirmation that change needs.
   - (a) **Recommended.** File a new launcher ticket (frontier, `gate: owner`, resource `v2-import-worker`). It turns `launcher check` into a probe run with the production `PROFILE` and writes a content-free readiness receipt: instance ID, credential epoch, runtime profile digest, the image digests it checked, one verified result per control, engine version and architecture, and a time. This command verifies that receipt (Build plan, Inputs step 6 and Transaction step 5). IMP-007S then depends on the new ticket, which needs your confirmation in this Log, and stays unbuildable until it merges. It meets r7 as written and keeps Docker access out of the operator command.
   - (b) Run the probes inside this command, through the launcher's `DockerEngine` on the launcher host. The operator command then needs Docker control as well as the owner database login. It also contradicts "Not in scope: ... the worker and launcher (IMP-007F)" and the `resources` field, so it needs changed gated text and a new Gate A. Size grows to L.
   - (c) Accept the existing `launcher check` output as the evidence. The command checks every HostConfig value against `PROFILE` and every catalog image digest, and the docs require the containment test suite to have passed on that engine. This can be built now, but it is weaker than r7: configuration only, no probes run at activation. You would be accepting a documented gap in the frozen r7 contract, which this ticket should record.
   - Not offered: a database-only check. It contradicts Requirements step 5.
3. **Rotation, re-activation after restore, and re-runs.** A restored instance is quarantined: no grants, `wl_pg.instance_state.ready` false, workers disabled. `verify_inventory` refuses it, and no ingestion finalize-restore command exists to restore the grants. This command may not add grants.
   **Resolved 2026-11-29: option (a).** Asked "Do you accept the planner's recommended option (a) for items 1, 2, 3 and 5?", the owner answered "Accept all (a)". This command does first activation and idempotent re-runs. IMP-109 (`operator finalize-ingestion-restore`) and IMP-110 (credential and CA rotation) were filed as backlog tickets.
   - (a) **Recommended.** This command does first activation and an idempotent re-run. With the same inputs it changes nothing; it re-enables a disabled worker row only when the row's ID, role, peer and epoch are unchanged. On a ready instance it refuses a different catalog, runtime digest, worker or epoch. On an instance that is not ready it may install a new catalog. It refuses a quarantined restored instance with `migration_target_invalid`. File two follow-up tickets. First, `operator finalize-ingestion-restore`: re-grants, sets `wl_pg.instance_state.ready`, ends the quarantine, after which this command re-activates. Second, credential and CA rotation: fence leases, raise `credential_epoch`, update the launcher's allowed peer, reconcile old children and recheck readiness, as protocol-appendix.md "Native controls and restart" asks.
   - (b) Add rotation to this command (`--rotate`): set `ready` false, cancel live leases, raise the epoch and peer, recheck readiness, set `ready` true. It needs no SQL change, but it cancels leases by direct owner writes outside the SQL functions and has to coordinate with launcher and worker restarts. Size grows to L.
   - (c) Also cover restore finalization here. That needs grants, which the approved text forbids, so it needs changed gated text and a new Gate A.
4. Gate A: the owner approves the Goal, Requirements and Acceptance criteria above, or asks for changes.
   **Resolved 2026-11-21.** Asked "Gate A, tickets whose text is unchanged since filing (full text on PR #95's branch). Which do you approve exactly as written?" with this ticket listed at sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31, the owner selected "IMP-007O,IMP-007P,IMP-007U,IMP-007S" (Q31). `gate_approval` and `spec_approved` record it. Items 1 to 3 stay open for this ticket's planner.
5. **What `workers.peer_identity` holds.** Nothing reads it today; it must be 1 to 256 characters and can change only with a higher epoch.
   **Resolved 2026-11-29: option (a).** Asked "Do you accept the planner's recommended option (a) for items 1, 2, 3 and 5?", the owner answered "Accept all (a)". `peer_identity` is `urn:wealth-ledger:instance:<instance-id>:peer:worker`.
   - (a) **Recommended.** The worker's URI SAN that `PeerTLS.verify_peer` already requires: `urn:wealth-ledger:instance:<instance-id>:peer:worker`, derived from `--instance-id`.
   - (b) A free-text `--peer-identity` the operator supplies, 1 to 256 printable ASCII characters.
   - (c) The worker certificate's DNS name (the launcher's `peer_dns`).
6. **Which recorded revisions activation accepts, now that `0005_invite_status` and `0006_user_preferences` are on `main`.**
   **Resolved 2026-12-08: option (a).** Relayed by the orchestrator from the owner's conversation, the owner's answer was "owner chose option (a) — accept only served revision `0006_user_preferences`". The Build plan is written for (a) and is unchanged.
   Requirements step 1 says the command refuses "a revision that the `ingestion` runtime profile does not serve" and runs "that revision's inventory check", and names the chain `0004` → `0005` → `0006`. On `f226563` the `ingestion` profile serves exactly `0006_user_preferences`: `Database(..., schema_mode='ingestion').revision` is that value, and the API's readiness check on that profile refuses any other revision (Context, "Findings from `main` at `f226563`"). The worker guard needs no change either way, because the `0005` and `0006` migrations rewrite its revision literal. Neither option changes SQL or the gated text.
   - (a) **Recommended.** Accept only the served revision, read from `Database(..., schema_mode='ingestion').revision` (`0006_user_preferences` today), and run that revision's inventory (`preferences_migration.verify_inventory`). Refuse `0004_ingestion` and `0005_invite_status` with `schema_unsupported`; the operator runs `migrate-invite-status` and `migrate-preferences` first. An instance this command marks ready can then serve imports, which is what AC-01 tests, and AC-03's "revision the profile does not serve" has real cases (`0004`, `0005`). When a later ticket moves the served revision, activation refuses with `schema_unsupported` until someone adds that revision's inventory to `INVENTORIES`; it never accepts an unchecked revision. The Build plan is written for this option.
   - (b) Accept any revision in the chain (`0004`, `0005` or `0006`) and run the matching inventory (`ingestion_migration`, `invite_status_migration` or `preferences_migration` `verify_inventory`). An operator could activate before upgrading, and the rows would survive the later migrations, which do not touch the three `wl_ingestion` tables. But an instance at `0004` or `0005` still cannot serve imports on the `ingestion` profile, so `ready = true` there would not make imports work, and AC-03's "not served" refusal would have only made-up revisions to test. The planner would amend Transaction step 1, the Tests and the Expected values before a build.
   - Not offered: changing `_guard_worker_v1` or any SQL to accept several revisions. Requirements forbid SQL changes here, and the merged migrations already keep the guard on the current revision.
7. **Where Transaction step 1 checks the revision relative to the identity lock.** Raised by the builder (`opencode/gpt-6.2-sol`) on 2026-12-08 after claiming. The old step 1 took `_source_operator_lock` before reading the recorded revision. On a valid `0001_foundation` database `wl_pg.alembic_version` exists but `wl_identity.instance_auth_state` (created by `0002_identity`) does not, so the lock helper failed and the run ended with `migration_target_invalid` instead of the planned `schema_unsupported`. The planner confirmed this on `fd4261f` (Context, "Findings from `main` at `fd4261f`") and found no other step with the same problem. Every option below still refuses and writes nothing, so AC-03 holds; they differ in the refusal code and in how closely they follow the merged migration commands. None changes SQL or the gated text.
   **Resolved 2026-12-08: option (a).** Relayed by the orchestrator from the owner's conversation: asked "Where activation checks the recorded revision relative to the identity lock" with the options below, the owner chose option (a), "the merged migrate-command order (Recommended)". The Build plan was already written for (a); only the pending markers were removed.
   - (a) **Recommended.** Use the order the merged `migrate_ingestion`, `migrate_invite_status` and `migrate_preferences` already use: `_checked_roles`, then `pg_advisory_xact_lock(1950174004)`, then the `to_regclass('wl_pg.alembic_version')` check, then read the revision and refuse anything other than `0006_user_preferences` with `schema_unsupported`, and only then `_source_operator_lock` and the `0006` inventory. No separate recheck: every merged path that writes `alembic_version` takes the same advisory lock first, so the revision cannot change after the read, and the inventory re-reads it anyway. A `0001_foundation` or `0002_identity` database gets `schema_unsupported`. A `0001` database whose `alembic_version` was edited to say `0006` gets `migration_target_invalid` from the lock, which matches "an inventory that does not match its recorded revision".
   - (b) Read and refuse the revision with no lock held, then take `_source_operator_lock` and read the revision again under it, refusing `schema_unsupported` if it changed. Same refusal codes as (a), but it reads the revision without the advisory lock, adds a second read that (a) does not need, and departs from the pattern the three merged migration commands share.
   - (c) Keep the old order and add a `to_regclass('wl_identity.instance_auth_state')` check before `_source_operator_lock`, refusing `schema_unsupported` when it is missing. It fixes `0001_foundation` only by testing one table, so the next table a lock helper touches would need its own check.
   - Not offered: keeping the old order and accepting `migration_target_invalid` for a `0001_foundation` database. It still refuses and writes nothing, but it reports a valid older database as a damaged one, and the operator would look for corruption instead of running the missing migrations.

## Handoff

- State: Draft PR #176 is open. Independent QA and Architecture both passed with no blocking findings. The approved round 1 repairs are complete locally.
- Next step: Run publication and candidate image checks on the repair commit and post the approved review disposition on PR #176. Wait for separate approval before pushing the repair. Do not edit the PR description without approval.
- Verify: Round 1: eight focused tests and seven isolated PostgreSQL activation tests passed without skips; the catalog-size regression also passed under `python -O`. Initial build: 256 unchanged ingestion regression tests passed without skips; foundation discovery ran 272 tests with 195 expected skips and no failures. Full discovery ran 1,825 tests with 384 skips, one failure and one error: the provider-reference check fails on unchanged `ANL-113.md`, and the source-import `stale_plan` error did not reproduce standalone on base or branch. The language check flagged two unchanged lines in `ANL-012C.md`.
- Gotchas: Read the revision under the advisory lock before taking the source operator row locks. A disabled worker on a ready instance can be re-enabled with its exact registration; it cannot be swapped for another worker.
- Open questions: No blocking findings or implementation decisions remain. F4 and A3–A5 are not addressed in this PR.

## Log

- 2026-11-20 claude-code/opus-5.5: filed in plan pull request #87 from the owner's decision of 2026-11-20 on "Nothing on main switches a real instance on: wrapper catalog, runtime profile digest, instance_budgets, the worker row and ready. Who builds activation?": the owner chose "New operator ticket (Recommended)": "e.g. `operator activate-ingestion`, depending on IMP-007E and IMP-007F; neither approved scope changes." Status backlog; no Gate A yet.
- 2026-11-21 claude-code/opus-5.5: reworded the unapproved draft so activation accepts the revision the `ingestion` runtime profile serves, not only `0004`. APP-011I plans `0005_invite_status` and APP-011E plans `0006_user_preferences` after it (owner answer Q4), and the old text would have refused instances at either. Requirements step 1 now reads the recorded revision, refuses an unmigrated database or a revision the profile does not serve and runs that revision's inventory check; AC-03 refuses an unmigrated database, a revision the profile does not serve and an inventory that does not match its recorded revision; the Goal and AC-01 no longer name `0004` alone. Spec hash now sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31. Still backlog with no Gate A.
- 2026-11-21 claude-code/opus-5.5: recorded Gate A in plan pull request #95. Asked "Gate A, tickets whose text is unchanged since filing (full text on PR #95's branch). Which do you approve exactly as written?" (Q31) with this ticket listed at sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31, the owner selected "IMP-007O,IMP-007P,IMP-007U,IMP-007S". `gate_approval` set to "owner 2026-11-21, Gate A on the text as written on PR #95's branch (Q31)"; `spec_approved` set to sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31, which `tickets.py spec` reports as the current hash; status backlog becomes ready. Decisions needed item 4 resolved; items 1 to 3 stay open for this ticket's planner. The question noted that the served-revision list in Requirements step 1 stops at `0006` and that IMP-007T's later revision will need a small text change, which needs a new Gate A. No Build plan yet; the planner writes it in a later pull request.
- 2026-11-29 claude-code/opus-5.5: wrote the Build plan in plan pull request #131 from `main` at `3ab27ab`, after IMP-007E (#115) and IMP-007F (#116) merged. Added Context findings from the merged code, options with a recommendation for Decisions needed items 1 to 3, and a new item 5 (`workers.peer_identity`). No merged interface proves native-control readiness as r7 asks (`launcher check` is configuration-only), so the plan is not buildable until the owner answers item 2; the recommended option adds a launcher readiness-receipt ticket and a `depends_on` entry, which needs the owner's confirmation here. Gated sections unchanged; the spec hash still matches sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31.
- 2026-11-29 claude-code/opus-5.5: recorded the owner's answers in plan pull request #131. The owner was asked "Do you accept the planner's recommended option (a) for items 1, 2, 3 and 5?", the owner answered "Accept all (a)". Items 1, 2, 3 and 5 are resolved with option (a). `depends_on` gains IMP-108 (filed in the same pull request: the launcher readiness probe and receipt); the owner's acceptance of item 2 (a), which names that new dependency, is the confirmation a `depends_on` change needs. Filed IMP-109 and IMP-110 as the item 3 follow-ups. The Build plan now uses IMP-108's `runtime_profile` interface. Front matter, Context, Build plan, Plan, Decisions needed and Log changed; Goal, Requirements and Acceptance criteria did not, and the spec hash still matches sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31.
- 2026-12-08 opencode/opus-5.5: amended the Build plan in plan pull request #169 (branch `plan/imp-007s-revisions`), from `main` at `f226563`. The builder had stopped before claiming on the old Before you claim step 3, because `0005_invite_status` (#129) and `0006_user_preferences` (#134) merged; IMP-108 (#159) merged too. Added Context findings from the merged code: the `ingestion` profile serves only `0006_user_preferences`, each revision has its own operator inventory, and the `0005` and `0006` migrations already rewrite the `_guard_worker_v1` revision literal, so no SQL change is needed. Replaced the obsolete stop rule with a check that no revision after `0006` has merged; rewrote Transaction step 1 to accept the served revision through an `INVENTORIES` map and that revision's inventory; updated the Command output, Interfaces, Expected values, the AC-03 and AC-04 test rows, Verify, Do not touch and Stop and ask. Added open Decisions needed item 6 (which revisions activation accepts), recommending option (a); the plan is written for (a) and is not claimable until the owner answers. Goal, Requirements and Acceptance criteria unchanged; the spec hash still matches sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31.
- 2026-12-08 opencode/opus-5.5: recorded the owner's answer to Decisions needed item 6 in plan pull request #169. The orchestrator relayed the owner's answer from its conversation: "owner chose option (a) — accept only served revision `0006_user_preferences`". Item 6 is resolved with option (a); the Build plan was already written for (a) and is otherwise unchanged. Gated sections unchanged; the spec hash still matches sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31.
- 2026-12-08 opencode/opus-5.5: amended the Build plan in a plan pull request (branch `plan/imp-007s-lock-order`), from `main` at `fd4261f`, for the blocker the builder `opencode/gpt-6.2-sol` recorded on its ticket branch: `_source_operator_lock` ran before the revision check, so a valid `0001_foundation` database would get `migration_target_invalid` instead of `schema_unsupported`. Confirmed it against the merged code and found no other step with the same existence or lock-order problem. Added open Decisions needed item 7 with options, recommending (a), the order the merged migration commands use; rewrote Transaction step 1 for (a), marked pending the owner's answer; added AC-03 rows for `0001_foundation`, `0002_identity` and a `0001` database labelled `0006`, a negative case and two Stop and ask entries. Front matter, Handoff, Goal, Requirements and Acceptance criteria unchanged; the spec hash still matches sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31.
- 2026-12-08 opencode/opus-5.5: recorded the owner's answer to Decisions needed item 7 in the plan pull request on branch `plan/imp-007s-lock-order`. The orchestrator relayed it: asked "Where activation checks the recorded revision relative to the identity lock", the owner chose option (a), the order the merged migration commands use. Item 7 is resolved with option (a); the pending markers in the Build plan were removed and the Plan line ticked, with no other Build plan change. Gated sections unchanged; the spec hash still matches sha256:167663b2dd59da7a397217e95289901da086e266862c36f3b094266c4f213d31.
- 2026-12-09 opencode/gpt-6.2-sol: claimed after checking the merged plan and spec. Blocked before implementation on the revision refusal and lock order in Decisions needed item 7. No Build plan, gated text or SQL changed.
- 2026-12-09 opencode/gpt-6.2-sol: resumed after merging the approved lock-order amendment from origin/main.
- 2026-12-09 opencode/gpt-6.2-sol: implemented the planned activation flow and verified the live HTTP transition and rollback on isolated PostgreSQL. Added exact acceptance IDs to the test docstrings.
- 2026-12-09 opencode/gpt-6.2-sol: verified the item 3 boundary for a ready instance with a disabled worker: the same registration may be enabled again, but a different worker ID is refused.
- 2026-12-09 opencode/gpt-6.2-sol: completed locked PostgreSQL regression verification (256 passed, no skips) and recorded the full-suite baseline failure and standalone-passing flake. No Build plan or gated text changed. Push, PR creation, and independent review are pending.
- 2026-12-09 opencode/gpt-6.2-sol: Outcome: implemented by opencode/gpt-6.2-sol and independently reviewed by opencode/opus-5.5 (QA PASS, Architect PASS; no blocking findings). One repair round resolved F1/A1, F2 and A2; F3 confirms Decisions needed item 3(a). F4 and A3–A5 are not addressed in PR #176. The Build plan's regression command omits `tests` from `PYTHONPATH` (F4); no implementation decisions were missing.
- 2026-12-10 opencode/gpt-6.2-sol: merged `origin/main` at `00cb984` to resolve the PR #176 workflow conflict. Kept activation and restore coverage; the foundation guard expects 197 skips (188 original, 7 activation, 2 restore). Status and PR URL are unchanged.
