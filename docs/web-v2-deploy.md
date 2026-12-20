# Run the V2 MVP

This source deployment creates an empty Kurafolio V2 project with PostgreSQL,
the bundled browser app and an isolated import worker. It does not open,
modify or migrate an existing SQLite portfolio.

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
python3 scripts/v2_mvp.py upgrade
```

`status` shows service state, readiness and schema revision. `stop` keeps all
volumes. If the first `start` is interrupted during ingestion migrations, rerun
`start`. It reads the database revision and runs only the remaining migrations.
Reference fetches are on initially; `--no-reference-fetch` persists
across restarts and upgrades. Use `start --reference-fetch` to turn them back
on. `start`, `stop`, `status`, `backup` and `export-key` do not need an Internet
connection when the required local images are present and reference fetches
are off.

`upgrade` builds the API, operator and import services from the current checkout
and keeps the original child image ID. Do not prune that child image. Back up
before upgrading. If services fail their health checks, inspect the project
logs and rerun `upgrade`; there is no automatic rollback.

## Backup and quarantined restore

```sh
python3 scripts/v2_mvp.py backup --output work/v2-backup
python3 scripts/v2_mvp.py export-key --output work/v2-instance.key
python3 scripts/v2_mvp.py restore --from work/v2-backup --key-file work/v2-instance.key \
  --project kurafolio-v2-restore --port 8101 --db-subnet 172.30.232.0/24
```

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
- `realm_mismatch` or `native_readiness_failed`: leave the project stopped
  and inspect the project settings, pinned addresses and readiness controls.
- `migration_role_required`: the operator connection or a configured role is
  not the distinct unprivileged role this migration expects. Do not grant extra
  privileges or edit roles; leave the project stopped and seek assistance.
- `migration_target_invalid`: the database schema, functions, roles or grants
  do not match the expected revision. Do not repair tables, grants or roles by
  hand; leave the project stopped and seek assistance.
- `operation_failed`: the operator command failed without a more specific
  documented code, and diagnostics are withheld. Do not edit state or database
  files; leave the project stopped and inspect the project logs.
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
- One portfolio per user. Securities use values from the imported file until
  MKT-009B. The Import Data page (APP-011D) and independent import acceptance
  (IMP-007G) are separate from this deployment.
