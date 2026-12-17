"""Offline V2 deployment contract tests use source-only synthetic inputs."""

import hashlib
import json
from pathlib import Path
import tempfile
import unittest

from scripts import v2_bootstrap
from kurafolio.data_sources.contract_v1 import installation_id
from kurafolio.ingestion.activation_inputs import wrapper_catalog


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
