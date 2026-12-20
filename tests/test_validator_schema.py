"""SQL rendering contracts for the bounded ingestion validators."""
import hashlib
from pathlib import Path
import re
import unittest

from kurafolio.ingestion.contracts import definition
from kurafolio.persistence import closure_schema, ingestion_migration, validator_migration, validator_schema
from kurafolio.persistence import ingestion_schema as schema


ROOT = Path(__file__).resolve().parents[1]


class ValidatorSchemaTests(unittest.TestCase):
    def test_ac_imp_115_05_predecessor_renders_unchanged(self):
        self.assertEqual(hashlib.sha256(ingestion_migration.function_ddl().encode()).hexdigest(),
                         'c7bfc0407357e0adb0f5728acb244f46c876b617bce3b8dafc51862920b6b786')
        self.assertEqual(hashlib.sha256(closure_schema.function_ddl().encode()).hexdigest(),
                         '139cba476610d7a05c8d1d7f991c1691245d616ba995ac36b86135ce2c9d8a03')

    def test_ac_imp_115_07_revision_constants(self):
        s = validator_schema
        self.assertEqual((s.REVISION, s.PREDECESSOR), ('0008_bounded_validators', '0007_account_closures'))
        migration = (ROOT / 'src/kurafolio/persistence/migrations/versions/0008_bounded_validators.py').read_text()
        for text in ('down_revision = "0007_account_closures"', 'validators_operator_roles',
                     'Explicit bounded validators operator transaction required'):
            self.assertIn(text, migration)
        self.assertEqual(s.FUNCTIONS, 71)
        self.assertEqual([point for point, _ in s.phases('runtime', 'owner')],
                         ['after_replacement_guards', 'after_functions'])

    def test_ac_imp_115_07_guards_and_replacements(self):
        s = validator_schema
        guards = s.guard_replacements()
        self.assertEqual(guards.count('CREATE OR REPLACE FUNCTION '), 31)
        self.assertEqual(guards.count("'0008_bounded_validators'"), 31)
        self.assertNotIn("'0007_account_closures'", guards)
        replaced = validator_migration._expected_replaced()
        self.assertEqual(tuple(replaced), (*closure_schema.REPLACED, '_validate_minimal_v1'))
        plan = schema.plan_validator_ddl(closures=True, bounded=True).split('$plan$')
        self.assertEqual(replaced['_validate_plan_v1'][3], plan[1])
        self.assertEqual(s.inventory()['functions_replaced'], ['_validate_minimal_v1', '_validate_plan_v1'])

    def test_ac_imp_115_05_bounded_render_keeps_rules(self):
        for fn, options, tag in (
            (schema.minimal_validator_ddl, {}, '$minimal$'),
            (schema.plan_validator_ddl, {'closures': False}, '$plan$'),
            (schema.plan_validator_ddl, {'closures': True}, '$plan$'),
        ):
            with self.subTest(fn=fn.__name__, options=options):
                original, bounded = fn(**options), fn(**options, bounded=True)
                self.assertEqual(bounded.split(tag, 1)[0], original.split(tag, 1)[0])
                self.assertEqual(bounded.strip().splitlines()[-1], original.strip().splitlines()[-1])
                messages = set(re.findall(r"MESSAGE='[^']+'", original + bounded))
                for marker in (*messages, '4194304', 'depth>32', '131072', '_canonical_v1(payload)'):
                    self.assertEqual(bounded.count(marker), original.count(marker), marker)

    def test_ac_imp_115_07_predecessor_pin(self):
        from test_bounded_validators_postgres import PREDECESSOR_COMMIT

        self.assertRegex(PREDECESSOR_COMMIT, r'\A[0-9a-f]{40}\Z')
        workflow = (ROOT / '.github/workflows/ci.yml').read_text()
        job = re.search(r'(?ms)^  postgres-closures:\n(.*?)(?=^  \w[\w-]*:|\Z)', workflow)
        self.assertIsNotNone(job)
        self.assertRegex(job[1], r'(?m)^      - uses: actions/checkout@[^\n]+\n        with:\n'
                         r'          persist-credentials: false\n          fetch-depth: 0$')

    def test_ac_imp_115_05_bounded_shape_is_uncached(self):
        # Frozen from the static split render at 4fb0923. The bounded minimal
        # validator renders the root records property statically (O6); every
        # other bounded shape statement stays an uncached EXECUTE.
        cases = (
            ('Minimal', 'r7', schema.minimal_validator_ddl,
             '309075fcd16f1a9c28c69d26060b7cc3e66989aceba82278deb8b25b97d9833e',
             frozenset({'records'})),
            ('Plan', 'r7', schema.plan_validator_ddl,
             '11ab0a4f5eacf1c0e775b1fcb83526132b00ee004ee609b0e7c5814b51b2a308',
             frozenset()),
            ('Plan', 'live', lambda **kw: schema.plan_validator_ddl(closures=True, **kw),
             '4bc6a2141be5d1b8dd8b3bdd2f95934052e4594bc2fef737e323947b7c088fb9',
             frozenset()),
        )
        execute = re.compile(
            r'^(?:IF shape_status=0 THEN )?EXECUTE \$shape\$SELECT ([^\n]+?) '
            r'FROM \(SELECT \$1\) AS shape_input\(payload\)\$shape\$ '
            r'INTO shape_status USING payload;(?: END IF;)?$', re.M)
        for contract, profile, validator, fingerprint, static_names in cases:
            with self.subTest(contract=contract, profile=profile):
                shape = schema._MinimalErrorPredicate(profile=profile, bounded=True)
                definition_schema = definition(contract, profile=profile)
                static = shape.static_assignments(definition_schema)
                self.assertEqual(hashlib.sha256(static.encode()).hexdigest(), fingerprint)
                expected = [expr for expr in re.findall(r'shape_status:=([^\n]+?);', static)
                            if expr not in ('0', '1')]
                self.assertTrue(expected)
                sql = validator(bounded=True)
                if contract == 'Minimal':
                    static_expected = {}
                    lines = static.splitlines()
                    for index, name in enumerate(definition_schema['properties']):
                        values = re.findall(r'shape_status:=([^\n]+?);', lines[index + 1])
                        if values and values[0] not in ('0', '1'):
                            static_expected[name] = values[0]
                    records_expr = static_expected['records']
                    uncached = [expr for expr in expected if expr != records_expr]
                else:
                    static_expected = {}
                    uncached = expected
                self.assertEqual(execute.findall(sql), uncached)
                self.assertEqual(sql.count('$shape$'), 2 * len(uncached))
                self.assertEqual(sql.count('EXECUTE '), len(uncached))
                nonconstant = [value for value in re.findall(
                    r'shape_status:=([^\n]+?);', execute.sub('', sql))
                    if value not in ('0', '1')]
                self.assertEqual(len(nonconstant), len(static_names))
                for name in static_names:
                    expr = static_expected[name]
                    self.assertEqual(nonconstant, [expr])
                    block = f'IF shape_status=0 THEN shape_status:={expr}; END IF;'
                    self.assertIn(block, sql)
                    if contract == 'Minimal':
                        matches = {match.group(1): match.start()
                                   for match in execute.finditer(sql)}
                        self.assertLess(matches[static_expected['provenance']], sql.index(block))
                        self.assertLess(sql.index(block), matches[static_expected['snapshots']])

        # Reject constructs that could terminate the query literal or hide
        # the single payload column from the expression.
        for expr in ("'$shape$'", 'shape_input.value', '(SELECT 1 AS payload)',
                     '(SELECT 1 "PAYLOAD")', '(SELECT 1 FROM (VALUES (1)) t(payload))'):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                schema._MinimalErrorPredicate._uncached_shape_statement(expr)

    def test_ac_imp_115_05_bounded_static_properties_validate(self):
        minimal = definition('Minimal', profile='r7')
        with self.assertRaises(ValueError):
            schema._MinimalErrorPredicate(
                bounded=True, static_properties=frozenset({'missing'})).assignments(minimal)
        with self.assertRaises(ValueError):
            schema._MinimalErrorPredicate(
                bounded=False, static_properties=frozenset({'records'})).assignments(minimal)
