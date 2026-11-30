"""PLG-105 AC-07: accepted Bull SELL facts on a disposable PostgreSQL database.

Reuses the container and helpers of the append-only ingestion tests. Skipped
unless KURAFOLIO_INGESTION_TEST=1; it uses only a unique synthetic container.
"""
from copy import deepcopy
import json
import os
import unittest

from kurafolio.ingestion import approval, codec, mapping, reconciliation
from kurafolio.ingestion.mapping import MappingIndex
from kurafolio.persistence import ingestion_schema as schema
import tests.test_postgres_migration as pg
from tests.test_ingestion_discovery_sales import WITH_SALES, admit, positions, staged_bull

ORACLE = pg.ORACLE
D = codec.digest


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL SELL acceptance')
class SalePostgresTests(pg.IngestionAppendOnlyPostgresTests):
    def build_plan(self):
        """A first-use Plan over the AC-01 minimal, hand-built from the oracle template."""
        minimal = codec.decode(admit(staged_bull(WITH_SALES)))
        plan = deepcopy(ORACLE['plan-first-use.json'])
        pin, tenant, portfolio = plan['pinned_sources'][0], plan['tenant_id'], plan['portfolio_id']
        member, provenance = pin['member_id'], minimal['provenance']
        pin.update(installation_id=provenance['installation_id'],
                   wrapper_profile_digest=provenance['wrapper_profile_digest'],
                   format_version=provenance['format_selection'])
        plan['inputs'][0].update(stage_digest=D(minimal), raw_digest=provenance['raw_sha256'],
                                 discovery_digest=provenance['discovery_sha256'])
        plan['mappings'], plan['new_entities'] = [], []
        number = 0x101
        for kind, rows in (('account', minimal['accounts']), ('instrument', minimal['assets'])):
            for row in rows:
                entity = '40000000-0000-4000-8000-%012x' % number
                number += 1
                version = D(mapping.proposed_body(minimal, kind, row['local_id'], entity, tenant, portfolio,
                                                  plan['mappings']))
                plan['mappings'].append({'entity_kind': kind, 'local_id': row['local_id'], 'member_id': member,
                                         'target': {'id': entity, 'mode': 'proposed', 'version': version}})
                plan['new_entities'].append({'id': entity, 'kind': kind, 'local_id': row['local_id'],
                                             'member_id': member, 'version': version})
        index = MappingIndex(plan['mappings'], member)
        scope = {'tenant_id': tenant, 'portfolio_id': portfolio, 'connection_id': pin['connection_id']}
        collections = ([('records', r['local_id']) for r in minimal['records']] +
                       [('coverage', c['local_id']) for c in minimal['coverage']] + [('membership', '0')])
        plan['facts'], plan['heads'] = [], []
        for ordinal, (collection, local_id) in enumerate(collections):
            revision = '60000000-0000-4000-8000-%012x' % (0x101 + ordinal)
            group = '80000000-0000-4000-8000-%012x' % (0x101 + ordinal) if collection == 'records' else None
            plan['facts'].append({'accepted_revision_id': revision, 'action': 'append', 'collection': collection,
                'economic_group_id': group, 'local_id': local_id, 'member_id': member, 'parent_revision_id': None,
                'financial_digest': D(reconciliation.financial_projection(minimal, collection, local_id, index,
                                                                           scope=scope))})
            if group:
                plan['heads'].append({'active': True, 'complete_base_id': None, 'kind': 'activity',
                    'prior_revision_id': None, 'next_revision_id': revision,
                    'key_digest': D({'version': 1, 'tenant_id': tenant, 'portfolio_id': portfolio,
                                     'economic_group_id': group})})
        decisions = {'version': 1, 'operation_id': '10000000-0000-4000-8000-0000000000c2',
                     'expected_set_revision': '1',
                     **{k: plan[k] for k in ('mappings', 'new_entities', 'authorities', 'parents')}}
        plan['decision_digest'] = D(decisions)
        return minimal, plan, decisions

    def test_ac_07_an_accepted_sell_is_stored_as_projected_and_counted_as_a_sale(self):
        """AC-PLG-105-07"""
        minimal, plan, decisions = self.build_plan()
        member = plan['pinned_sources'][0]['member_id']
        approval.verify_staged_material(plan, {member: codec.encode(minimal)})
        heads = ''.join('CREATE TRIGGER ' + t['name'] + ' BEFORE INSERT OR UPDATE OR DELETE ON wl_ingestion.' +
            t['table'] + ' FOR EACH ROW EXECUTE FUNCTION wl_ingestion._head_v1();'
            for t in schema.inventory()['triggers'] if t['function'] == '_head_v1')
        count = lambda table: "(SELECT count(*) FROM wl_ingestion." + table + ')'
        script = (self._plan_seed(plan, decisions=decisions, stages={D(minimal): minimal}) +
            self._preview_seed(plan) + heads + self.references_call(plan) +
            "SELECT 'RESULT '||" + self.effects_call(plan, 'b0000000-0000-4000-8000-0000000000c2') + '::text;' +
            "SELECT 'REVS '||COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_array(collection,local_id,id,"
            "pg_catalog.convert_from(typed_bytes,'UTF8'),financial_digest) ORDER BY collection,local_id),'[]')::text "
            "FROM wl_ingestion.source_revisions;"
            "SELECT 'HEADS '||COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_array(economic_group_id,"
            "revision_id,active) ORDER BY economic_group_id),'[]')::text FROM wl_ingestion.activity_heads;"
            "SELECT 'MAPS '||pg_catalog.jsonb_build_array(" + count('mappings') + ',' + count('source_revisions') + ')::text;')
        out = self.run_labelled(script)
        self.assertEqual('6', out['RESULT']['new_facts'])
        revisions = {(row[0], row[1]): row for row in out['REVS']}
        self.assertEqual(6, len(revisions))
        self.assertEqual({('records', str(i)) for i in range(4)} | {('coverage', '0'), ('membership', '0')},
                         set(revisions))
        staged = {('records', r['local_id']): r for r in minimal['records']}
        staged[('coverage', '0')], staged[('membership', '0')] = minimal['coverage'][0], minimal['membership']
        facts = {(f['collection'], f['local_id']): f for f in plan['facts']}
        for key, row in revisions.items():
            self.assertEqual(codec.encode(staged[key]).decode(), row[3], key)
            self.assertEqual(facts[key]['financial_digest'], row[4], key)
            self.assertEqual(facts[key]['accepted_revision_id'], row[2], key)
        stored = [json.loads(revisions[('records', str(i))][3]) for i in range(4)]
        for index in (1, 2):
            self.assertEqual('SELL', stored[index]['kind'])
            self.assertEqual('completed', stored[index]['status'])
            self.assertEqual(minimal['records'][index]['legs'], stored[index]['legs'])
            self.assertEqual(['PAYMENT', 'OTHER'], [leg['role'] for leg in stored[index]['legs']])
            self.assertNotIn('ACQUISITION', [leg['role'] for leg in stored[index]['legs']])
            self.assertIsNone(stored[index]['acquisition_cost'])
        self.assertEqual(4, len(out['HEADS']))
        self.assertTrue(all(row[2] for row in out['HEADS']))
        self.assertEqual([5, 6], out['MAPS'])
        result = positions(minimal, records=stored)
        self.assertEqual((2, True, 2), (result.crypto.purchases_counted, result.crypto.sales_counted,
                                        result.crypto.sales_counted_count))
        self.assertEqual((), result.gaps)


def load_tests(loader, tests, pattern):
    """Run only this module's own case, not the inherited base-class tests."""
    suite = unittest.TestSuite()
    suite.addTest(SalePostgresTests('test_ac_07_an_accepted_sell_is_stored_as_projected_and_counted_as_a_sale'))
    return suite


if __name__ == '__main__':
    unittest.main()
