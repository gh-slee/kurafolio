# Run the V2 MVP

This source deployment creates an empty Kurafolio V2 project with PostgreSQL,
the bundled browser app, an isolated import worker and the market price-refresh
service. It does not open, modify or migrate an existing SQLite portfolio.

## Prerequisites

Use Git, Python 3.12 or later, and a local Linux Docker engine on amd64 or arm64,
with cgroup v2 and at least two CPUs. On Windows, run the script from a WSL 2
shell connected to a local Docker engine. The WSL 2 path has not been verified
on the reference engine; cross-platform acceptance is OPS-015. Volume subpaths require
[Docker Engine 26.0](https://docs.docker.com/engine/release-notes/26.0/#2600)
and [Compose 2.26](https://github.com/docker/compose/releases/tag/v2.26.0) or later.
The reference engine is Docker Desktop with classic `overlay2`, Engine 29.6.1
and Compose 5.3.0. The containerd image store is not yet verified.

On a clean engine the build can fetch four digest-pinned images: the Node and
Python stages in `Dockerfile`, the Docker CLI stage in `Dockerfile.ingestion`,
and the PostgreSQL image from `compose.pg-foundation.yaml`. The parser child is
built locally and never pulled. Builds for `init`, `upgrade` and `restore`
need network access when image or npm, pip, Debian or PGDG package caches miss.
`init` and `upgrade` keep their source-only build contexts under `work/`.

## First run

From the repository root:

```sh
python3 scripts/v2_mvp.py init
python3 scripts/v2_mvp.py migrate
python3 scripts/v2_mvp.py admin
python3 scripts/v2_mvp.py start
```

Complete setup in your browser using the one-use link printed by `admin` before
running `start`. Treat the link as a credential. It is only valid until setup
completes or the code expires.

The default project is `kurafolio-v2`, and its browser address is
`http://127.0.0.1:8100`. To choose a different project, pass `--project NAME`
to every command. Set `--port` and `--db-subnet` at `init`. The default database
subnet is `172.30.231.0/24`; PostgreSQL takes address `.10` and has no published
port. The PostgreSQL container has a `mem_limit` of `1g`. Use a non-overlapping
private subnet when running a second project. Port
and subnet are fixed for that project.

After setup, sign in, enable a source in the Parser Plugin Store, import a file
and open the analysis pages that are available in your checkout. Use a
synthetic file when evaluating a new deployment.

## Daily operation and upgrade

```sh
python3 scripts/v2_mvp.py status
python3 scripts/v2_mvp.py stop
python3 scripts/v2_mvp.py start --no-reference-fetch
python3 scripts/v2_mvp.py start \
  --market-config work/market.json --refresh-config work/refresh.json
python3 scripts/v2_mvp.py upgrade
```

`status` shows service state, readiness and schema revision. It includes
`refresh-market` while that service runs. `stop` keeps all volumes. If the first
`start` is interrupted during ingestion migrations, rerun `start`. It reads the
database revision and runs only the remaining migrations, and the database
revision is the authority even when `state.json` already says that ingestion is
installed. `start` refuses a project whose recorded image target is missing or
differs from the current checkout, with `Images do not match this checkout; run
upgrade.`, before anything starts or changes; `status`, `stop`, `backup` and
`export-key` still work with those older images.

The `start` command reaches `0012_market_fx`. It provisions the separate
`kf_market` PostgreSQL login and its private market secret directory once, and
installs or restarts the services with the current schema. The `refresh-market`
service is on by default: with the shipped configuration its market provider is
`none`, but the Bitcoin price is fetched every five minutes from Coinbase and
daily FX rates are fetched from the Bank of Canada, Frankfurter (ECB) and the
Taiwan central bank. Pass a refresh configuration with `{"btc": false}` to turn
the Bitcoin request off, and `{"fx": false}` to stop the daily FX fetch only. To
stop all outbound requests, use `start --no-reference-fetch`; it also stops
`refresh-market`, request-time FX fetches and keeps the service stopped across
`stop`, `start` and `upgrade`. Use `start --reference-fetch` to turn reference
fetches and the refresh service back on. Without `--no-reference-fetch`, the API
may also fetch missing FX rates at request time. `start`, `stop`, `status`,
`backup` and `export-key` do not need an Internet connection when the required
local images are present and reference fetches are off.

Before `upgrade` across `migrate-market-fx`, stop the services and run `backup`
and `export-key` with the old checkout. Then run `upgrade` with the new checkout.
The upgrade validates stored imports and open previews once and can take longer
with many stored documents; open previews can still be confirmed after a
successful upgrade.

`start` and `upgrade` accept `--reference-fetch` and `--no-reference-fetch`.
Omitting both keeps the stored choice. When given, the choice is saved together
with the project settings before migrations run, so a later interruption or a
plain `start` or `upgrade` keeps it. A command that is refused before that point,
or an `upgrade` whose image build fails, saves no choice; repeat the option. Use
`upgrade --no-reference-fetch` to repair a stuck project without starting
`refresh-market` or making a reference request.

After a crash, `start` waits until the dead refresh process's lease has expired
and the new process holds its own. The wait grows with `lease_seconds` and can
pass the 120-second service limit. When `start` then fails that way, it names
`refresh-market` and leaves that service running. The advice is one step: run
plain `start` again, at any time, without configuration options. There is no
need to wait for the lease to expire, because the replacement keeps running and
takes the lease when it can. The largest accepted `lease_seconds` (300) with the
largest poll interval can need up to three runs in total (calculated: 300 + 30 +
about 15 seconds). Do not use `upgrade` or a configuration option for this
rerun, because both stop the replacement. A planned stop normally releases the
lease, but a stop during a long price refresh can exceed Docker's 10-second
grace period, and the next `start` then waits as after a crash.
On the reference Docker Desktop engine on 2026-12-28 the opt-in journey
measured a clean `start` at about 25 to 29 seconds, a `start` after killing
`refresh-market` with the default lease at about 64 to 69 seconds, and a
`lease_seconds` 180 clean start at about 23 to 26 seconds. The long-lease crash
`start` failed at the 120-second limit (about 121 to 124 seconds with command
overhead) with about 52 to 57 seconds of the old lease left; a rerun before
expiry succeeded in about 55 to 66 seconds, and a rerun right after the holder
changed succeeded in about 4 to 10 seconds from an `unhealthy` container. A
later rerun took about 2 seconds. A planned `docker stop` released the lease at
once, and starting with the default lease again took about 23 to 24 seconds.

Before updating the source checkout, take a backup with the existing checkout and
images:

```sh
python3 scripts/v2_mvp.py backup --output work/v2-backup
python3 scripts/v2_mvp.py export-key --output work/v2-instance.key
```

A project that never activated has no imports and cannot be backed up. It can be
repaired by upgrading instead. `upgrade` builds the API, operator and import
services from the current checkout, keeps the original child image ID, provisions
the market login when missing, runs every remaining migration step and activates
the project if needed. It works for an activated project and for a project stuck
at `0007_account_closures` with `ingestion_installed: true` and `activated:
false`. Do not prune the recorded child image. Running `upgrade` again after
success migrates nothing and keeps the child image, accounts, imports, receipts,
instance key and existing passwords. `upgrade` saves its settings before it
calls `start`. If it fails while building images or before saving its settings,
or a service other than only `refresh-market` fails its health check, inspect
the project logs and rerun `upgrade`; there is no automatic rollback. If the
health failure message names only `refresh-market`, do not rerun `upgrade`:
run plain `start` as described above for a refresh lease wait.

### Market configuration and the refresh service

The `refresh-market` service runs the merged `refresh-market` command in the API
image with the same container hardening as the other services, no published port
and no Docker socket. It mounts only its own private `market` secret directory,
read-only, and connects as the separate `kf_market` login. The API, worker and
launcher containers do not mount that directory. Its health check tracks the
running container's own process and passes only after the lease is renewed or
taken over while that process is alive; a lease that is still live but left by a
dead process does not make the replacement healthy. The accepted limit is that a second
`refresh-market` process started by hand while this container starts cannot be
distinguished until it takes over the lease later.

Pass `start --market-config FILE` and `start --refresh-config FILE` to replace
one or both stored configuration files. Each file is a regular JSON file of at
most 4096 bytes. The script copies the pair to the operator container, validates
it with the same settings code as the service (including the provider's delay
floor), stores it in the project's private secrets directory and restarts the
refresh service so the new configuration applies. An invalid file is refused
with `invalid_config`; the stored configuration and running services stay as
they were. Valid stored values survive `stop`, `start` and `upgrade`. If a
configuration change is interrupted between replacing the two stored files, or
after validation succeeds but before `refresh-market` is stopped and restarted,
rerun the same `start` command with the same files; validation and replacement
are repeatable and recover both the pair and the service state. The market
configuration defaults to `{"provider":"none"}` and the refresh configuration to
`{}`, which keeps both Bitcoin and the daily FX fetch on. See
[market data](market-data.md#scheduled-and-on-demand-refresh-v2) for all keys
and provider limits, including the optional unofficial adapter.

## Backup and quarantined restore

```sh
python3 scripts/v2_mvp.py backup --output work/v2-backup
python3 scripts/v2_mvp.py export-key --output work/v2-instance.key
python3 scripts/v2_mvp.py restore --from work/v2-backup --key-file work/v2-instance.key \
  --project kurafolio-v2-restore --port 8101 --db-subnet 172.30.232.0/24
```

Take a backup before upgrading a project whose schema revision changes,
especially before `migrate-market-fx` and any other migration that adds tables.
Keep the dump, manifest and receipt together and the separately exported
instance key somewhere else. Protect both locations. The command uses a new
mode-0700 backup directory and a new mode-0600 key file. Never put either in
version control. A restore needs a new project and the original key. It revokes
all restored sessions and leaves the new database quarantined, without starting
an API. It is not a working replacement instance until IMP-109.

## Local state and troubleshooting

Settings in `work/v2/<project>/settings.json` are private to the checkout but
contain no secrets. Keep this file and the project's recorded build contexts.
Do not edit settings or repoint tags to different images. The separate secrets
volume holds the database connection files, instance key and TLS files with
private file modes. Do not paste setup links, keys or backups into issue reports.

- `Finish setup first.` Run `admin` and complete the browser step before `start`.
- A port or subnet conflict requires a different `--port` or `--db-subnet`
  on a new project. Do not stop another application to free a test port.
- `Pinned child image missing.` Do not substitute a new image. Recover the
  exact local image or seek assistance.
- `Images do not match this checkout; run upgrade.` The project's recorded
  image target is missing or differs from the current checkout. Run `upgrade`;
  do not edit `settings.json`.
- `invalid_config`: a configuration file was not a valid, bounded JSON file for
  the merged market or refresh settings. The stored files were not changed.
- `Services could not be started. Check fixed project logs and retry.` A
  `docker compose up -d` command failed, for example because a port is in use or
  an image is missing. No container was killed; inspect the fixed project logs
  and retry.
- `Services did not become healthy: <names>. Check fixed project logs and retry.`
  The script read container health directly and the named services (with
  `postgres` first when it was awaited) were not all running and healthy before
  the 120-second limit. A named service that stopped (`exited` or `dead` in two
  consecutive readings) or kept restarting (a restart count at least three above
  its lowest value seen during the wait) fails before the 120-second limit with
  the same message. The names come from the script, never from Docker output.
  Inspect the fixed project logs and retry; for a refresh lease wait, see the
  rerun advice under "Daily operation and upgrade".
- `Launcher readiness failed (controls=<names>).` One or more launcher readiness
  controls failed; the listed control names are printed in fixed order. A failed
  control means the Docker engine does not enforce the listed limits. Leave the
  project stopped, inspect the engine and cgroup settings, and rerun `start` when
  they are corrected. Each attempt clears the old readiness receipt and probes
  again, so a passing receipt from an earlier run is never reused.
- `Launcher readiness failed (code=<code>).` The launcher refused the probe with
  one of `invalid_config`, `output_exists`, `image_unavailable` or
  `engine_unavailable` (or `probe_cleanup_pending`). `output_exists` should not
  occur in normal use because the script clears the receipt first. For
  `probe_cleanup_pending`, remove leftover probe containers by exact ID as
  [the readiness probe section](web-v2-import-worker.md#readiness-probe)
  describes, then retry. For the other codes, leave the project stopped and seek
  assistance.
- `readiness_receipt_invalid`: something other than the script's own regular
  receipt file is at the readiness receipt path, or the readiness directory is
  not a private directory owned by the service user. Nothing was deleted. Leave
  the project stopped and seek assistance.
- `realm_mismatch` or `native_readiness_failed`: leave the project stopped
  and inspect the project settings, pinned addresses and readiness controls.
- `migration_role_required`: the operator connection or a configured role is
  not the distinct unprivileged role this migration expects, including a
  `kf_market` login that does not match its stored connection file or whose
  authentication is refused. Do not grant extra privileges or edit roles; leave
  the project stopped and seek assistance.
- `market_login_unavailable`: the script could not check the market login
  because the database connection was unavailable or transiently failed, or the
  database server was starting, refusing connections or out of connection
  slots. Nothing needs repair. Rerun the same command; if it repeats, leave the
  project stopped and inspect the PostgreSQL logs.
- `migration_target_invalid`: the database schema, functions or grants
  do not match the expected revision. Do not repair tables or grants by hand;
  leave the project stopped and seek assistance.
- `migration_target_invalid (refused_stages=N, refused_accepted_inputs=M)`: when
  `migrate-import-scale` refuses stored inputs, the transaction rolls back to
  `0009_market_prices`; when `migrate-competing-streams` refuses stored inputs,
  stages or Plans, it rolls back to `0010_import_scale`; when `migrate-market-fx`
  refuses stored inputs, stages or Plans, it rolls back to `0011_competing_streams`
  and the database stays at the predecessor with nothing changed. The command
  prints only this code with the two counts. Those two counts cover only refused
  accepted inputs and stages: when a confirmable Plan fails validation, the
  command still prints this code and the two counts can both be `0` (both zero
  means a stored preview was refused). Leave the project stopped, inspect the
  refused documents and seek assistance before retrying `upgrade`; the refused
  upgrade has not exposed document contents and no tables or grants were changed.
- `operation_failed`: the operator command failed without a more specific
  documented code, and diagnostics are withheld. Do not edit state or database
  files; leave the project stopped and seek assistance.
- `schema_unsupported`: the database revision, PostgreSQL server version,
  restore client version or server encoding is not one this command accepts.
  Do not stamp or edit the revision or substitute another client; leave the
  project stopped and seek assistance.
- `Unexpected schema revision; no migration was run.` The revision read is not
  one of the ingestion chain revisions, including a failed read. No migration
  ran; do not edit the revision or state by hand, and leave the project stopped.
- `Recorded schema step is ahead of the database.` The state file records a
  later chain step than the database. Do not edit the state file or database
  revision; leave the project stopped and seek assistance.
- `Recorded schema step is not in the ingestion chain.` The state file records
  a schema step that is not a V2 ingestion revision. Do not edit the state file;
  leave the project stopped and seek assistance.
- A failed `init` does not delete volumes or resume. Inspect the project before
  deliberately removing the failed attempt and choosing a new project.

To remove the default project deliberately, stop it and remove only its exact
containers, verified by the Compose project label. Then, if you intend to
delete its data, remove the following volumes:

```sh
docker volume rm kurafolio-v2_pg-data kurafolio-v2_secrets kurafolio-v2_backups \
  kurafolio-v2_import-worker-journal kurafolio-v2_import-launcher-journal
```

For a different project substitute its exact prefix. Removing a checkout or
reverting the deployment code does not remove the volumes.

## What the MVP leaves out

- No public prebuilt image (OPS-104) or cross-platform release acceptance (OPS-015).
- No native Windows execution; use a WSL 2 shell on Windows.
- No SQLite migration (OPS-014). Start fresh and import the original files again.
- No usable restored instance until IMP-109, and no child image rotation (IMP-121).
- No verified containerd-store deployment (IMP-120) or native discovery (IMP-007Z).
- No remote access or browser TLS. Cookies are not `Secure` over loopback HTTP,
  and the forwarder gives all clients one shared per-peer budget.
- Certificates expire after 825 days. Certificate and credential-epoch rotation
  are not implemented.
- One portfolio per user. The refresh service defaults to provider `none`, so
  securities use values from the imported file until a provider is configured;
  no official quote provider ships yet (MKT-101). The trial Import Data page
  (APP-011J) uploads, reviews and confirms files that only add new data;
  replacing saved data, older files, two accounts of the same type and later
  Bull Bitcoin order exports with new orders wait for APP-011D and IMP-143.
  The full Import Data workflow (APP-011D) and independent import acceptance
  (IMP-007G) are separate from this deployment.
