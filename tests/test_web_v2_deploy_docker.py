"""Opt-in acceptance for a new, claim-scoped V2 Compose deployment."""

from contextlib import contextmanager
from decimal import Decimal
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import stat
import subprocess
import sys
import tempfile
import time
import unittest
from urllib.parse import parse_qs, urlsplit
from uuid import uuid4

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from docker_context import prepare_context
import v2_mvp
from v2_mvp import PROJECT_LABEL, Project


def docker(*args):
    return subprocess.run(["docker", *args], capture_output=True, text=True, check=True, timeout=900).stdout


def resources(project):
    label = f"label=com.docker.compose.project={project}"
    return {
        "containers": docker("ps", "-aq", "--filter", label).splitlines(),
        "volumes": docker("volume", "ls", "-q", "--filter", label).splitlines(),
        "networks": docker("network", "ls", "-q", "--filter", label).splitlines(),
    }


def resource_names(project):
    label = f"label=com.docker.compose.project={project}"
    return {
        "containers": docker("ps", "-a", "--filter", label, "--format", "{{.Names}}").splitlines(),
        "volumes": docker("volume", "ls", "--filter", label, "--format", "{{.Name}}").splitlines(),
        "networks": docker("network", "ls", "--filter", label, "--format", "{{.Name}}").splitlines(),
    }


def cleanup(project):
    found = resources(project)
    for kind, verb, flags in (("containers", "container", ("--force",)), ("networks", "network", ()),
                               ("volumes", "volume", ())):
        if found[kind]:
            docker(verb, "rm", *flags, *found[kind])
    images = set(docker("image", "ls", "-q", "--filter", f"label={PROJECT_LABEL}={project}").splitlines())
    for image in sorted(images):
        item = json.loads(docker("image", "inspect", image))[0]
        tags = item.get("RepoTags") or []
        owned = [tag for tag in tags if tag.startswith(("kurafolio-v2-" + project + "-", project + ":"))]
        if owned:
            docker("image", "rm", *owned)
        elif not tags:
            docker("image", "rm", image)


@unittest.skipUnless(os.environ.get("KURAFOLIO_V2_DEPLOY_TEST") == "1", "V2 deployment acceptance is opt-in")
class V2DeploymentTests(unittest.TestCase):
    def setUp(self):
        import httpx

        isolation = os.environ.get("KURAFOLIO_V2_TEST_ISOLATION_ID", "")
        self.assertRegex(isolation, r"^[a-z0-9][a-z0-9-]{0,25}$")
        self.a = f"kurafolio-v2-test-{isolation}-a"
        self.b = f"kurafolio-v2-test-{isolation}-b"
        self.sqlite = f"kurafolio-test-{isolation}"
        self.port = int(os.environ["KURAFOLIO_V2_TEST_PORT_BASE"])
        if self._testMethodName == "test_legacy_project_upgrade_to_latest_migration":
            self.port += 10
        self.assertTrue(1024 <= self.port <= 65531)
        self.assertFalse(set(range(self.port, self.port + 3)) & {8000, 8001})
        self.origin = f"http://127.0.0.1:{self.port}"
        self.subnet_a = f"10.{self.port // 256 % 256}.{self.port % 254}.0/24"
        self.subnet_b = f"10.{self.port // 256 % 256}.{(self.port + 1) % 254}.0/24"
        work = ROOT / "work"
        work.mkdir(exist_ok=True)
        temporary = tempfile.TemporaryDirectory(dir=work, prefix=isolation + "-deploy-")
        self.addCleanup(temporary.cleanup)
        self.work = Path(temporary.name)
        for project in (self.a, self.b, self.sqlite):
            self.assertFalse(any(resources(project).values()), "Test project already owns Docker resources")
            self.assertFalse((work / "v2" / project).exists(), "Test project settings already exist")
            self.assertFalse(docker("image", "ls", "-q", "--filter", f"label={PROJECT_LABEL}={project}").strip(),
                             "Test project already owns images")
            self.addCleanup(self.remove_project, project)
        self.client = httpx.Client(base_url=self.origin, trust_env=False, timeout=40)
        self.addCleanup(self.client.close)
        self.headers = {}
        self.credentials = {"username": "SyntheticDeploy", "password": secrets.token_urlsafe(32)}

    def remove_project(self, project):
        import shutil

        cleanup(project)
        settings = ROOT / "work/v2" / project
        if settings.is_dir() and not settings.is_symlink():
            shutil.rmtree(settings)

    def cli(self, action, *args, project=None, failure=None, private_failure=False):
        result = subprocess.run(
            [sys.executable, "scripts/v2_mvp.py", action, "--project", project or self.a, *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=900)
        if private_failure:
            self.assertNotEqual(result.returncode, 0, f"{action} unexpectedly succeeded")
            # Assert the entire output without echoing potential secret or archive contents on failure.
            self.assertTrue(result.stdout == "" and result.stderr == failure + "\n",
                            f"{action} emitted output other than its fixed refusal")
        elif failure is None:
            self.assertEqual(result.returncode, 0, f"{action}: {result.stderr.strip()}")
        else:
            self.assertNotEqual(result.returncode, 0, f"{action} unexpectedly succeeded")
            self.assertIn(failure, result.stderr)
        return result.stdout.strip()

    def get(self, path, expected=200, **kwargs):
        response = self.client.get(path, **kwargs)
        self.assertEqual(response.status_code, expected, path)
        return response

    def change(self, method, path, *, status, body=None, content=None, headers=None):
        supplied = self.headers | (headers or {})
        response = self.client.request(method, path, json=body, content=content, headers=supplied)
        self.assertEqual(response.status_code, status, (path, response.json().get("error", {}).get("code")))
        return response.json()

    def nonce(self):
        return str(uuid4())

    def auth_headers(self):
        return {"Origin": self.origin, "X-CSRF-Token": self.get("/api/v2/auth/csrf").json()["csrf_token"]}

    def login(self):
        self.client.cookies.clear()
        self.headers = self.auth_headers()
        logged = self.change("POST", "/api/v2/auth/login", status=200, body=self.credentials)
        self.headers["X-CSRF-Token"] = logged["csrf_token"]

    def prepare_instance(self):
        self.cli("init", "--port", self.port, "--db-subnet", self.subnet_a)
        original = resources(self.a)
        self.cli("init", "--port", self.port, "--db-subnet", self.subnet_a, failure="already exists")
        self.assertEqual(resources(self.a), original)
        self.cli("migrate")
        self.cli("migrate")
        link = self.cli("admin")
        self.assertTrue(bool(re.fullmatch(re.escape(self.origin) + r"/setup\?token=[A-Za-z0-9_-]+", link)),
                        "Admin did not return a valid private setup link")
        markup = self.get("/setup")
        self.assertIn("text/html", markup.headers["Content-Type"])
        self.assertIn("script-src 'self'", markup.headers["Content-Security-Policy"])
        self.assertIn('id="root"', markup.text)
        asset = re.search(r'(?:src|href)="(/assets/[^"]+)"', markup.text)[1]
        self.get(asset)
        self.cli("start", failure="Finish setup first")
        self.assertEqual(json.loads(self.cli("status"))["schema_revision"], "0003_source_lifecycle")
        for method, path in (("POST", "/api/v2/import-sets"),
                             ("PUT", f"/api/v2/import-sets/{self.nonce()}/members/{self.nonce()}/raw")):
            error = self.change(method, path, status=404)
            self.assertEqual(error["error"]["code"], "not_found")
        self.change("POST", "/api/v2/auth/setup", status=201, headers=self.auth_headers(),
                    body=self.credentials | {"setup_token": parse_qs(urlsplit(link).query)["token"][0]})
        return link

    def container_state(self):
        inspect = json.loads(docker("container", "inspect", *resources(self.a)["containers"]))
        return {item["Config"]["Labels"]["com.docker.compose.service"]: item for item in inspect}

    def assert_container_isolation(self, *, refresh_expected=False):
        by_service = self.container_state()
        socket_services = {
            name for name, item in by_service.items()
            if any(m["Destination"] == "/var/run/docker.sock" for m in item["Mounts"])
        }
        self.assertEqual(socket_services, {"import-launcher"})
        for name in ("api", "api-forward", "import-worker", "import-launcher"):
            if name not in by_service:
                continue
            destinations = {m["Destination"] for m in by_service[name]["Mounts"]}
            self.assertNotIn("/run/kurafolio", destinations)
            self.assertNotIn("/run/kurafolio/market", destinations)
        if refresh_expected:
            refresh = by_service["refresh-market"]
            volume_destinations = {m["Destination"] for m in refresh["Mounts"] if m["Type"] == "volume"}
            self.assertEqual(volume_destinations, {"/run/kurafolio/market"})
            self.assertNotIn("/var/run/docker.sock", {m["Destination"] for m in refresh["Mounts"]})
            ports = refresh["NetworkSettings"].get("Ports") or {}
            self.assertTrue(all(binding is None for binding in ports.values()), ports)
            self.assertFalse(refresh["HostConfig"].get("PortBindings") or {})
            self.assertEqual(refresh["State"]["Health"]["Status"], "healthy")
        return by_service

    def stored_config(self):
        program = """
import json, pathlib
print(json.dumps({name: pathlib.Path('/run/kurafolio/market/' + name).read_text()
                  for name in ('market.json', 'refresh.json')}))
"""
        project = Project(self.a)
        project.load()
        return json.loads(project.operator("-c", program, entrypoint="python", full=True).stdout)

    def running_container_ids(self):
        return set(docker("ps", "-q", "--filter", f"label=com.docker.compose.project={self.a}").splitlines())

    def connect_probe(self, name):
        project = Project(name)
        project.load()
        program = """
import json, pathlib, psycopg
results = {}
for label, path in (('runtime', '/run/kurafolio/api/runtime.conninfo'),
                    ('identity', '/run/kurafolio/api/identity.conninfo'),
                    ('worker', '/run/kurafolio/worker/worker.conninfo'),
                    ('market', '/run/kurafolio/market/market.conninfo')):
    try:
        with psycopg.connect(pathlib.Path(path).read_text(), connect_timeout=3) as connection:
            connection.execute('SELECT 1')
        results[label] = True
    except Exception:
        results[label] = False
print(json.dumps(results))
"""
        return json.loads(project.operator("-c", program, entrypoint="python", full=True).stdout)

    def setup_instance(self):
        self.prepare_instance()
        self.cli("start", "--no-reference-fetch")
        state = json.loads(self.cli("status"))
        self.assertEqual(state["schema_revision"], "0010_import_scale")
        self.assertEqual(set(state["services"]), {"postgres", "api", "api-forward", "import-worker", "import-launcher"})
        self.assertEqual(state["health"], {"/healthz": 200, "/readyz": 200})
        self.assert_container_isolation()

    def poll(self, path, needed):
        for _ in range(44):
            value = self.get(path).json()
            if value["state"] in needed and value["preview_id"]:
                return value
            self.assertNotIn(value["state"], ("REJECTED", "EXPIRED", "CANCELLED"),
                             [member["error_code"] for member in value["members"]])
            time.sleep(1)
        self.fail("The synthetic import did not reach a preview.")

    def imported_receipt(self):
        self.login()
        catalog = self.get("/api/v2/sources").json()
        capability = next(item for item in catalog["items"] if item["plugin_id"] == "wealthsimple")["capabilities"][0]
        installation = capability["active_installation_id"]
        base = {"expected_realm": catalog["realm"], "expected_revision": "0", "installation_id": installation}
        self.change("PUT", "/api/v2/sources/wealthsimple/capabilities/FILE_IMPORT", status=200,
                    body=base | {"enabled": True, "operation_id": self.nonce()})
        connection = self.change("POST", "/api/v2/source-connections", status=201, body=base | {
            "plugin_id": "wealthsimple", "capability": "FILE_IMPORT", "operation_id": self.nonce(),
            "display_label": "Synthetic holdings", "parser_source_alias": None,
        })["resource"]["id"]
        raw = (ROOT / "examples/data/wealthsimple-holdings.csv").read_bytes()
        created = self.change("POST", "/api/v2/import-sets", status=201, body={
            "operation_id": self.nonce(), "members": [{"connection_id": connection, "installation_id": installation,
                "format_version": "wealthsimple-holdings-footer-v1", "declared_bytes": len(raw)}],
        })
        path = f"/api/v2/import-sets/{created['id']}"
        self.change("PUT", f"{path}/members/{created['members'][0]['id']}/raw", status=202,
                    content=raw, headers={"Content-Type": "application/octet-stream"})
        mapping = self.poll(path, {"NEEDS_MAPPING"})
        preview = self.get("/api/v2/import-previews/" + mapping["preview_id"]).json()
        rows = list(preview["rows"])
        while preview.get("next_cursor"):
            preview = self.get("/api/v2/import-previews/" + mapping["preview_id"],
                               params={"cursor": preview["next_cursor"]}).json()
            rows.extend(preview["rows"])
        candidates = [row["candidate"] for row in rows if row["type"] == "target_candidate"
                      and row["candidate"]["target"]["mode"] == "proposed"]
        self.assertTrue(candidates)
        self.change("PUT", path + "/decisions", status=202, body={"set_id": created["id"], "decisions": {
            "version": 1, "operation_id": self.nonce(), "expected_set_revision": mapping["revision"],
            "mappings": [{key: candidate[key] for key in ("member_id", "entity_kind", "local_id", "target")}
                         for candidate in candidates],
            "new_entities": [{"kind": candidate["entity_kind"], "id": candidate["target"]["id"],
                              "version": candidate["target"]["version"], "member_id": candidate["member_id"],
                              "local_id": candidate["local_id"]} for candidate in candidates],
            "authorities": [], "parents": [],
        }})
        ready = self.poll(path, {"READY"})
        preview_path = "/api/v2/import-previews/" + ready["preview_id"]
        preview = self.get(preview_path).json()
        self.assertTrue(preview["can_confirm"])
        return self.change("POST", preview_path + "/confirm", status=200, body={
            "operation_id": self.nonce(), "preview_digest": preview["preview_digest"],
        })

    def securities(self):
        result = self.get("/api/v2/analysis/securities?currency=CAD").json()
        self.assertEqual(result["contract_version"], 1)
        self.assertEqual(len(result["rows"]), 6)
        line = next(item for item in result["lines"] if item["asset_class"] == "securities")
        self.assertEqual({item["currency"]: Decimal(item["amount"]) for item in line["native_known"]},
                         {"CAD": Decimal("440"), "USD": Decimal("125")})
        self.assertEqual((line["value"]["status"], Decimal(line["value"]["known_subtotal"]),
                          line["value"]["counted_count"], line["value"]["position_count"]),
                         ("partial", Decimal("440"), 2, 3))
        beta = next(row for row in result["rows"] if row["instrument"]["ticker"] == "DEMO-B")
        self.assertIn("fx_unavailable", beta["gaps"])
        return {key: value for key, value in result.items() if key not in ("valuation_time", "calculation_id")}

    def sql_state(self, name):
        project = Project(name)
        project.load()
        program = """
import json, pathlib, psycopg
with psycopg.connect(pathlib.Path('/run/kurafolio/operator/operator.conninfo').read_text()) as c:
    result = c.execute('''SELECT incarnation::text, restore_epoch,
        (SELECT count(*) FROM wl_identity.sessions WHERE NOT revoked),
        (SELECT count(*) FROM wl_ingestion.receipts WHERE operation_kind = 'ACCEPT')
        FROM wl_pg.instance_state WHERE id=1''').fetchone()
    print(json.dumps(result))
"""
        return json.loads(project.operator("-c", program, entrypoint="python").stdout)

    @contextmanager
    def sqlite_project(self):
        import httpx

        port = self.port + 2
        origin = f"http://127.0.0.1:{port}"
        image = self.sqlite + ":compose"
        context = self.work / "sqlite-context"
        prepare_context(ROOT, context)
        model = json.loads(docker("compose", "-f", "compose.yaml", "config", "--format", "json"))
        model["name"] = self.sqlite
        model["volumes"] = {"wealth-data": {"name": self.sqlite + "-data"}}
        model["networks"] = {"default": {}}
        web = model["services"]["web"]
        web["image"] = image
        web.pop("build")
        web["pull_policy"] = "never"
        web["ports"] = [{"host_ip": "127.0.0.1", "target": 8000, "published": str(port), "protocol": "tcp"}]
        web["environment"]["KURAFOLIO_PUBLIC_ORIGIN"] = origin
        web["healthcheck"].update(interval="1s", start_period="1s")
        del model["services"]["worker"]
        file = self.work / "sqlite.json"
        file.write_text(json.dumps(model))
        docker("build", "--pull=false", "--label", f"{PROJECT_LABEL}={self.sqlite}", "-t", image, str(context))
        subprocess.run(["docker", "compose", "-p", self.sqlite, "-f", str(file), "run",
                        "--rm", "--no-deps", "-T", "web", "init-owner", "--password-stdin"],
                       input=secrets.token_urlsafe(32) + "\n", capture_output=True, text=True,
                       check=True, timeout=60)
        docker("compose", "-p", self.sqlite, "-f", str(file), "up", "-d", "--wait", "--wait-timeout", "90")
        with httpx.Client(base_url=origin, trust_env=False) as client:
            before = resources(self.sqlite)
            cid = before["containers"][0]
            started = docker("inspect", "--format", "{{.State.StartedAt}}", cid)
            self.assertEqual(client.get("/healthz").status_code, 200)
            yield
            self.assertEqual(client.get("/healthz").status_code, 200)
            self.assertEqual(resources(self.sqlite), before)
            self.assertEqual(docker("inspect", "--format", "{{.State.StartedAt}}", cid), started)
            self.assertTrue(set(resources(self.a)["volumes"]).isdisjoint(before["volumes"]))

    def test_first_run_import_restart_upgrade_and_restore(self):
        """AC-OPS-021-01, AC-OPS-021-02, AC-OPS-021-03, AC-OPS-021-04, AC-OPS-021-05,
        AC-OPS-107-01, AC-OPS-107-04, AC-OPS-107-07, AC-OPS-107-08, AC-OPS-107-09, AC-OPS-107-10."""
        proof_filter = "label=kurafolio.test=source-content-proof"
        proofs = set(docker("ps", "-aq", "--filter", proof_filter).splitlines())
        self.setup_instance()
        self.assertEqual(set(docker("ps", "-aq", "--filter", proof_filter).splitlines()), proofs)
        receipt = self.imported_receipt()
        receipt_path = "/api/v2/import-receipts/" + receipt["id"]
        analysis = self.securities()
        project = Project(self.a)
        project.load()
        for label in ("kurafolio.launcher.instance", "kurafolio.readiness.instance"):
            self.assertFalse(docker("ps", "-aq", "--filter", f"label={label}={project.settings['instance_id']}").strip())
        child = project.settings["images"]["child"]
        with self.sqlite_project():
            self.cli("stop")
            self.cli("start")
            v2 = resource_names(self.a)
            sqlite = resource_names(self.sqlite)
            for kind, names in v2.items():
                self.assertTrue(names, kind)
                self.assertTrue(all(name.startswith(self.a) for name in names), kind)
                self.assertTrue(set(names).isdisjoint(sqlite[kind]), kind)
        self.login()
        self.assertEqual(self.get(receipt_path).json(), receipt)
        self.assertEqual(self.securities(), analysis)

        configured = self.work / "config"
        configured.mkdir(mode=0o700)
        market_file = configured / "market.json"
        refresh_file = configured / "refresh.json"
        market_text = '{"provider":"none","cache_seconds":120}'
        refresh_text = '{"btc":false}'
        market_file.write_text(market_text)
        refresh_file.write_text(refresh_text)
        self.cli("start", "--reference-fetch", "--market-config", market_file,
                 "--refresh-config", refresh_file)
        self.assertEqual(self.get("/healthz").status_code, 200)
        self.assertEqual(self.get("/readyz").status_code, 200)
        self.assertTrue(self.get("/api/v2/market/status").json()["refresh_available"])
        self.assert_container_isolation(refresh_expected=True)
        stored = {"market.json": market_text, "refresh.json": refresh_text}
        self.assertEqual(self.stored_config(), stored)
        invalid_files = {
            "unknown.json": ("market", b'{"unknown": true}'),
            "range.json": ("refresh", b'{"lease_seconds": 10}'),
            "terms.json": ("market", b'{"provider":"unofficial-yahoo-chart"}'),
            "large.json": ("market", b'{"provider":"none"}' + b" " * 4096),
        }
        running = self.running_container_ids()
        running_services = set(json.loads(self.cli("status"))["services"])
        self.assertIn("refresh-market", running_services)
        for filename, (kind, payload) in invalid_files.items():
            with self.subTest(invalid=filename):
                path = configured / filename
                path.write_bytes(payload)
                option = "--market-config" if kind == "market" else "--refresh-config"
                self.cli("start", option, path, failure="invalid_config")
                self.assertEqual(self.running_container_ids(), running)
                self.assertEqual(self.stored_config(), stored)
                self.assertEqual(set(json.loads(self.cli("status"))["services"]), running_services)
        self.cli("stop")
        self.assertEqual(self.stored_config(), stored)
        self.cli("start")
        self.assertEqual(self.stored_config(), stored)
        self.cli("start", "--no-reference-fetch")
        stopped = json.loads(self.cli("status"))
        self.assertEqual(stopped["schema_revision"], "0010_import_scale")
        self.assertNotIn("refresh-market", stopped["services"])
        self.assertEqual(self.stored_config(), stored)
        self.cli("start")
        self.assertNotIn("refresh-market", json.loads(self.cli("status"))["services"])
        self.assertEqual(self.stored_config(), stored)

        self.cli("upgrade")
        project.load()
        self.assertEqual(project.settings["images"]["child"], child)
        self.assertFalse(project.settings["reference_fetch"])
        status = json.loads(self.cli("status"))
        self.assertEqual(status["schema_revision"], "0010_import_scale")
        self.assertEqual(status["health"], {"/healthz": 200, "/readyz": 200})
        self.assertNotIn("refresh-market", status["services"])
        self.assertEqual(self.stored_config(), stored)
        self.login()
        self.assertEqual(self.get(receipt_path).json(), receipt)
        self.assertEqual(self.securities(), analysis)
        backup, key = self.work / "backup", self.work / "instance.key"
        self.cli("backup", "--output", backup)
        self.cli("export-key", "--output", key)
        self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o700)
        self.assertEqual(stat.S_IMODE(key.stat().st_mode), 0o600)
        self.assertEqual({p.name for p in backup.iterdir()}, {"ingestion.dump", "manifest.json", "receipt.json"})
        source = self.sql_state(self.a)
        self.assertGreater(source[2], 0)
        self.assertEqual(source[3], 1)
        restore = ("--from", backup, "--key-file", key, "--port", self.port + 1, "--db-subnet", self.subnet_b)
        receipt_file = backup / "receipt.json"
        original = receipt_file.read_bytes()
        self.assertEqual(json.loads(original)["manifest_sha256"], hashlib.sha256((backup / "manifest.json").read_bytes()).hexdigest())
        receipt_file.write_text(json.dumps({"manifest_sha256": "0" * 64}))
        self.cli("restore", *restore, project=self.b, failure="Invalid or inaccessible")
        self.assertFalse(any(resources(self.b).values()))
        receipt_file.write_bytes(original)
        restored = json.loads(self.cli("restore", *restore, project=self.b))
        self.assertEqual(restored, {"schema_revision": "0010_import_scale", "ready": False, "quarantined": True})
        target = self.sql_state(self.b)
        self.assertNotEqual(target[0], source[0])
        self.assertEqual(target[1:], [source[1] + 1, 0, source[3]])
        self.assertEqual(self.connect_probe(self.b),
                         {"runtime": False, "identity": False, "worker": False, "market": False})
        before = resources(self.b)
        self.cli("restore", *restore, project=self.b, failure="already exists")
        self.assertEqual(resources(self.b), before)
        self.assertEqual(self.sql_state(self.b), target)
        self.cli("start", project=self.b, failure="quarantined")
        self.remove_project(self.b)
        key.write_bytes(secrets.token_bytes(32))
        self.cli("restore", *restore, project=self.b, private_failure=True,
                 failure="Restore instance key does not match; target remains quarantined.")
        self.assertEqual(json.loads(self.cli("status", project=self.b))["services"], ["postgres"])
        docker("image", "rm", child["id"])
        before = resources(self.a)
        self.cli("upgrade", failure="Pinned child image missing")
        self.assertEqual(resources(self.a), before)
        self.assertEqual(self.get(receipt_path).json(), receipt)

    def test_legacy_project_upgrade_to_latest_migration(self):
        """AC-OPS-107-03: a stuck 0007 project refuses start and upgrade repairs it to 0010."""
        self.prepare_instance()
        project = Project(self.a)
        project.load()
        child_id = project.settings["images"]["child"]["id"]
        project.compose("stop", *v2_mvp.SETUP_SERVICES)
        project.compose("rm", "--force", *v2_mvp.SETUP_SERVICES)
        for target, migration in (("0004_ingestion", "migrate-ingestion"),
                                  ("0005_invite_status", "migrate-invite-status"),
                                  ("0006_user_preferences", "migrate-preferences"),
                                  ("0007_account_closures", "migrate-account-closures")):
            project.migrate_step(migration, *v2_mvp.WORKER_FLAG, *v2_mvp.CATALOG_FLAG)
            project.update_state(schema_step=target)
        project.update_state(ingestion_installed=True)
        drop_role = """
import json, pathlib, psycopg
state = json.loads(pathlib.Path('/run/kurafolio/operator/state.json').read_text())
options = dict(host=state['settings']['postgres_ip'], port=5432, sslmode='disable', user='postgres',
               dbname='postgres', connect_timeout=5)
options['password'] = pathlib.Path('/run/kurafolio/operator/bootstrap.secret').read_text()
with psycopg.connect(**options, autocommit=True) as connection:
    connection.execute('REVOKE ALL ON DATABASE kurafolio_v2 FROM kf_market')
    connection.execute('DROP ROLE kf_market')
"""
        project.operator("-c", drop_role, entrypoint="python")
        docker("run", "--rm", "--pull", "never", "--name", self.a + "-legacy-market-rm",
               "--label", f"{PROJECT_LABEL}={self.a}", "--network", "none", "--read-only",
               "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "FOWNER",
               "--cap-add", "DAC_OVERRIDE", "--security-opt", "no-new-privileges:true",
               "--mount", f"type=volume,source={self.a}_secrets,target=/run/kurafolio",
               "--entrypoint", "python", project.settings["images"]["operator"]["id"], "-c",
               "import shutil; shutil.rmtree('/run/kurafolio/market')")
        project.settings.pop("schema_target", None)
        project.settings["reference_fetch"] = False
        v2_mvp.save_settings(project.path, project.settings, new=False)
        strip_state = """
import json, os, pathlib, tempfile
path = pathlib.Path('/run/kurafolio/operator/state.json')
data = json.loads(path.read_text())
data['settings'].pop('schema_target', None)
data['settings']['reference_fetch'] = False
data.pop('market_provisioned', None)
with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as stream:
    temp = pathlib.Path(stream.name)
    try:
        stream.write(json.dumps(data, sort_keys=True, separators=(',', ':')).encode())
        stream.flush()
        os.fsync(stream.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)
"""
        project.operator("-c", strip_state, entrypoint="python")
        state = project.state()
        self.assertNotIn("schema_target", project.settings)
        self.assertNotIn("market_provisioned", state)
        before = resources(self.a)
        self.cli("start", failure="Images do not match this checkout; run upgrade.")
        self.assertEqual(resources(self.a), before)
        self.cli("upgrade")
        project.load()
        self.assertEqual(project.settings["images"]["child"]["id"], child_id)
        self.assertEqual(project.settings["schema_target"], v2_mvp.REVISION)
        state = project.state()
        self.assertTrue(state["activated"])
        self.assertTrue(state["market_provisioned"])
        status = json.loads(self.cli("status"))
        self.assertEqual(status["schema_revision"], "0010_import_scale")
        self.assertEqual(status["health"], {"/healthz": 200, "/readyz": 200})
        self.login()
        self.assertEqual(self.get("/healthz").status_code, 200)
