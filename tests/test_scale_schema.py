"""Frozen predecessor renders and 0010 import-scale SQL contracts (no database)."""
import hashlib
import json
from pathlib import Path
import re
import unittest

from kurafolio.ingestion import contracts
from kurafolio.persistence import (
    closure_schema, ingestion_migration, ingestion_schema, market_migration, market_schema,
    scale_schema, validator_schema,
)

ROOT = Path(__file__).resolve().parents[1]
_FUNCTION = re.compile(
    r"CREATE(?: OR REPLACE)? FUNCTION wl_ingestion\.([a-z_0-9]+)\([^;]*? AS \$[a-z_]*\$.*?\$[a-z_]*\$;",
    re.S,
)


def _hash(text):
    return hashlib.sha256(text.encode()).hexdigest()


class ScaleSchemaTests(unittest.TestCase):
    def test_predecessor_renders_and_scale_false_renders_unchanged(self):
        cases = {
            'ingestion_migration': (ingestion_migration.function_ddl(),
                                    'c7bfc0407357e0adb0f5728acb244f46c876b617bce3b8dafc51862920b6b786'),
            'closure_schema': (closure_schema.function_ddl(),
                               '139cba476610d7a05c8d1d7f991c1691245d616ba995ac36b86135ce2c9d8a03'),
            'validator_schema': (validator_schema.function_ddl(),
                                 '9c8dbea328fa1e72ca63f845c478a1e6515c48e9417e6ff3bdb24135d33fa3d6'),
            'market_schema': (market_schema.function_ddl(),
                              '614f058bb6e849aa509d8092c13204c9293424bc387cb975bd1573237acff2fd'),
            'immutable_closures': (ingestion_schema.immutable_ddl(closures=True),
                                   '434378ab4dfd1f9c4331864be6e79e74c9d88e2259b4fd91196d2a4ccd60f61e'),
            'minimal_bounded': (ingestion_schema.minimal_validator_ddl(bounded=True),
                                '46e403ccc172f19ba599ded3f781f507fd95ba111b75d43630fa30ee5e877701'),
            'admit': (ingestion_schema.admit_stage_ddl(),
                      '214a86924b49cdae7ee9cd9d4853fb2eecd6c17cc9da9ceb201faa5262044687'),
            'plan_closures_bounded': (ingestion_schema.plan_validator_ddl(closures=True, bounded=True),
                                      '465188cb93e348dffe20a177870d5ef210fb5af12d1420256c6acbc5ad1f861b'),
            'references_closures': (ingestion_schema.reference_validator_ddl(closures=True),
                                    '99514c7d5ad603c2f48b3b55ae442c12ee3f9f19a2c93800675bf255a7f42419'),
            'effects_closures': (ingestion_schema.effects_ddl(closures=True),
                                 '35f106fb6ddd6748f413c44f4b6da7f8515412d6333d98c3f86cb00d634248bc'),
            'basis_closures': (ingestion_schema.read_plan_basis_ddl(closures=True),
                               '29fc64b5189848353909b196c3cd1ec4f1d03c0c5e8367964c502c7654be2502'),
            'prepare_closures': (ingestion_schema.prepare_preview_ddl(closures=True),
                                 'fb16ea3e2f8d7e332f2d0f7058e171d7534a603229f911f8411a3061dbfc5584'),
        }
        for label, (text, expected) in cases.items():
            with self.subTest(label=label):
                self.assertEqual(_hash(text), expected)

    def test_scale_replacements_match_the_changed_renders(self):
        old_parts = (
            ingestion_schema.immutable_ddl(closures=True),
            ingestion_schema.minimal_validator_ddl(bounded=True),
            ingestion_schema.admit_stage_ddl(),
            ingestion_schema.plan_validator_ddl(closures=True, bounded=True),
            ingestion_schema.reference_validator_ddl(closures=True),
            ingestion_schema.effects_ddl(closures=True),
            ingestion_schema.read_plan_basis_ddl(closures=True),
            ingestion_schema.prepare_preview_ddl(closures=True),
        )
        old = {}
        for text in old_parts:
            for match in _FUNCTION.finditer(text):
                old[match.group(1)] = re.sub(r'^CREATE(?: OR REPLACE)? FUNCTION',
                                             'CREATE OR REPLACE FUNCTION', match.group(0), 1)
        new_matches = _FUNCTION.finditer(scale_schema.function_ddl())
        new = {match.group(1): match.group(0) for match in new_matches}
        changed = tuple(name for name in old if old[name] != new.get(name))
        self.assertEqual(changed, scale_schema.REPLACED)
        self.assertEqual(set(old), set(new))
        self.assertEqual(len(old), 8)

    def test_scale_shape_statements_are_fenced_and_replacement_is_unfenced(self):
        renders = {
            'plan': ingestion_schema.plan_validator_ddl(
                closures=True, bounded=True, scale=True),
            'prepare': ingestion_schema.prepare_preview_ddl(closures=True, scale=True),
        }
        statement = re.compile(
            r'EXECUTE \$shape\$SELECT .*?\$shape\$ INTO shape_status USING [^;]+;', re.S)
        for label, text in renders.items():
            with self.subTest(render=label):
                statements = statement.findall(text)
                self.assertGreater(len(statements), 0, label)
                for item in statements:
                    self.assertIn('FROM (SELECT $1 OFFSET 0) AS shape_input(payload)', item, label)
                self.assertEqual(text.count('FROM (SELECT $1'), len(statements), label)
                self.assertEqual(text.count('(SELECT $1 OFFSET 0)'), len(statements), label)
        for label, text in (
            ('plan-0008', ingestion_schema.plan_validator_ddl(closures=True, bounded=True)),
            ('prepare-0007', ingestion_schema.prepare_preview_ddl(closures=True)),
            ('minimal-bounded', ingestion_schema.minimal_validator_ddl(bounded=True)),
            ('minimal-r7', ingestion_schema.minimal_validator_ddl()),
            ('plan-r7', ingestion_schema.plan_validator_ddl()),
            ('prepare-r7', ingestion_schema.prepare_preview_ddl()),
        ):
            with self.subTest(render=label):
                self.assertNotIn('(SELECT $1 OFFSET 0)', text, label)
        plan_schema = contracts.definition('Plan', profile='live')
        review_schema = contracts.definition('ReviewDocument', 'wire', profile='live')
        for label, schema, namespace in (
            ('plan', plan_schema, 'core'), ('review', review_schema, 'wire'),
        ):
            with self.subTest(expression=label):
                fenced = ingestion_schema._MinimalErrorPredicate(
                    profile='live', bounded=True, namespace=namespace,
                    fenced=True).assignments(schema)
                unfenced = ingestion_schema._MinimalErrorPredicate(
                    profile='live', bounded=True, namespace=namespace).assignments(schema)
                self.assertIn('(SELECT $1 OFFSET 0)', fenced)
                self.assertEqual(
                    fenced.replace('(SELECT $1 OFFSET 0)', '(SELECT $1)'), unfenced, label)

    def test_revision_constants_guards_inventory_and_phases(self):
        self.assertEqual((scale_schema.REVISION, scale_schema.PREDECESSOR),
                         ('0010_import_scale', '0009_market_prices'))
        self.assertEqual((scale_schema.FUNCTIONS, scale_schema.GUARDED), (71, 38))
        self.assertEqual(scale_schema.TABLES, ('revision_bookings', 'head_effects'))
        guards = scale_schema.guard_replacements()
        self.assertEqual(guards.count('CREATE OR REPLACE FUNCTION '), 38)
        self.assertEqual(guards.count("'0010_import_scale'"), 38)
        self.assertEqual(guards.count("'0009_market_prices'"), 0)
        rendered = scale_schema.function_ddl()
        self.assertNotIn("'0009_market_prices'", rendered)
        self.assertNotIn("'0009_market_prices'", guards)
        path = ROOT / 'src/kurafolio/persistence/migrations/versions/0010_import_scale.py'
        source = path.read_text()
        import importlib.util
        spec = importlib.util.spec_from_file_location('scale_migration_module', path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        self.assertEqual((module.revision, module.down_revision),
                         ('0010_import_scale', '0009_market_prices'))
        for text in ('Explicit import scale operator transaction required',
                     'scale_operator_roles', 'phases(runtime_role, market_role, owner_role)'):
            self.assertIn(text, source)
        self.assertIn('raise RuntimeError', source)
        inventory = scale_schema.inventory()
        self.assertEqual([table['name'] for table in inventory['tables']],
                         ['revision_bookings', 'head_effects'])
        self.assertEqual([item['name'] for item in inventory['triggers']],
                         ['revision_bookings_guard', 'head_effects_guard'])
        self.assertEqual(tuple(inventory['functions_replaced']), scale_schema.REPLACED)
        self.assertEqual(len(inventory['foreign_keys']), 7)
        self.assertEqual(len(inventory['indexes_and_unique_constraints']), 3)
        table = scale_schema.table_ddl()
        self.assertEqual(table.count('CREATE TABLE wl_ingestion.'), 2)
        self.assertEqual(table.count('ENABLE ROW LEVEL SECURITY'), 2)
        self.assertEqual(table.count('FORCE ROW LEVEL SECURITY'), 2)
        self.assertEqual(table.count('REVOKE ALL ON TABLE'), 2)
        for check in ('revision_bookings_values_ck', 'head_effects_values_ck',
                      'head_effects_revision_uq', 'revision_bookings_source_fk',
                      'head_effects_plan_fk'):
            self.assertIn(check, table)
        self.assertEqual([point for point, _ in scale_schema.phases('r', 'm', 'o')],
                         ['after_tables', 'after_replacement_guards', 'after_functions',
                          'after_policies', 'after_triggers', 'after_backfill',
                          'after_validation', 'after_stale'])

    def test_contract_profiles_freeze_closures_and_add_live_fields(self):
        names = {
            namespace: sorted(getattr(contracts, '_' + namespace.upper()))
            for namespace in ('core', 'wire', 'frozen')
        }

        def digest(profile):
            payload = {namespace + ':' + name: contracts.definition(name, namespace, profile=profile)
                       for namespace, values in names.items() for name in values}
            return _hash(json.dumps(payload, sort_keys=True, separators=(',', ':')))

        self.assertEqual(digest('closures'),
                         'c02d0f17fcc3f8a649438fc89a2dee0e083122342cf1812c2689595b2d39f1fa')
        self.assertEqual(digest('r7'),
                         'abf55a57a9c0c910454f4d41848f420123f0ef047139525c5e1a15fcfbb13f74')
        self.assertEqual(digest('live'),
                         '974e62c351873b76b092da7316dedf43fe52e6b102a5754c877ba861413166f6')
        r7 = contracts.definition('BasisRow', 'wire')
        closures = contracts.definition('BasisRow', 'wire', profile='closures')
        live = contracts.definition('BasisRow', 'wire', profile='live')
        self.assertEqual(r7, json.loads(contracts._WIRE['BasisRow']))
        self.assertNotEqual(r7, live)
        self.assertIn('holdings_head', json.dumps(closures))
        self.assertNotIn('holdings_account', json.dumps(closures))
        self.assertIn('holdings_account', json.dumps(live))
        self.assertNotIn('holdings_head', json.dumps(live))
        closure_rev = contracts.definition('AcceptedRevisionBasis', 'wire', profile='closures')
        live_rev = contracts.definition('AcceptedRevisionBasis', 'wire', profile='live')
        self.assertNotIn('tip', closure_rev['required'])
        self.assertIn('tip', live_rev['required'])
        self.assertEqual(live_rev['properties']['tip'], {'type': 'boolean'})
        self.assertEqual(contracts.definition('HeadPin', 'core', profile='closures'),
                         contracts.definition('HeadPin', 'core', profile='live'))

    def test_scale_basis_has_new_rows_and_no_historical_plan_decode(self):
        old_basis = ingestion_schema.read_plan_basis_ddl(closures=True)
        new_basis = ingestion_schema.read_plan_basis_ddl(closures=True, scale=True)
        for token in ("'tip'", 'holdings_account'):
            self.assertNotIn(token, old_basis)
            self.assertIn(token, new_basis)
        self.assertIn('holdings_head', old_basis)
        self.assertNotIn('holdings_head', new_basis)
        self.assertNotIn('accepted_plans', new_basis)
        prepared = ingestion_schema.prepare_preview_ddl(closures=True, scale=True)
        self.assertNotRegex(prepared, r'accepted_plans[^;]{0,200}canonical_bytes')
        closure_check = ingestion_schema._scale_references_closures_sql('p_tenant', 'p_portfolio')
        self.assertNotIn('accepted_plans', closure_check)
        old_refs = ingestion_schema.reference_validator_ddl(closures=True)
        new_refs = ingestion_schema.reference_validator_ddl(closures=True, scale=True)
        signature = ('CREATE FUNCTION wl_ingestion._references_v1('
                     'p_tenant uuid,p_portfolio uuid,p_preview uuid)')
        self.assertIn(signature, old_refs)
        self.assertIn(signature, new_refs)
        self.assertNotIn('_references_v1(uuid,uuid,uuid,', new_refs)

    def test_supported_size_render_and_no_fact_array_scans_in_loops(self):
        self.assertEqual((contracts.SUPPORTED_SET_ROWS, contracts.SUPPORTED_SET_SNAPSHOTS),
                         (1000, 64))
        minimal = ingestion_schema.minimal_validator_ddl(bounded=True, scale=True)
        admit = ingestion_schema.admit_stage_ddl(scale=True)
        self.assertIn("> 1000", minimal)
        self.assertIn("jsonb_array_length(payload->'snapshots') > 64", minimal)
        self.assertIn("> 1000", admit)
        self.assertIn("jsonb_array_length(evidence->'snapshots')", admit)
        self.assertIn("> 64", admit)
        for label, sql in (
            ('plan', ingestion_schema.plan_validator_ddl(closures=True, bounded=True, scale=True)),
            ('references', ingestion_schema.reference_validator_ddl(closures=True, scale=True)),
            ('effects', ingestion_schema.effects_ddl(closures=True, scale=True)),
        ):
            with self.subTest(function=label):
                depth = 0
                for number, line in enumerate(sql.splitlines(), 1):
                    starts_loop = bool(re.search(r'\b(FOR|FOREACH|WHILE)\b.*\bLOOP\b', line))
                    ends_loop = 'END LOOP' in line
                    if ("jsonb_array_elements(payload->'facts')" in line
                            and depth > 0 and not starts_loop):
                        self.fail(f'{label} line {number}: payload facts scan inside a loop')
                    if starts_loop and not ends_loop:
                        depth += 1
                    if ends_loop:
                        depth = max(0, depth - 1)
                self.assertEqual(depth, 0, label)

    def test_jit_off_only_on_the_two_scale_function_headers(self):
        from kurafolio.persistence import scale_migration
        self.assertEqual(scale_schema.JIT_OFF, ('_validate_plan_v1', 'prepare_preview_v1'))
        rendered = scale_schema.function_ddl()
        self.assertEqual(rendered.count('SET jit=off'), 2)
        blocks = {match.group(1): match.group(0) for match in _FUNCTION.finditer(rendered)}
        self.assertEqual(set(blocks), set(scale_schema.REPLACED))
        for name, block in blocks.items():
            header = block.split(' AS $', 1)[0]
            self.assertEqual(header.count('SET jit=off'),
                             1 if name in scale_schema.JIT_OFF else 0, name)
        for text in (
            ingestion_schema.immutable_ddl(closures=True),
            ingestion_schema.minimal_validator_ddl(bounded=True),
            ingestion_schema.admit_stage_ddl(),
            ingestion_schema.plan_validator_ddl(closures=True, bounded=True),
            ingestion_schema.reference_validator_ddl(closures=True),
            ingestion_schema.effects_ddl(closures=True),
            ingestion_schema.read_plan_basis_ddl(closures=True),
            ingestion_schema.prepare_preview_ddl(closures=True),
        ):
            self.assertNotIn('jit=off', text)
        expected = scale_migration._expected_replaced()
        for name, item in expected.items():
            if name in scale_schema.JIT_OFF:
                self.assertEqual(item[5], ('search_path=pg_catalog,pg_temp', 'jit=off'), name)
            else:
                self.assertEqual(item[5], ('search_path=pg_catalog,pg_temp',), name)

    def test_live_basis_row_and_revision_tip_contract(self):
        from kurafolio.ingestion.codec import IngestionError, validate
        account_id = 'b5000000-0000-4000-8000-000000000001'
        instant = {'tag': 'instant', 'token': '2026-01-01T12:00:00+00:00',
                   'zone': None, 'fractional_digits': 0}
        row = {
            'kind': 'holdings_account', 'account_id': account_id,
            'account_version': 'a' * 64, 'label': 'Synthetic Q',
            'connection_id': 'b5000000-0000-4000-8000-000000000002',
            'as_of': {'tag': 'instant', 'token': '2026-01-01T12:00:00+00:00',
                      'zone': None, 'fractional_digits': 0},
            'head_count': 1, 'position_count': 2,
            'heads': [{'key_digest': 'f' * 64,
                       'revision_id': 'b5000000-0000-4000-8000-000000000003'}],
            'closed': False, 'closing_time': None,
        }
        self.assertEqual(row, validate(row, 'BasisRow', namespace='wire'))
        modified = dict(row, connection_id=None, closed=True, closing_time=instant)
        self.assertEqual(modified, validate(modified, 'BasisRow', namespace='wire'))
        many = [{'key_digest': f'{index:064x}',
                 'revision_id': 'b5000000-0000-4000-8000-000000000003'} for index in range(65)]
        for bad in (dict(row, extra=True), {k: v for k, v in row.items() if k != 'closed'},
                    dict(row, head_count=0),
                    dict(row, head_count=9007199254740992),
                    dict(row, position_count=-1),
                    dict(row, heads=many, head_count=65),
                    dict(row, heads='bad')):
            with self.assertRaises(IngestionError):
                validate(bad, 'BasisRow', namespace='wire')
        revision = {
            'id': account_id, 'input_id': 'b5000000-0000-4000-8000-000000000004',
            'collection': 'records', 'local_id': '0',
            'source': {'provider': 'synthetic.qa', 'source_account_key': 'synthetic',
                       'kind': 'crypto_transactions', 'record_kind': None,
                       'source_id': 'trade-x', 'observation_id': '', 'revision': 'r1'},
            'source_key_digest': 'a' * 64, 'financial_digest': 'b' * 64,
            'economic_group_id': None, 'parent_revision_id': None,
            'accepted_change': 'original',
            'typed': {'acquisition_cost': None, 'acquisition_cost_cad': None,
                      'cash_flow': None, 'economic_references': [], 'event_time': instant,
                      'fees': None, 'identity': {'change': 'original', 'legacy': None,
                                                'observation_id': '', 'parent': None,
                                                'revision': 'r1', 'revision_reason': None,
                                                'source_id': 'trade-x'},
                      'kind': 'UNSUPPORTED', 'legs': [], 'lifecycle': None,
                      'lifecycle_reference': None, 'local_id': '0', 'record_type': 'activity',
                      'source_account_local_id': '0', 'source_kind': 'crypto_transactions',
                      'source_status': 'completed', 'source_type': 'other',
                      'status': 'unsupported',
                      'support': {'classification': 'unsupported',
                                  'reasons': ['unsupported_activity']},
                      'transfer_reference': None},
            'tip': True,
        }
        basis = {'kind': 'revision', 'revision': revision}
        self.assertEqual(basis, validate(basis, 'BasisRow', namespace='wire'))
        missing = {k: v for k, v in revision.items() if k != 'tip'}
        with self.assertRaises(IngestionError):
            validate({'kind': 'revision', 'revision': missing}, 'BasisRow', namespace='wire')
        with self.assertRaises(IngestionError):
            validate({'kind': 'revision', 'revision': dict(revision, tip='true')},
                     'BasisRow', namespace='wire')


if __name__ == '__main__':
    unittest.main()
