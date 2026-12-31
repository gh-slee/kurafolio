"""Offline V2 deployment contract tests use source-only synthetic inputs."""

import ast
from contextlib import contextmanager, redirect_stderr, redirect_stdout
import copy
import hashlib
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, call, patch

from scripts import v2_bootstrap
from kurafolio.data_sources.contract_v1 import installation_id
from kurafolio.ingestion.activation_inputs import wrapper_catalog

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import v2_mvp


def compose_services(text):
    section = text.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    blocks = re.split(r"\n  ([a-z-]+):\n", "\n" + section)
    return dict(zip(blocks[1::2], blocks[2::2], strict=True))


def compose_command(block):
    lines = block.splitlines()
    start = next(index for index, line in enumerate(lines) if line == "    command:")
    values = []
    for line in lines[start + 1:]:
        if not line.startswith("      - "):
            break
        values.append(line[8:].strip())
    return values


def compose_healthcheck_program():
    block = compose_services((ROOT / "compose.v2.yaml").read_text())["refresh-market"]
    lines = block.splitlines()
    start = next(index for index, line in enumerate(lines) if line == "    healthcheck:")
    marker = next(index for index in range(start, len(lines)) if lines[index].strip() == "- |")
    content_indent = None
    values = []
    for line in lines[marker + 1:]:
        if not line.strip():
            if content_indent is not None:
                values.append("")
            continue
        indent = len(line) - len(line.lstrip(" "))
        if content_indent is None:
            content_indent = indent
        if indent < content_indent:
            break
        values.append(line[content_indent:])
    return "\n".join(values).rstrip() + "\n"


def migration_order(root=ROOT):
    versions = Path(root) / "src/kurafolio/persistence/migrations/versions"
    revisions = {}
    for path in sorted(versions.glob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        values = {}
        for node in tree.body:
            if isinstance(node, ast.Assign):
                for target in node.targets:
                    if isinstance(target, ast.Name) and target.id in ("revision", "down_revision"):
                        values[target.id] = ast.literal_eval(node.value)
        if "revision" not in values:
            raise AssertionError(f"Migration missing revision: {path.name}")
        revisions[values["revision"]] = values.get("down_revision")
    successors = {}
    for revision, down in revisions.items():
        if down is not None:
            if down in successors:
                raise AssertionError(f"Branched migration after {down}")
            successors[down] = revision
    heads = [revision for revision in revisions if revision not in successors]
    if len(heads) != 1:
        raise AssertionError(f"Expected one migration head, found {sorted(heads)}")
    order = ["0003_source_lifecycle"]
    if order[0] not in revisions:
        raise AssertionError("Missing 0003_source_lifecycle")
    while order[-1] in successors:
        order.append(successors[order[-1]])
    unreachable = set(revisions) - {"0001_foundation", "0002_identity"} - set(order)
    if unreachable:
        raise AssertionError(f"Unreachable migrations after 0003: {sorted(unreachable)}")
    if order[-1] != heads[0]:
        raise AssertionError("The 0003 chain does not reach the single head")
    return order


def served_revision(root=ROOT):
    tree = ast.parse((Path(root) / "src/kurafolio/persistence/context.py").read_text(encoding="utf-8"))
    found = []
    for node in ast.walk(tree):
        if isinstance(node, ast.Dict):
            values = {}
            for key, value in zip(node.keys, node.values):
                if isinstance(key, ast.Constant) and isinstance(value, ast.Constant):
                    values[key.value] = value.value
            if "ingestion" in values:
                found.append(values["ingestion"])
    if len(found) != 1 or not isinstance(found[0], str):
        raise AssertionError(f"Expected one served ingestion revision, found {found}")
    return found[0]


def drift_problems(root=ROOT):
    order = migration_order(root)
    head = order[-1]
    served = served_revision(root)
    targets = [target for target, _, _ in v2_mvp.INGESTION_CHAIN]
    problems = []
    if targets != order:
        problems.append("chain targets differ from migration order")
    if v2_mvp.REVISION != head:
        problems.append("deployment revision differs from migration head")
    if v2_mvp.REVISION != served:
        problems.append("deployment revision differs from served revision")
    return problems


class _Result:
    def __init__(self, row):
        self.row = row

    def fetchone(self):
        return self.row


class FakeDatabase:
    def __init__(self):
        self.roles = {}
        self.grants = set()
        self.log = []
        self.connections = []
        self.fail_after = None
        self.current_user = None
        self.connect_hook = None

    def connect(self, *args, **kwargs):
        import psycopg
        from psycopg.conninfo import conninfo_to_dict
        options = conninfo_to_dict(args[0]) if args else dict(kwargs)
        if self.connect_hook is not None:
            self.connect_hook(options)
        user, password = options.get("user"), options.get("password")
        dbname = options.get("dbname", "kurafolio_v2")
        if user == "postgres":
            if password != "super-secret":
                raise psycopg.OperationalError(
                    'connection failed: FATAL: password authentication failed for user "postgres"')
        elif user not in self.roles or self.roles[user] != password:
            raise psycopg.OperationalError(
                f'connection failed: FATAL: password authentication failed for user "{user}"')
        elif dbname != "postgres" and user not in self.grants:
            raise psycopg.OperationalError(
                f'connection failed: FATAL: permission denied for database "{dbname}"')
        self.connections.append((user, dbname))
        return FakeConnection(self, user, dbname)


class FakeConnection:
    def __init__(self, database, user, dbname="postgres"):
        self.database = database
        self.user = user
        self.dbname = dbname

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def execute(self, query, params=None):
        text = query if isinstance(query, str) else query.as_string(None)
        self.database.log.append((self.user, text))
        if "ALTER ROLE" in text.upper():
            raise AssertionError("ALTER ROLE must never be issued")
        if text.startswith("SELECT 1 FROM pg_catalog.pg_roles WHERE rolname = %s"):
            return _Result((1,) if params and params[0] in self.database.roles else None)
        if text.startswith("CREATE ROLE "):
            name = re.search(r'CREATE ROLE "([^"]+)"', text)[1]
            role_secret = re.search(r"PASSWORD '([^']*)'", text)[1]
            if name in self.database.roles:
                raise RuntimeError("role already exists")
            self.database.roles[name] = role_secret
            if self.database.fail_after == "create_role":
                self.database.fail_after = None
                raise RuntimeError("injected stop")
            return _Result(None)
        if text.startswith("GRANT CONNECT ON DATABASE "):
            name = re.search(r' TO "([^"]+)"', text)[1]
            self.database.grants.add(name)
            if self.database.fail_after == "grant":
                self.database.fail_after = None
                raise RuntimeError("injected stop")
            return _Result(None)
        if text == "SELECT current_user":
            if self.user != "postgres" and self.database.fail_after == "verify":
                self.database.fail_after = None
                raise RuntimeError("injected stop")
            return _Result((self.database.current_user or self.user,))
        raise AssertionError("unexpected SQL: " + text)


class MarketBootstrapTests(unittest.TestCase):
    def make_secrets(self, *, quarantined=False):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        secrets = Path(temporary.name) / "secrets"
        for name in ("operator", "api", "worker", "market"):
            (secrets / name).mkdir(parents=True, mode=0o700)
        operator = secrets / "operator"
        (operator / "bootstrap.secret").write_bytes(b"super-secret")
        os.chmod(operator / "bootstrap.secret", 0o600)
        state = dict(settings=dict(postgres_ip="10.20.30.10"), migrated=False, setup_armed=False,
                     ingestion_installed=False, activated=False, quarantined=quarantined,
                     realm_digest=None, schema_step=None)
        v2_bootstrap.private(operator / "state.json", v2_bootstrap.json_bytes(state))
        return secrets, operator

    @contextmanager
    def patched_secrets(self, secrets):
        with (
            patch.object(v2_bootstrap, "SECRETS", secrets),
            patch.object(v2_bootstrap, "OPERATOR", secrets / "operator"),
        ):
            yield

    def read_state_file(self, operator):
        return json.loads((operator / "state.json").read_text())

    def test_market_provision_is_repeatable_after_each_step_and_refuses_mismatch(self):
        """AC-OPS-107-06: repeat after each provisioning step; refuse role/file mismatches without ALTER ROLE."""
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")

        def baseline():
            secrets, operator = self.make_secrets()
            database = FakeDatabase()
            with self.patched_secrets(secrets), patch.object(psycopg, "connect", side_effect=database.connect):
                with redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()):
                    self.assertEqual(v2_bootstrap.main(["market-provision"]), 0)
            return secrets, operator, database

        reference_secrets, reference_operator, reference_database = baseline()
        self.assertEqual(set(reference_database.roles), {"kf_market"})
        self.assertEqual(reference_database.grants, {"kf_market"})
        self.assertTrue(self.read_state_file(reference_operator)["market_provisioned"])
        self.assertEqual({path.name for path in (reference_secrets / "market").iterdir()},
                         {"market.json", "market.conninfo", "refresh.json"})
        self.assertEqual((reference_secrets / "market/market.json").read_bytes(), b'{"provider":"none"}')
        self.assertEqual((reference_secrets / "market/refresh.json").read_bytes(), b"{}")
        self.assertEqual(stat.S_IMODE((reference_secrets / "market/market.conninfo").stat().st_mode), 0o600)
        self.assertNotIn("ALTER ROLE", "\n".join(text for _, text in reference_database.log).upper())
        log = list(reference_database.log)
        grant_index = next(index for index, (_, text) in enumerate(log)
                           if "GRANT CONNECT" in text.upper())
        verify_index = next(index for index, (user, text) in enumerate(log)
                            if user == "kf_market" and text == "SELECT current_user")
        self.assertLess(verify_index, grant_index)
        self.assertEqual(reference_database.connections,
                         [("postgres", "postgres"), ("kf_market", "postgres"),
                          ("kf_market", "kurafolio_v2")])

        for step in range(1, 8):
            with self.subTest(step=step):
                secrets, operator = self.make_secrets()
                database = FakeDatabase()
                if step == 3:
                    database.fail_after = "create_role"
                elif step == 4:
                    database.fail_after = "verify"
                elif step == 5:
                    database.fail_after = "grant"
                fault = {"step": step}
                real_private = v2_bootstrap.private
                real_write_state = v2_bootstrap.write_state

                def private_hook(path, data, *, unchanged=False):
                    real_private(path, data, unchanged=unchanged)
                    name = Path(path).name
                    if fault["step"] == 1 and name == "refresh.json":
                        fault["step"] = None
                        raise RuntimeError("injected stop")
                    if fault["step"] == 2 and name == "market.conninfo":
                        fault["step"] = None
                        raise RuntimeError("injected stop")

                def write_state_hook(value):
                    if fault["step"] == 6:
                        fault["step"] = None
                        raise RuntimeError("injected stop")
                    real_write_state(value)
                    if fault["step"] == 7:
                        fault["step"] = None
                        raise RuntimeError("injected stop")

                with (
                    self.patched_secrets(secrets),
                    patch.object(psycopg, "connect", side_effect=database.connect),
                    patch.object(v2_bootstrap, "private", private_hook),
                    patch.object(v2_bootstrap, "write_state", write_state_hook),
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(v2_bootstrap.main(["market-provision"]), 1)
                    if step in (1, 2, 6, 7):
                        self.assertIsNone(fault["step"])
                    self.assertEqual(v2_bootstrap.main(["market-provision"]), 0)
                self.assertEqual(set(database.roles), set(reference_database.roles))
                self.assertEqual(database.grants, reference_database.grants)
                self.assertEqual(self.read_state_file(operator),
                                 self.read_state_file(reference_operator) | {
                                     "settings": self.read_state_file(operator)["settings"]})
                self.assertEqual((secrets / "market/market.json").read_bytes(),
                                 (reference_secrets / "market/market.json").read_bytes())
                self.assertEqual((secrets / "market/refresh.json").read_bytes(),
                                 (reference_secrets / "market/refresh.json").read_bytes())
                conninfo = (secrets / "market/market.conninfo").read_text()
                from psycopg.conninfo import conninfo_to_dict
                parsed = conninfo_to_dict(conninfo)
                self.assertEqual(parsed["user"], "kf_market")
                self.assertEqual(database.roles["kf_market"], parsed["password"])
                self.assertEqual(stat.S_IMODE((secrets / "market/market.conninfo").stat().st_mode), 0o600)
                self.assertNotIn("ALTER ROLE", "\n".join(text for _, text in database.log).upper())

        # Existing kf_market role without a connection file.
        secrets, operator = self.make_secrets()
        database = FakeDatabase()
        database.roles = {"kf_market": "legacy-password", "kf_worker": "worker-password"}
        (secrets / "market/market.json").write_bytes(b'{"provider":"none","cache_seconds":42}')
        (secrets / "market/refresh.json").write_bytes(b'{"btc":false}')
        for path in (secrets / "market/market.json", secrets / "market/refresh.json"):
            os.chmod(path, 0o600)
        state_before = (operator / "state.json").read_bytes()
        stderr = io.StringIO()
        with (
            self.patched_secrets(secrets),
            patch.object(psycopg, "connect", side_effect=database.connect),
            redirect_stdout(io.StringIO()), redirect_stderr(stderr),
        ):
            self.assertEqual(v2_bootstrap.main(["market-provision"]), 1)
        self.assertEqual(stderr.getvalue(), "migration_role_required\n")
        self.assertEqual(database.roles, {"kf_market": "legacy-password", "kf_worker": "worker-password"})
        self.assertEqual(database.grants, set())
        self.assertFalse((secrets / "market/market.conninfo").exists())
        self.assertEqual((secrets / "market/market.json").read_bytes(), b'{"provider":"none","cache_seconds":42}')
        self.assertEqual((secrets / "market/refresh.json").read_bytes(), b'{"btc":false}')
        self.assertEqual((operator / "state.json").read_bytes(), state_before)
        self.assertNotIn("ALTER ROLE", "\n".join(text for _, text in database.log).upper())

        # Existing role whose stored connection file has a different password.
        secrets, operator = self.make_secrets()
        database = FakeDatabase()
        database.roles = {"kf_market": "right-password", "kf_worker": "worker-password"}
        (secrets / "market/market.json").write_bytes(b'{"provider":"none","cache_seconds":42}')
        (secrets / "market/refresh.json").write_bytes(b'{"btc":false}')
        for path in (secrets / "market/market.json", secrets / "market/refresh.json"):
            os.chmod(path, 0o600)
        from psycopg.conninfo import make_conninfo
        wrong = make_conninfo(host="10.20.30.10", port=5432, dbname="kurafolio_v2", user="kf_market",
                              sslmode="disable", password="wrong-password")
        v2_bootstrap.private(secrets / "market/market.conninfo", wrong.encode())
        state_before = (operator / "state.json").read_bytes()
        stderr = io.StringIO()
        with (
            self.patched_secrets(secrets),
            patch.object(psycopg, "connect", side_effect=database.connect),
            redirect_stdout(io.StringIO()), redirect_stderr(stderr),
        ):
            self.assertEqual(v2_bootstrap.main(["market-provision"]), 1)
        self.assertEqual(stderr.getvalue(), "migration_role_required\n")
        self.assertEqual(database.roles, {"kf_market": "right-password", "kf_worker": "worker-password"})
        self.assertEqual(database.grants, set())
        self.assertEqual((secrets / "market/market.conninfo").read_bytes(), wrong.encode())
        self.assertEqual((secrets / "market/market.json").read_bytes(), b'{"provider":"none","cache_seconds":42}')
        self.assertEqual((secrets / "market/refresh.json").read_bytes(), b'{"btc":false}')
        self.assertEqual((operator / "state.json").read_bytes(), state_before)
        self.assertNotIn("ALTER ROLE", "\n".join(text for _, text in database.log).upper())

    def test_market_provision_recovers_leftover_temporary_files(self):
        """AC-OPS-107-06: torn writes and stale temp files for all three market files do not break reruns."""
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")
        for phase in ("before_publish", "after_publish_before_unlink"):
            with self.subTest(phase=phase):
                secrets, operator = self.make_secrets()
                database = FakeDatabase()
                names = ("market.json", "refresh.json", "market.conninfo")
                directory = secrets / "market"
                if phase == "before_publish":
                    for name in names:
                        temp = v2_bootstrap.temporary_path(directory / name)
                        temp.write_bytes(b"partial")
                        os.chmod(temp, 0o600)
                else:
                    with (
                        self.patched_secrets(secrets),
                        patch.object(psycopg, "connect", side_effect=database.connect),
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                    ):
                        self.assertEqual(v2_bootstrap.main(["market-provision"]), 0)
                    for name in names:
                        path = directory / name
                        os.link(path, v2_bootstrap.temporary_path(path))
                        self.assertEqual(path.stat().st_nlink, 2)
                before = {name: (directory / name).read_bytes() for name in names
                          if phase == "after_publish_before_unlink"}
                with (
                    self.patched_secrets(secrets),
                    patch.object(psycopg, "connect", side_effect=database.connect),
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(v2_bootstrap.main(["market-provision"]), 0)
                for name in names:
                    path = directory / name
                    self.assertEqual(path.stat().st_nlink, 1)
                    self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
                    self.assertFalse(v2_bootstrap.temporary_path(path).exists())
                    self.assertGreater(len(path.read_bytes()), 0)
                    if name in before:
                        self.assertEqual(path.read_bytes(), before[name])
                self.assertTrue(self.read_state_file(operator)["market_provisioned"])
                self.assertEqual(set(database.roles), {"kf_market"})
                self.assertEqual(database.grants, {"kf_market"})

    def test_private_never_exposes_a_torn_file_for_any_market_file(self):
        """AC-OPS-107-06: all three market files publish atomically with link count one."""
        with tempfile.TemporaryDirectory() as temporary:
            directory = Path(temporary)
            for name in ("market.json", "refresh.json", "market.conninfo"):
                with self.subTest(name=name, phase="during_write"):
                    target = directory / name
                    target.unlink(missing_ok=True)
                    temp = v2_bootstrap.temporary_path(target)
                    with patch.object(v2_bootstrap.os, "fsync", side_effect=RuntimeError("injected stop")):
                        with self.assertRaisesRegex(RuntimeError, "injected stop"):
                            v2_bootstrap.private(target, b"complete-value")
                    self.assertFalse(target.exists())
                    self.assertFalse(temp.exists())
                    v2_bootstrap.private(target, b"complete-value")
                    self.assertEqual(v2_bootstrap.read_private(target, 64), b"complete-value")
                    self.assertEqual(target.stat().st_nlink, 1)
                    self.assertFalse(temp.exists())
                with self.subTest(name=name, phase="before_publish"):
                    target = directory / name
                    target.unlink(missing_ok=True)
                    temp = v2_bootstrap.temporary_path(target)
                    temp.write_bytes(b"partial")
                    os.chmod(temp, 0o600)
                    v2_bootstrap.private(target, b"complete-value")
                    self.assertEqual(v2_bootstrap.read_private(target, 64), b"complete-value")
                    self.assertEqual(target.stat().st_nlink, 1)
                    self.assertFalse(temp.exists())
                with self.subTest(name=name, phase="after_publish_before_unlink"):
                    target = directory / name
                    target.unlink(missing_ok=True)
                    v2_bootstrap.private(target, b"complete-value")
                    temp = v2_bootstrap.temporary_path(target)
                    os.link(target, temp)
                    with patch.object(v2_bootstrap, "SECRETS", directory):
                        with self.assertRaisesRegex(ValueError, "invalid_private_file"):
                            v2_bootstrap.read_private(target, 64)
                        self.assertEqual(target.stat().st_nlink, 2)
                        self.assertTrue(temp.exists())
                        self.assertEqual(v2_bootstrap.read_owned_private(target, 64),
                                         b"complete-value")
                    self.assertEqual(target.stat().st_nlink, 1)
                    self.assertFalse(temp.exists())
                    os.link(target, temp)
                    v2_bootstrap.private(target, b"complete-value", unchanged=True)
                    self.assertEqual(target.stat().st_nlink, 1)
                    self.assertFalse(temp.exists())
                with self.subTest(name=name, phase="existing_different_content"):
                    target = directory / name
                    with self.assertRaises(FileExistsError):
                        v2_bootstrap.private(target, b"different-value")
                    self.assertEqual(v2_bootstrap.read_private(target, 64), b"complete-value")
                    self.assertEqual(target.stat().st_nlink, 1)

    def test_read_private_is_side_effect_free_and_owned_reads_clear_temporaries(self):
        """AC-OPS-107-06: only secrets-volume temporaries are cleared when reading."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            outside = root / "outside"
            outside.mkdir(mode=0o700)
            key = outside / "key"
            key.write_bytes(b"x" * 32)
            os.chmod(key, 0o600)
            sibling = v2_bootstrap.temporary_path(key)
            sibling.write_bytes(b"keep-sibling")
            self.assertEqual(v2_bootstrap.read_private(key, 32), b"x" * 32)
            self.assertEqual(sibling.read_bytes(), b"keep-sibling")

            secrets = root / "secrets"
            secrets.mkdir(mode=0o700)
            with patch.object(v2_bootstrap, "SECRETS", secrets):
                with self.assertRaisesRegex(ValueError, "invalid_private_file"):
                    v2_bootstrap.read_owned_private(key, 32)
                with self.assertRaisesRegex(ValueError, "invalid_private_file"):
                    v2_bootstrap.read_owned_private(secrets / ".." / "outside" / "key", 32)
            self.assertEqual(sibling.read_bytes(), b"keep-sibling")

            owned = secrets / "owned"
            owned.write_bytes(b"complete-value")
            os.chmod(owned, 0o600)
            temp = v2_bootstrap.temporary_path(owned)
            temp.write_bytes(b"partial")
            os.chmod(temp, 0o600)
            with patch.object(v2_bootstrap, "SECRETS", secrets):
                self.assertEqual(v2_bootstrap.read_owned_private(owned, 64), b"complete-value")
            self.assertFalse(temp.exists())

            absent = secrets / "absent"
            temp = v2_bootstrap.temporary_path(absent)
            temp.write_bytes(b"partial")
            os.chmod(temp, 0o600)
            with patch.object(v2_bootstrap, "SECRETS", secrets):
                with self.assertRaises(FileNotFoundError):
                    v2_bootstrap.read_owned_private(absent, 64)
            self.assertFalse(temp.exists())

            temp = v2_bootstrap.temporary_path(owned)
            os.link(owned, temp)
            self.assertEqual(owned.stat().st_nlink, 2)
            with patch.object(v2_bootstrap, "SECRETS", secrets):
                self.assertEqual(v2_bootstrap.read_owned_private(owned, 64), b"complete-value")
            self.assertEqual(owned.stat().st_nlink, 1)
            self.assertFalse(temp.exists())

    def test_market_provision_login_failure_codes_and_transient_retry(self):
        """AC-OPS-107-06: classify login failures in steps 4 and 6 without leaking driver text."""
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")
        from psycopg.conninfo import make_conninfo

        def run_with(database, secrets, operator):
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                self.patched_secrets(secrets),
                patch.object(psycopg, "connect", side_effect=database.connect),
                redirect_stdout(stdout), redirect_stderr(stderr),
            ):
                code = v2_bootstrap.main(["market-provision"])
            return code, stdout.getvalue(), stderr.getvalue()

        def make_valid_file(secrets):
            value = make_conninfo(
                **{"host": "10.20.30.10", "port": 5432, "dbname": "kurafolio_v2",
                   "user": "kf_market", "sslmode": "disable", "password": "right-password"})
            v2_bootstrap.private(secrets / "market/market.conninfo", value.encode())
            return value

        # Role/file match cases in the terminal code.
        for case in ("no_password", "wrong_user", "wrong_dbname"):
            with self.subTest(case=case):
                secrets, operator = self.make_secrets()
                database = FakeDatabase()
                database.roles = {"kf_market": "right-password"}
                values = dict(host="10.20.30.10", port=5432, dbname="kurafolio_v2",
                              user="kf_market", sslmode="disable", password="right-password")
                if case == "no_password":
                    values.pop("password")
                elif case == "wrong_user":
                    values["user"] = "other"
                else:
                    values["dbname"] = "other"
                value = make_conninfo(**values)
                v2_bootstrap.private(secrets / "market/market.conninfo", value.encode())
                code, stdout, stderr = run_with(database, secrets, operator)
                self.assertEqual((code, stdout, stderr), (1, "", "migration_role_required\n"))
                self.assertEqual(database.grants, set())
                self.assertNotIn("market_provisioned", self.read_state_file(operator))

        # Current-user mismatch in steps 4 and 6.
        for step in ("verify", "stored"):
            with self.subTest(step=step, mismatch=True):
                secrets, operator = self.make_secrets()
                database = FakeDatabase()
                database.roles = {"kf_market": "right-password"}
                make_valid_file(secrets)
                seen = {"rows": 0}

                def mismatch_hook(options):
                    if options.get("user") == "kf_market" and options.get("dbname") == (
                            "postgres" if step == "verify" else "kurafolio_v2"):
                        seen["rows"] += 1
                        database.current_user = "kf_other"

                database.connect_hook = mismatch_hook
                code, stdout, stderr = run_with(database, secrets, operator)
                self.assertEqual((code, stdout, stderr), (1, "", "migration_role_required\n"))
                self.assertEqual(seen["rows"], 1)
                self.assertEqual(database.grants, set() if step == "verify" else {"kf_market"})
                self.assertNotIn("market_provisioned", self.read_state_file(operator))

        # OperationalError text classification in steps 4 and 6.
        classes = (
            ("password authentication failed for user", "migration_role_required"),
            ("is not permitted to log in", "migration_role_required"),
            ("connection refused", "market_login_unavailable"),
            ("timeout expired", "market_login_unavailable"),
            ("the database system is starting up", "market_login_unavailable"),
            ("too many connections", "market_login_unavailable"),
            ("server closed the connection unexpectedly", "market_login_unavailable"),
        )
        for step in ("verify", "stored"):
            for text, expected in classes:
                with self.subTest(step=step, text=text):
                    secrets, operator = self.make_secrets()
                    database = FakeDatabase()
                    database.roles = {"kf_market": "right-password"}
                    make_valid_file(secrets)
                    marker = "MARKER-DO-NOT-PRINT"
                    calls = {"count": 0}

                    def failure_hook(options):
                        target = "postgres" if step == "verify" else "kurafolio_v2"
                        if options.get("user") == "kf_market" and options.get("dbname") == target:
                            calls["count"] += 1
                            raise psycopg.OperationalError(f"connection failed: {text}: {marker}")

                    database.connect_hook = failure_hook
                    code, stdout, stderr = run_with(database, secrets, operator)
                    self.assertEqual((code, stdout, stderr), (1, "", expected + "\n"))
                    self.assertNotIn(marker, stdout + stderr)
                    self.assertEqual(calls["count"], 1)
                    self.assertEqual(database.grants, set() if step == "verify" else {"kf_market"})
                    self.assertNotIn("market_provisioned", self.read_state_file(operator))

        # Malformed file and non-driver exception become operator_bootstrap_failed.
        secrets, operator = self.make_secrets()
        database = FakeDatabase()
        database.roles = {"kf_market": "right-password"}
        v2_bootstrap.private(secrets / "market/market.conninfo", b"not-a-conninfo")
        code, stdout, stderr = run_with(database, secrets, operator)
        self.assertEqual((code, stdout, stderr), (1, "", "operator_bootstrap_failed\n"))
        self.assertEqual(database.grants, set())

        for step in ("verify", "stored"):
            with self.subTest(step=step, other_exception=True):
                secrets, operator = self.make_secrets()
                database = FakeDatabase()
                database.roles = {"kf_market": "right-password"}
                make_valid_file(secrets)
                marker = "MARKER-OTHER"

                def other_hook(options):
                    target = "postgres" if step == "verify" else "kurafolio_v2"
                    if options.get("user") == "kf_market" and options.get("dbname") == target:
                        raise RuntimeError(marker)

                database.connect_hook = other_hook
                code, stdout, stderr = run_with(database, secrets, operator)
                self.assertEqual((code, stdout, stderr), (1, "", "operator_bootstrap_failed\n"))
                self.assertNotIn(marker, stdout + stderr)
                self.assertEqual(database.grants, set() if step == "verify" else {"kf_market"})

        # Rerun after a transient failure succeeds.
        for step in ("verify", "stored"):
            with self.subTest(step=step, retry=True):
                secrets, operator = self.make_secrets()
                database = FakeDatabase()
                database.roles = {"kf_market": "right-password"}
                make_valid_file(secrets)
                target = "postgres" if step == "verify" else "kurafolio_v2"
                state = {"failed": False}
                marker = "MARKER-TRANSIENT"

                def transient_hook(options):
                    if (not state["failed"] and options.get("user") == "kf_market"
                            and options.get("dbname") == target):
                        state["failed"] = True
                        raise psycopg.OperationalError(f"connection refused: {marker}")

                database.connect_hook = transient_hook
                self.assertEqual(run_with(database, secrets, operator),
                                 (1, "", "market_login_unavailable\n"))
                self.assertEqual(database.grants, set() if step == "verify" else {"kf_market"})
                self.assertEqual(run_with(database, secrets, operator), (0, "", ""))
                self.assertEqual(database.grants, {"kf_market"})
                self.assertTrue(self.read_state_file(operator)["market_provisioned"])

    def test_market_login_unavailable_is_visible_to_host_operator(self):
        """AC-OPS-107-06: Project.operator surfaces the retryable code without driver text."""
        project = v2_mvp.Project("synthetic-test-v2")
        marker = "MARKER-HOST"
        with patch.object(project, "compose", return_value=SimpleNamespace(
                returncode=1, stdout=b"", stderr=f"{marker}\nmarket_login_unavailable\n".encode())):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^market_login_unavailable$"):
                project.operator("market-provision", full=True)

    def test_market_provision_requires_matching_current_user(self):
        """AC-OPS-107-06: the verified connection must be the kf_market role."""
        try:
            import psycopg
            from psycopg.conninfo import make_conninfo
        except ImportError:
            self.skipTest("psycopg is not installed")
        secrets, operator = self.make_secrets()
        database = FakeDatabase()
        database.roles = {"kf_market": "right-password"}
        database.current_user = "kf_other"
        value = make_conninfo(host="10.20.30.10", port=5432, dbname="kurafolio_v2", user="kf_market",
                              sslmode="disable", password="right-password")
        v2_bootstrap.private(secrets / "market/market.conninfo", value.encode())
        stderr = io.StringIO()
        with (
            self.patched_secrets(secrets),
            patch.object(psycopg, "connect", side_effect=database.connect),
            redirect_stdout(io.StringIO()), redirect_stderr(stderr),
        ):
            self.assertEqual(v2_bootstrap.main(["market-provision"]), 1)
        self.assertEqual(stderr.getvalue(), "migration_role_required\n")
        self.assertNotIn("market_provisioned", self.read_state_file(operator))
        self.assertEqual(database.grants, set())
        self.assertTrue(any(text == "SELECT current_user" for _, text in database.log))

    def test_market_provision_quarantined_skips_grant_and_verification(self):
        """AC-OPS-107-06: a quarantined project never grants CONNECT or opens the market login."""
        try:
            import psycopg
        except ImportError:
            self.skipTest("psycopg is not installed")
        secrets, operator = self.make_secrets(quarantined=True)
        database = FakeDatabase()
        with (
            self.patched_secrets(secrets),
            patch.object(psycopg, "connect", side_effect=database.connect),
            redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
        ):
            self.assertEqual(v2_bootstrap.main(["market-provision"]), 0)
        self.assertEqual(set(database.roles), {"kf_market"})
        self.assertEqual(database.grants, set())
        self.assertNotIn("GRANT CONNECT", "\n".join(text for _, text in database.log).upper())
        self.assertFalse(any(text == "SELECT current_user" for _, text in database.log))
        self.assertTrue(self.read_state_file(operator)["market_provisioned"])
        self.assertEqual({path.name for path in (secrets / "market").iterdir()},
                         {"market.json", "market.conninfo", "refresh.json"})

    def test_market_directory_creates_by_rename_and_recovers_mid_create(self):
        """AC-OPS-107-06: creates market through a temporary sibling and repeats after each stop."""
        for stopped_after in ("create", "chmod", "chown"):
            with self.subTest(stopped_after=stopped_after):
                with tempfile.TemporaryDirectory() as temporary:
                    secrets = Path(temporary)
                    temporary_dir = secrets / ".market.tmp"
                    target = secrets / "market"
                    chown = Mock(side_effect=RuntimeError("injected stop") if stopped_after == "chmod"
                                 else None)
                    chmod = Mock(side_effect=RuntimeError("injected stop") if stopped_after == "create"
                                  else None)
                    renaming = Mock(side_effect=RuntimeError("injected stop"))
                    fake_os = SimpleNamespace(lstat=os.lstat, rmdir=os.rmdir,
                                              chmod=chmod, chown=chown)
                    if stopped_after in ("chown",):
                        fake_os.chmod = os.chmod
                    with (
                        patch.object(v2_bootstrap, "SECRETS", secrets),
                        patch.object(v2_bootstrap, "os", fake_os),
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                    ):
                        if stopped_after == "chown":
                            # Let chmod and chown complete, then stop the rename.
                            with patch.object(Path, "rename", renaming):
                                self.assertEqual(v2_bootstrap.main(["market-directory"]), 1)
                        else:
                            self.assertEqual(v2_bootstrap.main(["market-directory"]), 1)
                    self.assertTrue(temporary_dir.is_dir())
                    self.assertFalse(target.exists())
                    chown = Mock()
                    fake_os = SimpleNamespace(lstat=os.lstat, rmdir=os.rmdir,
                                              chmod=os.chmod, chown=chown)
                    with (
                        patch.object(v2_bootstrap, "SECRETS", secrets),
                        patch.object(v2_bootstrap, "os", fake_os),
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                    ):
                        self.assertEqual(v2_bootstrap.main(["market-directory"]), 0)
                    self.assertTrue(target.is_dir() and not target.is_symlink())
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o700)
                    self.assertFalse(temporary_dir.exists())
                    chown.assert_called_once_with(temporary_dir, 10001, 10001)
                    valid = SimpleNamespace(st_mode=stat.S_IFDIR | 0o700, st_uid=10001)
                    chown = Mock()
                    with (
                        patch.object(v2_bootstrap, "SECRETS", secrets),
                        patch.object(v2_bootstrap, "os",
                                     SimpleNamespace(lstat=lambda path: valid, chown=chown,
                                                     rmdir=Mock(), chmod=Mock())),
                        redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                    ):
                        self.assertEqual(v2_bootstrap.main(["market-directory"]), 0)
                    chown.assert_not_called()

    def test_market_directory_rejects_leftovers_and_bad_existing_directory(self):
        """AC-OPS-107-06: stale temp content, wrong owner, wrong mode and symlinks are refused."""
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            temporary_dir = secrets / ".market.tmp"
            temporary_dir.mkdir(mode=0o700)
            (temporary_dir / "content").write_text("synthetic")
            stderr = io.StringIO()
            with (
                patch.object(v2_bootstrap, "SECRETS", secrets),
                patch.object(v2_bootstrap, "os",
                             SimpleNamespace(lstat=os.lstat, rmdir=os.rmdir, chmod=os.chmod,
                                             chown=Mock())),
                redirect_stdout(io.StringIO()), redirect_stderr(stderr),
            ):
                self.assertEqual(v2_bootstrap.main(["market-directory"]), 1)
            self.assertEqual(stderr.getvalue(), "operator_bootstrap_failed\n")
            self.assertEqual((temporary_dir / "content").read_text(), "synthetic")
            self.assertFalse((secrets / "market").exists())

        for label, mode in (("owner", 0o700), ("mode", 0o755)):
            with self.subTest(label=label):
                with tempfile.TemporaryDirectory() as temporary:
                    secrets = Path(temporary)
                    target = secrets / "market"
                    target.mkdir(mode=mode)
                    os.chmod(target, mode)
                    info = target.stat()
                    uid = 501 if label == "owner" else 10001
                    valid = SimpleNamespace(st_mode=info.st_mode, st_uid=uid)
                    chown = Mock()
                    stderr = io.StringIO()
                    with (
                        patch.object(v2_bootstrap, "SECRETS", secrets),
                        patch.object(v2_bootstrap, "os",
                                     SimpleNamespace(lstat=lambda path: valid, chown=chown,
                                                     rmdir=Mock(), chmod=Mock())),
                        redirect_stdout(io.StringIO()), redirect_stderr(stderr),
                    ):
                        self.assertEqual(v2_bootstrap.main(["market-directory"]), 1)
                    self.assertEqual(stderr.getvalue(), "operator_bootstrap_failed\n")
                    chown.assert_not_called()
                    self.assertTrue(target.is_dir())
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            target = secrets / "target"
            target.mkdir(mode=0o700)
            link = secrets / "market"
            link.symlink_to(target, target_is_directory=True)
            stderr = io.StringIO()
            with (
                patch.object(v2_bootstrap, "SECRETS", secrets),
                patch.object(v2_bootstrap, "os",
                             SimpleNamespace(lstat=os.lstat, rmdir=Mock(), chmod=Mock(),
                                             chown=Mock())),
                redirect_stdout(io.StringIO()), redirect_stderr(stderr),
            ):
                self.assertEqual(v2_bootstrap.main(["market-directory"]), 1)
            self.assertEqual(stderr.getvalue(), "operator_bootstrap_failed\n")
            self.assertTrue(link.is_symlink())
            self.assertTrue(target.is_dir())

    def test_market_config_validates_the_pair_and_replaces_only_supplied_files(self):
        """AC-OPS-107-09: invalid files leave stored bytes unchanged; valid pairs update supplied files."""
        def run(payload, secrets):
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                patch.object(v2_bootstrap, "SECRETS", secrets),
                patch("sys.stdin", io.StringIO(json.dumps(payload))),
                redirect_stdout(stdout), redirect_stderr(stderr),
            ):
                code = v2_bootstrap.main(["market-config"])
            return code, stdout.getvalue(), stderr.getvalue()

        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            (secrets / "market").mkdir(mode=0o700)
            market_path = secrets / "market/market.json"
            refresh_path = secrets / "market/refresh.json"
            v2_bootstrap.private(market_path, b'{"provider":"none"}')
            v2_bootstrap.private(refresh_path, b"{}")
            original_market = market_path.read_bytes()
            original_refresh = refresh_path.read_bytes()
            for label, payload in (
                ("unknown key", {"market": '{"unknown":true}', "refresh": None}),
                ("out of range", {"market": None, "refresh": '{"lease_seconds":10}'}),
                ("bad fx", {"market": None, "refresh": '{"fx":"no"}'}),
                ("unofficial terms", {"market": '{"provider":"unofficial-yahoo-chart"}', "refresh": None}),
                ("oversized", {"market": '{"provider":"none"}' + " " * 4096, "refresh": None}),
            ):
                with self.subTest(label=label):
                    code, out, err = run(payload, secrets)
                    self.assertEqual((code, out, err), (1, "", "invalid_config\n"))
                    self.assertEqual(market_path.read_bytes(), original_market)
                    self.assertEqual(refresh_path.read_bytes(), original_refresh)
                    self.assertEqual({path.name for path in (secrets / "market").iterdir()},
                                     {"market.json", "refresh.json"})

            # A stored refresh file whose interval is valid for none but below the provider floor.
            v2_bootstrap.replace_private(refresh_path, b'{"securities_interval_seconds":60}')
            v2_bootstrap.replace_private(market_path, b'{"provider":"none"}')
            before_market = market_path.read_bytes()
            before_refresh = refresh_path.read_bytes()
            code, out, err = run({"market": '{"provider":"unofficial-yahoo-chart","accept_unofficial_terms":true}',
                                  "refresh": None}, secrets)
            self.assertEqual((code, out, err), (1, "", "invalid_config\n"))
            self.assertEqual(market_path.read_bytes(), before_market)
            self.assertEqual(refresh_path.read_bytes(), before_refresh)

            # A valid supplied pair replaces both, using mode 0600 with no temporary files left.
            code, out, err = run({"market": '{"provider":"none","cache_seconds":120}', "refresh": '{"btc":false}'},
                                 secrets)
            self.assertEqual((code, out, err), (0, "", ""))
            self.assertEqual(market_path.read_bytes(), b'{"provider":"none","cache_seconds":120}')
            self.assertEqual(refresh_path.read_bytes(), b'{"btc":false}')
            self.assertEqual({path.name for path in (secrets / "market").iterdir()},
                             {"market.json", "refresh.json"})
            for path in (market_path, refresh_path):
                self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

            # A null value reuses and keeps the stored file.
            code, out, err = run({"market": None, "refresh": '{"btc":true}'}, secrets)
            self.assertEqual((code, out, err), (0, "", ""))
            self.assertEqual(market_path.read_bytes(), b'{"provider":"none","cache_seconds":120}')
            self.assertEqual(refresh_path.read_bytes(), b'{"btc":true}')
            # AC-MKT-009C: fx:false is accepted and replaces only the refresh file.
            code, out, err = run({"market": None, "refresh": '{"fx":false}'}, secrets)
            self.assertEqual((code, out, err), (0, "", ""))
            self.assertEqual(market_path.read_bytes(), b'{"provider":"none","cache_seconds":120}')
            self.assertEqual(refresh_path.read_bytes(), b'{"fx":false}')

    def test_backup_and_restore_arguments_pass_market_role_only_at_market_revisions(self):
        """AC-OPS-107-10, AC-MKT-009C: backup and restore use --market-role at 0009 through 0012."""
        for revision in ("0004_ingestion", "0005_invite_status", "0006_user_preferences",
                         "0007_account_closures", "0008_bounded_validators",
                         "0009_market_prices", "0010_import_scale",
                         "0011_competing_streams", "0012_market_fx"):
            with self.subTest(revision=revision):
                arguments = list(v2_bootstrap.backup_arguments("/synthetic/backup", revision))
                has_market = "--market-role" in arguments
                self.assertEqual(has_market, revision in v2_bootstrap.MARKET_REVISIONS)
                if has_market:
                    self.assertEqual(arguments[arguments.index("--market-role") + 1], "kf_market")
                self.assertEqual(arguments[arguments.index("--runtime-role") + 1], v2_bootstrap.ROLES[1])
                self.assertEqual(arguments[arguments.index("--identity-role") + 1], v2_bootstrap.ROLES[2])
                self.assertEqual(arguments[arguments.index("--worker-role") + 1], v2_bootstrap.ROLES[3])

        with tempfile.TemporaryDirectory() as temporary:
            backup_root = Path(temporary)
            calls = []

            def web_command(*parts):
                calls.append(parts)
                return {"manifest_sha256": "a" * 64}

            with (
                tempfile.TemporaryDirectory() as backup_dir,
                patch.object(v2_bootstrap, "BACKUP_ROOT", backup_dir),
                patch.object(v2_bootstrap, "revision", return_value="0012_market_fx"),
                patch.object(v2_bootstrap, "web_command", side_effect=web_command),
                patch.object(v2_bootstrap, "pack_backup"),
            ):
                v2_bootstrap.backup_stream()
            self.assertEqual(calls[0][0:2], ("operator", "backup-ingestion"))
            self.assertIn("--market-role", calls[0])
            self.assertEqual(calls[0][calls[0].index("--market-role") + 1], "kf_market")
            calls.clear()

            for manifest_revision in ("0004_ingestion", "0008_bounded_validators",
                                      "0009_market_prices", "0010_import_scale",
                                      "0011_competing_streams", "0012_market_fx"):
                with self.subTest(manifest_revision=manifest_revision):
                    calls.clear()

                    def unpack(source, directory, revision=manifest_revision):
                        v2_bootstrap.private(directory / "manifest.json",
                                             json.dumps({"revision": revision}).encode())
                        v2_bootstrap.private(directory / "receipt.json",
                                             json.dumps({"manifest_sha256": "b" * 64}).encode())

                    with tempfile.TemporaryDirectory() as backup_dir:
                        with (
                            patch.object(v2_bootstrap, "BACKUP_ROOT", backup_dir),
                            patch.object(v2_bootstrap, "unpack_backup", side_effect=unpack),
                            patch.object(v2_bootstrap, "backup_receipt", return_value="b" * 64),
                            patch.object(v2_bootstrap, "web_command", side_effect=web_command),
                            patch.object(v2_bootstrap, "verify_key"),
                            patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO())),
                            redirect_stdout(io.StringIO()),
                        ):
                            v2_bootstrap.restore_stream()
                    self.assertEqual(calls[0][0:2], ("operator", "restore-ingestion"))
                    self.assertEqual(calls[0][-2:], ("--manifest-sha256", "b" * 64))
                    has_market = "--market-role" in calls[0]
                    self.assertEqual(has_market, manifest_revision in v2_bootstrap.MARKET_REVISIONS)
                    if has_market:
                        self.assertEqual(calls[0][calls[0].index("--market-role") + 1], "kf_market")
            calls.clear()

            # A receipt that fails manifest verification stops before reading the revision.
            def bad_unpack(source, directory):
                v2_bootstrap.private(directory / "manifest.json",
                                     json.dumps({"revision": "0009_market_prices"}).encode())
                v2_bootstrap.private(directory / "receipt.json",
                                     json.dumps({"manifest_sha256": "c" * 64}).encode())

            with tempfile.TemporaryDirectory() as backup_dir:
                with (
                    patch.object(v2_bootstrap, "BACKUP_ROOT", backup_dir),
                    patch.object(v2_bootstrap, "unpack_backup", side_effect=bad_unpack),
                    patch.object(v2_bootstrap, "web_command", side_effect=web_command),
                    patch("sys.stdin", SimpleNamespace(buffer=io.BytesIO())),
                    redirect_stdout(io.StringIO()), redirect_stderr(io.StringIO()),
                ):
                    self.assertEqual(v2_bootstrap.main(["restore-stream"]), 1)
            self.assertEqual(calls, [])


class ReadinessBootstrapTests(unittest.TestCase):
    def run_clear(self, secrets):
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(v2_bootstrap, "SECRETS", secrets),
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            code = v2_bootstrap.main(["readiness-clear"])
        return code, stdout.getvalue(), stderr.getvalue()

    def readiness_dir(self, base):
        directory = base / "readiness"
        directory.mkdir(mode=0o700)
        os.chmod(directory, 0o700)
        return directory

    def test_readiness_clear_removes_regular_receipts_and_refuses_unsafe_paths(self):
        """AC-OPS-107-02: readiness-clear removes regular receipts and refuses unsafe paths."""
        for content in (None, b'{"ok":true}', b'{"ok":false}', b"", b'{"ok":'):
            with self.subTest(content=content):
                with tempfile.TemporaryDirectory() as temporary:
                    secrets = Path(temporary)
                    readiness = self.readiness_dir(secrets)
                    receipt = readiness / "receipt.json"
                    if content is not None:
                        receipt.write_bytes(content)
                        os.chmod(receipt, 0o600)
                    self.assertEqual(self.run_clear(secrets), (0, "", ""))
                    self.assertFalse(receipt.exists())
                    self.assertTrue(readiness.is_dir())
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            readiness = self.readiness_dir(secrets)
            target = secrets / "outside"
            target.write_bytes(b"outside")
            link = readiness / "receipt.json"
            link.symlink_to(target)
            self.assertEqual(self.run_clear(secrets), (1, "", "readiness_receipt_invalid\n"))
            self.assertTrue(link.is_symlink())
            self.assertEqual(target.read_bytes(), b"outside")
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            readiness = self.readiness_dir(secrets)
            link = readiness / "receipt.json"
            link.symlink_to(secrets / "missing")
            self.assertEqual(self.run_clear(secrets), (1, "", "readiness_receipt_invalid\n"))
            self.assertTrue(link.is_symlink())
            self.assertFalse((secrets / "missing").exists())
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            readiness = self.readiness_dir(secrets)
            receipt = readiness / "receipt.json"
            receipt.mkdir()
            (receipt / "content").write_text("synthetic")
            self.assertEqual(self.run_clear(secrets), (1, "", "readiness_receipt_invalid\n"))
            self.assertEqual((receipt / "content").read_text(), "synthetic")
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            target = secrets / "target"
            target.mkdir(mode=0o700)
            os.chmod(target, 0o700)
            (target / "receipt.json").write_text("preserved")
            link = secrets / "readiness"
            link.symlink_to(target, target_is_directory=True)
            self.assertEqual(self.run_clear(secrets), (1, "", "readiness_receipt_invalid\n"))
            self.assertTrue(link.is_symlink())
            self.assertEqual((target / "receipt.json").read_text(), "preserved")
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            readiness = self.readiness_dir(secrets)
            receipt = readiness / "receipt.json"
            receipt.write_bytes(b"preserved")
            os.chmod(receipt, 0o600)
            os.chmod(readiness, 0o755)
            self.assertEqual(self.run_clear(secrets), (1, "", "readiness_receipt_invalid\n"))
            self.assertEqual(receipt.read_bytes(), b"preserved")
        with tempfile.TemporaryDirectory() as temporary:
            secrets = Path(temporary)
            self.assertEqual(self.run_clear(secrets), (1, "", "readiness_receipt_invalid\n"))

    def test_prepare_worker_recovers_torn_files_and_refuses_other_content(self):
        """AC-OPS-107-02: only an empty or truncated worker.json is replaced with the expected bytes."""
        state = {"settings": {"instance_id": "synthetic-instance", "worker_id": "synthetic-worker",
                              "credential_epoch": "1"},
                 "realm_digest": None}

        def make_worker_secrets():
            temporary = tempfile.TemporaryDirectory()
            self.addCleanup(temporary.cleanup)
            secrets = Path(temporary.name) / "secrets"
            (secrets / "worker").mkdir(parents=True, mode=0o700)
            return secrets

        def run_worker(secrets):
            write_state = Mock()
            with (
                patch.object(v2_bootstrap, "SECRETS", secrets),
                patch.object(v2_bootstrap, "read_state", return_value=dict(state)),
                patch.object(v2_bootstrap, "realm", return_value="synthetic-realm"),
                patch.object(v2_bootstrap, "write_state", write_state),
            ):
                v2_bootstrap.prepare_worker()
            write_state.assert_called_once_with(
                state | {"realm_digest": "synthetic-realm"})

        def expected_bytes(secrets):
            target = secrets / "worker/worker.json"
            run_worker(secrets)
            value = target.read_bytes()
            target.unlink()
            return value

        for length in (0, 1, 2, 100):
            with self.subTest(kind="truncated", length=length):
                secrets = make_worker_secrets()
                expected = expected_bytes(secrets)
                target = secrets / "worker/worker.json"
                target.write_bytes(expected[:min(length, len(expected) - 1)])
                os.chmod(target, 0o600)
                run_worker(secrets)
                self.assertEqual(target.read_bytes(), expected)
                self.assertEqual(stat.S_IMODE(target.stat().st_mode), 0o600)
        secrets = make_worker_secrets()
        expected = expected_bytes(secrets)
        target = secrets / "worker/worker.json"
        target.write_bytes(expected)
        os.chmod(target, 0o600)
        before = target.stat()
        run_worker(secrets)
        after = target.stat()
        self.assertEqual(target.read_bytes(), expected)
        self.assertEqual((after.st_ino, after.st_mtime_ns), (before.st_ino, before.st_mtime_ns))
        for kind in ("different", "longer"):
            with self.subTest(kind=kind):
                secrets = make_worker_secrets()
                expected = expected_bytes(secrets)
                target = secrets / "worker/worker.json"
                content = (b"x" + expected[1:]) if kind == "different" else expected + b" "
                target.write_bytes(content)
                os.chmod(target, 0o600)
                with self.assertRaises((FileExistsError, ValueError)):
                    run_worker(secrets)
                self.assertEqual(target.read_bytes(), content)

    def test_readiness_message_uses_fixed_codes_and_controls(self):
        """AC-OPS-107-02: readiness failures print only fixed codes or controls in fixed order."""
        from kurafolio.ingestion.runtime_profile import CONTROLS as RUNTIME_CONTROLS

        self.assertEqual(v2_mvp.READINESS_CONTROLS, RUNTIME_CONTROLS)

        def result(code, stdout="", stderr=""):
            return SimpleNamespace(returncode=code, stdout=stdout.encode(), stderr=stderr.encode())

        for code in ("invalid_config", "output_exists", "image_unavailable", "engine_unavailable"):
            with self.subTest(code=code):
                message = v2_mvp.readiness_message(result(
                    2, "marker stdout\n", f"marker\nreadiness_refused code={code}\n"))
                self.assertEqual(message, f"Launcher readiness failed (code={code}).")
                self.assertNotIn("marker", message)
        message = v2_mvp.readiness_message(result(3, "", "marker\nreadiness_refused code=probe_cleanup_pending\n"))
        self.assertEqual(message, "Launcher readiness failed (code=probe_cleanup_pending).")
        for code, text in (
            (2, "readiness_refused code=probe_cleanup_pending"),
            (3, "readiness_refused code=invalid_config"),
            (2, "readiness_refused code=unknown_code"),
            (2, "marker without a code"),
            (0, "marker"),
            (4, "marker"),
            (130, "marker"),
        ):
            with self.subTest(code=code, text=text):
                self.assertEqual(v2_mvp.readiness_message(result(code, "marker\n", text + "\n")),
                                 "Launcher readiness failed.")
        ordered = v2_mvp.readiness_message(result(
            1, 'marker line\n{"ok":false,"failed":["pids","network"]}\nmarker after\n'))
        self.assertEqual(ordered, "Launcher readiness failed (controls=network,pids).")
        all_failed = v2_mvp.readiness_message(result(
            1, json.dumps({"ok": False, "failed": list(reversed(RUNTIME_CONTROLS))}) + "\n"))
        self.assertEqual(all_failed, "Launcher readiness failed (controls=" + ",".join(RUNTIME_CONTROLS) + ").")
        for bad in (
            '{"ok":true,"failed":[]}',
            '{"ok":false,"failed":[]}',
            '{"ok":false,"failed":["network","network"]}',
            '{"ok":false,"failed":["unknown"]}',
            '{"ok":false,"failed":[1]}',
            '{"ok":false,"failed":"network"}',
            '{"failed":["network"]}',
            'marker not json',
            '[]',
        ):
            with self.subTest(bad=bad):
                self.assertEqual(v2_mvp.readiness_message(result(1, bad + "\n", "marker\n")),
                                 "Launcher readiness failed.")


class ReadinessRetryTests(unittest.TestCase):
    def make_launcher(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        receipt = root / "receipt.json"
        settings = dict(
            instance_id="instance", worker_id="worker", credential_epoch="1", reference_fetch=False,
            port=39200, schema_target=v2_mvp.REVISION,
            images={"child": {"tag": "child", "id": "sha256:" + "c" * 64},
                    "operator": {"tag": "operator", "id": "sha256:" + "b" * 64}},
            context_manifest="/synthetic/context-manifest.json",
        )
        project = v2_mvp.Project("synthetic-test-v2", settings)
        state = dict(migrated=True, ingestion_installed=True, quarantined=False, activated=False,
                     market_provisioned=True, settings=copy.deepcopy(settings))
        control = dict(clears=0, probes=0, activations=[], saved_activated=0, writes=0,
                       fail_clear=False, fail_probe=None, fail_worker=False, fail_activation=False,
                       fail_activation_save=False, events=[])
        for action in ("check_images", "detect_socket", "up", "persist"):
            setattr(project, action, Mock())
        project.state = Mock(side_effect=lambda **kwargs: copy.deepcopy(state))

        def update_state(**fields):
            if fields.get("activated") is True:
                if control["fail_activation_save"]:
                    control["fail_activation_save"] = False
                    raise v2_mvp.DeploymentError("injected stop")
                control["saved_activated"] += 1
                control["events"].append(("saved", control["saved_activated"]))
            for key, value in fields.items():
                state[key] = copy.deepcopy(value)

        project.update_state = Mock(side_effect=update_state)

        def operator(*args, **kwargs):
            if args[:1] == ("revision",):
                return SimpleNamespace(
                    returncode=0,
                    stdout=json.dumps({"schema_revision": v2_mvp.REVISION}).encode(), stderr=b"")
            if args[:1] == ("readiness-clear",):
                control["clears"] += 1
                if control["fail_clear"]:
                    raise v2_mvp.DeploymentError("readiness_receipt_invalid")
                receipt.unlink(missing_ok=True)
                return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")
            if args[:1] == ("worker",):
                if control["fail_worker"]:
                    raise v2_mvp.DeploymentError("worker failed")
                return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")

        project.operator = Mock(side_effect=operator)

        def compose(*args, **kwargs):
            if args[:1] == ("run",):
                control["probes"] += 1
                if receipt.exists():
                    return SimpleNamespace(returncode=2, stdout=b"",
                                           stderr=b"readiness_refused code=output_exists\n")
                failure = control["fail_probe"]
                if failure == "raise":
                    control["fail_probe"] = None
                    raise RuntimeError("killed during probe")
                if failure == "partial":
                    control["fail_probe"] = None
                    receipt.write_text("partial")
                    raise RuntimeError("killed during probe")
                control["writes"] += 1
                if failure == "exit1":
                    control["fail_probe"] = None
                    receipt.write_text(f"failed-{control['writes']}")
                    return SimpleNamespace(returncode=1, stdout=b'{"ok":false,"failed":["network"]}\n',
                                           stderr=b"")
                receipt.write_text(f"receipt-{control['writes']}")
                return SimpleNamespace(returncode=0, stdout=b'{"ok":true,"failed":[]}\n', stderr=b"")
            if args[:1] == ("config",):
                return SimpleNamespace(
                    returncode=0,
                    stdout=b'{"services":{"api":{"command":["serve"]}}}', stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        project.compose = Mock(side_effect=compose)

        def migrate_step(name, *args, **kwargs):
            if name == "activate-ingestion":
                if control["fail_activation"]:
                    control["fail_activation"] = False
                    raise v2_mvp.DeploymentError("activation refused")
                content = receipt.read_text() if receipt.exists() else None
                control["activations"].append(content)
                control["events"].append(("activation", content))
            return None

        project.migrate_step = Mock(side_effect=migrate_step)
        return project, state, control, receipt

    def test_start_clears_before_every_probe_and_retries_after_stops(self):
        """AC-OPS-107-02: every retry clears, probes fresh and activates only the new receipt."""
        project, state, control, receipt = self.make_launcher()
        receipt.write_text("old-receipt")
        control["fail_worker"] = True
        with self.assertRaisesRegex(v2_mvp.DeploymentError, "^worker failed$"):
            project.start()
        self.assertEqual(receipt.read_text(), "old-receipt")
        self.assertEqual((control["clears"], control["probes"], control["activations"]), (0, 0, []))
        control["fail_worker"] = False
        project.start()
        self.assertEqual((control["clears"], control["probes"], control["saved_activated"]), (1, 1, 1))
        self.assertEqual(control["activations"], ["receipt-1"])
        self.assertEqual(receipt.read_text(), "receipt-1")
        self.assertEqual(control["events"][-2:], [("activation", "receipt-1"), ("saved", 1)])

        for mode, expected_after in (("raise", None), ("partial", "partial")):
            with self.subTest(mode=mode):
                project, state, control, receipt = self.make_launcher()
                receipt.write_text("old-receipt")
                control["fail_probe"] = mode
                with self.assertRaisesRegex(RuntimeError, "killed during probe"):
                    project.start()
                if expected_after is None:
                    self.assertFalse(receipt.exists())
                else:
                    self.assertEqual(receipt.read_text(), expected_after)
                self.assertEqual(control["activations"], [])
                self.assertEqual(control["saved_activated"], 0)
                project.start()
                self.assertEqual((control["clears"], control["probes"], control["saved_activated"]),
                                 (2, 2, 1))
                self.assertEqual(control["activations"], ["receipt-1"])
                self.assertEqual(receipt.read_text(), "receipt-1")

        project, state, control, receipt = self.make_launcher()
        receipt.write_text("old-receipt")
        control["fail_probe"] = "exit1"
        with self.assertRaisesRegex(v2_mvp.DeploymentError,
                                    "^Launcher readiness failed \\(controls=network\\)\\.$"):
            project.start()
        self.assertEqual(receipt.read_text(), "failed-1")
        self.assertEqual(control["activations"], [])
        self.assertEqual(control["saved_activated"], 0)
        project.start()
        self.assertEqual((control["clears"], control["probes"], control["saved_activated"]), (2, 2, 1))
        self.assertEqual(control["activations"], ["receipt-2"])
        self.assertEqual(receipt.read_text(), "receipt-2")

        project, state, control, receipt = self.make_launcher()
        receipt.write_text("old-receipt")
        control["fail_activation"] = True
        with self.assertRaisesRegex(v2_mvp.DeploymentError, "^activation refused$"):
            project.start()
        self.assertEqual(receipt.read_text(), "receipt-1")
        self.assertEqual(control["activations"], [])
        self.assertEqual(control["saved_activated"], 0)
        project.start()
        self.assertEqual((control["clears"], control["probes"], control["saved_activated"]), (2, 2, 1))
        self.assertEqual(control["activations"], ["receipt-2"])
        self.assertEqual(receipt.read_text(), "receipt-2")

        project, state, control, receipt = self.make_launcher()
        receipt.write_text("old-receipt")
        control["fail_activation_save"] = True
        with self.assertRaisesRegex(v2_mvp.DeploymentError, "^injected stop$"):
            project.start()
        self.assertEqual(control["activations"], ["receipt-1"])
        self.assertEqual(control["saved_activated"], 0)
        self.assertIs(state["activated"], False)
        self.assertEqual(receipt.read_text(), "receipt-1")
        project.start()
        self.assertEqual((control["clears"], control["probes"], control["saved_activated"]), (2, 2, 1))
        self.assertEqual(control["activations"], ["receipt-1", "receipt-2"])
        self.assertEqual(receipt.read_text(), "receipt-2")
        self.assertEqual(control["events"][-2:], [("activation", "receipt-2"), ("saved", 1)])

        project, state, control, receipt = self.make_launcher()
        receipt.write_text("old-receipt")
        control["fail_clear"] = True
        with self.assertRaisesRegex(v2_mvp.DeploymentError, "^readiness_receipt_invalid$"):
            project.start()
        self.assertEqual(control["clears"], 1)
        self.assertEqual(control["probes"], 0)
        self.assertEqual(control["activations"], [])
        self.assertEqual(control["saved_activated"], 0)
        self.assertEqual(receipt.read_text(), "old-receipt")


class BootstrapTests(unittest.TestCase):
    def test_revision_is_read_only_and_suppresses_database_errors(self):
        """AC-OPS-021-01: read exactly one string revision using the operator connection."""
        for rows in ([("0005_invite_status",)], [], [("first",), ("second",)], [(7,)], None):
            with self.subTest(rows=rows):
                driver = Mock()
                connection = driver.connect.return_value = Mock()
                connection.__enter__ = Mock(return_value=connection)
                connection.__exit__ = Mock(return_value=False)
                query = connection.execute
                query.return_value.fetchmany.return_value = rows
                if rows is None:
                    query.side_effect = RuntimeError("synthetic database text")
                out, err = io.StringIO(), io.StringIO()
                with (patch.dict(sys.modules, {"psycopg": driver}),
                      patch.object(v2_bootstrap, "read_private", return_value=b"synthetic DSN") as read,
                      redirect_stdout(out), redirect_stderr(err)):
                    code = v2_bootstrap.main(["revision"])
                read.assert_called_once_with(v2_bootstrap.OPERATOR / "operator.conninfo", 4096)
                driver.connect.assert_called_once_with("synthetic DSN")
                self.assertIs(connection.read_only, True)
                query.assert_called_once_with("SELECT version_num FROM wl_pg.alembic_version")
                if rows is not None:
                    query.return_value.fetchmany.assert_called_once_with(2)
                if rows == [("0005_invite_status",)]:
                    self.assertEqual((code, json.loads(out.getvalue()), err.getvalue()),
                                     (0, {"schema_revision": "0005_invite_status"}, ""))
                else:
                    self.assertEqual((code, out.getvalue(), err.getvalue()),
                                     (1, "", "operator_bootstrap_failed\n"))

    def test_artifact_catalog_and_profiles(self):
        """AC-OPS-021-05: the pinned child proves both V2 import descriptors."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            manifest = root / "context-manifest.json"
            source = "src/kurafolio/source_builtin.py"
            wrapper = "src/kurafolio/ingestion/runner_child.py"
            inputs = {}
            for name in (source, wrapper):
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                content = ("# Synthetic input: " + path.name + "\n").encode()
                path.write_bytes(content)
                inputs[name] = hashlib.sha256(content).hexdigest()
            manifest.write_text(json.dumps({"files": inputs}))
            (root / "pyproject.toml").write_text('[project]\nname="kurafolio"\nversion="1.0"\n')
            child_id = "sha256:" + "a" * 64
            artifact, catalog, encoded_catalog, profiles, proof = v2_bootstrap.proof_inputs(
                manifest, child_id, root=root)
            self.assertEqual(json.loads(encoded_catalog)["catalog_revision"], "1")
            self.assertEqual({a.status for a in catalog.availability}, {"ACTIVE"})
            self.assertEqual({d.display_name for d in catalog.definitions}, {"Wealthsimple holdings", "Bull Bitcoin orders"})
            self.assertEqual({d.publisher_label for d in catalog.definitions}, {"Kurafolio built-in"})
            self.assertEqual({d.docs_url for d in catalog.definitions}, {None})
            self.assertEqual({e["target"] for e in json.loads(artifact)["entry_points"]}, {v2_bootstrap.TARGET})
            self.assertEqual({d.entry_point_name for d in catalog.installations},
                             {"wealthsimple.holdings", "bullbitcoin.orders"})
            self.assertEqual({p["installation_id"] for p in json.loads(proof)["installations"]},
                             {installation_id(d) for d in catalog.installations})
            self.assertEqual(wrapper_catalog(json.loads(profiles))[0], profiles)
            by_installation = {installation_id(d): d for d in catalog.installations}
            for item in json.loads(profiles):
                desc = by_installation[item["installation_id"]]
                self.assertEqual(item["image_digest"], child_id[7:])
                self.assertEqual(item["wrapper_sha256"], inputs[wrapper])
                self.assertEqual(item["distribution"], desc.package_distribution)
                self.assertEqual(item["entry_point"], desc.entry_point_target)
                self.assertEqual(item["format_versions"], list(desc.format_versions))
                self.assertEqual(item["projection"], "parser2-minimal-v1")
                self.assertEqual(item["identity_policy"], {
                    "wealthsimple": "snapshot_semantic", "bullbitcoin": "provider_scoped_stable",
                }[desc.provider_id])
            (root / wrapper).write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "invalid_context_manifest"):
                v2_bootstrap.proof_inputs(manifest, child_id, root=root)


class HostTests(unittest.TestCase):
    def test_init_root_run_argv(self):
        """AC-OPS-021-01: the root run can only initialize the isolated secrets volume."""
        project = v2_mvp.Project("synthetic-test-v2")
        args = v2_mvp.parser().parse_args(["init", "--project", project.name])
        with (
            tempfile.TemporaryDirectory() as temporary,
            patch.object(v2_mvp, "command", return_value=Mock(stdout=b"")) as docker,
            patch.object(v2_mvp, "bind_available"),
            patch.object(v2_mvp, "select_subnet", return_value=("10.20.30.0/24", "10.20.30.10")),
            patch.object(v2_mvp, "engine_info"),
            patch.object(v2_mvp, "require_postgres"),
            patch.object(v2_mvp, "pg_user", return_value=("999", "998")),
            patch.object(v2_mvp, "build", return_value={"images": {"operator": {"id": "synthetic-image"}}}),
            patch.object(project, "operator"),
            patch.object(project, "up"),
        ):
            project.path = Path(temporary) / "new-project" / "settings.json"
            v2_mvp.initialize(project, args)
        self.assertEqual([c for c in docker.call_args_list if c.args[0] == "run"], [call(
            "run", "--rm", "--pull", "never", "--name", "synthetic-test-v2-secrets-init",
            "--label", "kurafolio.v2.project=synthetic-test-v2", "--network", "none", "--read-only",
            "--user", "0:0", "--cap-drop", "ALL", "--cap-add", "CHOWN", "--cap-add", "FOWNER",
            "--cap-add", "DAC_OVERRIDE", "--security-opt", "no-new-privileges:true",
            "--mount", "type=volume,source=synthetic-test-v2_secrets,target=/run/kurafolio",
            "--entrypoint", "python", "synthetic-image", "/app/scripts/v2_bootstrap.py", "directories",
            "--pg-uid", "999", "--pg-gid", "998",
        )])

    def test_native_windows_refusal_happens_before_parsing(self):
        """AC-OPS-021-01: the native Windows refusal touches neither Docker nor files."""
        with (tempfile.TemporaryDirectory() as temporary, patch.object(v2_mvp, "ROOT", Path(temporary)),
              patch.object(v2_mvp, "os", SimpleNamespace(name="nt")),
              patch.object(v2_mvp, "parser") as parser, patch.object(v2_mvp, "command") as docker,
              redirect_stderr(io.StringIO()) as stderr):
            self.assertEqual(v2_mvp.main(["init"]), 2)
            self.assertFalse((Path(temporary) / "work").exists())
        parser.assert_not_called()
        docker.assert_not_called()
        self.assertEqual(stderr.getvalue(),
                         "Run this script from a WSL 2 shell on Windows; native Windows is not supported.\n")

    def test_windows_docs_name_wsl_and_verification_boundary(self):
        """AC-OPS-021-06: require WSL 2 and name native Windows as unsupported."""
        text = (ROOT / "docs/web-v2-deploy.md").read_text()
        prerequisites = text.split("## Prerequisites", 1)[1].split("## First run", 1)[0]
        self.assertIn("On Windows, run the script from a WSL 2", prerequisites)
        self.assertIn("has not been verified", prerequisites)
        limits = text.split("## What the MVP leaves out", 1)[1]
        self.assertIn("No native Windows", limits)
        self.assertIn("OPS-015", limits)

    def test_exact_pull_policies_and_stage_pins(self):
        """AC-OPS-021-01: provision only the approved digest and local project images."""
        compose = (ROOT / "compose.v2.yaml").read_text()
        blocks = re.split(r"\n  ([a-z-]+):\n", "\n" + compose.split("services:\n", 1)[1].split("\nnetworks:\n", 1)[0])
        by_name = dict(zip(blocks[1::2], blocks[2::2], strict=True))
        pg = re.search(r"^\s+image:\s+(postgres@sha256:[a-f0-9]{64})", by_name["postgres"], re.M)[1]
        self.assertIn(pg, (ROOT / "compose.pg-foundation.yaml").read_text())
        self.assertIn("pull_policy: missing", by_name["postgres"])
        images = re.findall(r"^\s+image:\s+(.+)$", compose, re.M)
        self.assertEqual(set(images), {pg, *(
            "${KURAFOLIO_V2_IMAGE_PREFIX}-" + name + ":local" for name in ("api", "operator", "ingestion")
        )})
        self.assertEqual(compose.count("pull_policy: never"), 6)
        self.assertEqual(compose.count("/var/run/docker.sock:/var/run/docker.sock"), 1)
        operator = (ROOT / "Dockerfile.operator").read_text()
        ingestion = (ROOT / "Dockerfile.ingestion").read_text()
        self.assertEqual(operator.splitlines()[1], ingestion.splitlines()[1])
        self.assertNotIn("--require-hashes", operator)
        self.assertIn("-r /app/requirements-pg-test.lock", operator)

    def test_postgres_is_pulled_by_digest_only_on_cache_miss(self):
        """AC-OPS-021-01: no pulls on a cached digest."""
        with patch.object(v2_mvp, "image_id", return_value="sha256:" + "0" * 64), patch.object(v2_mvp, "command") as call:
            v2_mvp.require_postgres()
            call.assert_not_called()
        with patch.object(v2_mvp, "image_id", return_value=None), patch.object(v2_mvp, "command") as call:
            v2_mvp.require_postgres()
            self.assertEqual(len(call.call_args_list), 1)
            self.assertEqual(call.call_args.args, ("pull", v2_mvp.POSTGRES))

    def test_reserved_project_and_taken_port_preflight(self):
        """AC-OPS-021-04: refuse SQLite's name and in-use port before mutation."""
        with patch.object(v2_mvp, "docker") as docker:
            self.assertEqual(v2_mvp.main(["init", "--project", "kurafolio"]), 1)
            docker.assert_not_called()
        project = v2_mvp.Project("synthetic-test-v2")
        with patch.object(v2_mvp, "command", return_value=subprocess.CompletedProcess([], 0, b"", b"")) as call:
            with patch.object(v2_mvp, "bind_available", side_effect=v2_mvp.DeploymentError("Loopback port is in use.")):
                args = v2_mvp.parser().parse_args(["init", "--project", project.name, "--port", "8000"])
                with self.assertRaisesRegex(v2_mvp.DeploymentError, "port is in use"):
                    v2_mvp.initialize(project, args)
            self.assertEqual([entry.args[:2] for entry in call.call_args_list], [("volume", "ls")])

    def test_minimum_versions_and_containerd_warning(self):
        """AC-OPS-021-01: enforce subpath minima without changing engine state."""
        def result(value):
            return subprocess.CompletedProcess([], 0, value, b"")

        for old in ((b"25.0.5", b"2.26.0"), (b"26.0.0", b"2.25.0")):
            with patch.object(v2_mvp, "command", side_effect=map(result, old)) as docker:
                with self.assertRaisesRegex(v2_mvp.DeploymentError, "26.0"):
                    v2_mvp.engine_info()
                self.assertEqual(docker.call_count, 2)
        engine = dict(OSType="linux", Architecture="arm64", NCPU=2, CgroupVersion="2")
        for containerd in (False, True):
            engine["DriverStatus"] = ([["driver-type", "io.containerd.snapshotter.v1"]] if containerd else [])
            with patch.object(v2_mvp, "command", side_effect=map(result, (
                b"26.0.0", b"2.26.0", json.dumps(engine).encode()
            ))), patch("builtins.print") as printer:
                v2_mvp.engine_info()
                self.assertEqual(printer.call_count, int(containerd))

    def test_port_check_checks_docker_then_local_tcp(self):
        """AC-OPS-021-04: refuse a Docker publication even if a local bind could succeed."""
        with patch.object(v2_mvp, "command") as docker, patch.object(v2_mvp.socket, "socket") as socket:
            docker.return_value.stdout = b"published-container\n"
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "port is in use"):
                v2_mvp.bind_available(39200)
            docker.assert_called_once_with("ps", "--quiet", "--filter", "publish=39200/tcp")
            socket.assert_not_called()
            docker.return_value.stdout = b""
            v2_mvp.bind_available(39200)
            bind = socket.return_value.__enter__.return_value.bind
            bind.assert_called_once_with(("127.0.0.1", 39200))
            bind.side_effect = OSError("in use")
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "port is in use"):
                v2_mvp.bind_available(39200)

    def test_failed_init_reports_retained_volumes_and_never_deletes(self):
        """AC-OPS-021-01: preserve initialized resources and give decision 47 cleanup names."""
        for failure in (v2_mvp.DeploymentError, OSError, KeyboardInterrupt):
            with self.subTest(failure=failure.__name__), tempfile.TemporaryDirectory() as temporary:
                project = v2_mvp.Project("synthetic-test-v2")
                project.path = Path(temporary) / "new-project" / "settings.json"
                args = v2_mvp.parser().parse_args(["init", "--project", project.name])
                error = failure()
                stderr = io.StringIO()
                with (
                    patch.object(v2_mvp, "command", side_effect=[
                        Mock(stdout=b""), Mock(), error,
                    ]) as docker,
                    patch.object(v2_mvp, "bind_available"),
                    patch.object(v2_mvp, "select_subnet", return_value=("10.20.30.0/24", "10.20.30.10")),
                    patch.object(v2_mvp, "engine_info"),
                    patch.object(v2_mvp, "require_postgres"),
                    patch.object(v2_mvp, "pg_user", return_value=("999", "999")),
                    patch.object(v2_mvp, "build", return_value={}),
                    redirect_stderr(stderr),
                    self.assertRaises(failure) as raised,
                ):
                    v2_mvp.initialize(project, args)
                self.assertIs(raised.exception, error)
                self.assertTrue(project.path.is_file())
                self.assertEqual([entry.args[:2] for entry in docker.call_args_list],
                                 [("volume", "ls"), ("volume", "create"), ("volume", "create")])
                self.assertIn(
                    "docker volume rm synthetic-test-v2_pg-data synthetic-test-v2_secrets "
                    "synthetic-test-v2_backups synthetic-test-v2_import-worker-journal "
                    "synthetic-test-v2_import-launcher-journal",
                    stderr.getvalue(),
                )

    def test_missing_settings_state_mismatch_and_wrong_tag(self):
        """AC-OPS-021-01: refuse inconsistent instance identity."""
        project = v2_mvp.Project("synthetic-test-v2", {"images": {
            "api": {"tag": "synthetic-test-v2-api:local", "id": "sha256:" + "a" * 64},
            "child": None,
        }})
        with tempfile.TemporaryDirectory() as temporary:
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "settings"):
                v2_mvp.read_settings(Path(temporary) / "missing")
        with patch.object(project, "operator", return_value=subprocess.CompletedProcess(
                [], 0, b'{"settings":{}}', b"")):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "differ"):
                project.state()
        with patch.object(v2_mvp, "image_id", return_value="sha256:" + "b" * 64):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "tag"):
                project.check_images()

    def test_limits_are_documented(self):
        """AC-OPS-021-06: deployment docs name the release and recovery limits."""
        text = (ROOT / "docs/web-v2-deploy.md").read_text().split("## What the MVP leaves out", 1)[1]
        for ticket in ("OPS-104", "OPS-014", "IMP-109", "IMP-007Z", "OPS-015", "IMP-120", "IMP-121"):
            self.assertIn(ticket, text)

    def test_overlapping_subnet_is_refused(self):
        """AC-OPS-021-01: overlapping IPAM is detected using read-only Docker calls."""
        network = [{"IPAM": {"Config": [{"Subnet": "172.30.0.0/16"}]}}]
        with patch.object(v2_mvp, "command", side_effect=[
            subprocess.CompletedProcess([], 0, b"example-id\n", b""),
            subprocess.CompletedProcess([], 0, json.dumps(network).encode(), b""),
        ]) as docker:
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "overlaps"):
                v2_mvp.select_subnet("172.30.231.0/24")
        self.assertEqual([call.args[:2] for call in docker.call_args_list],
                         [("network", "ls"), ("network", "inspect")])

    def test_proof_socket_is_not_mounted_for_other_operator_runs(self):
        """AC-OPS-021-01: only explicitly requested proof work mounts the socket."""
        project = v2_mvp.Project("synthetic-test-v2", {"context_manifest": "/synthetic/context-manifest.json"})
        ok = subprocess.CompletedProcess([], 0, b"", b"")
        with patch.object(project, "compose", return_value=ok) as compose:
            project.operator("state")
            self.assertIsNone(compose.call_args.kwargs["overlay"])
            project.operator("catalog", full=True)
            mounts = compose.call_args.kwargs["overlay"]["operator"]["volumes"]
            self.assertEqual([mount["type"] for mount in mounts], ["volume"])
            project.operator("migrate-proven", proof=True)
            mounts = compose.call_args.kwargs["overlay"]["operator"]["volumes"]
            self.assertEqual([mount["target"] for mount in mounts],
                             ["/var/run/docker.sock", "/run/context-manifest.json"])
            self.assertTrue(mounts[1]["read_only"])

    def test_compose_api_market_role_and_refresh_service_isolation(self):
        """AC-OPS-107-07: only refresh-market mounts market; it has no ports, environment or socket."""
        compose = (ROOT / "compose.v2.yaml").read_text()
        services = compose_services(compose)
        self.assertIn("- --market-role=kf_market", services["api"])
        self.assertLess(services["api"].index("- --worker-role=kf_worker"),
                        services["api"].index("- --market-role=kf_market"))
        self.assertNotIn("market-role", services["api-setup"])
        for name in ("api", "import-worker", "import-launcher"):
            block = services[name]
            self.assertNotIn("subpath: market", block)
            self.assertNotIn("target: /run/kurafolio/market", block)
            self.assertNotIn("target: /run/kurafolio\n", block)
        refresh = services["refresh-market"]
        self.assertIn("<<: *hardening", refresh)
        self.assertIn("image: ${KURAFOLIO_V2_IMAGE_PREFIX}-api:local", refresh)
        self.assertIn("pull_policy: never", refresh)
        self.assertIn("postgres: {condition: service_healthy}", refresh)
        self.assertIn('entrypoint: ["python", "-m", "kurafolio.web_v2"]', refresh)
        self.assertEqual(compose_command(services["refresh-market"]), [
            "refresh-market",
            "--market-file=/run/kurafolio/market/market.conninfo",
            "--market-config=/run/kurafolio/market/market.json",
            "--refresh-config=/run/kurafolio/market/refresh.json",
        ])
        self.assertIn("networks: [db, edge]", refresh)
        self.assertNotIn("ports:", refresh)
        self.assertNotIn("environment:", refresh)
        self.assertNotIn("/var/run/docker.sock", refresh)
        volumes = refresh.split("volumes:\n", 1)[1].split("healthcheck:\n", 1)[0]
        self.assertEqual(volumes.count("type: volume"), 1)
        self.assertIn("source: secrets", volumes)
        self.assertIn("target: /run/kurafolio/market", volumes)
        self.assertIn("subpath: market", volumes)
        self.assertIn("read_only: true", volumes)
        program = compose_healthcheck_program()
        self.assertIn("wl_market.runner WHERE id=1", program)
        self.assertIn("lease_expires_at > pg_catalog.clock_timestamp()", program)
        self.assertIn("/proc/1/stat", program)
        self.assertIn("/run/kurafolio/market/market.conninfo", program)
        self.assertIn("/tmp/kurafolio-refresh-health.json", program)
        self.assertIn("interval: 10s", refresh)
        self.assertIn("timeout: 5s", refresh)
        self.assertIn("retries: 12", refresh)

    def test_restore_requires_a_separate_private_key_before_initializing(self):
        """AC-OPS-021-03: reject missing or invalid key files without Docker calls."""
        with self.assertRaises(SystemExit):
            v2_mvp.parser().parse_args(["restore", "--project", "synthetic-target", "--from", "backup"])
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            backup = root / "backup"
            backup.mkdir(mode=0o700)
            key = root / "key"
            key.write_bytes(b"x" * 31)
            key.chmod(0o600)
            link = root / "link"
            link.symlink_to(key)
            misplaced = backup / "key"
            misplaced.write_bytes(b"x" * 32)
            misplaced.chmod(0o600)
            args = ["restore", "--project", "synthetic-target", "--from", str(backup), "--key-file"]
            with patch.object(v2_mvp, "initialize") as initialize:
                for invalid in (key, link, misplaced):
                    self.assertEqual(v2_mvp.main(args + [str(invalid)]), 1)
                key.write_bytes(b"x" * 32)
                key.chmod(0o644)
                self.assertEqual(v2_mvp.main(args + [str(key)]), 1)
                initialize.assert_not_called()

    def test_restore_reads_unwritable_directories_without_touching_siblings(self):
        """AC-OPS-021-03, AC-OPS-107-06: restore reads preserve sibling files in read-only media."""
        for directory_mode in (0o700, 0o500):
            with self.subTest(directory_mode=oct(directory_mode)):
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary)
                    key_directory = root / "key-directory"
                    backup = root / "backup"
                    key_directory.mkdir(mode=0o700)
                    backup.mkdir(mode=0o700)
                    key = key_directory / "instance.key"
                    key.write_bytes(b"k" * 32)
                    key.chmod(0o600)
                    manifest = backup / "manifest.json"
                    manifest.write_text('{"revision": "0012_market_fx"}')
                    manifest.chmod(0o600)
                    receipt = backup / "receipt.json"
                    receipt.write_text(json.dumps({
                        "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                    }))
                    receipt.chmod(0o600)
                    dump = backup / "ingestion.dump"
                    dump.write_bytes(b"synthetic backup stream")
                    dump.chmod(0o600)
                    siblings = {
                        v2_bootstrap.temporary_path(key): key_directory,
                        v2_bootstrap.temporary_path(receipt): backup,
                        v2_bootstrap.temporary_path(manifest): backup,
                    }
                    for path in siblings:
                        path.write_bytes(b"keep-" + path.name.encode())
                        path.chmod(0o600)
                    try:
                        key_directory.chmod(directory_mode)
                        backup.chmod(directory_mode)
                        project = v2_mvp.Project("synthetic-target")
                        project.operator = Mock()

                        @contextmanager
                        def stream_operator(action, *, stdin=None, stdout=None):
                            self.assertEqual(action, "restore-stream")
                            result = SimpleNamespace(
                                stdin=io.BytesIO(),
                                stdout=io.BytesIO(b'{"schema_revision": "0012_market_fx"}'))
                            yield result

                        project.stream_operator = Mock(side_effect=stream_operator)
                        args = SimpleNamespace(source=backup, key_file=key)
                        output, error = io.StringIO(), io.StringIO()
                        with (
                            patch.object(v2_mvp, "initialize") as initialize,
                            redirect_stdout(output), redirect_stderr(error),
                        ):
                            project.restore(args)
                        initialize.assert_called_once_with(project, args, restore=True)
                        project.operator.assert_called_once()
                        self.assertEqual(project.operator.call_args.args, ("import-key",))
                        self.assertEqual(project.operator.call_args.kwargs,
                                         {"data": b"k" * 32, "full": True})
                        self.assertEqual(json.loads(output.getvalue()),
                                         {"schema_revision": "0012_market_fx"})
                        self.assertEqual(error.getvalue(), "")
                        for path, parent in siblings.items():
                            self.assertEqual(path.read_bytes(), b"keep-" + path.name.encode())
                            self.assertEqual(path.parent, parent)
                        self.assertEqual(key.read_bytes(), b"k" * 32)
                        self.assertEqual(receipt.read_bytes(), json.dumps({
                            "manifest_sha256": hashlib.sha256(manifest.read_bytes()).hexdigest(),
                        }).encode())
                        self.assertEqual(manifest.read_text(), '{"revision": "0012_market_fx"}')
                    finally:
                        key_directory.chmod(0o700)
                        backup.chmod(0o700)


NO_HEALTH = object()


def up_id(service, suffix="1"):
    return hashlib.sha256(f"{service}:{suffix}".encode()).hexdigest()


def up_container(service, *, id=None, status="running", health="healthy", restarts=0,
                 oneoff="False"):
    return {
        "id": id or up_id(service), "service": service, "status": status,
        "health": health, "restarts": restarts, "oneoff": oneoff,
    }


def up_inspect_item(spec, project_name="synthetic-test-v2"):
    labels = {
        "com.docker.compose.project": project_name,
        "com.docker.compose.service": spec["service"],
    }
    if spec.get("oneoff") is not None:
        labels["com.docker.compose.oneoff"] = spec["oneoff"]
    state = {"Status": spec["status"]}
    if spec.get("health") is not NO_HEALTH:
        state["Health"] = {"Status": spec["health"]}
    return {
        "Id": spec["id"], "Config": {"Labels": labels}, "State": state,
        "RestartCount": spec["restarts"],
    }


class FakeUpClock:
    def __init__(self):
        self.value = 0.0
        self.sleeps = []

    def monotonic(self):
        return self.value

    def sleep(self, seconds):
        self.sleeps.append(seconds)
        self.value += seconds

    def advance(self, seconds):
        self.value += seconds


class FakeUpHarness:
    def __init__(self, testcase, readings, compose_actions=None):
        self.clock = FakeUpClock()
        self.readings = readings
        self.compose_actions = list(compose_actions or [])
        self.compose_calls = []
        self.ps_calls = []
        self.inspect_calls = []
        self.all_calls = []
        self.reading_index = 0
        self.pending = None
        temporary = tempfile.TemporaryDirectory()
        testcase.addCleanup(temporary.cleanup)
        self.project = v2_mvp.Project("synthetic-test-v2", dict(
            port=39200, db_subnet="10.0.0.0/24", postgres_ip="10.0.0.10",
            postgres_uid="999", postgres_gid="999", instance_id="instance",
            socket_gid=65534, reference_fetch=True,
        ))
        self.project.path = Path(temporary.name) / "settings.json"

    def next_descriptor(self):
        index = self.reading_index
        self.reading_index += 1
        if callable(self.readings):
            return self.readings(index, self)
        if index >= len(self.readings):
            raise AssertionError("unexpected extra container reading")
        return self.readings[index]

    def docker(self, *args, **kwargs):
        args = tuple(args)
        self.all_calls.append((args, kwargs))
        if args and args[0] == "compose":
            self.compose_calls.append((args, kwargs))
            action = self.compose_actions.pop(0) if self.compose_actions else None
            if action is None:
                return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
            if callable(action):
                return action(self, args, kwargs)
            if action.get("advance"):
                self.clock.advance(action["advance"])
            return SimpleNamespace(returncode=action.get("returncode", 0),
                                   stdout=action.get("stdout", b""),
                                   stderr=action.get("stderr", b""))
        if args and args[0] == "ps":
            self.ps_calls.append((args, kwargs))
            descriptor = self.next_descriptor()
            self.pending = descriptor
            kind = descriptor[0]
            if kind == "containers":
                ids = [spec["id"] for spec in descriptor[1]]
                return SimpleNamespace(returncode=0, stdout="\n".join(ids).encode(), stderr=b"")
            if kind == "ps_timeout":
                raise subprocess.TimeoutExpired("docker", 10)
            if kind == "ps_result":
                return SimpleNamespace(returncode=descriptor[1], stdout=descriptor[2], stderr=b"marker")
            if kind in ("inspect_timeout", "inspect_result"):
                ids = [spec["id"] for spec in descriptor[1]]
                return SimpleNamespace(returncode=0, stdout="\n".join(ids).encode(), stderr=b"")
            raise AssertionError(f"unknown descriptor {descriptor!r}")
        if len(args) >= 2 and args[0] == "container" and args[1] == "inspect":
            self.inspect_calls.append((args, kwargs))
            descriptor = self.pending
            kind = descriptor[0]
            if kind == "containers":
                payload = [up_inspect_item(spec, self.project.name) for spec in descriptor[1]]
                return SimpleNamespace(returncode=0, stdout=json.dumps(payload).encode(), stderr=b"")
            if kind == "inspect_timeout":
                raise subprocess.TimeoutExpired("docker", 10)
            if kind == "inspect_result":
                return SimpleNamespace(returncode=descriptor[2], stdout=descriptor[3], stderr=b"marker")
            raise AssertionError(f"unexpected inspect descriptor {descriptor!r}")
        raise AssertionError(f"unexpected docker call {args!r}")


class ServiceHealthTests(unittest.TestCase):
    def harness(self, readings, compose_actions=None):
        return FakeUpHarness(self, readings, compose_actions)

    @contextmanager
    def run_up(self, harness):
        with (
            patch.object(v2_mvp, "docker", harness.docker),
            patch.object(v2_mvp, "time", harness.clock),
        ):
            yield harness

    def compose_tails(self, harness):
        result = []
        for args, _ in harness.compose_calls:
            index = args.index("up")
            result.append(args[index:])
        return result

    def assert_safe_calls(self, harness):
        for args, kwargs in harness.all_calls:
            if args[0] == "compose":
                index = args.index("up")
                tail = args[index:]
                self.assertEqual(tail[0], "up")
                for forbidden in ("--wait", "--wait-timeout", "stop", "restart",
                                  "--force-recreate"):
                    self.assertNotIn(forbidden, tail)
            elif args[0] == "ps" or args[:2] == ("container", "inspect"):
                self.assertEqual(kwargs.get("timeout"), 10)
                self.assertIs(kwargs.get("capture_output"), True)
            else:
                self.fail(f"unsafe docker call {args!r}")

    def assert_health_message(self, names):
        return ("Services did not become healthy: " + ", ".join(names)
                + ". Check fixed project logs and retry.")

    def test_up_runs_postgres_then_other_services_with_no_deps_and_overlay(self):
        """AC-OPS-107-01, AC-OPS-107-08: two compose commands, one wait, no wait flags."""
        readings = [
            ("containers", [up_container("postgres")]),
            ("containers", [up_container("postgres"), up_container("api")]),
        ]
        harness = self.harness(readings)
        with self.run_up(harness):
            harness.project.up("postgres", "api")
        self.assertEqual(self.compose_tails(harness), [
            ("up", "-d", "postgres"),
            ("up", "-d", "--no-deps", "api"),
        ])
        self.assert_safe_calls(harness)
        self.assertEqual(harness.clock.sleeps, [])
        self.assertEqual(len(harness.inspect_calls), 2)
        self.assertEqual(harness.inspect_calls[0][1].get("timeout"), 10)

        readings = [("containers", [up_container("postgres")])]
        harness = self.harness(readings)
        with self.run_up(harness):
            harness.project.up("postgres")
        self.assertEqual(self.compose_tails(harness), [("up", "-d", "postgres")])
        self.assert_safe_calls(harness)

        readings = [
            ("containers", [up_container("postgres")]),
            ("containers", [up_container("postgres"), up_container("api")]),
        ]
        harness = self.harness(readings)
        overlay = {"api": {"command": ["serve", "--no-reference-fetch"]}}
        with self.run_up(harness):
            harness.project.up("postgres", "api", overlay=overlay)
        self.assertEqual(self.compose_tails(harness), [
            ("up", "-d", "postgres"),
            ("up", "-d", "--no-deps", "api"),
        ])
        first_args = harness.compose_calls[0][0]
        second_args = harness.compose_calls[1][0]
        self.assertEqual(list(first_args).count("-f"), 1)
        self.assertEqual(list(second_args).count("-f"), 2)

    def test_up_waits_through_unhealthy_and_accepts_healthy_at_deadline(self):
        """AC-OPS-107-08: unhealthy is not final; a last-reading pass succeeds."""
        for first in ("unhealthy", "starting"):
            with self.subTest(first=first):
                readings = [
                    ("containers", [up_container("postgres", health=first)]),
                    ("containers", [up_container("postgres", health="healthy")]),
                ]
                harness = self.harness(readings)
                with self.run_up(harness):
                    harness.project.up("postgres")
                self.assertEqual(harness.clock.value, 1.0)
                self.assertEqual(harness.clock.sleeps, [1.0])
                self.assert_safe_calls(harness)

        def last_reading(index, harness):
            if index == 120:
                return ("containers", [up_container("postgres")])
            return ("containers", [up_container("postgres", health="unhealthy")])

        harness = self.harness(last_reading)
        with self.run_up(harness):
            harness.project.up("postgres")
        self.assertEqual(harness.clock.value, 120.0)
        self.assertEqual(len(harness.clock.sleeps), 120)
        self.assertEqual(set(harness.clock.sleeps), {1.0})

    def test_up_deadline_names_only_unhealthy_services(self):
        """AC-OPS-107-08: starting, unhealthy, missing, duplicate, one-off and no Health time out."""
        failing = {
            "starting": ("containers", [up_container("postgres"), up_container("api", health="starting")]),
            "unhealthy": ("containers", [up_container("postgres"), up_container("api", health="unhealthy")]),
            "missing": ("containers", [up_container("postgres")]),
            "duplicate": ("containers", [up_container("postgres"),
                                          up_container("api", id=up_id("api", "1")),
                                          up_container("api", id=up_id("api", "2"))]),
            "oneoff": ("containers", [up_container("postgres"),
                                       up_container("api", oneoff="TRUE")]),
            "no-health": ("containers", [up_container("postgres"), up_container("api", health=NO_HEALTH)]),
        }
        for label, failing_reading in failing.items():
            with self.subTest(case=label):
                def readings(index, harness, failing_reading=failing_reading):
                    if index == 0:
                        return ("containers", [up_container("postgres")])
                    return failing_reading

                harness = self.harness(readings)
                with self.run_up(harness):
                    with self.assertRaises(v2_mvp.DeploymentError) as failed:
                        harness.project.up("postgres", "api")
                self.assertEqual(str(failed.exception), self.assert_health_message(["api"]))
                self.assertEqual(harness.clock.value, 120.0)
                self.assert_safe_calls(harness)
                self.assertEqual(self.compose_tails(harness), [
                    ("up", "-d", "postgres"),
                    ("up", "-d", "--no-deps", "api"),
                ])

    def test_up_unknown_readings_are_not_final_and_name_all_when_never_readable(self):
        """AC-OPS-107-08: every unknown read keeps waiting and names all awaited services."""
        unknown = {
            "ps-timeout": ("ps_timeout",),
            "ps-nonzero": ("ps_result", 1, b""),
            "ps-bad-bytes": ("ps_result", 0, b"\xff"),
            "ps-bad-id": ("ps_result", 0, b"not-an-id\n"),
            "inspect-timeout": ("inspect_timeout", [up_container("postgres"), up_container("api")]),
            "inspect-nonzero": ("inspect_result", [up_container("postgres"), up_container("api")], 1, b""),
            "inspect-bad-json": ("inspect_result", [up_container("postgres"), up_container("api")], 0, b"{"),
            "inspect-wrong-count": ("inspect_result", [up_container("postgres"), up_container("api")],
                                    0, json.dumps([up_inspect_item(up_container("postgres"))]).encode()),
            "inspect-malformed": ("inspect_result", [up_container("postgres"), up_container("api")],
                                  0, json.dumps([{"Id": "bad"}]).encode()),
        }
        for label, bad in unknown.items():
            with self.subTest(case=label):
                def readings(index, harness, bad=bad):
                    if index == 0:
                        return ("containers", [up_container("postgres")])
                    return bad

                harness = self.harness(readings)
                with self.run_up(harness):
                    with self.assertRaises(v2_mvp.DeploymentError) as failed:
                        harness.project.up("postgres", "api")
                self.assertEqual(str(failed.exception),
                                 self.assert_health_message(["postgres", "api"]))
                self.assertEqual(harness.clock.value, 120.0)
                self.assert_safe_calls(harness)

        # Unknown is not final: the next valid reading can succeed.
        readings = [
            ("containers", [up_container("postgres")]),
            ("ps_result", 1, b""),
            ("containers", [up_container("postgres"), up_container("api")]),
        ]
        harness = self.harness(readings)
        with self.run_up(harness):
            harness.project.up("postgres", "api")
        self.assertEqual(harness.clock.value, 1.0)

    def test_up_requires_one_reading_with_every_service_healthy(self):
        """AC-OPS-107-08: split readings never pass; postgres unhealthy in step 2 fails."""
        def alternating(index, harness):
            if index == 0:
                return ("containers", [up_container("postgres"), up_container("api", health="unhealthy")])
            if index % 2 == 1:
                return ("containers", [up_container("postgres"), up_container("api", health="unhealthy")])
            return ("containers", [up_container("postgres", health="unhealthy"), up_container("api")])

        harness = self.harness(alternating)
        with self.run_up(harness):
            with self.assertRaises(v2_mvp.DeploymentError) as failed:
                harness.project.up("postgres", "api")
        self.assertEqual(str(failed.exception), self.assert_health_message(["api"]))
        self.assertEqual(harness.clock.value, 120.0)

        def postgres_fails_in_step2(index, harness):
            if len(harness.compose_calls) < 2:
                return ("containers", [up_container("postgres"), up_container("api")])
            return ("containers", [up_container("postgres", health="unhealthy"), up_container("api")])

        harness = self.harness(postgres_fails_in_step2)
        with self.run_up(harness):
            with self.assertRaises(v2_mvp.DeploymentError) as failed:
                harness.project.up("postgres", "api")
        self.assertEqual(str(failed.exception), self.assert_health_message(["postgres"]))
        self.assertEqual(harness.clock.value, 120.0)
        self.assertEqual(harness.clock.sleeps, [1.0] * 120)

    def test_up_uses_one_deadline_across_both_compose_steps(self):
        """AC-OPS-107-08: the 120-second deadline is set once and never extended."""
        def readings(index, harness):
            if harness.clock.value < 30:
                return ("containers", [up_container("postgres", health="starting")])
            if harness.clock.value == 30 and len(harness.compose_calls) < 2:
                return ("containers", [up_container("postgres"), up_container("api")])
            return ("containers", [up_container("postgres"), up_container("api", health="unhealthy")])

        harness = self.harness(readings)
        with self.run_up(harness):
            with self.assertRaises(v2_mvp.DeploymentError) as failed:
                harness.project.up("postgres", "api")
        self.assertEqual(str(failed.exception), self.assert_health_message(["api"]))
        self.assertEqual(harness.clock.value, 120.0)
        self.assertEqual(len(harness.clock.sleeps), 120)

    def test_up_exited_twice_and_crash_loop_fail_before_deadline(self):
        """AC-OPS-107-08: exited/dead twice and 3 restarts above the lowest fail early."""
        readings = [
            ("containers", [up_container("postgres", status="exited")]),
            ("containers", [up_container("postgres")]),
        ]
        harness = self.harness(readings)
        with self.run_up(harness):
            harness.project.up("postgres")
        self.assertEqual(harness.clock.value, 1.0)

        for second in ("exited", "dead"):
            with self.subTest(second=second):
                same = up_id("postgres")
                readings = [
                    ("containers", [up_container("postgres", id=same, status="exited")]),
                    ("containers", [up_container("postgres", id=same, status=second)]),
                ]
                harness = self.harness(readings)
                with self.run_up(harness):
                    with self.assertRaises(v2_mvp.DeploymentError) as failed:
                        harness.project.up("postgres")
                self.assertEqual(str(failed.exception), self.assert_health_message(["postgres"]))
                self.assertEqual(harness.clock.value, 1.0)
                self.assertEqual(harness.clock.sleeps, [1.0])

        # Different container IDs reset the exited pair; a healthy replacement succeeds.
        readings = [
            ("containers", [up_container("postgres", id=up_id("postgres", "old"), status="exited")]),
            ("containers", [up_container("postgres", id=up_id("postgres", "new"), status="exited")]),
            ("containers", [up_container("postgres", id=up_id("postgres", "new"))]),
        ]
        harness = self.harness(readings)
        with self.run_up(harness):
            harness.project.up("postgres")
        self.assertEqual(harness.clock.value, 2.0)

        same = up_id("postgres")
        readings = [("containers", [up_container("postgres", id=same, health="starting",
                                                  restarts=value)]) for value in (2, 3, 4, 5)]
        harness = self.harness(readings)
        with self.run_up(harness):
            with self.assertRaises(v2_mvp.DeploymentError) as failed:
                harness.project.up("postgres")
        self.assertEqual(str(failed.exception), self.assert_health_message(["postgres"]))
        self.assertEqual(harness.clock.value, 3.0)
        self.assertEqual(harness.clock.sleeps, [1.0, 1.0, 1.0])

    def test_up_created_paused_and_restarting_keep_waiting(self):
        """AC-OPS-107-08: created, paused and restarting statuses keep waiting."""
        for status in ("created", "paused", "restarting"):
            with self.subTest(status=status):
                readings = [
                    ("containers", [up_container("postgres", status=status)]),
                    ("containers", [up_container("postgres")]),
                ]
                harness = self.harness(readings)
                with self.run_up(harness):
                    harness.project.up("postgres")
                self.assertEqual(harness.clock.value, 1.0)
                self.assertEqual(harness.clock.sleeps, [1.0])
                self.assert_safe_calls(harness)

    def test_up_exited_unknown_exited_then_healthy_succeeds(self):
        """AC-OPS-107-08: an unknown reading breaks the exited pair before a healthy reading."""
        same = up_id("postgres")
        readings = [
            ("containers", [up_container("postgres", id=same, status="exited")]),
            ("ps_result", 1, b""),
            ("containers", [up_container("postgres", id=same, status="exited")]),
            ("containers", [up_container("postgres", id=same)]),
        ]
        harness = self.harness(readings)
        with self.run_up(harness):
            harness.project.up("postgres")
        self.assertEqual(harness.clock.value, 3.0)
        self.assertEqual(harness.clock.sleeps, [1.0, 1.0, 1.0])
        self.assert_safe_calls(harness)

    def test_up_without_postgres_requested_still_awaits_postgres(self):
        """AC-OPS-107-08: admin-style up requests still wait for postgres and name it."""
        def readings(index, harness):
            if index == 0:
                return ("containers", [up_container("postgres")])
            return ("containers", [
                up_container("postgres", health="unhealthy"),
                up_container("api-setup"),
                up_container("api-setup-forward"),
            ])

        harness = self.harness(readings)
        with self.run_up(harness):
            with self.assertRaises(v2_mvp.DeploymentError) as failed:
                harness.project.up("api-setup", "api-setup-forward")
        self.assertEqual(str(failed.exception), self.assert_health_message(["postgres"]))
        self.assertEqual(harness.clock.value, 120.0)
        self.assertEqual(self.compose_tails(harness), [
            ("up", "-d", "postgres"),
            ("up", "-d", "--no-deps", "api-setup", "api-setup-forward"),
        ])
        self.assert_safe_calls(harness)

    def test_up_compose_failure_and_late_compose_return(self):
        """AC-OPS-107-08: compose nonzero fails at once; a post-deadline compose still reads once."""
        for actions in ([{"returncode": 1, "stderr": b"MARKER-COMPOSE"}],
                        [{"returncode": 0}, {"returncode": 2, "stderr": b"MARKER-COMPOSE"}]):
            with self.subTest(actions=actions):
                readings = [("containers", [up_container("postgres")])]
                harness = self.harness(readings, actions)
                with self.run_up(harness):
                    with self.assertRaises(v2_mvp.DeploymentError) as failed:
                        harness.project.up("postgres", "api")
                self.assertEqual(str(failed.exception),
                                 "Services could not be started. Check fixed project logs and retry.")
                self.assertNotIn("MARKER", str(failed.exception))
                self.assertEqual(harness.clock.sleeps, [])
                self.assert_safe_calls(harness)

        for api_health in ("healthy", "unhealthy"):
            with self.subTest(api_health=api_health):
                readings = [
                    ("containers", [up_container("postgres")]),
                    ("containers", [up_container("postgres"),
                                    up_container("api", health=api_health)]),
                ]
                harness = self.harness(readings, [{"returncode": 0}, {"returncode": 0, "advance": 121}])
                with self.run_up(harness):
                    if api_health == "healthy":
                        harness.project.up("postgres", "api")
                    else:
                        with self.assertRaises(v2_mvp.DeploymentError) as failed:
                            harness.project.up("postgres", "api")
                        self.assertEqual(str(failed.exception), self.assert_health_message(["api"]))
                self.assertEqual(harness.clock.value, 121.0)
                self.assertEqual(harness.clock.sleeps, [])
                self.assert_safe_calls(harness)

    def test_every_up_caller_aborts_without_address_or_later_mutation(self):
        """AC-OPS-107-01, AC-OPS-107-08: init, restore, migrate, admin, start and upgrade stop on health failure."""
        message = self.assert_health_message(["postgres"])
        failure = v2_mvp.DeploymentError(message)

        # migrate and admin through main.
        project = v2_mvp.Project("synthetic-test-v2", dict(
            port=39200, instance_id="instance", worker_id="worker", credential_epoch="1",
            schema_target=v2_mvp.REVISION, reference_fetch=True,
        ))
        project.load = Mock()
        project.check_images = Mock()
        project.state = Mock(return_value=dict(
            migrated=False, ingestion_installed=False, quarantined=False, activated=False))
        project.up = Mock(side_effect=failure)
        project.update_state = Mock()
        project.operator = Mock()
        project.web = Mock()
        for action in ("migrate", "admin"):
            project.state.return_value = dict(
                migrated=True if action == "admin" else False,
                ingestion_installed=False, quarantined=False, activated=False,
                schema_step=None,
            )
            stdout, stderr = io.StringIO(), io.StringIO()
            with (
                patch.object(v2_mvp, "Project", return_value=project),
                redirect_stdout(stdout), redirect_stderr(stderr),
            ):
                self.assertEqual(v2_mvp.main([action, "--project", project.name]), 1)
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn(message, stderr.getvalue())
            self.assertEqual(project.update_state.call_args_list, [])
            self.assertEqual(project.operator.call_args_list, [])
            self.assertEqual(project.web.call_args_list, [])

        # init and restore via initialize.
        for restore in (False, True):
            with self.subTest(restore=restore):
                project = v2_mvp.Project("synthetic-test-v2")
                args = v2_mvp.parser().parse_args(["init" if not restore else "restore",
                                                   "--project", project.name, "--port", "39200",
                                                   *(["--from", "backup", "--key-file", "key"] if restore else [])])
                project.up = Mock(side_effect=failure)
                project.operator = Mock()
                stdout, stderr = io.StringIO(), io.StringIO()
                with (
                    patch.object(v2_mvp, "command", return_value=SimpleNamespace(returncode=0, stdout=b"")),
                    patch.object(v2_mvp, "bind_available"),
                    patch.object(v2_mvp, "select_subnet", return_value=("10.20.30.0/24", "10.20.30.10")),
                    patch.object(v2_mvp, "engine_info"),
                    patch.object(v2_mvp, "require_postgres"),
                    patch.object(v2_mvp, "pg_user", return_value=("999", "999")),
                    patch.object(v2_mvp, "build", return_value={
                        "images": {"operator": {"id": "sha256:" + "a" * 64}}}),
                    patch.object(v2_mvp, "save_settings"),
                    patch.object(v2_mvp, "root_bootstrap"),
                    redirect_stdout(stdout), redirect_stderr(stderr),
                    self.assertRaises(v2_mvp.DeploymentError) as failed,
                ):
                    v2_mvp.initialize(project, args, restore=restore)
                self.assertEqual(str(failed.exception), message)
                self.assertEqual(stdout.getvalue(), "")
                project.operator.assert_called_once_with(
                    "secrets", *(("--restore",) if restore else ()),
                    full=True, data=json.dumps(project.settings).encode())

        # start: both up calls fail without later mutations or output.
        for when in ("postgres", "final"):
            with self.subTest(start=when):
                project = v2_mvp.Project("synthetic-test-v2", dict(
                    instance_id="instance", worker_id="worker", credential_epoch="1",
                    schema_target=v2_mvp.REVISION, reference_fetch=True, images={
                        "child": {"tag": "child", "id": "sha256:" + "c" * 64}}))
                project.load = Mock()
                project.settings = project.settings
                project.check_images = Mock()
                state = dict(migrated=True, ingestion_installed=True, quarantined=False,
                             activated=True, market_provisioned=True)
                project.state = Mock(side_effect=lambda **_: dict(state))
                project.update_state = Mock()
                project.operator = Mock(return_value=SimpleNamespace(
                    returncode=0, stdout=json.dumps({"schema_revision": v2_mvp.REVISION}).encode(),
                    stderr=b""))
                project.web = Mock()
                project.detect_socket = Mock()
                project.compose = Mock(return_value=SimpleNamespace(
                    returncode=0, stdout=b'{"services":{"api":{"command":["serve"]}}}', stderr=b""))
                project.persist = Mock()
                calls = {"count": 0}

                def fail_up(*args, **kwargs):
                    calls["count"] += 1
                    if (when == "postgres" and calls["count"] == 1) or (
                            when == "final" and calls["count"] == 2):
                        raise failure

                project.up = Mock(side_effect=fail_up)
                stdout, stderr = io.StringIO(), io.StringIO()
                with (
                    patch.object(v2_mvp, "Project", return_value=project),
                    redirect_stdout(stdout), redirect_stderr(stderr),
                ):
                    self.assertEqual(v2_mvp.main(["start", "--project", project.name]), 1)
                self.assertEqual(stdout.getvalue(), "")
                self.assertIn(message, stderr.getvalue())
                self.assertEqual(project.update_state.call_args_list, [])
                if when == "postgres":
                    self.assertEqual(project.operator.call_args_list, [])

        # upgrade fails at its postgres up before build or start.
        project = v2_mvp.Project("synthetic-test-v2", dict(
            instance_id="instance", worker_id="worker", credential_epoch="1",
            schema_target=v2_mvp.REVISION, reference_fetch=True,
            images={"child": {"tag": "child", "id": "sha256:" + "c" * 64}}))
        project.load = Mock()
        project.state = Mock(return_value=dict(migrated=True, quarantined=False))
        project.up = Mock(side_effect=failure)
        project.update_state = Mock()
        project.start = Mock()
        project.build = Mock()
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(v2_mvp, "Project", return_value=project),
            patch.object(v2_mvp, "image_id", return_value="sha256:" + "c" * 64),
            patch.object(v2_mvp, "build") as build,
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            self.assertEqual(v2_mvp.main(["upgrade", "--project", project.name]), 1)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn(message, stderr.getvalue())
        build.assert_not_called()
        project.start.assert_not_called()
        project.update_state.assert_not_called()


class HealthcheckTests(unittest.TestCase):
    def test_compose_healthcheck_tracks_renewal_and_takeover(self):
        """AC-OPS-107-08: the Compose health program passes only after the live lease changes or stays pinned."""
        source = compose_healthcheck_program()
        with tempfile.TemporaryDirectory() as temporary:
            base = Path(temporary)
            stat_path = base / "stat"
            market_path = base / "market.conninfo"
            state_path = base / "refresh-health.json"
            market_path.write_text("host=synthetic user=kf_market dbname=kurafolio_v2")
            for original, replacement in (
                ("/proc/1/stat", stat_path),
                ("/run/kurafolio/market/market.conninfo", market_path),
                ("/tmp/kurafolio-refresh-health.json", state_path),
            ):
                literal = f"pathlib.Path('{original}')"
                self.assertEqual(source.count(literal), 1)
                source = source.replace(literal, f"pathlib.Path({str(replacement)!r})")

            def write_stat(start):
                tokens = ["S"] + ["0"] * 18 + [str(start)]
                stat_path.write_text("123 (py) name) " + " ".join(tokens) + "\n")

            def run(row):
                connections = []

                class Connection:
                    def __init__(self):
                        self.read_only = False
                        self.query = None

                    def __enter__(self):
                        return self

                    def __exit__(self, *exc):
                        return False

                    def execute(self, query):
                        self.query = query
                        return SimpleNamespace(fetchone=lambda: row)

                def connect(dsn):
                    self.assertEqual(dsn, market_path.read_text())
                    connection = Connection()
                    connections.append(connection)
                    return connection

                out, err = io.StringIO(), io.StringIO()
                fake = SimpleNamespace(connect=connect)
                with (
                    patch.dict(sys.modules, {"psycopg": fake}),
                    redirect_stdout(out), redirect_stderr(err),
                ):
                    with self.assertRaises(SystemExit) as raised:
                        exec(compile(source, "<healthcheck>", "exec"), {"__name__": "__main__"})
                self.assertEqual((out.getvalue(), err.getvalue()), ("", ""))
                self.assertEqual(len(connections), 1)
                self.assertIs(connections[0].read_only, True)
                self.assertIn("wl_market.runner WHERE id=1", connections[0].query)
                self.assertIn("clock_timestamp()", connections[0].query)
                return raised.exception.code

            write_stat("11111")
            self.assertEqual(run(("holder-a", "2026-01-01T00:00:00.000000", True)), 1)
            state = json.loads(state_path.read_text())
            self.assertEqual((state["pid_start"], state["holder"], state["pinned"]),
                             ("11111", "holder-a", None))
            for _ in range(2):
                self.assertEqual(run(("holder-a", "2026-01-01T00:00:00.000000", True)), 1)
            self.assertIsNone(json.loads(state_path.read_text())["pinned"])
            self.assertEqual(run(("holder-a", "2026-01-01T00:00:10.000000", True)), 0)
            self.assertEqual(json.loads(state_path.read_text())["pinned"], "holder-a")
            self.assertEqual(run(("holder-a", "2026-01-01T00:00:20.000000", True)), 0)
            self.assertEqual(run(("holder-a", "2026-01-01T00:00:20.000000", False)), 1)
            self.assertEqual(run(("holder-a", None, True)), 1)
            self.assertEqual(run(("holder-b", "2026-01-01T00:00:30.000000", True)), 1)
            self.assertEqual(json.loads(state_path.read_text())["pinned"], "holder-a")
            write_stat("22222")
            self.assertEqual(run(("holder-c", "2026-01-01T00:00:40.000000", True)), 1)
            state = json.loads(state_path.read_text())
            self.assertEqual((state["pid_start"], state["holder"], state["pinned"]),
                             ("22222", "holder-c", None))
            self.assertEqual(run(("holder-d", "2026-01-01T00:00:50.000000", True)), 0)
            self.assertEqual(json.loads(state_path.read_text())["pinned"], "holder-d")
            state_path.write_text("{broken")
            self.assertEqual(run(("holder-e", "2026-01-01T00:01:00.000000", True)), 1)
            state = json.loads(state_path.read_text())
            self.assertEqual((state["holder"], state["pinned"]), ("holder-e", None))
            state_path.write_text('{"unexpected": true}')
            self.assertEqual(run(("holder-f", "2026-01-01T00:01:10.000000", True)), 1)
            self.assertEqual(json.loads(state_path.read_text())["holder"], "holder-f")
            self.assertEqual(run(("holder-e", "2026-01-01T00:01:20.000000", True)), 0)
            self.assertEqual(json.loads(state_path.read_text())["pinned"], "holder-e")


class StartTests(unittest.TestCase):
    def make_project(self, revision):
        project = v2_mvp.Project("synthetic-test-v2", dict(
            instance_id="instance", worker_id="worker", credential_epoch="1", reference_fetch=True,
            port=39200, schema_target=v2_mvp.REVISION,
        ))
        state = dict(migrated=True, ingestion_installed=False, quarantined=False, activated=False,
                     market_provisioned=True)
        events = Mock()
        for action in ("check_images", "state", "up", "operator", "web", "compose",
                       "migrate_step", "update_state", "detect_socket", "persist"):
            setattr(project, action, getattr(events, action))
        project.state.side_effect = state.copy
        project.update_state.side_effect = lambda **fields: state.update(fields)
        project.web.return_value = SimpleNamespace(stdout=b'{"bootstrap_closed": false}')
        project.compose.return_value = SimpleNamespace(
            returncode=0, stdout=b'{"services":{"api":{"command":["serve"]}}}')
        project.operator.return_value = SimpleNamespace(
            returncode=int(revision is None), stdout=json.dumps({"schema_revision": revision}).encode())
        return project, state, events

    def test_start_resumes_at_every_committed_ingestion_revision(self):
        """AC-OPS-021-01, AC-OPS-107-02, AC-MKT-009C: resume from 0003 through 0012 with ingestion_installed true or false."""
        targets = [target for target, _, _ in v2_mvp.INGESTION_CHAIN]
        self.assertEqual(targets, [
            "0003_source_lifecycle", "0004_ingestion", "0005_invite_status",
            "0006_user_preferences", "0007_account_closures", "0008_bounded_validators",
            "0009_market_prices", "0010_import_scale", "0011_competing_streams",
            "0012_market_fx",
        ])
        for installed in (False, True):
            for index, revision in enumerate(targets):
                with self.subTest(revision=revision, installed=installed):
                    project, state, events = self.make_project(revision)
                    state["ingestion_installed"] = installed
                    if revision == "0003_source_lifecycle":
                        project.web.return_value = SimpleNamespace(stdout=b'{"bootstrap_closed": true}')
                    project.start()
                    if revision == "0003_source_lifecycle":
                        self.assertEqual(project.web.call_args,
                                         call("identity", "status", "--schema-profile", "sources"))
                    else:
                        project.web.assert_not_called()
                    remaining = v2_mvp.INGESTION_CHAIN[index + 1:]
                    expected = [call.check_images(), call.state(), call.up("postgres"),
                                call.operator("revision", ok=False)]
                    if revision == "0003_source_lifecycle":
                        expected.append(call.web("identity", "status", "--schema-profile", "sources"))
                    if remaining:
                        expected.extend([call.compose("stop", *v2_mvp.SETUP_SERVICES),
                                         call.compose("rm", "--force", *v2_mvp.SETUP_SERVICES)])
                        for target, migration, market in remaining:
                            extra = (*v2_mvp.WORKER_FLAG, *v2_mvp.CATALOG_FLAG,
                                     *(v2_mvp.MARKET_FLAG if market else ()))
                            expected.extend([call.migrate_step(migration, *extra),
                                             call.update_state(schema_step=target)])
                    if not installed:
                        expected.append(call.update_state(ingestion_installed=True))
                    expected.append(call.operator("worker", full=True))
                    self.assertEqual(events.mock_calls[:len(expected)], expected)
                    self.assertEqual(
                        tuple(project.migrate_step.call_args.args[:5]),
                        ("activate-ingestion", *v2_mvp.WORKER_FLAG, *v2_mvp.MARKET_FLAG))
                    if remaining:
                        self.assertEqual(state["schema_step"], v2_mvp.REVISION)
                    self.assertTrue(state["activated"])

    def test_ac_mkt_009c_resume_from_0011_and_refused_fx_counts(self):
        """AC-MKT-009C, AC-OPS-107-02/11: active 0011 resumes FX only; zero-count refusal changes nothing."""
        project, state, events = self.make_project("0011_competing_streams")
        state.update(schema_step="0011_competing_streams", ingestion_installed=True, activated=True)
        project.start()
        self.assertEqual([entry.args[0] for entry in project.migrate_step.call_args_list],
                         ["migrate-market-fx"])
        self.assertIn("--market-role", project.migrate_step.call_args.args)
        self.assertNotIn("activate-ingestion",
                         [entry.args[0] for entry in project.migrate_step.call_args_list])
        self.assertEqual(state["schema_step"], "0012_market_fx")
        self.assertTrue(state["activated"])

        error = "migration_target_invalid (refused_stages=0, refused_accepted_inputs=0)"
        project, state, events = self.make_project("0011_competing_streams")
        state.update(schema_step="0011_competing_streams", ingestion_installed=True, activated=True)
        project.migrate_step.side_effect = v2_mvp.DeploymentError(error)
        with self.assertRaises(v2_mvp.DeploymentError) as failed:
            project.start()
        self.assertEqual(str(failed.exception), error)
        self.assertEqual([entry.args[0] for entry in project.migrate_step.call_args_list],
                         ["migrate-market-fx"])
        self.assertEqual(state["schema_step"], "0011_competing_streams")
        self.assertEqual(project.update_state.call_args_list, [])
        self.assertEqual(project.up.call_args_list, [call("postgres")])
        self.assertNotIn(call("operator", "worker", full=True), events.mock_calls)
        stdout, stderr = io.StringIO(), io.StringIO()
        fake = SimpleNamespace(load=Mock(), start=Mock(side_effect=v2_mvp.DeploymentError(error)))
        with (patch.object(v2_mvp, "Project", return_value=fake),
              redirect_stdout(stdout), redirect_stderr(stderr)):
            self.assertEqual(v2_mvp.main(["start", "--project", "synthetic-test-v2"]), 1)
        self.assertEqual((stdout.getvalue(), stderr.getvalue()), ("", error + "\n"))

    def test_start_on_sources_revision_runs_all_chain_steps_with_checkpoints(self):
        """AC-OPS-021-01: a fresh 0003 start runs all eight migrations and records each step."""
        project, state, events = self.make_project("0003_source_lifecycle")
        project.web.return_value = SimpleNamespace(stdout=b'{"bootstrap_closed": true}')
        project.start()
        expected = [call.check_images(), call.state(), call.up("postgres"),
                    call.operator("revision", ok=False),
                    call.web("identity", "status", "--schema-profile", "sources"),
                    call.compose("stop", *v2_mvp.SETUP_SERVICES),
                    call.compose("rm", "--force", *v2_mvp.SETUP_SERVICES)]
        for target, migration, market in v2_mvp.INGESTION_CHAIN[1:]:
            extra = (*v2_mvp.WORKER_FLAG, *v2_mvp.CATALOG_FLAG, *(v2_mvp.MARKET_FLAG if market else ()))
            expected.extend([call.migrate_step(migration, *extra),
                             call.update_state(schema_step=target)])
        expected.extend([call.update_state(ingestion_installed=True), call.operator("worker", full=True)])
        self.assertEqual(events.mock_calls[:len(expected)], expected)
        self.assertEqual([entry.args[0] for entry in project.migrate_step.call_args_list],
                         ["migrate-ingestion", "migrate-invite-status", "migrate-preferences",
                          "migrate-account-closures", "migrate-bounded-validators", "migrate-market",
                          "migrate-import-scale", "migrate-competing-streams",
                          "migrate-market-fx", "activate-ingestion"])
        self.assertEqual(state["schema_step"], "0012_market_fx")
        self.assertTrue(state["activated"])

    def test_start_refuses_recorded_schema_step_outside_chain_before_setup(self):
        """AC-OPS-021-01: a non-null schema_step outside the chain is refused before changes."""
        for revision, recorded in (
            ("0003_source_lifecycle", "0002_identity"),
            ("0003_source_lifecycle", ""),
            ("0004_ingestion", "unknown_revision"),
            ("0007_account_closures", "0003_source_lifecycle_extra"),
        ):
            with self.subTest(revision=revision, recorded=recorded):
                project, state, events = self.make_project(revision)
                state["schema_step"] = recorded
                with self.assertRaises(v2_mvp.DeploymentError) as failed:
                    project.start()
                self.assertEqual(str(failed.exception), "Recorded schema step is not in the ingestion chain.")
                self.assertEqual(events.mock_calls, [call.check_images(), call.state(), call.up("postgres"),
                                                     call.operator("revision", ok=False)])

    def test_start_refuses_invalid_or_ahead_revision_before_stopping_setup(self):
        """AC-OPS-021-01: preserve setup services on revision or setup refusal."""
        for revision, recorded, message in (
            ("0002_identity", None, "Unexpected schema revision; no migration was run."),
            ("unknown_revision", None, "Unexpected schema revision; no migration was run."),
            (None, None, "Unexpected schema revision; no migration was run."),
            ("0004_ingestion", "0005_invite_status", "Recorded schema step is ahead of the database."),
            ("0003_source_lifecycle", None, "Finish setup first."),
        ):
            with self.subTest(revision=revision, recorded=recorded):
                project, state, events = self.make_project(revision)
                state["schema_step"] = recorded
                with self.assertRaises(v2_mvp.DeploymentError) as failed:
                    project.start()
                self.assertEqual(str(failed.exception), message)
                expected = [call.check_images(), call.state(), call.up("postgres"),
                            call.operator("revision", ok=False)]
                if revision == "0003_source_lifecycle":
                    expected.append(call.web("identity", "status", "--schema-profile", "sources"))
                self.assertEqual(events.mock_calls, expected)

    def test_failed_step_preserves_last_checkpoint_and_can_retry(self):
        """AC-OPS-021-01, AC-OPS-107-02: a migration refusal leaves the last success and retries pending steps."""
        project, state, _ = self.make_project("0004_ingestion")
        project.migrate_step.side_effect = [None, v2_mvp.DeploymentError("migration_target_invalid")]
        with self.assertRaisesRegex(v2_mvp.DeploymentError, "^migration_target_invalid$"):
            project.start()
        self.assertEqual(state["schema_step"], "0005_invite_status")
        self.assertFalse(state["ingestion_installed"])
        project.operator.return_value.stdout = b'{"schema_revision":"0005_invite_status"}'
        project.migrate_step.reset_mock(side_effect=True)
        project.start()
        self.assertEqual([entry.args[0] for entry in project.migrate_step.call_args_list],
                         ["migrate-preferences", "migrate-account-closures",
                          "migrate-bounded-validators", "migrate-market",
                          "migrate-import-scale", "migrate-competing-streams",
                          "migrate-market-fx", "activate-ingestion"])
        self.assertEqual(state["schema_step"], "0012_market_fx")

    def test_migration_refusal_surfaces_only_the_documented_code(self):
        """AC-OPS-021-01: operator failure keeps the migration code without diagnostic text."""
        project = v2_mvp.Project("synthetic-test-v2")
        for code in ("migration_role_required", "migration_target_invalid", "operation_failed"):
            with self.subTest(code=code), patch.object(project, "compose", return_value=SimpleNamespace(
                returncode=2, stderr=b'synthetic log\n' + json.dumps({"error": code}).encode(),
            )):
                with self.assertRaisesRegex(v2_mvp.DeploymentError, "^" + code + "$"):
                    project.migrate_step("migrate-preferences")

    def test_admin_refuses_recorded_ingestion_progress_and_status_reads_revision(self):
        """AC-OPS-021-01: intermediate ingestion is visible in status and blocks admin."""
        project, state, _ = self.make_project("0006_user_preferences")
        state["schema_step"] = "0006_user_preferences"
        with self.assertRaisesRegex(v2_mvp.DeploymentError, "Admin requires a migrated sources-only project"):
            project.admin()
        project.up.assert_not_called()
        project.compose.return_value.stdout = b"postgres\n"
        with (patch.object(v2_mvp.urllib.request, "build_opener") as build,
              redirect_stdout(io.StringIO()) as out):
            build.return_value.open.side_effect = OSError
            project.status()
        self.assertEqual(json.loads(out.getvalue())["schema_revision"], "0006_user_preferences")
        project.web.assert_not_called()

    def test_reference_fetch_remains_disabled_on_plain_start(self):
        """AC-OPS-021-01: the CLI persists no-reference-fetch and reuses it on plain start."""
        project, state, _ = self.make_project(v2_mvp.REVISION)
        state.update(ingestion_installed=True, activated=True)
        project.load = Mock()
        with patch.object(v2_mvp, "Project", return_value=project), redirect_stdout(io.StringIO()):
            self.assertEqual(v2_mvp.main(["start", "--no-reference-fetch"]), 0)
            self.assertEqual(v2_mvp.main(["start"]), 0)
        self.assertIs(project.settings["reference_fetch"], False)
        project.persist.assert_called_once_with()
        active = call(*v2_mvp.ACTIVE_SERVICES, overlay={"api": {"command": ["serve", "--no-reference-fetch"]}})
        self.assertEqual(project.up.call_args_list, [call("postgres"), active, call("postgres"), active])
        self.assertIn(call("stop", v2_mvp.MARKET_SERVICE), project.compose.call_args_list)

    def test_start_toggles_refresh_service_with_reference_fetch(self):
        """AC-OPS-107-08: reference fetches on include refresh-market; off stops it and omits it from up."""
        project, state, _ = self.make_project(v2_mvp.REVISION)
        state.update(ingestion_installed=True, activated=True, reference_fetch=True)
        project.start(reference_fetch=True)
        self.assertEqual(project.up.call_args_list[-1],
                         call(*v2_mvp.ACTIVE_SERVICES, v2_mvp.MARKET_SERVICE, overlay=None))
        self.assertNotIn(call("stop", v2_mvp.MARKET_SERVICE), project.compose.call_args_list)
        project, state, _ = self.make_project(v2_mvp.REVISION)
        state.update(ingestion_installed=True, activated=True, reference_fetch=True)
        project.start(reference_fetch=False)
        self.assertIn(call("stop", v2_mvp.MARKET_SERVICE), project.compose.call_args_list)
        overlay = {"api": {"command": ["serve", "--no-reference-fetch"]}}
        self.assertEqual(project.up.call_args_list[-1], call(*v2_mvp.ACTIVE_SERVICES, overlay=overlay))
        self.assertNotIn(v2_mvp.MARKET_SERVICE, project.up.call_args_list[-1].args)

    def test_start_refuses_images_recorded_for_other_or_no_target(self):
        """AC-OPS-107-05: missing, older and newer recorded targets refuse before any container."""
        for target in (None, "0009_market_prices", "0011_competing_streams", "0013_synthetic"):
            with self.subTest(target=target):
                project, state, events = self.make_project(v2_mvp.REVISION)
                if target is None:
                    project.settings.pop("schema_target")
                else:
                    project.settings["schema_target"] = target
                state.update(ingestion_installed=True, activated=True)
                with self.assertRaises(v2_mvp.DeploymentError) as failed:
                    project.start()
                self.assertEqual(str(failed.exception), "Images do not match this checkout; run upgrade.")
                self.assertEqual(events.mock_calls, [call.check_images(), call.state()])

    def test_start_refuses_bad_configuration_files_before_starting_containers(self):
        """AC-OPS-107-05, AC-OPS-107-09: config paths must be bounded regular files read before Docker."""
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing = root / "missing.json"
            directory = root / "directory"
            directory.mkdir()
            valid = root / "valid.json"
            valid.write_text("{}")
            link = root / "link.json"
            link.symlink_to(valid)
            large = root / "large.json"
            large.write_bytes(b" " * 4097)
            exact = root / "exact.json"
            exact.write_bytes(b" " * 4096)
            for path in (missing, directory, link, large):
                with self.subTest(path=path.name):
                    project, state, events = self.make_project(v2_mvp.REVISION)
                    state.update(ingestion_installed=True, activated=True)
                    with self.assertRaises(v2_mvp.DeploymentError) as failed:
                        project.start(market_config=path)
                    self.assertEqual(str(failed.exception), "invalid_config")
                    self.assertEqual(events.mock_calls, [call.check_images(), call.state()])
            self.assertEqual(v2_mvp.read_config_file(exact), " " * 4096)
            parsed = v2_mvp.parser().parse_args(["start", "--market-config", str(valid)])
            self.assertEqual(parsed.market_config, valid)
            self.assertIsNone(parsed.refresh_config)
            parsed = v2_mvp.parser().parse_args(["start", "--refresh-config", str(valid)])
            self.assertEqual(parsed.refresh_config, valid)
            self.assertIsNone(parsed.market_config)

    def test_migration_target_invalid_reports_counts_only_when_valid(self):
        """AC-OPS-107-11: counts are printed only for two non-negative integer fields."""
        project = v2_mvp.Project("synthetic-test-v2")
        cases = (
            (b'log line\n{"error":"migration_target_invalid","refused_stages":2,"refused_accepted_inputs":1}\n',
             "migration_target_invalid (refused_stages=2, refused_accepted_inputs=1)"),
            (b'{"error":"migration_target_invalid","refused_stages":0,"refused_accepted_inputs":0}\n',
             "migration_target_invalid (refused_stages=0, refused_accepted_inputs=0)"),
            (b'{"error":"migration_target_invalid"}\n', "migration_target_invalid"),
            (b'{"error":"migration_target_invalid","refused_stages":-1,"refused_accepted_inputs":1}\n',
             "migration_target_invalid"),
            (b'{"error":"migration_target_invalid","refused_stages":true,"refused_accepted_inputs":1}\n',
             "migration_target_invalid"),
            (b'{"error":"migration_target_invalid","refused_stages":"2","refused_accepted_inputs":1}\n',
             "migration_target_invalid"),
            (b'{"error":"migration_target_invalid","refused_stages":2}\n',
             "migration_target_invalid"),
            (b'not json\n{"error":"migration_target_invalid","refused_stages":1.0,"refused_accepted_inputs":1}\n',
             "migration_target_invalid"),
        )
        for stderr, expected in cases:
            with self.subTest(stderr=stderr):
                with patch.object(project, "compose", return_value=SimpleNamespace(
                        returncode=2, stderr=stderr)):
                    with self.assertRaises(v2_mvp.DeploymentError) as failed:
                        project.operator("operator", "migrate-import-scale")
                self.assertEqual(str(failed.exception), expected)

    def test_refused_upgrade_prints_counts_without_recording_the_step(self):
        """AC-OPS-107-11: a refused final migration leaves the checkpoint and prints only the code and counts."""
        project, state, events = self.make_project("0009_market_prices")
        state["schema_step"] = "0009_market_prices"
        error = "migration_target_invalid (refused_stages=2, refused_accepted_inputs=1)"
        project.migrate_step.side_effect = v2_mvp.DeploymentError(error)
        with self.assertRaises(v2_mvp.DeploymentError) as failed:
            project.start()
        self.assertEqual(str(failed.exception), error)
        self.assertEqual(state["schema_step"], "0009_market_prices")
        self.assertEqual(project.update_state.call_args_list, [])
        self.assertNotIn(call(schema_step="0010_import_scale"), project.update_state.call_args_list)
        project, state, events = self.make_project("0010_import_scale")
        state["schema_step"] = "0010_import_scale"
        project.migrate_step.side_effect = v2_mvp.DeploymentError(error)
        with self.assertRaises(v2_mvp.DeploymentError) as failed:
            project.start()
        self.assertEqual(str(failed.exception), error)
        self.assertEqual(state["schema_step"], "0010_import_scale")
        self.assertEqual(project.update_state.call_args_list, [])
        self.assertNotIn(call(schema_step="0011_competing_streams"),
                         project.update_state.call_args_list)
        project, state, events = self.make_project("0011_competing_streams")
        state["schema_step"] = "0011_competing_streams"
        state["ingestion_installed"] = True
        state["activated"] = True
        project.migrate_step.side_effect = v2_mvp.DeploymentError(error)
        with self.assertRaises(v2_mvp.DeploymentError) as failed:
            project.start()
        self.assertEqual(str(failed.exception), error)
        self.assertEqual(state["schema_step"], "0011_competing_streams")
        self.assertEqual([entry.args[0] for entry in project.migrate_step.call_args_list],
                         ["migrate-market-fx"])
        self.assertIn("--market-role", project.migrate_step.call_args.args)
        self.assertNotIn(call("operator", "worker", full=True), events.mock_calls)
        project.migrate_step.reset_mock(side_effect=True)
        project.start()
        self.assertEqual([entry.args[0] for entry in project.migrate_step.call_args_list],
                         ["migrate-market-fx"])
        self.assertEqual(state["schema_step"], "0012_market_fx")
        fake = SimpleNamespace(load=Mock(), start=Mock(side_effect=v2_mvp.DeploymentError(error)))
        stdout, stderr = io.StringIO(), io.StringIO()
        with (
            patch.object(v2_mvp, "Project", return_value=fake),
            redirect_stdout(stdout), redirect_stderr(stderr),
        ):
            self.assertEqual(v2_mvp.main(["start", "--project", "synthetic-test-v2"]), 1)
        self.assertEqual((stdout.getvalue(), stderr.getvalue()), ("", error + "\n"))

    def test_ensure_market_uses_root_helper_and_operator_for_existing_project(self):
        """AC-OPS-107-03, AC-OPS-107-06: a project without market provisioning runs both helpers once."""
        project = v2_mvp.Project("synthetic-test-v2", {"images": {"operator": {"id": "sha256:" + "a" * 64}}})
        operator_result = SimpleNamespace(returncode=0, stdout=b"", stderr=b"")
        with (
            patch.object(v2_mvp, "root_bootstrap") as root,
            patch.object(project, "operator", return_value=operator_result) as operator,
        ):
            project.ensure_market({})
        root.assert_called_once_with(project, "sha256:" + "a" * 64,
                                     "synthetic-test-v2-market-directory", "market-directory")
        self.assertEqual(operator.call_args, call("market-provision", full=True))
        with (
            patch.object(v2_mvp, "root_bootstrap") as root,
            patch.object(project, "operator") as operator,
        ):
            project.ensure_market({"market_provisioned": True})
        root.assert_not_called()
        operator.assert_not_called()

    def test_start_provisions_market_and_applies_config_before_migrations(self):
        """AC-OPS-107-02, AC-OPS-107-08, AC-OPS-107-09: start applies config and market before migrating."""
        project, state, events = self.make_project("0004_ingestion")
        state.pop("market_provisioned")
        project.settings["images"] = {"operator": {"id": "sha256:" + "a" * 64}}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            market_file = root / "market.json"
            refresh_file = root / "refresh.json"
            market_file.write_text('{"provider":"none"}')
            refresh_file.write_text('{"btc":false}')
            with patch.object(v2_mvp, "root_bootstrap") as root_run:
                project.start(market_config=market_file, refresh_config=refresh_file)
            root_run.assert_called_once_with(project, "sha256:" + "a" * 64,
                                             "synthetic-test-v2-market-directory", "market-directory")
        mocks = events.mock_calls
        provision_index = mocks.index(call.operator("market-provision", full=True))
        config_call = next(item for item in mocks if item.args[:1] == ("market-config",))
        self.assertTrue(config_call.kwargs["full"])
        self.assertEqual(json.loads(config_call.kwargs["data"]),
                         {"market": '{"provider":"none"}', "refresh": '{"btc":false}'})
        config_index = mocks.index(config_call)
        stop_market_index = mocks.index(call.compose("stop", v2_mvp.MARKET_SERVICE))
        stop_setup_index = mocks.index(call.compose("stop", *v2_mvp.SETUP_SERVICES))
        migration_index = next(index for index, item in enumerate(mocks)
                               if item.args[:1] == ("migrate-invite-status",))
        self.assertLess(provision_index, config_index)
        self.assertLess(config_index, stop_market_index)
        self.assertLess(stop_market_index, stop_setup_index)
        self.assertLess(stop_setup_index, migration_index)


class UpgradeTests(unittest.TestCase):
    child = {"tag": "synthetic-child:local", "id": "sha256:" + "c" * 64}

    def make_project(self, revision="0012_market_fx", *, migrated=True, activated=False, quarantined=False):
        settings = dict(
            instance_id="instance", worker_id="worker", credential_epoch="1", reference_fetch=False,
            port=39200, schema_target="0009_market_prices",
            images={"child": dict(self.child),
                    "operator": {"tag": "operator", "id": "sha256:" + "b" * 64}},
            context_manifest="/synthetic/context-manifest.json",
        )
        project = v2_mvp.Project("synthetic-test-v2", settings)
        state = dict(migrated=migrated, ingestion_installed=False, quarantined=quarantined,
                     activated=activated, market_provisioned=True)
        events = Mock()
        for action in ("check_images", "state", "up", "operator", "web", "compose",
                       "migrate_step", "update_state", "detect_socket", "persist", "start"):
            setattr(project, action, getattr(events, action))
        project.state.return_value = state.copy()
        project.operator.return_value = SimpleNamespace(
            returncode=0 if revision is not None else 1,
            stdout=json.dumps({"schema_revision": revision}).encode(), stderr=b"")
        project.web.return_value = SimpleNamespace(stdout=b'{"bootstrap_closed": false}')
        return project, state, events

    def fake_build(self, name, *, restore=False, child=None):
        return dict(
            images={
                "api": {"tag": "new-api", "id": "sha256:" + "1" * 64},
                "ingestion": {"tag": "new-ingestion", "id": "sha256:" + "2" * 64},
                "operator": {"tag": "new-operator", "id": "sha256:" + "3" * 64},
                "child": dict(child) if child is not None else {"tag": "new-child", "id": "sha256:" + "d" * 64},
            },
            source_context="/new/source", operator_context="/new/operator",
            context_manifest="/new/context-manifest.json", schema_target=v2_mvp.REVISION)

    def test_upgrade_keeps_child_runs_for_activated_and_never_activated_and_starts(self):
        """AC-OPS-107-03, AC-OPS-107-04: upgrade keeps the child, accepts never-activated projects and starts."""
        for revision in ("0007_account_closures", "0010_import_scale"):
            for activated in (True, False):
                with self.subTest(revision=revision, activated=activated):
                    project, state, events = self.make_project(revision, activated=activated)
                    with (
                        patch.object(v2_mvp, "image_id", return_value=self.child["id"]),
                        patch.object(v2_mvp, "build", side_effect=self.fake_build) as build,
                    ):
                        project.upgrade()
                    build.assert_called_once_with("synthetic-test-v2", child=self.child)
                    self.assertEqual(project.settings["images"]["child"], self.child)
                    self.assertEqual(project.settings["context_manifest"], "/synthetic/context-manifest.json")
                    self.assertEqual(project.settings["schema_target"], v2_mvp.REVISION)
                    project.up.assert_called_once_with("postgres")
                    project.compose.assert_called_once_with("stop")
                    project.persist.assert_called_once_with()
                    project.start.assert_called_once_with()
                    project.web.assert_not_called()

    def test_upgrade_accepts_closed_setup_at_sources_revision(self):
        """AC-OPS-107-03: setup is checked at 0003 before building and a closed setup proceeds."""
        project, state, events = self.make_project("0003_source_lifecycle")
        project.web.return_value = SimpleNamespace(stdout=b'{"bootstrap_closed": true}')
        with (
            patch.object(v2_mvp, "image_id", return_value=self.child["id"]),
            patch.object(v2_mvp, "build", side_effect=self.fake_build) as build,
        ):
            project.upgrade()
        project.web.assert_called_once_with("identity", "status", "--schema-profile", "sources")
        build.assert_called_once_with("synthetic-test-v2", child=self.child)
        project.start.assert_called_once_with()

    def test_upgrade_refusals_happen_before_build(self):
        """AC-OPS-107-03, AC-OPS-107-04: every upgrade refusal happens before image build and start."""
        project, state, events = self.make_project(migrated=False)
        with (
            patch.object(v2_mvp, "image_id", return_value=self.child["id"]),
            patch.object(v2_mvp, "build") as build,
        ):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^Run migrate and finish setup first\\.$"):
                project.upgrade()
        project.state.assert_called_once_with()
        project.up.assert_not_called()
        build.assert_not_called()
        project.start.assert_not_called()

        project, state, events = self.make_project("0013_synthetic")
        with (
            patch.object(v2_mvp, "image_id", return_value=self.child["id"]),
            patch.object(v2_mvp, "build") as build,
        ):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^Unexpected schema revision; no migration was run\\.$"):
                project.upgrade()
        project.up.assert_called_once_with("postgres")
        project.web.assert_not_called()
        build.assert_not_called()
        project.start.assert_not_called()

        project, state, events = self.make_project("0003_source_lifecycle")
        with (
            patch.object(v2_mvp, "image_id", return_value=self.child["id"]),
            patch.object(v2_mvp, "build") as build,
        ):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^Finish setup first\\.$"):
                project.upgrade()
        project.up.assert_called_once_with("postgres")
        project.web.assert_called_once_with("identity", "status", "--schema-profile", "sources")
        build.assert_not_called()
        project.start.assert_not_called()

        project, state, events = self.make_project()
        project.settings["images"]["child"] = None
        with patch.object(v2_mvp, "build") as build:
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^Restored instance is quarantined\\.$"):
                project.upgrade()
        project.state.assert_not_called()
        project.up.assert_not_called()
        build.assert_not_called()
        project.start.assert_not_called()

        project, state, events = self.make_project()
        with (
            patch.object(v2_mvp, "image_id", return_value=None),
            patch.object(v2_mvp, "build") as build,
        ):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^Pinned child image missing\\.$"):
                project.upgrade()
        project.state.assert_not_called()
        project.up.assert_not_called()
        build.assert_not_called()
        project.start.assert_not_called()

    def test_build_records_schema_target(self):
        """AC-OPS-107-03, AC-OPS-107-05: build records the deployment target in settings."""
        with tempfile.TemporaryDirectory() as temporary:
            with (
                patch.object(v2_mvp, "ROOT", Path(temporary)),
                patch.object(v2_mvp, "prepare_context"),
                patch.object(v2_mvp, "docker", return_value=SimpleNamespace(returncode=0, stdout=b"", stderr=b"")),
                patch.object(v2_mvp, "image_id",
                             side_effect=lambda reference, **kwargs: "sha256:" + hashlib.sha256(str(reference).encode()).hexdigest()),
            ):
                result = v2_mvp.build("synthetic-test-v2")
        self.assertEqual(result["schema_target"], v2_mvp.REVISION)
        self.assertEqual(set(result["images"]), {"api", "ingestion", "child", "operator"})


class ReferenceChoiceTests(unittest.TestCase):
    def make_project(self, *, reference_fetch=True, revision="0004_ingestion", installed=False,
                     activated=False, settings_overrides=None, state_overrides=None):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        root = Path(temporary.name)
        settings = dict(
            instance_id="instance", worker_id="worker", credential_epoch="1",
            reference_fetch=reference_fetch, port=39200, schema_target=v2_mvp.REVISION,
            images={
                "child": {"tag": "child", "id": "sha256:" + "c" * 64},
                "operator": {"tag": "operator", "id": "sha256:" + "b" * 64},
            },
            context_manifest="/synthetic/context-manifest.json",
        )
        if settings_overrides:
            settings.update(settings_overrides)
        project = v2_mvp.Project("synthetic-test-v2", settings)
        project.path = root / "project" / "settings.json"
        v2_mvp.save_settings(project.path, settings, new=True)
        state = dict(migrated=True, ingestion_installed=installed, quarantined=False, activated=activated,
                     market_provisioned=True, settings=copy.deepcopy(settings))
        if state_overrides:
            state.update(state_overrides)
        events = Mock()
        for action in ("check_images", "operator", "web", "compose", "migrate_step",
                       "update_state", "detect_socket", "up"):
            setattr(project, action, getattr(events, action))

        def state_call(*, check=True):
            if check and state["settings"] != project.settings:
                raise v2_mvp.DeploymentError("Host settings differ from the volume state.")
            return copy.deepcopy(state)

        project.state = Mock(side_effect=state_call)
        events.update_state.side_effect = lambda **fields: state.update(
            {key: copy.deepcopy(value) for key, value in fields.items()})

        def operator(*args, **kwargs):
            if args[:1] == ("revision",):
                return SimpleNamespace(returncode=0,
                                       stdout=json.dumps({"schema_revision": revision}).encode(),
                                       stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")

        events.operator.side_effect = operator
        events.web.return_value = SimpleNamespace(returncode=0, stdout=b'{"bootstrap_closed": true}', stderr=b"")

        def compose(*args, **kwargs):
            if args[:1] == ("config",):
                return SimpleNamespace(returncode=0,
                                       stdout=b'{"services":{"api":{"command":["serve"]}}}', stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"", stderr=b"")

        events.compose.side_effect = compose
        return project, state, events

    def settings_updates(self, project):
        return [entry for entry in project.update_state.call_args_list if "settings" in entry.kwargs]

    def assert_not_saved(self, project, state, initial):
        host = v2_mvp.read_settings(project.path)
        self.assertIs(host["reference_fetch"], initial)
        self.assertEqual(state["settings"], host)
        self.assertEqual(project.settings, host)
        self.assertEqual(self.settings_updates(project), [])

    def test_start_refusals_do_not_save_reference_choice(self):
        """AC-OPS-107-08: refusals at steps 1 to 7 save no choice and stop no refresh service."""
        cases = ("quarantine", "migrated", "schema_target", "config_file",
                 "revision", "setup", "provision", "market_config")
        for initial, choice in ((True, False), (False, True)):
            for case in cases:
                with self.subTest(initial=initial, choice=choice, case=case):
                    kwargs = {}
                    if case == "quarantine":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True,
                                      state_overrides={"quarantined": True})
                        expected = "^Restored instance is quarantined\\.$"
                    elif case == "migrated":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True,
                                      state_overrides={"migrated": False})
                        expected = "^Run migrate and finish setup first\\.$"
                    elif case == "schema_target":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True,
                                      settings_overrides={"schema_target": "0009_market_prices"})
                        expected = "^Images do not match this checkout; run upgrade\\.$"
                    elif case == "config_file":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True)
                        expected = "^invalid_config$"
                    elif case == "revision":
                        kwargs = dict(revision="0013_synthetic", installed=True, activated=True)
                        expected = "^Unexpected schema revision; no migration was run\\.$"
                    elif case == "setup":
                        kwargs = dict(revision="0003_source_lifecycle", installed=True, activated=True)
                        expected = "^Finish setup first\\.$"
                    elif case == "provision":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True,
                                      state_overrides={"market_provisioned": False})
                        expected = "^market provisioning failed$"
                    else:
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True)
                        expected = "^invalid_config$"
                    project, state, events = self.make_project(reference_fetch=initial, **kwargs)
                    before_host = project.path.read_bytes()
                    config = None
                    if case == "config_file":
                        config = project.path.parent / "missing.json"
                    elif case == "setup":
                        events.web.return_value = SimpleNamespace(
                            returncode=0, stdout=b'{"bootstrap_closed": false}', stderr=b"")
                    elif case == "provision":
                        project.ensure_market = Mock(side_effect=v2_mvp.DeploymentError(
                            "market provisioning failed"))
                    elif case == "market_config":
                        config = project.path.parent / "market.json"
                        config.write_text('{"provider":"none"}')
                        base_operator = events.operator.side_effect

                        def fail_config(*args, **kwargs):
                            if args[:1] == ("market-config",):
                                raise v2_mvp.DeploymentError("invalid_config")
                            return base_operator(*args, **kwargs)

                        events.operator.side_effect = fail_config
                    with self.assertRaisesRegex(v2_mvp.DeploymentError, expected):
                        project.start(reference_fetch=choice, market_config=config)
                    self.assertEqual(project.path.read_bytes(), before_host)
                    self.assert_not_saved(project, state, initial)
                    self.assertNotIn(call("stop", v2_mvp.MARKET_SERVICE),
                                     project.compose.call_args_list)
                    project.migrate_step.assert_not_called()

    def check_plain_commands(self, choice):
        project, state, events = self.make_project(
            reference_fetch=choice, revision=v2_mvp.REVISION, installed=True, activated=True)
        project.start()
        if choice:
            self.assertEqual(project.up.call_args_list[-1],
                             call(*v2_mvp.ACTIVE_SERVICES, v2_mvp.MARKET_SERVICE, overlay=None))
            self.assertNotIn(call("stop", v2_mvp.MARKET_SERVICE), project.compose.call_args_list)
        else:
            self.assertEqual(project.up.call_args_list[-1],
                             call(*v2_mvp.ACTIVE_SERVICES,
                                  overlay={"api": {"command": ["serve", "--no-reference-fetch"]}}))
            self.assertIn(call("stop", v2_mvp.MARKET_SERVICE), project.compose.call_args_list)
            self.assertNotIn(v2_mvp.MARKET_SERVICE, project.up.call_args_list[-1].args)
        self.assertEqual(self.settings_updates(project), [])

        project, state, events = self.make_project(
            reference_fetch=choice, revision=v2_mvp.REVISION, installed=True, activated=True)
        project.start = Mock()

        def fake_build(name, *, restore=False, child=None):
            self.assertIsNotNone(child)
            return dict(
                images={
                    "api": {"tag": "new-api", "id": "sha256:" + "1" * 64},
                    "ingestion": {"tag": "new-ingestion", "id": "sha256:" + "2" * 64},
                    "operator": {"tag": "new-operator", "id": "sha256:" + "3" * 64},
                    "child": dict(child),
                },
                source_context="/new/source", operator_context="/new/operator",
                context_manifest="/new/context-manifest.json", schema_target=v2_mvp.REVISION)

        with (
            patch.object(v2_mvp, "image_id", return_value=project.settings["images"]["child"]["id"]),
            patch.object(v2_mvp, "build", side_effect=fake_build),
        ):
            project.upgrade()
        project.start.assert_called_once_with()
        self.assertIs(project.settings["reference_fetch"], choice)
        self.assertIs(v2_mvp.read_settings(project.path)["reference_fetch"], choice)
        self.assertIs(state["settings"]["reference_fetch"], choice)

    def test_start_failures_save_choice_before_work_and_plain_commands_keep_it(self):
        """AC-OPS-107-08: failures save the reference choice before later work and plain commands keep it."""
        for initial, choice in ((True, False), (False, True)):
            for failure in ("migration", "worker", "readiness", "activation", "up"):
                with self.subTest(initial=initial, choice=choice, failure=failure):
                    if failure == "migration":
                        kwargs = dict(revision="0004_ingestion", installed=False, activated=False)
                    elif failure == "worker":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True)
                    elif failure == "readiness":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=False)
                    elif failure == "activation":
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=False)
                    else:
                        kwargs = dict(revision=v2_mvp.REVISION, installed=True, activated=True)
                    project, state, events = self.make_project(reference_fetch=initial, **kwargs)
                    captured = {}

                    def record():
                        captured["host"] = v2_mvp.read_settings(project.path)
                        captured["volume"] = copy.deepcopy(state["settings"])

                    if failure == "migration":
                        def fail_migration(*args, **kwargs):
                            record()
                            raise v2_mvp.DeploymentError("migration failed")

                        project.migrate_step.side_effect = fail_migration
                    elif failure == "worker":
                        base_operator = events.operator.side_effect

                        def fail_worker(*args, **kwargs):
                            if args[:1] == ("worker",):
                                record()
                                raise v2_mvp.DeploymentError("worker failed")
                            return base_operator(*args, **kwargs)

                        events.operator.side_effect = fail_worker
                    elif failure == "readiness":
                        base_compose = events.compose.side_effect

                        def fail_readiness(*args, **kwargs):
                            if args[:1] == ("run",):
                                record()
                                return SimpleNamespace(returncode=1, stdout=b"", stderr=b"")
                            return base_compose(*args, **kwargs)

                        events.compose.side_effect = fail_readiness
                    elif failure == "activation":
                        def fail_activation(name, *args, **kwargs):
                            if name == "activate-ingestion":
                                record()
                                raise v2_mvp.DeploymentError("activation failed")

                        project.migrate_step.side_effect = fail_activation
                    else:
                        calls = {"count": 0}

                        def fail_up(*args, **kwargs):
                            calls["count"] += 1
                            if calls["count"] == 2:
                                record()
                                raise v2_mvp.DeploymentError("services failed")

                        project.up.side_effect = fail_up
                    with self.assertRaisesRegex(v2_mvp.DeploymentError, "(failed|Launcher readiness failed)"):
                        project.start(reference_fetch=choice)
                    self.assertEqual(captured["host"], captured["volume"])
                    self.assertIs(captured["host"]["reference_fetch"], choice)
                    self.assertIs(project.settings["reference_fetch"], choice)
                    self.assertEqual(len(self.settings_updates(project)), 1)
                    self.check_plain_commands(choice)

    def test_upgrade_reference_option_and_failures(self):
        """AC-OPS-107-08: upgrade saves the choice only after build succeeds and plain upgrade keeps it."""
        for initial in (True, False):
            for option in (None, True, False):
                with self.subTest(initial=initial, option=option):
                    project, state, events = self.make_project(
                        reference_fetch=initial, revision=v2_mvp.REVISION, installed=True, activated=True)
                    project.start = Mock()

                    def fake_build(name, *, restore=False, child=None):
                        return dict(
                            images={
                                "api": {"tag": "new-api", "id": "sha256:" + "1" * 64},
                                "ingestion": {"tag": "new-ingestion", "id": "sha256:" + "2" * 64},
                                "operator": {"tag": "new-operator", "id": "sha256:" + "3" * 64},
                                "child": dict(child),
                            },
                            source_context="/new/source", operator_context="/new/operator",
                            context_manifest="/new/context-manifest.json", schema_target=v2_mvp.REVISION)

                    with (
                        patch.object(v2_mvp, "image_id", return_value=project.settings["images"]["child"]["id"]),
                        patch.object(v2_mvp, "build", side_effect=fake_build),
                    ):
                        project.upgrade(option)
                    expected = initial if option is None else option
                    self.assertIs(project.settings["reference_fetch"], expected)
                    self.assertIs(v2_mvp.read_settings(project.path)["reference_fetch"], expected)
                    self.assertIs(state["settings"]["reference_fetch"], expected)
                    self.assertEqual(len(self.settings_updates(project)), 1)
                    project.start.assert_called_once_with()

        refusal, state, events = self.make_project(
            reference_fetch=True, revision=v2_mvp.REVISION, installed=True, activated=True,
            state_overrides={"migrated": False})
        refusal.start = Mock()
        with (
            patch.object(v2_mvp, "image_id", return_value=refusal.settings["images"]["child"]["id"]),
            patch.object(v2_mvp, "build") as build,
        ):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^Run migrate and finish setup first\\.$"):
                refusal.upgrade(False)
        build.assert_not_called()
        refusal.start.assert_not_called()
        self.assertEqual(self.settings_updates(refusal), [])
        host = v2_mvp.read_settings(refusal.path)
        self.assertIs(host["reference_fetch"], True)
        self.assertEqual(state["settings"], host)

        failed, state, events = self.make_project(
            reference_fetch=True, revision=v2_mvp.REVISION, installed=True, activated=True)
        failed.start = Mock()
        with (
            patch.object(v2_mvp, "image_id", return_value=failed.settings["images"]["child"]["id"]),
            patch.object(v2_mvp, "build", side_effect=v2_mvp.DeploymentError("build failed")),
        ):
            with self.assertRaisesRegex(v2_mvp.DeploymentError, "^build failed$"):
                failed.upgrade(False)
        failed.start.assert_not_called()
        self.assertEqual(self.settings_updates(failed), [])
        host = v2_mvp.read_settings(failed.path)
        self.assertIs(host["reference_fetch"], True)
        self.assertEqual(state["settings"], host)
        self.assertIs(failed.settings["reference_fetch"], True)

    def test_upgrade_reference_flags_parser_and_main(self):
        """AC-OPS-107-08: upgrade parser accepts reference flags and main passes the choice."""
        parser = v2_mvp.parser()
        self.assertIsNone(parser.parse_args(["upgrade"]).reference_fetch)
        self.assertIs(parser.parse_args(["upgrade", "--reference-fetch"]).reference_fetch, True)
        self.assertIs(parser.parse_args(["upgrade", "--no-reference-fetch"]).reference_fetch, False)
        with self.assertRaises(SystemExit):
            parser.parse_args(["upgrade", "--reference-fetch", "--no-reference-fetch"])
        for flag, expected in (([], None), (["--reference-fetch"], True), (["--no-reference-fetch"], False)):
            with self.subTest(flag=flag):
                project = SimpleNamespace(load=Mock(), upgrade=Mock(),
                                          origin="http://127.0.0.1:39200")
                with patch.object(v2_mvp, "Project", return_value=project), redirect_stdout(io.StringIO()):
                    self.assertEqual(v2_mvp.main(["upgrade", *flag]), 0)
                project.upgrade.assert_called_once_with(expected)


class DriftAndParserTests(unittest.TestCase):
    def test_offline_drift_test_follows_migrations_and_served_revision(self):
        """AC-OPS-107-12: chain and revision drift from migrations or context.py fails offline."""
        self.assertEqual(drift_problems(), [])
        order = migration_order()
        self.assertEqual(order[0], "0003_source_lifecycle")
        self.assertEqual(order[-1], "0012_market_fx")
        self.assertEqual(v2_mvp.REVISION, "0012_market_fx")
        self.assertEqual(served_revision(), v2_mvp.REVISION)
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            versions = root / "src/kurafolio/persistence/migrations/versions"
            shutil.copytree(ROOT / "src/kurafolio/persistence/migrations/versions", versions)
            context = root / "src/kurafolio/persistence/context.py"
            context.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / "src/kurafolio/persistence/context.py", context)
            synthetic = versions / "0013_synthetic.py"
            synthetic.write_text('revision = "0013_synthetic"\ndown_revision = "0012_market_fx"\n',
                                 encoding="utf-8")
            self.assertTrue(drift_problems(root))
            synthetic.unlink()
            context.write_text(context.read_text(encoding="utf-8").replace(
                '"0012_market_fx"', '"0013_import_scale"'), encoding="utf-8")
            self.assertTrue(drift_problems(root))
            context.write_text((ROOT / "src/kurafolio/persistence/context.py").read_text(encoding="utf-8"),
                               encoding="utf-8")
            self.assertEqual(drift_problems(root), [])

    def test_parser_accepts_all_deployment_commands_and_provisioned_roles(self):
        """AC-OPS-107-13: real parser accepts commands captured from script, bootstrap and Compose."""
        from kurafolio.web_v2.__main__ import parser

        commands = []
        settings = dict(instance_id="synthetic-instance", worker_id="synthetic-worker",
                        credential_epoch="1", reference_fetch=True, port=39200,
                        schema_target=v2_mvp.REVISION)

        # Capture the real chain and activation argv emitted by Project.start().
        project = v2_mvp.Project("synthetic-test-v2", settings)
        state = dict(migrated=True, ingestion_installed=False, quarantined=False, activated=False,
                     market_provisioned=True)
        compose_result = SimpleNamespace(
            returncode=0, stdout=b'{"services":{"api":{"command":["serve"]}}}', stderr=b"")

        def start_operator(*args, **kwargs):
            if args[:2] == ("-m", "kurafolio.web_v2"):
                commands.append(list(args[2:]))
                if args[2:4] == ("identity", "status"):
                    return SimpleNamespace(returncode=0, stdout=b'{"bootstrap_closed": true}', stderr=b"")
                return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")
            if args[:1] == ("revision",):
                return SimpleNamespace(returncode=0,
                                       stdout=b'{"schema_revision":"0003_source_lifecycle"}', stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")

        with (
            patch.object(project, "check_images"),
            patch.object(project, "state", return_value=dict(state)),
            patch.object(project, "operator", side_effect=start_operator),
            patch.object(project, "up"),
            patch.object(project, "compose", return_value=compose_result),
            patch.object(project, "detect_socket"),
            patch.object(project, "update_state"),
            patch.object(project, "persist"),
        ):
            project.start()

        # Capture migrate-identity, both identity status calls and sources catalog-apply from Project.migrate().
        project = v2_mvp.Project("synthetic-test-v2", settings)

        def migrate_operator(*args, **kwargs):
            if args[:2] == ("-m", "kurafolio.web_v2"):
                commands.append(list(args[2:]))
                if args[2:4] == ("identity", "status"):
                    return SimpleNamespace(returncode=1, stdout=b"{}", stderr=b"")
                return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")
            return SimpleNamespace(returncode=0, stdout=b"{}", stderr=b"")

        with (
            patch.object(project, "check_images"),
            patch.object(project, "state", return_value={"migrated": False}),
            patch.object(project, "operator", side_effect=migrate_operator),
            patch.object(project, "up"),
            patch.object(project, "detect_socket"),
            patch.object(project, "update_state"),
        ):
            project.migrate()

        # Capture migrate-sources and setup arm argv from the real bootstrap helpers.
        with (
            patch.object(v2_bootstrap, "prepare_proof"),
            patch.object(v2_bootstrap, "web_command") as web_command,
        ):
            v2_bootstrap.migrate_proven_sources(Path("/run/context-manifest.json"))
        commands.append(list(web_command.call_args.args) +
                        ["--secret-file", str(v2_bootstrap.OPERATOR / "operator.conninfo")])

        with patch.object(v2_bootstrap, "web_command") as web_command:
            def arm_command(*parts):
                output = Path(parts[parts.index("--output") + 1])
                v2_bootstrap.private(output, b"synthetic-token")
                return {}

            web_command.side_effect = arm_command
            self.assertEqual(v2_bootstrap.arm(), "synthetic-token")
            commands.append(list(web_command.call_args.args) +
                            ["--secret-file", str(v2_bootstrap.OPERATOR / "operator.conninfo")])

        secret = v2_mvp.OPERATOR + "/operator.conninfo"
        for revision in ("0004_ingestion", "0008_bounded_validators", "0009_market_prices",
                         "0010_import_scale", "0011_competing_streams", "0012_market_fx"):
            backup = v2_bootstrap.backup_arguments("/run/kurafolio-backups/synthetic", revision)
            commands.append(["operator", "backup-ingestion", "--secret-file", secret, *backup])
            commands.append(["operator", "restore-ingestion", "--secret-file", secret, *backup,
                             "--manifest-sha256", "0" * 64])
        services = compose_services((ROOT / "compose.v2.yaml").read_text())
        for service in ("api", "api-setup"):
            commands.append(compose_command(services[service]))
        commands.append(compose_command(services["refresh-market"]))

        names = [" ".join(command[:2]) for command in commands]
        for expected in (("operator", "migrate-ingestion"), ("operator", "migrate-invite-status"),
                         ("operator", "migrate-preferences"), ("operator", "migrate-account-closures"),
                         ("operator", "migrate-bounded-validators"), ("operator", "migrate-market"),
                         ("operator", "migrate-import-scale"),
                         ("operator", "migrate-competing-streams"),
                         ("operator", "migrate-market-fx"),
                         ("operator", "activate-ingestion"),
                         ("operator", "migrate-identity"), ("operator", "migrate-sources"),
                         ("sources", "catalog-apply"), ("identity", "status"), ("setup", "arm"),
                         ("operator", "backup-ingestion"), ("operator", "restore-ingestion")):
            self.assertIn(" ".join(expected), names)
        self.assertTrue(any(command[:1] == ["serve"] for command in commands))
        self.assertTrue(any(command[:1] == ["refresh-market"] for command in commands))

        roles = {"--runtime-role": v2_bootstrap.ROLES[1], "--identity-role": v2_bootstrap.ROLES[2],
                 "--worker-role": v2_bootstrap.ROLES[3], "--market-role": v2_bootstrap.ROLES[4]}
        self.assertEqual(set(roles.values()), set(v2_bootstrap.ROLES[1:]))
        for command in commands:
            with self.subTest(command=command[:3]):
                parsed = parser().parse_args(list(command))
                self.assertIsNotNone(parsed.action)
                for flag, expected in roles.items():
                    value = getattr(parsed, flag[2:].replace("-", "_"), None)
                    if value is not None:
                        self.assertEqual(value, expected)
                for index, token in enumerate(command):
                    if token in roles:
                        self.assertEqual(command[index + 1], roles[token])
                    elif token.startswith("--") and "=" in token:
                        flag, value = token.split("=", 1)
                        if flag in roles:
                            self.assertEqual(value, roles[flag])
        self.assertEqual([operation for _, operation, market in v2_mvp.INGESTION_CHAIN if market],
                         ["migrate-market", "migrate-import-scale",
                          "migrate-competing-streams", "migrate-market-fx"])
        order = migration_order()
        expected_market = tuple(order[order.index("0009_market_prices"):])
        self.assertEqual(tuple(v2_bootstrap.MARKET_REVISIONS), expected_market)
