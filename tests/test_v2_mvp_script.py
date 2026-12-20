"""Offline V2 deployment contract tests use source-only synthetic inputs."""

from contextlib import redirect_stderr
import hashlib
import io
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

from scripts import v2_bootstrap
from kurafolio.data_sources.contract_v1 import installation_id
from kurafolio.ingestion.activation_inputs import wrapper_catalog

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
import v2_mvp


class BootstrapTests(unittest.TestCase):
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
        self.assertEqual(compose.count("pull_policy: never"), 5)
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
