"""SQL rendering contracts for the bounded ingestion validators."""
import hashlib
import re
import unittest

from kurafolio.ingestion.contracts import definition
from kurafolio.persistence import ingestion_schema as schema


class ValidatorSchemaTests(unittest.TestCase):
    def test_ac_imp_115_05_bounded_shape_is_uncached(self):
        # Frozen from the static split render at 4fb0923.
        cases = (
            ('Minimal', 'r7', schema.minimal_validator_ddl,
             '309075fcd16f1a9c28c69d26060b7cc3e66989aceba82278deb8b25b97d9833e'),
            ('Plan', 'r7', schema.plan_validator_ddl,
             '11ab0a4f5eacf1c0e775b1fcb83526132b00ee004ee609b0e7c5814b51b2a308'),
            ('Plan', 'live', lambda **kw: schema.plan_validator_ddl(closures=True, **kw),
             '4bc6a2141be5d1b8dd8b3bdd2f95934052e4594bc2fef737e323947b7c088fb9'),
        )
        execute = re.compile(
            r'^(?:IF shape_status=0 THEN )?EXECUTE \$shape\$SELECT ([^\n]+?) '
            r'FROM \(SELECT \$1\) AS shape_input\(payload\)\$shape\$ '
            r'INTO shape_status USING payload;(?: END IF;)?$', re.M)
        for contract, profile, validator, fingerprint in cases:
            with self.subTest(contract=contract, profile=profile):
                shape = schema._MinimalErrorPredicate(profile=profile, bounded=True)
                static = shape.static_assignments(definition(contract, profile=profile))
                self.assertEqual(hashlib.sha256(static.encode()).hexdigest(), fingerprint)
                expected = [expr for expr in re.findall(r'shape_status:=([^\n]+?);', static)
                            if expr not in ('0', '1')]
                sql = validator(bounded=True)
                self.assertTrue(expected)
                self.assertEqual(execute.findall(sql), expected)
                self.assertEqual(sql.count('$shape$'), 2 * len(expected))
                self.assertEqual(sql.count('EXECUTE '), len(expected))
                self.assertTrue(all(value in ('0', '1') for value in
                                    re.findall(r'shape_status:=([^\n]+?);', execute.sub('', sql))))

        # Reject constructs that could terminate the query literal or hide
        # the single payload column from the expression.
        for expr in ("'$shape$'", 'shape_input.value', '(SELECT 1 AS payload)',
                     '(SELECT 1 "PAYLOAD")', '(SELECT 1 FROM (VALUES (1)) t(payload))'):
            with self.subTest(expr=expr), self.assertRaises(ValueError):
                schema._MinimalErrorPredicate._uncached_shape_statement(expr)
