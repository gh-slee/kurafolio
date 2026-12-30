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
import tarfile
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
        elif self._testMethodName == "test_0010_project_upgrade_to_latest_and_restore":
            self.port += 4
        elif self._testMethodName == "test_ac_mkt_009c_active_0011_project_upgrade":
            self.port += 6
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
        for build in sorted((ROOT / "work").glob(project + "-build-*")):
            if build.is_dir() and not build.is_symlink():
                shutil.rmtree(build)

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
        self.assert_wrong_password_refused()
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

    def assert_wrong_password_refused(self):
        project = Project(self.a)
        project.load()
        setup_program = r'''
import hashlib, json, os, pathlib, secrets, psycopg
from psycopg.conninfo import conninfo_to_dict, make_conninfo
market = pathlib.Path('/run/kurafolio/market')
original = (market / 'market.conninfo').read_bytes()
original_path = market / 'market.conninfo.test-orig'
fd = os.open(original_path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, 'wb') as stream:
    stream.write(original)
values = conninfo_to_dict(original.decode())
wrong_password = 'wrong-' + secrets.token_urlsafe(24)
wrong = make_conninfo(**dict(values, password=wrong_password)).encode()
temp = market / '.market.conninfo.test.tmp'
fd = os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600)
with os.fdopen(fd, 'wb') as stream:
    stream.write(wrong)
temp.replace(market / 'market.conninfo')
try:
    with psycopg.connect(**dict(values, password=wrong_password, dbname='postgres', connect_timeout=5)) as probe:
        probe.execute('SELECT 1')
    wrong_text_class = 'connected'
except psycopg.OperationalError as error:
    text = str(error)
    if 'password authentication failed for user' in text:
        wrong_text_class = 'password_authentication_failed'
    elif 'is not permitted to log in' in text:
        wrong_text_class = 'not_permitted_to_log_in'
    else:
        wrong_text_class = 'other_operational_error'
except Exception:
    wrong_text_class = 'other_exception'
state = json.loads(pathlib.Path('/run/kurafolio/operator/state.json').read_text())
options = dict(host=state['settings']['postgres_ip'], port=5432, sslmode='disable', user='postgres', dbname='postgres', connect_timeout=5)
options['password'] = pathlib.Path('/run/kurafolio/operator/bootstrap.secret').read_text()
with psycopg.connect(**options, autocommit=True) as connection:
    connection.execute('REVOKE CONNECT ON DATABASE kurafolio_v2 FROM kf_market')
    privilege = connection.execute("SELECT pg_catalog.has_database_privilege('kf_market','kurafolio_v2','CONNECT')").fetchone()[0]
    role_digest = connection.execute("SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.row_to_json(r)::text,'UTF8')),'hex') FROM (SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, rolbypassrls, rolconnlimit, rolpassword, rolvaliduntil FROM pg_catalog.pg_authid WHERE rolname='kf_market') r").fetchone()[0]
print(json.dumps({'original_digest': hashlib.sha256(original).hexdigest(), 'wrong_digest': hashlib.sha256(wrong).hexdigest(), 'role_digest': role_digest, 'privilege': bool(privilege), 'wrong_text_class': wrong_text_class}))
'''
        first = json.loads(project.operator("-c", setup_program, entrypoint="python", full=True).stdout)
        self.assertIs(first["privilege"], False)
        self.assertEqual(first["wrong_text_class"], "password_authentication_failed")
        print("WRONG_PASSWORD_TEXT_CLASS " + first["wrong_text_class"], flush=True)
        result = project.operator("market-provision", full=True, ok=False)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("migration_role_required", result.stderr.decode())
        probe_program = r'''
import hashlib, json, pathlib, psycopg
market_file = pathlib.Path('/run/kurafolio/market/market.conninfo').read_bytes()
state = json.loads(pathlib.Path('/run/kurafolio/operator/state.json').read_text())
options = dict(host=state['settings']['postgres_ip'], port=5432, sslmode='disable', user='postgres', dbname='postgres', connect_timeout=5)
options['password'] = pathlib.Path('/run/kurafolio/operator/bootstrap.secret').read_text()
with psycopg.connect(**options) as connection:
    connection.read_only = True
    privilege = connection.execute("SELECT pg_catalog.has_database_privilege('kf_market','kurafolio_v2','CONNECT')").fetchone()[0]
    role_digest = connection.execute("SELECT pg_catalog.encode(pg_catalog.sha256(pg_catalog.convert_to(pg_catalog.row_to_json(r)::text,'UTF8')),'hex') FROM (SELECT rolname, rolsuper, rolinherit, rolcreaterole, rolcreatedb, rolcanlogin, rolreplication, rolbypassrls, rolconnlimit, rolpassword, rolvaliduntil FROM pg_catalog.pg_authid WHERE rolname='kf_market') r").fetchone()[0]
print(json.dumps({'file_digest': hashlib.sha256(market_file).hexdigest(), 'role_digest': role_digest, 'privilege': bool(privilege)}))
'''
        second = json.loads(project.operator("-c", probe_program, entrypoint="python", full=True).stdout)
        self.assertEqual(second, {"file_digest": first["wrong_digest"],
                                  "role_digest": first["role_digest"], "privilege": False})
        restore_program = r'''
import os, pathlib
market = pathlib.Path('/run/kurafolio/market')
original = (market / 'market.conninfo.test-orig').read_bytes()
(market / 'market.conninfo').write_bytes(original)
os.unlink(market / 'market.conninfo.test-orig')
'''
        project.operator("-c", restore_program, entrypoint="python", full=True)
        restored = project.operator("market-provision", full=True)
        self.assertEqual(restored.returncode, 0)
        third = json.loads(project.operator("-c", probe_program, entrypoint="python", full=True).stdout)
        self.assertEqual(third, {"file_digest": first["original_digest"],
                                 "role_digest": first["role_digest"], "privilege": True})

    def lease_state(self):
        project = Project(self.a)
        project.load()
        program = r'''
import json, pathlib, psycopg
state = json.loads(pathlib.Path('/run/kurafolio/operator/state.json').read_text())
options = dict(host=state['settings']['postgres_ip'], port=5432, sslmode='disable', user='postgres', dbname='kurafolio_v2', connect_timeout=5)
options['password'] = pathlib.Path('/run/kurafolio/operator/bootstrap.secret').read_text()
with psycopg.connect(**options) as connection:
    connection.read_only = True
    row = connection.execute("SELECT holder::text, extract(epoch FROM lease_expires_at)::text, COALESCE(lease_expires_at > pg_catalog.clock_timestamp(), false), COALESCE(extract(epoch FROM lease_expires_at - pg_catalog.clock_timestamp()), 0) FROM wl_market.runner WHERE id=1").fetchone()
print(json.dumps({'holder': row[0], 'expires_at': row[1], 'live': bool(row[2]), 'remaining': float(row[3])}))
'''
        result = project.operator("-c", program, entrypoint="python", ok=False)
        if result.returncode:
            raise AssertionError(
                f"lease_state failed ({result.returncode}): stdout={result.stdout.decode(errors='replace')!r} "
                f"stderr={result.stderr.decode(errors='replace')!r}")
        return json.loads(result.stdout)

    def refresh_container(self):
        ids = docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={self.a}",
                     "--filter", "label=com.docker.compose.service=refresh-market").splitlines()
        if not ids:
            return None
        return json.loads(docker("container", "inspect", ids[0]))[0]

    def timed_start(self, args, *, expect_success=True, expected_message=None,
                    exact_exit_message=False):
        started = time.monotonic()
        result = subprocess.run(
            [sys.executable, "scripts/v2_mvp.py", "start", "--project", self.a, *map(str, args)],
            cwd=ROOT, capture_output=True, text=True, timeout=900)
        elapsed = time.monotonic() - started
        if expect_success:
            self.assertEqual(result.returncode, 0, result.stderr.strip())
            self.assertEqual(result.stdout.strip(), self.origin)
        else:
            self.assertNotEqual(result.returncode, 0, "start unexpectedly succeeded")
            self.assertEqual(result.stdout, "")
            if expected_message is not None:
                if exact_exit_message:
                    self.assertEqual(result.stderr.strip(), expected_message)
                else:
                    self.assertIn(expected_message, result.stderr)
        return result, elapsed

    def observed_start(self, args, old_holder, *, expect_success):
        process = subprocess.Popen(
            [sys.executable, "scripts/v2_mvp.py", "start", "--project", self.a, *map(str, args)],
            cwd=ROOT, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        started = time.monotonic()
        observations = []
        while process.poll() is None:
            container = self.refresh_container()
            if container and container.get("State", {}).get("Running"):
                status = container.get("State", {}).get("Health", {}).get("Status")
                if status not in observations:
                    observations.append(status)
                if status == "healthy":
                    lease = self.lease_state()
                    if lease["live"] and lease["holder"] == old_holder:
                        process.kill()
                        process.communicate()
                        self.fail("refresh-market became healthy while a dead holder's lease was live")
            time.sleep(1)
        stdout, stderr = process.communicate()
        elapsed = time.monotonic() - started
        if expect_success:
            self.assertEqual(process.returncode, 0, stderr.strip())
        else:
            self.assertNotEqual(process.returncode, 0, "start unexpectedly succeeded")
            self.assertIn("Services did not become healthy", stderr)
        self.assertTrue(observations, "did not observe the replacement while the dead lease was live")
        return elapsed, observations, stderr

    def setup_instance(self):
        self.prepare_instance()
        self.cli("start", "--no-reference-fetch")
        state = json.loads(self.cli("status"))
        self.assertEqual(state["schema_revision"], "0012_market_fx")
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

    def measure_refresh_timing(self, configured, clean_start):
        expected_name = "Services did not become healthy: refresh-market. Check fixed project logs and retry."
        results = {}
        clean_lease = self.lease_state()
        self.assertTrue(clean_lease["live"])
        self.assertIsNotNone(clean_lease["holder"])
        results["case1_clean_start"] = {
            "outcome": "success", "elapsed_seconds": round(clean_start, 2),
            "holder": clean_lease["holder"],
        }

        # Case 2: default lease crash, new holder, no healthy while dead lease live.
        default_lease = self.lease_state()
        self.assertTrue(default_lease["live"])
        self.assertIsNotNone(default_lease["holder"])
        self.assertEqual(self.refresh_container()["State"]["Health"]["Status"], "healthy")
        docker("kill", self.refresh_container()["Id"])
        self.assertTrue(self.lease_state()["live"], "host too slow for this case")
        default_crash, default_observations, _ = self.observed_start(
            (), default_lease["holder"], expect_success=True)
        self.assertEqual(self.refresh_container()["State"]["Health"]["Status"], "healthy")
        recovered = self.lease_state()
        self.assertTrue(recovered["live"])
        self.assertNotEqual(recovered["holder"], default_lease["holder"])
        results["case2_default_lease_crash"] = {
            "outcome": "success", "elapsed_seconds": round(default_crash, 2),
            "observations": default_observations,
            "holder_before": default_lease["holder"], "holder_after": recovered["holder"],
        }

        # Case 3: 180-second lease, plain start must fail at 120s with only refresh-market named.
        long_refresh_text = '{"btc":false,"fx":false,"lease_seconds":180}'
        long_file = configured / "long-refresh.json"
        long_file.write_text(long_refresh_text)
        _, long_config = self.timed_start(
            ["--reference-fetch", "--refresh-config", long_file], expect_success=True)
        self.assertEqual(self.refresh_container()["State"]["Health"]["Status"], "healthy")
        long_lease = self.lease_state()
        self.assertTrue(long_lease["live"])
        self.assertGreater(long_lease["remaining"], 150)
        results["case3_long_config_start"] = {
            "outcome": "success", "elapsed_seconds": round(long_config, 2),
            "remaining_seconds": round(long_lease["remaining"], 2),
        }
        killed = self.refresh_container()
        docker("kill", killed["Id"])
        self.assertTrue(self.lease_state()["live"], "host too slow for this case")
        long_failure, long_failed = self.timed_start(
            (), expect_success=False, expected_message=expected_name, exact_exit_message=True)
        after_failure = self.refresh_container()
        self.assertIsNotNone(after_failure)
        after_case3_lease = self.lease_state()
        self.assertTrue(after_case3_lease["live"], "host too slow for this case")
        self.assertEqual(after_case3_lease["holder"], long_lease["holder"])
        results["case3_long_crash_start"] = {
            "outcome": "failed_as_required", "elapsed_seconds": round(long_failed, 2),
            "returncode": long_failure.returncode, "stdout": long_failure.stdout,
            "message": long_failure.stderr.strip(),
            "remaining_seconds_after_exit": round(after_case3_lease["remaining"], 2),
            "dead_lease_still_live_after_exit": True,
        }

        # Case 4: rerun before expiry succeeds, same container ID/StartedAt, new holder.
        before_case4 = self.lease_state()
        self.assertTrue(before_case4["live"] and before_case4["holder"] == long_lease["holder"],
                        "host too slow for this case")
        _, case4 = self.timed_start([], expect_success=True)
        after_case4 = self.refresh_container()
        case4_lease = self.lease_state()
        self.assertTrue(case4_lease["live"])
        self.assertNotEqual(case4_lease["holder"], long_lease["holder"])
        self.assertEqual(after_case4["Id"], after_failure["Id"])
        self.assertEqual(after_case4["State"]["StartedAt"], after_failure["State"]["StartedAt"])
        results["case4_rerun_before_expiry"] = {
            "outcome": "success", "elapsed_seconds": round(case4, 2),
            "remaining_seconds_before_start": round(before_case4["remaining"], 2),
            "holder_before": long_lease["holder"], "holder_after": case4_lease["holder"],
            "same_container": True,
        }

        # Case 5: repeat case 3, then rerun right after holder changes; record Docker health.
        case5_old = self.lease_state()
        self.assertTrue(case5_old["live"])
        self.assertEqual(self.refresh_container()["State"]["Health"]["Status"], "healthy")
        docker("kill", self.refresh_container()["Id"])
        self.assertTrue(self.lease_state()["live"], "host too slow for this case")
        case5_failure, case5_failed = self.timed_start(
            (), expect_success=False, expected_message=expected_name, exact_exit_message=True)
        case5_remaining = self.lease_state()
        self.assertTrue(case5_remaining["live"], "host too slow for this case")
        self.assertEqual(case5_remaining["holder"], case5_old["holder"])
        waiting = time.monotonic()
        while True:
            current = self.lease_state()
            if current["holder"] != case5_old["holder"]:
                break
            time.sleep(2)
        waited = time.monotonic() - waiting
        health_at_rerun = self.refresh_container()["State"]["Health"]["Status"]
        self.assertIn(health_at_rerun, ("unhealthy", "healthy"))
        _, case5_rerun = self.timed_start([], expect_success=True)
        self.assertEqual(self.refresh_container()["State"]["Health"]["Status"], "healthy")
        case5_after = self.lease_state()
        self.assertTrue(case5_after["live"])
        self.assertNotEqual(case5_after["holder"], case5_old["holder"])
        results["case5_rerun_after_expiry"] = {
            "crash_outcome": "failed_as_required", "crash_elapsed_seconds": round(case5_failed, 2),
            "crash_message": case5_failure.stderr.strip(),
            "crash_remaining_seconds_after_exit": round(case5_remaining["remaining"], 2),
            "wait_for_holder_change_seconds": round(waited, 2),
            "health_at_rerun": health_at_rerun,
            "rerun_outcome": "success", "rerun_elapsed_seconds": round(case5_rerun, 2),
            "holder_before": case5_old["holder"], "holder_after": case5_after["holder"],
        }

        # Case 6: once healthy, rerun later leaves container ID and StartedAt unchanged.
        before_case6 = self.refresh_container()
        self.assertEqual(before_case6["State"]["Health"]["Status"], "healthy")
        _, case6 = self.timed_start([], expect_success=True)
        after_case6 = self.refresh_container()
        self.assertEqual(after_case6["Id"], before_case6["Id"])
        self.assertEqual(after_case6["State"]["StartedAt"], before_case6["State"]["StartedAt"])
        self.assertEqual(after_case6["State"]["Health"]["Status"], "healthy")
        results["case6_rerun_later"] = {
            "outcome": "success", "elapsed_seconds": round(case6, 2),
            "unchanged_container_id_and_started_at": True,
        }

        # Case 7: docker stop releases or wait out lease, then restore default lease.
        stopped_at = time.monotonic()
        docker("stop", self.refresh_container()["Id"])
        stop_elapsed = time.monotonic() - stopped_at
        stopped_lease = self.lease_state()
        release_wait = 0.0
        if stopped_lease["live"]:
            release_started = time.monotonic()
            while self.lease_state()["live"]:
                time.sleep(2)
            release_wait = time.monotonic() - release_started
        default_refresh_file = configured / "refresh.json"
        default_refresh_text = default_refresh_file.read_text()
        self.assertEqual(default_refresh_text, '{"btc":false,"fx":false}')
        _, case7 = self.timed_start(
            ["--reference-fetch", "--refresh-config", default_refresh_file], expect_success=True)
        self.assertEqual(self.refresh_container()["State"]["Health"]["Status"], "healthy")
        case7_lease = self.lease_state()
        self.assertTrue(case7_lease["live"])
        self.assertGreater(case7_lease["remaining"], 30)
        self.assertLessEqual(case7_lease["remaining"], 60)
        results["case7_default_lease_restore"] = {
            "stop_elapsed_seconds": round(stop_elapsed, 2),
            "lease_was_live_after_stop": bool(stopped_lease["live"]),
            "lease_expiry_wait_seconds": round(release_wait, 2),
            "outcome": "success", "elapsed_seconds": round(case7, 2),
            "remaining_seconds": round(case7_lease["remaining"], 2),
        }
        print("REFRESH_TIMING " + json.dumps(results, sort_keys=True), flush=True)
        return default_refresh_text, results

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
        refresh_text = '{"btc":false,"fx":false}'
        market_file.write_text(market_text)
        refresh_file.write_text(refresh_text)
        clean_started = time.monotonic()
        self.cli("start", "--reference-fetch", "--market-config", market_file,
                 "--refresh-config", refresh_file)
        clean_start = time.monotonic() - clean_started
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
        final_refresh_text, _ = self.measure_refresh_timing(configured, clean_start)
        self.assertEqual(final_refresh_text, refresh_text)
        stored = {"market.json": market_text, "refresh.json": final_refresh_text}
        self.assertEqual(self.stored_config(), stored)
        self.cli("stop")
        self.assertEqual(self.stored_config(), stored)
        self.cli("start")
        self.assertEqual(self.stored_config(), stored)
        self.cli("start", "--no-reference-fetch")
        stopped = json.loads(self.cli("status"))
        self.assertEqual(stopped["schema_revision"], "0012_market_fx")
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
        self.assertEqual(status["schema_revision"], "0012_market_fx")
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
        self.assertEqual(restored, {"schema_revision": "0012_market_fx", "ready": False, "quarantined": True})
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

    def test_0010_project_upgrade_to_latest_and_restore(self):
        """AC-OPS-107-03, AC-OPS-107-10: a real 0010 project upgrades to the latest revision and restores."""
        old_commit = "5b528e82b68fc39c2683964ce0d291bf0af0db7f"
        archived = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", old_commit + "^{commit}"],
            capture_output=True, text=True)
        if archived.returncode:
            self.fail("Local commit 5b528e8 is required for the 0010 upgrade test; it was not fetched")
        old_root = self.work / "old-0010"
        archive = self.work / "old-0010.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar",
                        "-o", str(archive), old_commit], check=True, timeout=120)
        old_root.mkdir()
        with tarfile.open(archive) as bundle:
            bundle.extractall(old_root, filter="data")
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)

        def old_cli(action, *args, project=None, failure=None):
            result = subprocess.run(
                [sys.executable, "scripts/v2_mvp.py", action, "--project", project or self.a,
                 *map(str, args)],
                cwd=old_root, env=env, capture_output=True, text=True, timeout=1800)
            if failure is None:
                self.assertEqual(result.returncode, 0,
                                 f"old {action}: {result.stderr.strip()}")
            else:
                self.assertNotEqual(result.returncode, 0, f"old {action} unexpectedly succeeded")
                self.assertIn(failure, result.stderr)
            return result.stdout.strip()

        old_cli("init", "--port", self.port, "--db-subnet", self.subnet_a)
        old_cli("migrate")
        link = old_cli("admin")
        self.assertTrue(bool(re.fullmatch(re.escape(self.origin) + r"/setup\?token=[A-Za-z0-9_-]+", link)),
                        "Old 0010 admin did not return a valid private setup link")
        markup = self.get("/setup")
        self.assertIn("text/html", markup.headers["Content-Type"])
        asset = re.search(r'(?:src|href)="(/assets/[^"]+)"', markup.text)[1]
        self.get(asset)
        self.change("POST", "/api/v2/auth/setup", status=201, headers=self.auth_headers(),
                    body=self.credentials | {"setup_token": parse_qs(urlsplit(link).query)["token"][0]})
        old_cli("start", "--no-reference-fetch")
        old_status = json.loads(old_cli("status"))
        self.assertEqual(old_status["schema_revision"], "0010_import_scale")
        self.assertEqual(old_status["health"], {"/healthz": 200, "/readyz": 200})
        receipt = self.imported_receipt()
        old_settings_path = old_root / "work/v2" / self.a / "settings.json"
        old_settings = json.loads(old_settings_path.read_text())
        current_settings_path = ROOT / "work/v2" / self.a / "settings.json"
        v2_mvp.save_settings(current_settings_path, old_settings, new=True)
        old_cli("stop")

        self.cli("upgrade", "--no-reference-fetch")
        project = Project(self.a)
        project.load()
        self.assertEqual(project.settings["schema_target"], v2_mvp.REVISION)
        status = json.loads(self.cli("status"))
        self.assertEqual(status["schema_revision"], "0012_market_fx")
        self.assertEqual(status["health"], {"/healthz": 200, "/readyz": 200})
        self.assertNotIn("refresh-market", status["services"])
        self.login()
        receipt_path = "/api/v2/import-receipts/" + receipt["id"]
        self.assertEqual(self.get(receipt_path).json(), receipt)

        backup, key = self.work / "backup-0010", self.work / "instance-0010.key"
        self.cli("backup", "--output", backup)
        self.cli("export-key", "--output", key)
        restore = ("--from", backup, "--key-file", key, "--port", self.port + 1,
                   "--db-subnet", self.subnet_b)
        restored = json.loads(self.cli("restore", *restore, project=self.b))
        self.assertEqual(restored, {"schema_revision": "0012_market_fx",
                                    "ready": False, "quarantined": True})
        self.assertEqual(self.connect_probe(self.b),
                         {"runtime": False, "identity": False, "worker": False, "market": False})
        self.assertEqual(json.loads(self.cli("status", project=self.b))["services"], ["postgres"])

    def test_ac_mkt_009c_active_0011_project_upgrade(self):
        """AC-MKT-009C, AC-OPS-107-03: an active 0011 project with one import upgrades to 0012."""
        old_commit = "9567577bae0b95dcda2c7872b43be43c4cc252c9"
        archived = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", old_commit + "^{commit}"],
            capture_output=True, text=True)
        if archived.returncode:
            self.fail("Local commit 9567577 is required for the 0011 upgrade test; it was not fetched")
        old_root = self.work / "old-0011"
        archive = self.work / "old-0011.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar",
                        "-o", str(archive), old_commit], check=True, timeout=120)
        old_root.mkdir()
        with tarfile.open(archive) as bundle:
            bundle.extractall(old_root, filter="data")
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)

        def old_cli(action, *args, project=None, failure=None):
            result = subprocess.run(
                [sys.executable, "scripts/v2_mvp.py", action, "--project", project or self.a,
                 *map(str, args)],
                cwd=old_root, env=env, capture_output=True, text=True, timeout=1800)
            if failure is None:
                self.assertEqual(result.returncode, 0,
                                 f"old {action}: {result.stderr.strip()}")
            else:
                self.assertNotEqual(result.returncode, 0, f"old {action} unexpectedly succeeded")
                self.assertIn(failure, result.stderr)
            return result.stdout.strip()

        old_cli("init", "--port", self.port, "--db-subnet", self.subnet_a)
        old_cli("migrate")
        link = old_cli("admin")
        self.assertTrue(bool(re.fullmatch(re.escape(self.origin) + r"/setup\?token=[A-Za-z0-9_-]+", link)),
                        "Old 0011 admin did not return a valid private setup link")
        markup = self.get("/setup")
        self.assertIn("text/html", markup.headers["Content-Type"])
        asset = re.search(r'(?:src|href)="(/assets/[^"]+)"', markup.text)[1]
        self.get(asset)
        self.change("POST", "/api/v2/auth/setup", status=201, headers=self.auth_headers(),
                    body=self.credentials | {"setup_token": parse_qs(urlsplit(link).query)["token"][0]})
        old_cli("start", "--no-reference-fetch")
        old_status = json.loads(old_cli("status"))
        self.assertEqual(old_status["schema_revision"], "0011_competing_streams")
        self.assertEqual(old_status["health"], {"/healthz": 200, "/readyz": 200})
        self.assertIn("api", old_status["services"])
        old_settings_path = old_root / "work/v2" / self.a / "settings.json"
        old_settings = json.loads(old_settings_path.read_text())
        old_child = old_settings["images"]["child"]
        receipt = self.imported_receipt()
        receipt_path = "/api/v2/import-receipts/" + receipt["id"]
        analysis = self.securities()
        native_before = (
            [{key: line[key] for key in ("asset_class", "native_known")}
             for line in analysis["lines"]],
            [{key: row[key] for key in ("instrument", "quantity", "value", "cost", "unrealized_gain")}
             for row in analysis["rows"]],
        )
        # The old project's settings are copied to the new checkout before upgrade.
        current_settings_path = ROOT / "work/v2" / self.a / "settings.json"
        v2_mvp.save_settings(current_settings_path, old_settings, new=True)
        old_cli("stop")

        self.cli("upgrade", "--no-reference-fetch")
        project = Project(self.a)
        project.load()
        self.assertEqual(project.settings["schema_target"], v2_mvp.REVISION)
        self.assertEqual(project.settings["images"]["child"], old_child)
        status = json.loads(self.cli("status"))
        self.assertEqual(status["schema_revision"], "0012_market_fx")
        self.assertEqual(status["health"], {"/healthz": 200, "/readyz": 200})
        self.assertNotIn("refresh-market", status["services"])
        self.login()
        self.assertEqual(self.get(receipt_path).json(), receipt)
        after = self.securities()
        native_after = (
            [{key: line[key] for key in ("asset_class", "native_known")}
             for line in after["lines"]],
            [{key: row[key] for key in ("instrument", "quantity", "value", "cost", "unrealized_gain")}
             for row in after["rows"]],
        )
        self.assertEqual(native_after, native_before)
        self.assertTrue(project.state()["activated"])
        program = """
import json, pathlib, psycopg
with psycopg.connect(pathlib.Path('/run/kurafolio/market/market.conninfo').read_text()) as connection:
    rows = connection.execute('SELECT count(*) FROM wl_market.fx_checks').fetchone()[0]
    rates = connection.execute('SELECT count(*) FROM wl_market.fx_rates').fetchone()[0]
print(json.dumps({'fx_checks': rows >= 0, 'fx_rates': rates >= 0}))
"""
        self.assertEqual(json.loads(project.operator(
            "-c", program, entrypoint="python", full=True).stdout),
            {"fx_checks": True, "fx_rates": True})

    def test_legacy_project_upgrade_to_latest_migration(self):
        """AC-OPS-107-03, AC-OPS-107-06, AC-OPS-107-08: a real c95e544 project is repaired and imports."""
        archived = subprocess.run(
            ["git", "-C", str(ROOT), "cat-file", "-e", "c95e544^{commit}"],
            capture_output=True, text=True)
        if archived.returncode:
            self.fail("Local commit c95e544 is required for the legacy project test; it was not fetched")
        old_root = self.work / "old-checkout"
        archive = self.work / "old-checkout.tar"
        subprocess.run(["git", "-C", str(ROOT), "archive", "--format=tar",
                        "-o", str(archive), "c95e544"], check=True, timeout=120)
        old_root.mkdir()
        with tarfile.open(archive) as bundle:
            bundle.extractall(old_root, filter="data")
        env = dict(os.environ)
        env.pop("PYTHONPATH", None)

        def old_cli(action, *args, project=None, failure=None):
            result = subprocess.run(
                [sys.executable, "scripts/v2_mvp.py", action, "--project", project or self.a,
                 *map(str, args)],
                cwd=old_root, env=env, capture_output=True, text=True, timeout=1800)
            if failure is None:
                self.assertEqual(result.returncode, 0,
                                 f"old {action}: {result.stderr.strip()}")
            else:
                self.assertNotEqual(result.returncode, 0, f"old {action} unexpectedly succeeded")
                self.assertIn(failure, result.stderr)
            return result.stdout.strip()

        old_cli("init", "--port", self.port, "--db-subnet", self.subnet_a)
        old_cli("migrate")
        link = old_cli("admin")
        self.assertTrue(bool(re.fullmatch(re.escape(self.origin) + r"/setup\?token=[A-Za-z0-9_-]+", link)),
                        "Old admin did not return a valid private setup link")
        self.assertEqual(json.loads(old_cli("status"))["schema_revision"], "0003_source_lifecycle")
        old_cli("start", "--no-reference-fetch", failure="Finish setup first")
        markup = self.get("/setup")
        self.assertIn("text/html", markup.headers["Content-Type"])
        asset = re.search(r'(?:src|href)="(/assets/[^"]+)"', markup.text)[1]
        self.get(asset)
        self.change("POST", "/api/v2/auth/setup", status=201, headers=self.auth_headers(),
                    body=self.credentials | {"setup_token": parse_qs(urlsplit(link).query)["token"][0]})
        old_cli("start", "--no-reference-fetch", failure="schema_unsupported")
        old_status = json.loads(old_cli("status"))
        self.assertEqual(old_status["schema_revision"], "0007_account_closures")
        self.assertEqual(old_status["services"], ["postgres"])
        old_settings_path = old_root / "work/v2" / self.a / "settings.json"
        self.assertTrue(old_settings_path.is_file())
        old_settings = json.loads(old_settings_path.read_text())
        old_child = old_settings["images"]["child"]
        self.assertNotIn("schema_target", old_settings)
        self.assertIs(old_settings["reference_fetch"], True)
        current_settings_path = ROOT / "work/v2" / self.a / "settings.json"
        v2_mvp.save_settings(current_settings_path, old_settings, new=True)
        project = Project(self.a)
        project.load()
        self.assertEqual(project.settings, old_settings)
        state_before = project.state()
        self.assertEqual(state_before["settings"], old_settings)
        self.assertIs(state_before["ingestion_installed"], True)
        self.assertIs(state_before["activated"], False)
        self.assertEqual(state_before["schema_step"], "0007_account_closures")
        receipt_program = r'''
import hashlib, json, pathlib, stat
path = pathlib.Path('/run/kurafolio/readiness/receipt.json')
info = path.lstat()
data = path.read_bytes()
receipt = json.loads(data)
print(json.dumps({'regular': stat.S_ISREG(info.st_mode), 'sha256': hashlib.sha256(data).hexdigest(),
                  'ok': receipt.get('ok'), 'checked_at': receipt.get('checked_at'),
                  'image_digests': receipt.get('image_digests')}))
'''
        old_receipt = json.loads(project.operator("-c", receipt_program, entrypoint="python", full=True).stdout)
        self.assertIs(old_receipt["regular"], True)
        self.assertIs(old_receipt["ok"], True)
        project.detect_socket()
        overlay = {"import-launcher": {"volumes": [dict(
            type="volume", source="secrets", target="/run/readiness",
            volume={"subpath": "readiness"})]}}
        result = project.compose(
            "run", "--rm", "--no-deps", "-T", "import-launcher", "readiness",
            "--config", v2_mvp.SECRETS + "/launcher/launcher.json",
            "--output", "/run/readiness/receipt.json", overlay=overlay, ok=False)
        self.assertEqual(result.returncode, 2)
        self.assertIn(b"readiness_refused code=output_exists", result.stderr)
        unchanged_receipt = json.loads(project.operator(
            "-c", receipt_program, entrypoint="python", full=True).stdout)
        self.assertEqual(unchanged_receipt, old_receipt)
        self.output_exists_observed = True
        print("LEGACY_OUTPUT_EXISTS observed=True", flush=True)
        host_before = current_settings_path.read_bytes()
        self.cli("start", "--no-reference-fetch",
                 failure="Images do not match this checkout; run upgrade.")
        self.assertEqual(current_settings_path.read_bytes(), host_before)
        self.assertEqual(project.state(), state_before)
        self.assertEqual(json.loads(project.operator(
            "-c", receipt_program, entrypoint="python", full=True).stdout), old_receipt)

        self.cli("upgrade", "--no-reference-fetch")
        project.load()
        self.assertEqual(project.settings["images"]["child"], old_child)
        self.assertIs(project.settings["reference_fetch"], False)
        state = project.state()
        self.assertEqual(state["settings"], project.settings)
        self.assertIs(state["activated"], True)
        new_receipt = json.loads(project.operator(
            "-c", receipt_program, entrypoint="python", full=True).stdout)
        self.assertIs(new_receipt["regular"], True)
        self.assertIs(new_receipt["ok"], True)
        self.assertNotEqual(new_receipt["sha256"], old_receipt["sha256"])
        self.assertGreater(new_receipt["checked_at"]["token"], old_receipt["checked_at"]["token"])
        self.assertIn(old_child["id"].removeprefix("sha256:"), new_receipt["image_digests"])
        status = json.loads(self.cli("status"))
        self.assertEqual(status["schema_revision"], "0012_market_fx")
        self.assertEqual(status["health"], {"/healthz": 200, "/readyz": 200})
        self.assertEqual(set(status["services"]),
                         {"postgres", "api", "api-forward", "import-worker", "import-launcher"})
        self.assertFalse(docker("ps", "-aq", "--filter", f"label=com.docker.compose.project={self.a}",
                                "--filter", "label=com.docker.compose.service=refresh-market").strip())
        by_service = self.container_state()
        self.assertIn("--no-reference-fetch", by_service["api"]["Config"].get("Cmd") or [])
        receipt = self.imported_receipt()
        self.assertTrue(receipt.get("id"))
        self.assertEqual(self.get("/api/v2/import-receipts/" + receipt["id"]).json(), receipt)
