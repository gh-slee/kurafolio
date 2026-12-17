"""Image input privacy checks use invented files and a disposable code tree."""
import importlib.util
import hashlib
import json
from pathlib import Path
import shutil
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "scripts"))
from docker_context import FIXED, OPERATOR_FIXED, prepare_context
from check_publication import PUBLIC_ROLE_SKILLS, path_allowed


class DockerContextTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.root = self.base / "code"; self.root.mkdir()
        for name in FIXED:
            target = self.root / name; target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(ROOT / name, target)
        source = self.root / "src/kurafolio"; source.mkdir(parents=True)
        (source / "__init__.py").write_text('"""Synthetic code only."""\n')

    def test_explicit_context_excludes_financial_state_and_private_instructions(self):
        for name in ("data/source.csv", "reports/report.md", "private/notes.md", "config/local.toml",
                     "AGENTS.override.md", "src/kurafolio/AGENTS.override.md", ".env"):
            target = self.root / name; target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("invented private test marker")
        for name in PUBLIC_ROLE_SKILLS:
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("invented private test marker")
        output = self.base / "context"
        manifest = prepare_context(self.root, output)
        self.assertFalse((output / ".agents").exists())
        self.assertFalse(set(manifest["files"]) & PUBLIC_ROLE_SKILLS)
        self.assertEqual(set(manifest["files"]), set(FIXED) | {"src/kurafolio/__init__.py"})
        for path in output.rglob("*"):
            if path.is_file():
                self.assertNotIn(b"invented private test marker", path.read_bytes())
        with self.assertRaises(ValueError):
            prepare_context(self.root, output)
        with self.assertRaises(ValueError):
            prepare_context(self.root, self.root / "src/context")

    def test_source_credential_failure_does_not_create_context(self):
        (self.root / "src/kurafolio/private_code.py").write_text('password = "never-use-this-synthetic-value"\n')
        target = self.base / "rejected-context"
        with self.assertRaisesRegex(ValueError, "publication"):
            prepare_context(self.root, target)
        self.assertFalse(target.exists())

    def test_operator_context_has_only_audited_operator_inputs(self):
        """AC-OPS-021-01: operator mode does not widen the default context."""
        expected = {
            "Dockerfile.operator", "requirements.lock", "requirements-web.lock",
            "requirements-web-test.lock", "requirements-pg.lock", "requirements-pg-test.lock",
            "scripts/v2_bootstrap.py", "scripts/v2_forward.py", "scripts/postgres.py",
            "pyproject.toml", "LICENSE", "THIRD_PARTY_NOTICES.md",
        }
        self.assertEqual(set(OPERATOR_FIXED), expected)
        for name in expected - set(FIXED):
            target = self.root / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text("# Synthetic source\n")
        normal = self.base / "normal"
        self.assertEqual(set(prepare_context(self.root, normal)["files"]),
                         set(FIXED) | {"src/kurafolio/__init__.py"})
        output = self.base / "operator"
        manifest = prepare_context(self.root, output, operator=True)
        self.assertEqual(set(manifest["files"]), expected)
        self.assertEqual(json.loads((output / "context-manifest.json").read_text()), manifest)
        self.assertEqual({p.relative_to(output).as_posix() for p in output.rglob("*") if p.is_file()},
                         expected | {"context-manifest.json"})
        for name in expected:
            self.assertEqual(manifest["files"][name], hashlib.sha256((self.root / name).read_bytes()).hexdigest())

        source = self.root / "scripts/v2_bootstrap.py"
        source.write_text('password = "never-use-this-synthetic-value"\n')
        rejected = self.base / "rejected-operator"
        with self.assertRaisesRegex(ValueError, "publication"):
            prepare_context(self.root, rejected, operator=True)
        self.assertFalse(rejected.exists())
        source.unlink()
        source.symlink_to(self.root / "scripts/postgres.py")
        with self.assertRaisesRegex(ValueError, "Symlinks"):
            prepare_context(self.root, rejected, operator=True)
        self.assertFalse(rejected.exists())

    def test_v2_deployment_publication_uses_exact_paths(self):
        """AC-OPS-021-06: names are allowlisted, not filename patterns."""
        for path in ("Dockerfile.operator", "compose.v2.yaml", "docs/web-v2-deploy.md"):
            self.assertTrue(path_allowed(path), path)
        for path in ("Dockerfile.operator.local", "compose.v2.override.yaml", "docs/web-v2-deploy.local.md"):
            self.assertFalse(path_allowed(path), path)

    def test_dockerfile_copies_no_workspace_or_broad_checkout(self):
        text = (ROOT / "Dockerfile").read_text()
        lines = [line for line in text.splitlines() if line.startswith("COPY ")]
        self.assertFalse(any(line.startswith(("COPY . ", "COPY ./ ")) for line in lines))
        self.assertTrue(all(not any(s in line for s in ("data/", "private/", "reports/", ".git/", "local.toml")) for line in lines))
        self.assertIn("USER 10001:10001", text)
        self.assertIn("ARG KURAFOLIO_POSTGRES=0", text)
        self.assertIn("requirements-pg.lock", text)
        self.assertIn("@sha256:", text.splitlines()[0])
        compose = (ROOT / "compose.yaml").read_text()
        self.assertIn("context: ${KURAFOLIO_BUILD_CONTEXT:-./work/docker-context}", compose)
        self.assertIn('"127.0.0.1:8000:8000"', compose)
        self.assertIn("read_only: true", compose)
        self.assertNotIn("docker.sock", compose)


if __name__ == "__main__":
    unittest.main()
