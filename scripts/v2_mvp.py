"""Drive a local, loopback-only Kurafolio V2 Compose project."""

from __future__ import annotations

import argparse
from contextlib import contextmanager
import ipaddress
import json
import os
from pathlib import Path
import re
import shutil
import socket
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

from docker_context import prepare_context
from v2_bootstrap import BACKUP_FILES, backup_receipt, pack_backup, read_private, unpack_backup

ROOT = Path(__file__).resolve().parents[1]
COMPOSE = ROOT / "compose.v2.yaml"
PROJECT = "kurafolio-v2"
SUBNET = "172.30.231.0/24"
PORT = 8100
POSTGRES = "postgres@sha256:edb0c08dc33befd0262ab3b5cf1c4f3f8cfd8b09e88c05b45adee29d6761ddb6"
REVISION = "0012_market_fx"
INGESTION_CHAIN = (
    ("0003_source_lifecycle", None, False),
    ("0004_ingestion", "migrate-ingestion", False),
    ("0005_invite_status", "migrate-invite-status", False),
    ("0006_user_preferences", "migrate-preferences", False),
    ("0007_account_closures", "migrate-account-closures", False),
    ("0008_bounded_validators", "migrate-bounded-validators", False),
    ("0009_market_prices", "migrate-market", True),
    ("0010_import_scale", "migrate-import-scale", True),
    ("0011_competing_streams", "migrate-competing-streams", True),
    (REVISION, "migrate-market-fx", True),
)
SECRETS = "/run/kurafolio"
OPERATOR = SECRETS + "/operator"
BACKUPS = "/var/lib/kurafolio-backups"
PROJECT_LABEL = "kurafolio.v2.project"
VOLUMES = ("pg-data", "secrets", "backups", "import-worker-journal", "import-launcher-journal")
WARNING = "Warning: the containerd image store is not yet verified."
ACTIVE_SERVICES = ("postgres", "import-launcher", "import-worker", "api", "api-forward")
MARKET_SERVICE = "refresh-market"
SETUP_SERVICES = ("api-setup", "api-setup-forward")
READINESS_CONTROLS = (
    "network", "read_only_root", "user", "capabilities", "no_new_privileges",
    "ipc", "pids", "memory", "cpu_quota", "cpu_time", "nofile", "core", "tmpfs",
    "environment", "docker_socket", "output_limits", "wall_clock", "descendants",
)
READINESS_CODES = {
    2: {"invalid_config", "output_exists", "image_unavailable", "engine_unavailable"},
    3: {"probe_cleanup_pending"},
}
ROLE_FLAGS = ("--runtime-role", "kf_runtime", "--identity-role", "kf_identity")
WORKER_FLAG = ("--worker-role", "kf_worker")
MARKET_FLAG = ("--market-role", "kf_market")
KEY_FLAG = ("--key-file", OPERATOR + "/instance.key")
CATALOG_FLAG = ("--source-catalog-file", OPERATOR + "/source-catalog.json")


class DeploymentError(RuntimeError):
    pass


def docker(*args, **options):
    return subprocess.run(["docker", *map(str, args)], **options)


def command(*args, env=None, data=None, ok=True, message="Docker command failed."):
    result = docker(*args, env=env, input=data, capture_output=True)
    if ok and result.returncode:
        raise DeploymentError(message)
    return result


def parsed(result):
    return json.loads(result.stdout)


def readiness_message(result):
    stdout = result.stdout.decode(errors="replace")
    stderr = result.stderr.decode(errors="replace")
    if result.returncode in READINESS_CODES:
        match = re.search(r"readiness_refused code=([a-z0-9_]+)", stderr)
        if match and match[1] in READINESS_CODES[result.returncode]:
            return f"Launcher readiness failed (code={match[1]})."
    elif result.returncode == 1:
        for line in stdout.splitlines():
            try:
                value = json.loads(line)
            except ValueError:
                continue
            if not isinstance(value, dict) or value.get("ok") is not False:
                continue
            failed = value.get("failed")
            if (not isinstance(failed, list) or not failed
                    or not all(isinstance(name, str) for name in failed)
                    or len(set(failed)) != len(failed)
                    or not set(failed) <= set(READINESS_CONTROLS)):
                continue
            ordered = [name for name in READINESS_CONTROLS if name in set(failed)]
            return "Launcher readiness failed (controls=" + ",".join(ordered) + ")."
    return "Launcher readiness failed."


def image_id(reference, *, required=True):
    result = command("image", "inspect", "--format", "{{.Id}}", reference, ok=False)
    value = result.stdout.decode().strip()
    if not result.returncode and re.fullmatch(r"sha256:[a-f0-9]{64}", value):
        return value
    if required:
        raise DeploymentError("Local image missing; no image was pulled.")
    return None


def engine_info():
    version = command("version", "--format", "{{.Server.Version}}").stdout.decode().strip()
    compose_version = command("compose", "version", "--short").stdout.decode().strip()

    def version_tuple(text):
        match = re.match(r"v?(\d+)\.(\d+)\.(\d+)", text)
        return tuple(map(int, match.groups())) if match else (0, 0, 0)

    if version_tuple(version) < (26, 0, 0) or version_tuple(compose_version) < (2, 26, 0):
        raise DeploymentError("Docker Engine 26.0 and Compose 2.26 or newer are required.")
    info = parsed(command("info", "--format", "{{json .}}"))
    if (info["OSType"] != "linux" or info["Architecture"] not in ("x86_64", "aarch64", "amd64", "arm64")
            or info["NCPU"] < 2 or info["CgroupVersion"] != "2"):
        raise DeploymentError("A Linux amd64 or arm64 engine with cgroup v2 and at least two CPUs is required.")
    if any("io.containerd.snapshotter.v1" in item for item in info.get("DriverStatus") or []):
        print(WARNING, file=sys.stderr)


def require_postgres():
    if image_id(POSTGRES, required=False) is None:
        command("pull", POSTGRES, message="The pinned PostgreSQL image could not be fetched.")


def pg_user(project):
    result = command("run", "--rm", "--pull", "never", "--network", "none",
                     "--name", project + "-postgres-uid", "--label", f"{PROJECT_LABEL}={project}",
                     "--user", "65534:65534", "--read-only", "--cap-drop", "ALL",
                     "--security-opt", "no-new-privileges:true", "--tmpfs", "/var/lib/postgresql",
                     "--entrypoint", "id", POSTGRES, "postgres")
    match = re.match(rb"uid=(\d+)\(postgres\) gid=(\d+)\(postgres\)", result.stdout)
    if not match:
        raise DeploymentError("Could not find the pinned image's PostgreSQL UID and GID.")
    return tuple(map(int, match.groups()))


def validate_project(value):
    if value == "kurafolio" or not re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,47}", value):
        raise DeploymentError("Choose a separate, valid V2 project name.")
    return value


def bind_available(port):
    if command("ps", "--quiet", "--filter", f"publish={port}/tcp").stdout.strip():
        raise DeploymentError("Loopback port is in use.")
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind(("127.0.0.1", port))
    except OSError:
        raise DeploymentError("Loopback port is in use.") from None


def select_subnet(value):
    try:
        subnet = ipaddress.IPv4Network(value)
        if subnet.prefixlen > 28:
            raise ValueError()
    except ValueError:
        raise DeploymentError("Choose a valid IPv4 --db-subnet with room for PostgreSQL at offset 10.") from None
    ids = command("network", "ls", "--quiet").stdout.decode().splitlines()
    if ids:
        networks = parsed(command("network", "inspect", *ids))
        for network in networks:
            for entry in network.get("IPAM", {}).get("Config") or ():
                if address := entry.get("Subnet"):
                    existing = ipaddress.ip_network(address)
                    if existing.version == 4 and existing.overlaps(subnet):
                        raise DeploymentError("Database subnet overlaps a Docker network; choose --db-subnet.")
    return str(subnet), str(subnet.network_address + 10)


def read_settings(path):
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if (not stat.S_ISREG(info.st_mode) or stat.S_IMODE(info.st_mode) != 0o600
                    or info.st_uid != os.getuid() or info.st_nlink != 1 or info.st_size > 65536):
                raise ValueError()
            return json.load(stream)
    except (OSError, ValueError):
        raise DeploymentError("V2 project settings are missing or invalid.") from None


def save_settings(path, settings, *, new):
    payload = json.dumps(settings, sort_keys=True, indent=2).encode() + b"\n"
    if new:
        path.parent.mkdir(parents=True, exist_ok=False)
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(fd, "wb") as stream:
            stream.write(payload)
        return
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
        temp = Path(stream.name)
        try:
            stream.write(payload)
            stream.flush()
            os.fsync(stream.fileno())
            temp.replace(path)
        finally:
            temp.unlink(missing_ok=True)


def build(project, *, restore=False, child=None):
    work = ROOT / "work"
    work.mkdir(exist_ok=True)
    base = Path(tempfile.mkdtemp(prefix=project + "-build-", dir=work))
    source = base / "source"
    operator = base / "operator"
    prepare_context(ROOT, source)
    prepare_context(ROOT, operator, operator=True)
    prefix = "kurafolio-v2-" + project
    images = {}

    def one(name, context, dockerfile, flags=(), *, derived=False):
        tag = prefix + "-" + name + ":local"
        env = dict(os.environ, DOCKER_BUILDKIT="0" if derived else "1")
        extra = ("--force-rm",) if derived else ()
        result = docker("build", "--pull=false", *extra, "--label", f"{PROJECT_LABEL}={project}",
                        "--tag", tag, "--file", dockerfile, *flags, context, env=env, capture_output=True)
        (base / (name + ".log")).write_bytes(result.stdout + result.stderr)
        if result.returncode:
            raise DeploymentError("Local image build failed; see the project's build logs under work/.")
        images[name] = {"tag": tag, "id": image_id(tag)}

    one("api", source, source / "Dockerfile", ("--build-arg", "KURAFOLIO_POSTGRES=1"))
    inherited = ("--build-arg", "SOURCE_BASE=" + images["api"]["id"])
    if not restore:
        one("ingestion", source, ROOT / "Dockerfile.ingestion", inherited, derived=True)
        if child is None:
            one("child", source, source / "Dockerfile")
        else:
            images["child"] = child
    else:
        images["child"] = None
    one("operator", operator, operator / "Dockerfile.operator", inherited, derived=True)
    return dict(images=images, source_context=str(source), operator_context=str(operator),
                context_manifest=str(source / "context-manifest.json"), schema_target=REVISION)


def read_config_file(path):
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK)
        with os.fdopen(descriptor, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > 4096:
                raise ValueError()
            data = stream.read(4097)
            if len(data) > 4096:
                raise ValueError()
            return data.decode("utf-8")
    except (OSError, ValueError, UnicodeDecodeError):
        raise DeploymentError("invalid_config") from None


def root_bootstrap(project, image, name, *args):
    command("run", "--rm", "--pull", "never", "--name", name,
            "--label", f"{PROJECT_LABEL}={project.name}", "--network", "none", "--read-only",
            "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "FOWNER",
            "--cap-add", "DAC_OVERRIDE", "--security-opt", "no-new-privileges:true",
            "--mount", f"type=volume,source={project.name}_secrets,target={SECRETS}",
            "--entrypoint", "python", image, "/app/scripts/v2_bootstrap.py", *args)


class Project:
    def __init__(self, name, settings=None):
        self.name = validate_project(name)
        self.path = ROOT / "work/v2" / name / "settings.json"
        self.settings = settings
        # The launcher probe needs stat, not privileged socket access.
        self.socket_gid = 65534

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.settings['port']}"

    def load(self):
        self.settings = read_settings(self.path)

    def check_images(self):
        for image in self.settings["images"].values():
            if image and image_id(image["tag"], required=False) != image["id"]:
                if image == self.settings["images"]["child"] and not image_id(image["id"], required=False):
                    raise DeploymentError("Pinned child image missing.")
                raise DeploymentError("A local image tag no longer matches the recorded ID.")

    def environment(self):
        env = {key: value for key, value in os.environ.items() if not key.startswith(("COMPOSE_", "KURAFOLIO_V2_"))}
        env.update({
            "COMPOSE_PROJECT_NAME": self.name,
            "KURAFOLIO_V2_IMAGE_PREFIX": "kurafolio-v2-" + self.name,
            "KURAFOLIO_V2_PORT": str(self.settings["port"]),
            "KURAFOLIO_V2_DB_SUBNET": self.settings["db_subnet"],
            "KURAFOLIO_V2_POSTGRES_IP": self.settings["postgres_ip"],
            "KURAFOLIO_V2_PG_UID": str(self.settings["postgres_uid"]),
            "KURAFOLIO_V2_PG_GID": str(self.settings["postgres_gid"]),
            "KURAFOLIO_V2_INSTANCE_ID": self.settings["instance_id"],
            "KURAFOLIO_V2_DOCKER_GID": str(self.socket_gid),
        })
        return env

    @contextmanager
    def compose_args(self, overlay=None):
        args = ["compose", "--env-file", os.devnull, "-f", str(COMPOSE), "-p", self.name,
                "--profile", "setup", "--profile", "tools"]
        if overlay is None:
            yield args
        else:
            with tempfile.NamedTemporaryFile(mode="w", suffix=".json", dir=self.path.parent) as file:
                json.dump({"services": overlay}, file)
                file.flush()
                yield args + ["-f", file.name]

    def compose(self, *args, overlay=None, data=None, ok=True, message="Compose command failed."):
        with self.compose_args(overlay) as base:
            return command(*base, *args, env=self.environment(), data=data, ok=ok, message=message)

    def detect_socket(self):
        value = self.compose("run", "--rm", "--no-deps", "-T", "--entrypoint", "stat", "import-launcher",
                             "-c", "%g", "/var/run/docker.sock").stdout.decode().strip()
        if not value.isdecimal():
            raise DeploymentError("Could not detect the Docker socket group.")
        self.socket_gid = int(value)

    def operator(self, *args, entrypoint=None, data=None, full=False, proof=False, readiness=False, ok=True):
        service = {}
        mounts = []
        if full:
            mounts.append(dict(type="volume", source="secrets", target=SECRETS))
        if proof:
            mounts += [
                dict(type="bind", source="/var/run/docker.sock", target="/var/run/docker.sock",
                     bind={"create_host_path": False}),
                dict(type="bind", source=self.settings["context_manifest"], target="/run/context-manifest.json",
                     read_only=True, bind={"create_host_path": False}),
            ]
            service["group_add"] = [str(self.socket_gid)]
        if readiness:
            mounts.append(dict(type="volume", source="secrets", target="/run/readiness",
                               read_only=True, volume={"subpath": "readiness"}))
        if mounts:
            service["volumes"] = mounts
        flags = ["run", "--rm", "--no-deps", "-T"]
        if entrypoint:
            flags += ["--entrypoint", entrypoint]
        result = self.compose(*flags, "operator", *args, overlay={"operator": service} if service else None,
                              data=data, ok=False)
        if ok and result.returncode:
            text = result.stderr.decode(errors="replace")
            documented = next((code for code in (
                "schema_unsupported", "invalid_config", "setup_required", "restore_required",
                "migration_role_required", "migration_target_invalid", "operation_failed",
                "native_readiness_failed", "realm_mismatch", "restore_key_mismatch",
                "readiness_receipt_invalid", "market_login_unavailable",
            ) if re.search(r"\b" + code + r"\b", text)), None)
            if documented == "migration_target_invalid":
                for line in text.splitlines():
                    try:
                        value = json.loads(line)
                    except ValueError:
                        continue
                    if not isinstance(value, dict):
                        continue
                    stages = value.get("refused_stages")
                    accepted = value.get("refused_accepted_inputs")
                    if (type(stages) is int and type(accepted) is int
                            and stages >= 0 and accepted >= 0):
                        raise DeploymentError(
                            f"migration_target_invalid (refused_stages={stages}, "
                            f"refused_accepted_inputs={accepted})")
                raise DeploymentError("migration_target_invalid")
            raise DeploymentError(documented or "Operator command failed.")
        return result

    def web(self, *args, **kwargs):
        return self.operator("-m", "kurafolio.web_v2", *args, "--secret-file",
                             OPERATOR + "/operator.conninfo", entrypoint="python", **kwargs)

    def state(self, *, check=True):
        state = parsed(self.operator("state"))
        if check and state["settings"] != self.settings:
            raise DeploymentError("Host settings differ from the volume state.")
        return state

    def update_state(self, **changes):
        self.operator("set-state", data=json.dumps(changes).encode())

    def revision(self):
        result = self.operator("revision", ok=False)
        if not result.returncode:
            try:
                value = parsed(result)["schema_revision"]
            except (ValueError, KeyError, TypeError):
                return None
            if isinstance(value, str):
                return value
        return None

    def persist(self):
        self.update_state(settings=self.settings)
        save_settings(self.path, self.settings, new=False)

    def _container_reading(self):
        try:
            listed = docker("ps", "-a", "--no-trunc", "-q",
                            "--filter", f"label=com.docker.compose.project={self.name}",
                            capture_output=True, timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            return None
        if getattr(listed, "returncode", 1) != 0:
            return None
        stdout = getattr(listed, "stdout", None)
        if isinstance(stdout, bytes):
            try:
                stdout = stdout.decode()
            except UnicodeDecodeError:
                return None
        if not isinstance(stdout, str):
            return None
        ids = []
        for line in stdout.splitlines():
            value = line.strip()
            if not value:
                continue
            if not re.fullmatch(r"[0-9a-fA-F]+", value):
                return None
            ids.append(value)
        if len(set(ids)) != len(ids) or not ids:
            return [] if not ids else None
        try:
            inspected = docker("container", "inspect", *ids, capture_output=True, timeout=10)
        except (subprocess.TimeoutExpired, OSError):
            return None
        if getattr(inspected, "returncode", 1) != 0:
            return None
        stdout = getattr(inspected, "stdout", None)
        if isinstance(stdout, bytes):
            try:
                stdout = stdout.decode()
            except UnicodeDecodeError:
                return None
        if not isinstance(stdout, str):
            return None
        try:
            data = json.loads(stdout)
        except (TypeError, ValueError):
            return None
        if not isinstance(data, list) or len(data) != len(ids):
            return None
        containers = []
        seen_ids = set()
        for item in data:
            if not isinstance(item, dict):
                return None
            container_id = item.get("Id")
            config = item.get("Config")
            state = item.get("State")
            restarts = item.get("RestartCount")
            if (not isinstance(container_id, str) or container_id not in ids
                    or container_id in seen_ids
                    or not isinstance(config, dict) or not isinstance(state, dict)
                    or not isinstance(state.get("Status"), str)
                    or type(restarts) is not int or restarts < 0):
                return None
            seen_ids.add(container_id)
            labels = config.get("Labels")
            if not isinstance(labels, dict):
                return None
            if str(labels.get("com.docker.compose.oneoff", "")).lower() == "true":
                continue
            service = labels.get("com.docker.compose.service")
            if not isinstance(service, str):
                return None
            health = state.get("Health")
            health_status = None
            if isinstance(health, dict):
                health_status = health.get("Status")
                if health_status is not None and not isinstance(health_status, str):
                    return None
            elif health is not None:
                return None
            containers.append({
                "id": container_id, "service": service, "status": state["Status"],
                "health": health_status, "restarts": restarts,
            })
        if seen_ids != set(ids):
            return None
        return containers

    def _health_message(self, names):
        return ("Services did not become healthy: " + ", ".join(names)
                + ". Check fixed project logs and retry.")

    def _wait_healthy(self, awaited, deadline, tracker):
        while True:
            containers = self._container_reading()
            now = time.monotonic()
            if containers is None:
                tracker["exited"].clear()
                unhealthy = list(awaited)
            else:
                by_service = {name: [] for name in awaited}
                for item in containers:
                    if item["service"] in by_service:
                        by_service[item["service"]].append(item)
                unhealthy = []
                fail_now = False
                for name in awaited:
                    items = by_service[name]
                    if len(items) != 1:
                        unhealthy.append(name)
                        tracker["exited"].pop(name, None)
                        continue
                    item = items[0]
                    lowest = tracker["restarts"].get(item["id"])
                    if lowest is None or item["restarts"] < lowest:
                        tracker["restarts"][item["id"]] = item["restarts"]
                        lowest = item["restarts"]
                    if item["restarts"] - lowest >= 3:
                        unhealthy.append(name)
                        fail_now = True
                        tracker["exited"].pop(name, None)
                        continue
                    if item["status"] == "running" and item["health"] == "healthy":
                        tracker["exited"].pop(name, None)
                        continue
                    unhealthy.append(name)
                    if item["status"] in ("exited", "dead"):
                        if tracker["exited"].get(name) == item["id"]:
                            fail_now = True
                        else:
                            tracker["exited"][name] = item["id"]
                    else:
                        tracker["exited"].pop(name, None)
                if fail_now:
                    raise DeploymentError(self._health_message(unhealthy))
                if not unhealthy:
                    return
            if now >= deadline:
                raise DeploymentError(self._health_message(unhealthy))
            delay = min(1.0, deadline - now)
            if delay > 0:
                time.sleep(delay)

    def up(self, *services, overlay=None):
        others = tuple(service for service in services if service != "postgres")
        result = self.compose("up", "-d", "postgres", ok=False)
        if result.returncode:
            raise DeploymentError("Services could not be started. Check fixed project logs and retry.")
        deadline = time.monotonic() + 120
        tracker = {"exited": {}, "restarts": {}}
        self._wait_healthy(("postgres",), deadline, tracker)
        if others:
            result = self.compose("up", "-d", "--no-deps", *others, overlay=overlay, ok=False)
            if result.returncode:
                raise DeploymentError("Services could not be started. Check fixed project logs and retry.")
            self._wait_healthy(("postgres", *others), deadline, tracker)

    def migrate_step(self, name, *extra, **kwargs):
        return self.web("operator", name, *ROLE_FLAGS, *KEY_FLAG, *extra, **kwargs)

    def migrate(self):
        self.check_images()
        if self.state()["migrated"]:
            return
        self.up("postgres")
        identity = self.web("identity", "status", "--schema-profile", "identity", ok=False)
        sources = self.web("identity", "status", "--schema-profile", "sources", ok=False)
        if identity.returncode and sources.returncode:
            self.migrate_step("migrate-identity")
        self.detect_socket()
        self.operator("migrate-proven", "--manifest", "/run/context-manifest.json", proof=True)
        proof = ("--source-proof-file", OPERATOR + "/source-proof.json")
        self.web("sources", "catalog-apply", *ROLE_FLAGS, *KEY_FLAG, *CATALOG_FLAG, *proof,
                 "--expected-catalog-revision", "1", proof=True)
        self.operator("catalog", full=True)
        self.update_state(migrated=True)

    def admin(self):
        self.check_images()
        state = self.state()
        if (not state["migrated"] or state["ingestion_installed"] or state["quarantined"]
                or state.get("schema_step") is not None):
            raise DeploymentError("Admin requires a migrated sources-only project.")
        self.up(*SETUP_SERVICES)
        token = parsed(self.operator("arm"))["token"]
        self.update_state(setup_armed=True)
        print(self.origin + "/setup?token=" + token)

    def ensure_market(self, state):
        if state.get("market_provisioned"):
            return
        image = self.settings["images"]["operator"]["id"]
        root_bootstrap(self, image, self.name + "-market-directory", "market-directory")
        self.operator("market-provision", full=True)

    def start(self, reference_fetch=None, market_config=None, refresh_config=None):
        self.check_images()
        state = self.state()
        if state["quarantined"]:
            raise DeploymentError("Restored instance is quarantined.")
        if not state["migrated"]:
            raise DeploymentError("Run migrate and finish setup first.")
        if self.settings.get("schema_target") != REVISION:
            raise DeploymentError("Images do not match this checkout; run upgrade.")
        configuration = {}
        if market_config is not None:
            configuration["market"] = read_config_file(market_config)
        if refresh_config is not None:
            configuration["refresh"] = read_config_file(refresh_config)
        self.up("postgres")
        revision = self.revision()
        positions = {target: index for index, (target, _, _) in enumerate(INGESTION_CHAIN)}
        if revision not in positions:
            raise DeploymentError("Unexpected schema revision; no migration was run.")
        current = positions[revision]
        recorded = state.get("schema_step")
        if recorded is not None:
            if recorded not in positions:
                raise DeploymentError("Recorded schema step is not in the ingestion chain.")
            if positions[recorded] > current:
                raise DeploymentError("Recorded schema step is ahead of the database.")
        if current == 0:
            status = parsed(self.web("identity", "status", "--schema-profile", "sources"))
            if not status["bootstrap_closed"]:
                raise DeploymentError("Finish setup first.")
        self.ensure_market(state)
        if configuration:
            payload = {"market": configuration.get("market"), "refresh": configuration.get("refresh")}
            self.operator("market-config", full=True, data=json.dumps(payload).encode())
        if reference_fetch is not None and reference_fetch != self.settings["reference_fetch"]:
            self.settings["reference_fetch"] = reference_fetch
            self.persist()
        if configuration or not self.settings["reference_fetch"]:
            self.compose("stop", MARKET_SERVICE)
        remaining = INGESTION_CHAIN[current + 1:]
        if remaining:
            self.compose("stop", *SETUP_SERVICES)
            self.compose("rm", "--force", *SETUP_SERVICES)
            for target, migration, market in remaining:
                extra = (*WORKER_FLAG, *CATALOG_FLAG, *(MARKET_FLAG if market else ()))
                self.migrate_step(migration, *extra)
                self.update_state(schema_step=target)
            if not state["ingestion_installed"]:
                self.update_state(ingestion_installed=True)
        elif current == len(INGESTION_CHAIN) - 1 and not state["ingestion_installed"]:
            self.update_state(ingestion_installed=True)
        self.operator("worker", full=True)
        self.detect_socket()
        if not state["activated"]:
            self.operator("readiness-clear", full=True)
            overlay = {"import-launcher": {"volumes": [dict(
                type="volume", source="secrets", target="/run/readiness", volume={"subpath": "readiness"})]}}
            result = self.compose("run", "--rm", "--no-deps", "-T", "import-launcher", "readiness",
                                  "--config", SECRETS + "/launcher/launcher.json", "--output",
                                  "/run/readiness/receipt.json", overlay=overlay, ok=False)
            if result.returncode:
                raise DeploymentError(readiness_message(result))
            self.migrate_step("activate-ingestion", *WORKER_FLAG, *MARKET_FLAG, "--wrapper-profiles-file",
                              OPERATOR + "/profiles.json", "--native-readiness-file", "/run/readiness/receipt.json",
                              "--instance-id", self.settings["instance_id"], "--worker-id", self.settings["worker_id"],
                              "--credential-epoch", self.settings["credential_epoch"], readiness=True)
            self.update_state(activated=True)
        if not self.settings["reference_fetch"]:
            config = parsed(self.compose("config", "--format", "json"))
            overlay = {"api": {"command": config["services"]["api"]["command"] + ["--no-reference-fetch"]}}
            services = ACTIVE_SERVICES
        else:
            overlay = None
            services = (*ACTIVE_SERVICES, MARKET_SERVICE)
        self.up(*services, overlay=overlay)

    def status(self):
        running = self.compose("ps", "--services", "--status", "running").stdout.decode().splitlines()
        self.state()
        revision = self.revision() if "postgres" in running else None
        client = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        health = {}
        for endpoint in ("/healthz", "/readyz"):
            try:
                with client.open(self.origin + endpoint, timeout=2) as response:
                    health[endpoint] = response.status
            except urllib.error.HTTPError as error:
                health[endpoint] = error.code
            except OSError:
                health[endpoint] = None
        print(json.dumps(dict(services=running, health=health, schema_revision=revision,
                              reference_fetch=self.settings["reference_fetch"])))

    def upgrade(self, reference_fetch=None):
        child = self.settings["images"]["child"]
        if child is None:
            raise DeploymentError("Restored instance is quarantined.")
        if image_id(child["id"], required=False) is None:
            raise DeploymentError("Pinned child image missing.")
        state = self.state()
        if not state["migrated"]:
            raise DeploymentError("Run migrate and finish setup first.")
        self.up("postgres")
        revision = self.revision()
        positions = {target: index for index, (target, _, _) in enumerate(INGESTION_CHAIN)}
        if revision not in positions:
            raise DeploymentError("Unexpected schema revision; no migration was run.")
        if revision == INGESTION_CHAIN[0][0]:
            status = parsed(self.web("identity", "status", "--schema-profile", "sources"))
            if not status["bootstrap_closed"]:
                raise DeploymentError("Finish setup first.")
        previous_manifest = self.settings["context_manifest"]
        self.settings.update(build(self.name, child=child))
        # Keep the context manifest that attests the child installed at init.
        self.settings["context_manifest"] = previous_manifest
        self.compose("stop")
        if reference_fetch is not None:
            self.settings["reference_fetch"] = reference_fetch
        self.persist()
        self.start()

    @contextmanager
    def stream_operator(self, action, *, stdin=None, stdout=None):
        with self.compose_args() as args, tempfile.TemporaryFile() as errors:
            with subprocess.Popen(["docker", *args, "run", "--rm", "--no-deps", "-T",
                                   "operator", action], env=self.environment(),
                                  stdin=stdin, stdout=stdout, stderr=errors) as process:
                try:
                    yield process
                except BaseException:
                    process.kill()
                    raise
                code = process.wait()
                if code:
                    errors.seek(0)
                    if b"restore_key_mismatch" in errors.read(16384):
                        raise DeploymentError("Restore instance key does not match; target remains quarantined.")
                    raise DeploymentError("Backup or restore stream failed.")

    def backup(self, output):
        self.check_images()
        if not self.state()["activated"]:
            raise DeploymentError("Backup requires an activated V2 project.")
        output.mkdir(mode=0o700)
        try:
            with self.stream_operator("backup-stream", stdout=subprocess.PIPE) as process:
                unpack_backup(process.stdout, output)
            print("Backup written. Export the instance key separately.")
        except BaseException:
            for filename in BACKUP_FILES:
                (output / filename).unlink(missing_ok=True)
            output.rmdir()
            raise

    def export_key(self, output):
        self.check_images()
        if any(all((directory / name).exists() for name in BACKUP_FILES)
               for directory in output.resolve().parents):
            raise DeploymentError("Keep the key outside the backup directory.")
        fd = os.open(output, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
        try:
            with os.fdopen(fd, "wb") as stream:
                with self.stream_operator("export-key", stdout=stream):
                    pass
                if os.fstat(stream.fileno()).st_size != 32:
                    raise DeploymentError("Instance key export failed.")
        except BaseException:
            output.unlink(missing_ok=True)
            raise
        print("Instance key exported.")

    def restore(self, args):
        source = args.source.resolve(strict=True)
        if args.source.is_symlink() or args.key_file.resolve(strict=True).is_relative_to(source):
            raise DeploymentError("Use a separate private instance key file.")
        key = read_private(args.key_file, 32)
        if len(key) != 32:
            raise DeploymentError("Use a separate 32-byte instance key file with mode 0600.")
        backup_receipt(source)
        if not (source / "ingestion.dump").is_file() or (source / "ingestion.dump").is_symlink():
            raise DeploymentError("Backup archive missing or invalid.")
        initialize(self, args, restore=True)
        self.operator("import-key", data=key, full=True)
        with self.stream_operator("restore-stream", stdin=subprocess.PIPE, stdout=subprocess.PIPE) as process:
            pack_backup(source, process.stdin)
            process.stdin.close()
            result = process.stdout.read(16384)
        print(json.dumps(json.loads(result)))


def initialize(project, args, *, restore=False):
    if project.path.parent.exists() or command("volume", "ls", "-q", "--filter",
            "label=com.docker.compose.project=" + project.name).stdout.strip():
        raise DeploymentError("V2 project already exists.")
    if not 1 <= args.port <= 65535:
        raise DeploymentError("Invalid loopback port.")
    bind_available(args.port)
    db_subnet, postgres_ip = select_subnet(args.db_subnet)
    engine_info()
    require_postgres()
    postgres_uid, postgres_gid = pg_user(project.name)
    project.settings = dict(port=args.port, db_subnet=db_subnet, postgres_ip=postgres_ip,
                            postgres_uid=postgres_uid, postgres_gid=postgres_gid,
                            instance_id=str(uuid.uuid4()), worker_id=str(uuid.uuid4()), credential_epoch="1",
                            reference_fetch=True, **build(project.name, restore=restore))
    save_settings(project.path, project.settings, new=True)
    try:
        for volume in VOLUMES:
            command("volume", "create", "--label", "com.docker.compose.project=" + project.name,
                    "--label", "com.docker.compose.volume=" + volume, project.name + "_" + volume)
        image = project.settings["images"]["operator"]["id"]
        root_bootstrap(project, image, project.name + "-secrets-init", "directories",
                       "--pg-uid", postgres_uid, "--pg-gid", postgres_gid)
        project.operator("secrets", *(("--restore",) if restore else ()), full=True,
                         data=json.dumps(project.settings).encode())
        project.up("postgres")
        project.operator("roles", full=True)
    except BaseException:
        print("Volumes are retained. Deliberate removal after stopping and removing the project containers:",
              file=sys.stderr)
        print("docker volume rm", *(project.name + "_" + volume for volume in VOLUMES), file=sys.stderr)
        raise


def parser():
    root = argparse.ArgumentParser(description=__doc__)
    sub = root.add_subparsers(dest="action", required=True)
    for name in ("init", "migrate", "admin", "start", "stop", "status", "upgrade", "backup", "export-key", "restore"):
        item = sub.add_parser(name)
        item.add_argument("--project", default=None if name == "restore" else PROJECT, required=name == "restore")
        if name in ("init", "restore"):
            item.add_argument("--port", type=int, default=PORT)
            item.add_argument("--db-subnet", default=SUBNET)
        if name in ("start", "upgrade"):
            reference = item.add_mutually_exclusive_group()
            reference.add_argument("--reference-fetch", action="store_true", default=None)
            reference.add_argument("--no-reference-fetch", action="store_false", dest="reference_fetch")
        if name == "start":
            item.add_argument("--market-config", type=Path)
            item.add_argument("--refresh-config", type=Path)
        if name in ("backup", "export-key"):
            item.add_argument("--output", type=Path, required=True)
        if name == "restore":
            item.add_argument("--from", dest="source", type=Path, required=True)
            item.add_argument("--key-file", type=Path, required=True)
    return root


def main(argv=None):
    if os.name == "nt":
        print("Run this script from a WSL 2 shell on Windows; native Windows is not supported.", file=sys.stderr)
        return 2
    args = parser().parse_args(argv)
    try:
        project = Project(args.project)
        if args.action == "init":
            initialize(project, args)
            print(project.origin)
            return 0
        if args.action == "restore":
            project.restore(args)
            return 0
        project.load()
        match args.action:
            case "migrate":
                project.migrate()
            case "admin":
                project.admin()
            case "start":
                project.start(args.reference_fetch, args.market_config, args.refresh_config)
                print(project.origin)
            case "stop":
                project.compose("stop")
            case "status":
                project.status()
            case "upgrade":
                project.upgrade(args.reference_fetch)
                print(project.origin)
            case "backup":
                project.backup(args.output)
            case "export-key":
                project.export_key(args.output)
        return 0
    except DeploymentError as error:
        print(str(error), file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError):
        print("Invalid or inaccessible V2 deployment input.", file=sys.stderr)
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
