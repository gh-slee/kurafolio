"""Pure renderer, revision and inventory coverage for 0011_competing_streams."""
import hashlib
import json
from pathlib import Path
import re
import unittest

from kurafolio.ingestion import contracts
from kurafolio.persistence import ingestion_schema, scale_schema, streams_migration, streams_schema

ROOT = Path(__file__).resolve().parents[1]


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


class StreamsSchemaTests(unittest.TestCase):
    def test_ac_imp_007x_05_builder_limit_documentation(self):
        """AC-IMP-007X-05: competing-stream limit is removed; mirror limit remains."""
        text = (ROOT / 'docs/web-v2-imports.md').read_text()
        self.assertNotIn('cannot check competing streams', text)
        self.assertIn('IMP-007Y', text)
        self.assertIn('mirror', text)
        self.assertIn('128', text)

    def test_ac_imp_007x_06_scale_profile_and_render_combination(self):
        """AC-IMP-007X-06: frozen scale profile protects every 0010 render."""
        self.assertEqual(
            _hash(ingestion_schema.read_plan_basis_ddl(closures=True, scale=True)),
            '998d606022a169b9ed2a73f9c5cef1375a234b2a3d2a04a181ecba8f10783b55')
        self.assertEqual(
            _hash(ingestion_schema.prepare_preview_ddl(closures=True, scale=True)),
            'cb2c4932c6263ee822bef30260c3e0817416f79473a82903f25d1804a6fc6f88')
        self.assertEqual(
            _hash(ingestion_schema.plan_validator_ddl(closures=True, bounded=True, scale=True)),
            '8280d247e81b054be26e83b495d10d4f79309236e251d4de427d84f051d18e98')
        for function in (ingestion_schema.read_plan_basis_ddl, ingestion_schema.prepare_preview_ddl):
            for args in ({'streams': True}, {'streams': True, 'closures': True},
                         {'streams': True, 'scale': True}):
                with self.subTest(function=function.__name__, args=args):
                    with self.assertRaises(ValueError):
                        function(**args)
        live = contracts.definition('BasisRow', 'wire', profile='live')
        scale = contracts.definition('BasisRow', 'wire', profile='scale')
        self.assertIn('accepted_stream', json.dumps(live))
        self.assertIn('accepted_window', json.dumps(live))
        self.assertNotIn('accepted_stream', json.dumps(scale))
        self.assertNotIn('accepted_window', json.dumps(scale))

    def test_ac_imp_007x_07_basis_streams_contract(self):
        """AC-IMP-007X-07: stream and window rows, group keys and digest guards."""
        text = ingestion_schema.read_plan_basis_ddl(closures=True, scale=True, streams=True)
        for token in ("'accepted_stream'", "'accepted_window'", "'stream:'||",
                      "'window:'", "pg_catalog.lpad(sw.local_id,8,'0')",
                      "accepted_change<>'historical'", "window_group",
                      "stream_heads", "stream_windows", "stream_plans", "stream_inputs",
                      "pg_catalog.encode(pg_catalog.sha256(ai.canonical_bytes),'hex')",
                      "pg_catalog.encode(pg_catalog.sha256(ap.canonical_bytes),'hex')",
                      "internal_error", "staged_activities", "incoming_keys",
                      "named_head_revisions", "named_heads", "claim_revision_ids",
                      "incoming_groups", "resource IN ('revisions','heads')",
                      "sr.source_key=ik.source_digest"):
            self.assertIn(token, text)
        # Decoding is materialized once per needed plan and input.
        for cte in ('stream_plans AS MATERIALIZED', 'stream_inputs AS MATERIALIZED'):
            self.assertIn(cte, text)
        # The two stream kinds are only served on heads when decisions exist.
        self.assertIn("WHERE decisions IS NOT NULL AND resource='heads'", text)
        self.assertIn("resource='heads'", text)

    def test_ac_imp_007x_12_round3_basis_id_lists_render(self):
        """AC-IMP-007X-12 round 3: the main query reads revision ID lists, not competing_heads."""
        text = ingestion_schema.read_plan_basis_ddl(closures=True, scale=True, streams=True)
        head, tail = text.split('WITH RECURSIVE')
        for word in ('competing_heads', 'head_meta', 'active_heads',
                     'staged_activities', 'named_heads'):
            self.assertNotIn(word, tail)
        self.assertIn('unnest(stream_revision_ids)', tail)
        first = text.index('IF has_new_activity THEN')
        second = text.index('IF has_new_activity THEN', first + 1)
        competing = text.index('competing_heads AS MATERIALIZED')
        self.assertEqual(text.count('IF has_new_activity THEN'), 2)
        self.assertEqual(text.count('competing_heads AS MATERIALIZED'), 1)
        self.assertGreater(competing, second)
        closed = text.index('END IF;', second)
        self.assertLess(competing, closed)
        for token in ('jit', 'OR ah.revision_id=ANY', 'OR ah.economic_group_id IN'):
            self.assertNotIn(token, text)

    def test_ac_imp_007x_08_prepare_review_validation(self):
        """AC-IMP-007X-08: the SQL rejects invalid competing rows and checks accepted heads."""
        text = ingestion_schema.prepare_preview_ddl(closures=True, scale=True, streams=True)
        for token in ("WHEN 'competing_streams' THEN", "competing_row->'pairs'",
                      "competing_row->>'pair_count'", "pair_key<=prev.pair_key",
                      "competing_incoming_account", "competing_member_connection",
                      "incoming_fact->'required_decision'='null'::jsonb",
                      "incoming_record->>'record_type'<>'activity'",
                      "FROM wl_ingestion.activity_heads h",
                      "'active',(ah.revision_id IS NOT NULL)",
                      "MESSAGE='import_invalid'", "MESSAGE='import_stale'"):
            self.assertIn(token, text)
        old = ingestion_schema.prepare_preview_ddl(closures=True, scale=True)
        self.assertNotIn("competing_streams", old)

    def test_ac_imp_007x_09_10_revision_contract(self):
        """AC-IMP-007X-09, AC-IMP-007X-10: revision constants, phases and migration file."""
        self.assertEqual((streams_schema.REVISION, streams_schema.PREDECESSOR),
                         ('0011_competing_streams', '0010_import_scale'))
        self.assertEqual((streams_schema.FUNCTIONS, streams_schema.GUARDED), (71, 38))
        self.assertEqual(tuple(streams_schema.REPLACED),
                         ('read_plan_basis_v1', 'prepare_preview_v1'))
        guards = streams_schema.guard_replacements()
        self.assertEqual(guards.count("'0011_competing_streams'"), 38)
        self.assertEqual(guards.count("'0010_import_scale'"), 0)
        rendered = streams_schema.function_ddl()
        names = re.findall(r'CREATE OR REPLACE FUNCTION wl_ingestion\.([a-z_0-9]+)\(', rendered)
        self.assertEqual(tuple(names), streams_schema.REPLACED)
        self.assertIn("'competing_streams'", rendered)
        self.assertIn("'accepted_stream'", rendered)
        self.assertNotIn("'0010_import_scale'", rendered)
        self.assertEqual([point for point, _ in streams_schema.phases('r', 'm', 'o')],
                         ['after_replacement_guards', 'after_functions', 'after_validation'])
        self.assertEqual(streams_schema.inventory(), {
            'tables': [], 'foreign_keys': [], 'indexes_and_unique_constraints': [],
            'triggers': [], 'functions_replaced': ['read_plan_basis_v1', 'prepare_preview_v1'],
        })
        self.assertEqual(streams_migration.EXPECTED_STRUCTURE_SHA256_0011,
                         scale_schema and streams_migration.scale_migration.EXPECTED_STRUCTURE_SHA256_0010)
        path = ROOT / 'src/kurafolio/persistence/migrations/versions/0011_competing_streams.py'
        source = path.read_text()
        for token in ('revision = "0011_competing_streams"',
                      'down_revision = "0010_import_scale"',
                      'Explicit competing streams operator transaction required',
                      'streams_operator_roles', 'streams_fault',
                      'raise RuntimeError'):
            self.assertIn(token, source)
        expected = streams_migration._expected_replaced()
        self.assertEqual(set(expected), {
            '_immutable_v1', '_validate_plan_v1', '_references_v1', '_effects_v1',
            'decide_set_v1', 'read_plan_basis_v1', 'prepare_preview_v1',
            '_validate_minimal_v1', 'admit_stage_v1'})

    def test_ac_imp_007x_01_frozen_r7_and_amendment_doc(self):
        """AC-IMP-007X-01: approved amendment is named in the operator documentation."""
        text = (ROOT / 'docs/web-v2-imports.md').read_text()
        for token in ('competing-streams-v1', 'competing_streams', 'accepted_stream',
                      'accepted_window', 'window_group', 'pair_count'):
            self.assertIn(token, text)
        for name in ('README.md', 'spec.md', 'acceptance.md', 'codec-schema.json',
                     'wire-contracts.json', 'sql-inventory.json'):
            self.assertTrue((ROOT / 'docs/specs/imp-007-r7' / name).is_file())


if __name__ == '__main__':
    unittest.main()
