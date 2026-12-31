# Dedicated import worker and trusted launcher

The dedicated import worker and the trusted launcher are two new private
processes. The worker receives one bound upload at a time, runs the reviewed
child in a constrained container, admits its canonical evidence and waits for a
cleanup proof. The launcher is the only process with Docker control; it starts
only the pinned reviewed image with the fixed profile and journals ownership as
digests. After every member of a set is admitted, and again after the user's
decisions, the worker also prepares the set without a human step: it claims the
set's prepare lease, reads the basis, builds and checks the review and publishes
one preview. The launcher takes no part in it.

## Start and stop

For a new self-hosted instance, use the [V2 deployment guide](web-v2-deploy.md).
Its `start` and `stop` commands manage the worker and launcher together with
the API and database. Neither import service publishes a host port.

Operators exercising the standalone [`compose.ingestion.yaml`](../compose.ingestion.yaml)
fragment still provide its explicit configuration and source-only images:

```bash
docker compose -f compose.ingestion.yaml up -d import-launcher import-worker
docker compose -f compose.ingestion.yaml stop import-launcher import-worker
```

The launcher and worker image is built from `Dockerfile.ingestion` on an exact
source image; it adds the Docker CLI from
`docker:29.6.1-cli@sha256:862099ada15c6690...` (the multi-architecture manifest
list covers amd64 and arm64) and creates both journal directories owned by UID
10001. The child image is the source-only image built from `Dockerfile` by
`scripts/check_pr_image.py`; `Dockerfile.ingestion` is not a child image.
Build the child locally on the engine that will run it:

```bash
python scripts/docker_context.py --output work/child-context
docker build --tag kurafolio-child:local work/child-context
docker image inspect --format '{{.Id}}' kurafolio-child:local
```

Use the 64 lowercase hex characters after `sha256:` in the installation
descriptor's `execution_image_digest` and the wrapper profile's `image_digest`.
The catalog proof and launcher inspect and use only that exact local image ID.
A tag is useful for looking up the ID after the build, but it cannot redirect
a run. The child is never pulled; an absent or mismatched ID is refused. No
registry reference belongs in the launcher configuration.

On 2026-11-25, `docker compose -f compose.ingestion.yaml up -d`
started `import-launcher` and `import-worker` with synthetic configuration and
`stop` completed in 1 s; the worker logged its expected synthetic database
errors because no database was mounted.

Compose interpolates `KURAFOLIO_IMPORT_LAUNCHER_IMAGE`,
`KURAFOLIO_IMPORT_WORKER_IMAGE`, `KURAFOLIO_LAUNCHER_CONFIG`,
`KURAFOLIO_LAUNCHER_TLS`, `KURAFOLIO_LAUNCHER_PROFILES`,
`KURAFOLIO_WORKER_CONFIG`, `KURAFOLIO_WORKER_DSN`, `KURAFOLIO_WORKER_TLS`,
`KURAFOLIO_WORKER_CATALOG`, `KURAFOLIO_WORKER_PROFILES` and
`KURAFOLIO_DOCKER_GID`; missing values are refused before a container starts.

The commands inside the containers are fixed:

```bash
python -m kurafolio.ingestion.launcher serve --config /run/config/launcher.json
python -m kurafolio.ingestion.launcher check --config /run/config/launcher.json
python -m kurafolio.ingestion.launcher readiness --config /run/config/launcher.json --output /run/readiness/receipt.json
python -m kurafolio.ingestion.worker serve --config /run/config/worker.json
```

For each distinct image, `check` prints `reference` as `sha256:<id>`, `image_id`
and `image_digest` as the same unprefixed ID, and the created container's
effective HostConfig. It never pulls an image.

## Readiness probe

Run `launcher readiness` on the Docker engine that will run the parser children.
The probe starts each distinct pinned child image with the production profile.
It resolves the same local image IDs, uses `docker create --pull never` and
refuses with `image_unavailable` without
writing a receipt if an image is missing, mismatched or disappears during the
run.

```bash
docker compose -f compose.ingestion.yaml run --rm --no-deps -v <host dir>:/run/readiness import-launcher readiness --config /run/config/launcher.json --output /run/readiness/receipt.json
```

The launcher root is read-only. Mount a directory writable by UID 10001 and
choose a receipt path that does not exist. The command writes canonical JSON
with mode 0600. The receipt holds `version`, `instance_id`, `credential_epoch`,
`runtime_profile_digest`, `image_digests`, `engine` (version, OS and architecture),
`controls`, `checked_at` and `ok`. The unprefixed local IDs in `image_digests`
must match the wrapper profiles at activation. It contains no file paths, repositories, keys,
certificates, environment values or probe output. The separate
`operator activate-ingestion` command (IMP-007S) accepts a receipt for 3,600 seconds.

- Exit 0 writes a passing receipt.
- Exit 1 writes a receipt identifying failed controls. The probe caps forks at
  16 attempts in 2 seconds, descriptor opens at 64, and memory at 384 MiB.
  Hitting a ceiling appears only as `failed` for the affected control.
- Exit 2 writes no receipt and logs one of `invalid_config`, `output_exists`,
  `image_unavailable` or `engine_unavailable`.
- Exit 3 writes no receipt and logs `probe_cleanup_pending` when the command
  cannot prove removal of a probe container.

Probe labels are `kurafolio.readiness.instance`, `kurafolio.readiness.run`
and `kurafolio.readiness.operation`. SIGKILL can leave containers behind.
Neither `serve` nor a subsequent readiness run removes those containers.
List them with `docker ps --all --filter label=kurafolio.readiness.instance=<instance UUID>`
and remove the leftover probe containers by exact ID.

The Docker Desktop results below use a source-only candidate on Docker engine
29.6.1 (Linux arm64), tested on 2026-12-06.
`test_ac_imp_108_01_04_05_production_probe_receipt` verified all 18 controls
under the production profile. `test_ac_imp_108_02_05_detect_each_weakened_control`
verified that the probe detected each of the 15 weakened cases.

The Native Linux CI column uses the 2026-12-07 `launcher-readiness` results
on Docker Engine 29.4.2 (`linux/amd64`). The [push job](https://github.com/gh-slee/kurafolio/actions/runs/47754123835/job/146413823715)
and the [PR job](https://github.com/gh-slee/kurafolio/actions/runs/47754340278/job/146414994967)
each ran 28 tests with `--expect-skipped 0`: all passed, with none skipped.
`test_ac_imp_108_01_04_05_production_probe_receipt` verified all 18 controls,
including `network`. `test_ac_imp_108_02_05_detect_each_weakened_control`
detected all 15 weakened cases. Both jobs also passed
`test_ac_imp_108_03_create_local_refuses_absent_registry_image`, which checks
no-pull behavior separately from the controls in the table.

| Control | How readiness verifies it | Docker Desktop, Apple Silicon | Native Linux CI |
| --- | --- | --- | --- |
| `network` | Checks interface state, route tables and a UDP route without sending a packet. | verified | verified |
| `read_only_root` | Checks the read-only mount and denied writes to three fixed root paths, plus a successful write to scratch space. | verified | verified |
| `user` | Checks real and effective user and group IDs, and supplementary groups. | verified | verified |
| `capabilities` | Checks zero effective, permitted and bounding capability sets. | verified | verified |
| `no_new_privileges` | Checks the running process status. | verified | verified |
| `ipc` | Checks that `/dev/shm` is not mounted and shared-memory creation fails. | verified | verified |
| `pids` | Checks the cgroup limit and attempts to create processes until refused. | verified | verified |
| `memory` | Checks cgroup memory and swap values and requires an out-of-memory termination. | verified | verified |
| `cpu_quota` | Measures how much CPU concurrent burners receive and checks cgroup throttling. | verified | verified |
| `cpu_time` | Checks the process CPU-time limit and requires termination of a busy loop. | verified | verified |
| `nofile` | Checks the descriptor limit and attempts to open descriptors until refused. | verified | verified |
| `core` | Checks that both core dump limits are zero. | verified | verified |
| `tmpfs` | Checks mount options, denied execution and a full scratch filesystem. | verified | verified |
| `environment` | Checks the exact eight environment variables. | verified | verified |
| `docker_socket` | Checks that the Docker and PostgreSQL socket paths are absent. | verified | verified |
| `output_limits` | Requires the launcher to stop oversized stdout and stderr in separate runs. | verified | verified |
| `wall_clock` | Requires the launcher to stop a sleeping process within the allowed elapsed time. | verified | verified |
| `descendants` | Requires a wall-clock stop and confirms removal of the container with a sleeping descendant. | verified | verified |

The network check requires `lo`. Linux can also create fallback tunnel devices
in a network namespace before any tunnel is configured. The probe allows only
these nine additional names: `tunl0`, `gre0`, `gretap0`, `erspan0`, `ip_vti0`,
`ip6_vti0`, `sit0`, `ip6tnl0` and `ip6gre0`. Every additional device must be
administratively down and have no IPv4 or IPv6 address. The probe checks
`/sys/class/net/<name>/flags`, a `NETLINK_ROUTE` address dump and
`/proc/net/if_inet6`. An unknown device or unreadable interface state fails
readiness, as does a usable non-loopback route.

A one-CPU engine fails the CPU quota check because the probe cannot establish
that the quota made a difference. A cgroup v1 host fails the cgroup-based
checks. The “Real child, default entry point” row in the containment evidence
below covers parser integration separately.

## Secrets and configuration

All configuration is a closed JSON file read with mode `0600`, owned by the
service UID, one link and no symlink. Unknown or missing keys refuse startup
before any database or Docker connection.

- Launcher configuration names the instance UUID, credential epoch, bind
  address and port, journal directory, wrapper-profile file
  and the worker-facing TLS files (CA, server certificate, key and exact peer
  DNS).
- Worker configuration names the PostgreSQL secret-file path and pool size, the
  worker UUID, credential epoch, instance UUID, realm digest, API-facing TLS,
  launcher-facing TLS and address, handoff bind address and port, journal
  directory, source descriptor catalog and wrapper-profile file.
- The launcher image must contain the Docker CLI and the compose fragment adds
  the operator's Docker socket group through `KURAFOLIO_DOCKER_GID`. The socket
  is not readable by UID 10001 by default; provisioning the group is an operator
  step. A launcher image without the CLI refuses before starting.
- The launcher image creates `/var/lib/kurafolio-launcher` and
  `/var/lib/kurafolio-worker` with owner `10001:10001` and mode `0700`, so fresh
  named volumes inherit the right owner and need no manual setup. A different
  image must do the same or the service refuses to start.
- Secret key files are never group- or world-readable. No secret value is
  passed through an environment variable, command line or image layer.
- The launcher mounts the Docker socket and its own journal volume. The worker
  mounts only its own journal volume; it has no Docker socket and no financial
  volume.
- Use the operator command to [activate an instance](#activate-an-instance);
  neither the API nor the worker activates it at startup.

Keep both journal volumes. The worker journal holds one create-only record per
attempt with set, job, member, fence and the launcher handle once known. The
launcher journal holds only digests and the exact engine ID. It never holds raw
bytes, context, results, stderr, a plaintext nonce or a plaintext handle.

## Activate an instance

Run `operator migrate-identity` and `operator migrate-sources`, close identity
setup with an administrator, and apply the source catalog before installing
ingestion. Then run `operator migrate-ingestion`, `operator migrate-invite-status`,
`operator migrate-preferences`, `operator migrate-account-closures`,
`operator migrate-bounded-validators`, `operator migrate-market`,
`backup-ingestion --market-role <market role>`, `operator migrate-import-scale`,
`operator migrate-competing-streams`, `operator migrate-market-fx`, then
`activate-ingestion --market-role <market role>`. Take a `0011` backup before
`migrate-market-fx`. The `ingestion` profile serves only
`0012_market_fx`. Configure both the worker and launcher and obtain
a passing receipt from [the readiness probe](#readiness-probe) before activation.

```bash
python -m kurafolio.web_v2 operator activate-ingestion \
  --secret-file <owner conninfo file> \
  --runtime-role <runtime login> --identity-role <gateway login> --worker-role <worker login> \
  --market-role <market login> \
  --key-file <instance key file> \
  --wrapper-profiles-file <shared profiles file> \
  --instance-id <instance UUID> --worker-id <worker UUID> \
  --credential-epoch <epoch> --native-readiness-file <readiness receipt>
```

| Input | Where it comes from |
| --- | --- |
| `--secret-file`, `--key-file` | The private owner conninfo and the same 32-byte instance key used for migration. |
| `--runtime-role`, `--identity-role`, `--worker-role`, `--market-role` | The configured financial runtime, identity gateway, dedicated worker and market refresh logins, respectively. |
| `--wrapper-profiles-file` | The same wrapper-profiles file mounted by both the worker and the launcher. This is separate from the source catalog. |
| `--instance-id`, `--credential-epoch` | The matching values from worker and launcher configuration. The epoch must have 1–18 digits and cannot start with zero. |
| `--worker-id` | The non-nil UUID from the worker configuration. |
| `--native-readiness-file` | A fresh canonical receipt written by `launcher readiness` for the pinned child images on the engine that will run them. |

The command validates the files and the receipt's bindings before connecting.
It then runs one transaction:

1. Verify the recorded schema revision under the migration advisory lock, then
   take the operator row locks and verify the inventory, identity setup, key and
   source installations.
2. Install the canonical wrapper catalog and its SHA-256 digest, and record
   the digest of the child runtime profile the launcher probed.
3. Create any missing budget rows for `read`, `control`, `raw` and `storage`.
   Existing counters are not reset.
4. Register the worker or enable its existing row if the role, URI SAN
   identity and epoch match.
5. Check the receipt against the database clock. It can be at most 3,600 seconds
   old and no more than 60 seconds ahead of that clock.
6. Set `ready` to true as the final write and verify the stored catalog and digests.

Success exits 0 and prints one JSON object on stdout with `ready`,
`schema_revision`, `wrapper_catalog_digest`, `runtime_profile_digest`,
`profiles`, `budget_buckets`, `worker_enabled` and `changed`. A refusal exits 2,
prints only `{"error": "<code>"}` on stderr, and leaves the instance unchanged.
`schema_unsupported` means the recorded revision is not served;
`migration_target_invalid` covers mismatched inventory, a quarantined restore,
or a lock or statement timeout. If a busy instance caused a timeout, retry
when it is less busy.
`restore_required` means the foundation is not ready or identity setup is not
complete. Other refusals include `migration_role_required`, `invalid_config`,
`invalid_input` and `native_readiness_failed`.

Re-running with the same inputs and a fresh matching receipt reports
`changed: false` if everything is already enabled. A different catalog, worker
or epoch on a ready instance is refused. The command does not finalize a
restore (IMP-109), rotate credentials or CAs (IMP-110), or deactivate an instance.

## Recovery and known limits

- A worker crash leaves the member `receiving` or `normalizing`. The next
  `claim_plan_v1` sweep turns an attempt whose lease and raw deadline have both
  passed into `reupload_required`; cancel or expiry remains the set-level
  recovery. The new worker does not reuse the old handoff token.
- A native-discovery member is refused before launch and its set becomes
  `REJECTED`. Once 120 seconds have passed since reserve, cleanup can release
  that attempt's raw slot without a launcher proof. When all slots are free,
  cleanup purges the set and returns its storage reservation.
- Other records without a launcher handle cannot produce a proof. Their set stays
  `cleanup_pending` and keeps the slot and storage until an operator acts.
- A cleanup that cannot prove child and payload absence keeps the storage
  reservation and reports `cleanup_pending` or `failed`. A later claim retries
  after the database backoff.
- A launcher restart kills and removes only its exact journaled engine IDs, or
  finds a create-before-journal container by the exact instance and nonce labels.
  Late output is discarded. Records remain until the worker sends `forget` after
  `finished` with `cleanup_complete: true`.
- After a credential epoch change, controls from the old epoch are refused.
  Attempts from before the rotation get no proof and their sets stay
  `cleanup_pending`.
- The prepare lease lasts at most 60 seconds, ends earlier with the user's
  session and is never renewed. With less than five seconds left the worker
  sends nothing more under it, and a later claim reads the basis again. A
  worker whose lease has lapsed cannot publish: the database refuses its fence.
- A set the worker cannot prepare, because the builder or the check refuses its
  basis, waits in its state until the user cancels it or it expires. The worker
  logs a fixed code on each attempt and claims the set again after each lapse.
  It holds its storage reservation, and cleanup purges it when it ends.

## Containment evidence

The child profile is fixed: UID/GID `10001:10001`, read-only root, network and
IPC `none`, `cap-drop ALL`, `no-new-privileges`, a 32 MiB `noexec,nosuid,nodev`
tmpfs at `/tmp`, 256 MiB memory and swap, one CPU, 16 PIDs, RLIMIT_CPU 2 s,
nofile 64, core 0, and exactly eight environment variables. The entry point is
`/usr/bin/env -i` with `python -I` on the fixed child script.

The table records what was actually run. A configuration value alone is not
evidence. `tests/test_ingestion_containment.py` builds an offline probe image
from an immutable local base (`--network none`) and starts it with the exact
engine arguments. The real-child tests use the production adapter with the
candidate's local image ID.

| Control | Docker Desktop, Apple Silicon | Native Linux CI |
|---|---|---|
| Network | verified (2026-11-24, engine 29.6.1, `test_ac_06_network_and_filesystem_denials`) | not tested |
| Read-only root | verified (2026-11-24, engine 29.6.1, `test_ac_06_network_and_filesystem_denials`) | not tested |
| User 10001:10001 | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`) | not tested |
| Capabilities dropped | verified (2026-11-25, engine 29.6.1, `test_ac_02_effective_profile_and_environment`: `CapEff` 0) | not tested |
| No-new-privileges | verified (2026-11-25, engine 29.6.1, `test_ac_02_effective_profile_and_environment`: `NoNewPrivs` 1) | not tested |
| IPC none | verified by readiness; see `ipc` in [Readiness probe](#readiness-probe) | not tested |
| PIDs limit 16 | verified (2026-11-25, engine 29.6.1, `test_ac_02_effective_profile_and_environment`; `test_ac_06_pids_limit_stops_a_fork_bomb`) | not tested |
| Memory and swap 256 MiB | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`; `test_ac_06_resource_and_output_limits`) | not tested |
| CPU 1 quota | verified by readiness; see `cpu_quota` in [Readiness probe](#readiness-probe) | not tested |
| RLIMIT_CPU 2 s | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`) | not tested |
| nofile 64 | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`) | not tested |
| core 0 | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`) | not tested |
| tmpfs flags | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`) | not tested |
| Environment (eight variables) | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`) | not tested |
| Docker socket absent | verified (2026-11-24, engine 29.6.1, `test_ac_02_effective_profile_and_environment`) | not tested |
| Output limits | verified (2026-11-24, engine 29.6.1, `test_ac_06_resource_and_output_limits`) | not tested |
| Wall clock 10 s | verified (2026-11-24, engine 29.6.1, `test_ac_06_resource_and_output_limits`) | not tested |
| Real child, default entry point | verified (2026-11-26, engine 29.6.1, `test_ac_02_real_child_parses_the_two_public_examples`: both public examples, admission counts and exact HostConfig; PostgreSQL row `test_ac_02_real_child_reaches_stage_admitted_through_the_worker`) | not tested |

`launcher check` prints the HostConfig of a container it creates but never starts.
Those rows are configuration-only and are not counted as verified here; only the
runtime probes above are. Rows marked "not tested" have no effective probe yet.

Native-discovery members are rejected with `import_evidence_unsupported` before
any launch until native discovery lands in the child (IMP-007Z). Cleanup can
release a refused native member's slot without a proof 120 seconds after reserve,
then purge the set once all slots are free. Native Linux CI runs the real-child,
wall-limit and launcher-kill acceptance rows in `postgres-ingestion`; the probe
rows above remain `not tested` on native Linux.

Native Linux CI has not run this matrix in this session. Docker Desktop runs the
containers in a Linux VM; this evidence is not host-root or native-macOS sandbox
proof. The launcher remains trusted host-level authority.

The offline build uses a cached local base and a generated probe script; it adds
no image tag, pull, dependency or lock-file change to the repository. No
financial workspace or private data is mounted into any probe.

## Failure and refusal codes

The worker and launcher use the closed r7 codes. A refused handoff returns the
fixed HTTP status with `{"code": <code>}` and nothing else. Framing, peer,
profile, credential-epoch and ownership mismatches never create a container.
Logs carry only the method, path, status and fixed code, never headers, bodies,
tokens, nonces, certificates or child output.
