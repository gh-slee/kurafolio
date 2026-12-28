"""Frozen predecessor and live 0007 renderer checks (no database)."""
from hashlib import sha256
import json
from pathlib import Path
import unittest

from kurafolio.ingestion import contracts
from kurafolio.persistence import (
    closure_migration, closure_schema, ingestion_migration, ingestion_schema, invite_status_schema,
    preferences_migration, preferences_schema,
)

ROOT = Path(__file__).resolve().parents[1]
PRE_EXISTING_BASIS_DELTAS = {"BasisCursor", "BasisPage", "BasisRow", "ReadBasisRequest"}


class ClosureSchemaTests(unittest.TestCase):
    def test_ac_imp_007t_09_predecessors_remain_unchanged(self):
        cases = (
            (ingestion_migration.function_ddl(), "c7bfc0407357e0adb0f5728acb244f46c876b617bce3b8dafc51862920b6b786"),
            (invite_status_schema.ddl(), "a8cead93b25d741d8b41f2507137980eb9322d6d04b64601854fab63b2dd96ec"),
            (preferences_schema.ddl(), "faa55530bd5fbc893a81841c2bb875dd314f777c20e79091528586ec9fc540e6"),
            (ingestion_schema.policies_ddl("synthetic_reader", "synthetic_operator"),
             "a7ee4b151e475fdf17a823214e7acef9ae571cfb9a9f54f36a75dacf16b61c81"),
        )
        for text, expected in cases:
            self.assertEqual(sha256(text.encode()).hexdigest(), expected)
        self.assertEqual(ingestion_migration.EXPECTED_PREDECESSOR_SHA256,
                         "e000ca387b3e063fbfa5e27f1d7992d1a1bfbed0ea5ad9fcf08bb5290dd460ac")
        self.assertEqual(ingestion_migration.EXPECTED_STRUCTURE_SHA256,
                         "bfa65a6614b9c31be0acbaf2ee4ead29cfc814f18eae2b89267c6a2e5e67a9f3")
        self.assertEqual(ingestion_migration.EXPECTED_RESTORED_STRUCTURE_SHA256,
                         "7008e006523e3bb88f72b7816061f4658f1eade29958c411ecf78479608e7d67")
        self.assertEqual(preferences_migration.EXPECTED_STRUCTURE_SHA256_0006,
                         "50972d584b42d49ea08acdc3b8f05b5979280fe12bcf690fb5760e99b4f1e5ee")
        self.assertEqual(preferences_migration.EXPECTED_RESTORED_STRUCTURE_SHA256_0006,
                         "af2e387497c5749215cc8b2a66990d93aa865b84d342ef4d5727dd27a6c4e1c1")

    def test_ac_imp_007t_09_replacements_and_policy_install_order(self):
        c = closure_schema
        source = (ROOT / "src/kurafolio/persistence/migrations/versions/0007_account_closures.py").read_text()
        self.assertEqual((c.REVISION, c.PREDECESSOR), ("0007_account_closures", "0006_user_preferences"))
        self.assertIn('down_revision = "0006_user_preferences"', source)
        self.assertIn("closures_operator_roles", source)
        self.assertIn("Explicit account closures operator transaction required", source)
        guards = c.guard_replacements()
        self.assertEqual(len(list(preferences_schema._DEFINITION.finditer(guards))), 31)
        self.assertEqual(guards.count("'0007_account_closures'"), 31)
        self.assertNotIn("'0006_user_preferences'", guards)
        self.assertEqual(tuple(closure_migration._expected_replaced()), c.REPLACED)
        roles = ("synthetic_reader", "synthetic_operator")
        expected = ingestion_schema.policies_ddl(*roles).splitlines()[:2]
        expected = "\n".join(line.replace("wl_ingestion.roots", "wl_ingestion.account_closures")
                             for line in expected)
        sql = c.policies_ddl(*roles)
        self.assertEqual(sql, expected)
        for role in roles:
            self.assertEqual(sql.count(f'TO "{role}"'), 1)
        for pair in (("public", roles[1]), ("bad-name", roles[1]), (roles[0], roles[0])):
            with self.assertRaises(ValueError):
                c.policies_ddl(*pair)
        self.assertNotIn("CREATE POLICY", c.table_ddl())
        self.assertNotIn("CREATE TRIGGER", c.table_ddl())
        self.assertEqual([point for point, _ in c.phases(*roles)],
                         ["after_table", "after_replacement_guards", "after_functions",
                          "after_policies", "after_triggers"])

    def test_ac_imp_007t_09_contract_profiles(self):
        bundle = ROOT / "docs/specs/imp-007-r7"
        cases = (
            ("core", "codec-schema.json", "fa4c16054bd85e7dcfdc5612f4909873f19c3913e942a868b9d2256d10f0212e"),
            ("wire", "wire-contracts.json", "c3b8a59b00babbf74cb00c2ba1a42e07365c95717399e58057a86d0167d34cea"),
            ("frozen", "frozen-shapes.json", "9dd0d027dab344d2faa214abda66137dbecc2164070bf23bb54e2e0e4d7fd456"),
        )
        amended = set()
        for namespace, path, digest in cases:
            bundle_definitions = json.loads((bundle / path).read_text())["$defs"]
            defaults = {name: contracts.definition(name, namespace) for name in bundle_definitions}
            canonical = json.dumps(defaults, sort_keys=True, separators=(",", ":")).encode()
            self.assertEqual(sha256(canonical).hexdigest(), digest)
            self.assertEqual({n for n, value in defaults.items() if bundle_definitions[n] != value},
                             PRE_EXISTING_BASIS_DELTAS if namespace == "wire" else set())
            amended.update(n for n, value in defaults.items()
                           if contracts.definition(n, namespace, profile="live") != value)
        amended.update(contracts.CORE_NAMES_LIVE - contracts.CORE_NAMES)
        self.assertEqual(amended, {"Decisions", "Plan", "ClosureDecision", "HeadPin",
                                   "PlanClosure", "BasisRow", "AcceptedRevisionBasis", "PreviewRow"})
