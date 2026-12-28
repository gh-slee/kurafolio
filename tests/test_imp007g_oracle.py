"""Static oracle checks; no product acceptance verdicts are assigned here."""

import ast
from decimal import Decimal
import json
import unittest

from test_imp007g_support import (
    CATALOG_IDENTITY_FILE, DELTA_ZERO, ROOT, bundle_hashes, canonical, catalog_identity,
    combined_snapshot_vectors, digest, expected, load_vectors, materialize, matrix,
)
from kurafolio.data_sources.catalog_v1 import validate_catalog
from kurafolio.data_sources.contract_v1 import (
    Availability, CatalogSnapshot, ContractError, Definition, Descriptor,
    decode as decode_contract, installation_id,
)
from kurafolio.domain.validation_v1 import decode_domain_v1
from kurafolio.ingestion.codec import decode
from kurafolio.ingestion.discovery import _native_projection


class OracleTests(unittest.TestCase):
    def test_o1_published_bundle(self):
        """O1; AC-IMP-007G-01."""
        self.assertEqual(len(bundle_hashes()), 20)

    def test_o2_helper_is_independent(self):
        """O2; AC-IMP-007G-01."""
        tree = ast.parse((ROOT / 'tests/test_imp007g_support.py').read_text(encoding='utf-8'))
        allowed = {'csv', 'decimal', 'hashlib', 'json', 'pathlib'}
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                self.assertEqual(node.level, 0)
                imports.add(node.module)
        self.assertLessEqual(imports, allowed)

    def test_o3_canonical_wire_bindings(self):
        """O3; AC-IMP-007G-01; check fixture bindings with explicit preimages."""
        vectors = load_vectors()
        for row in vectors['positive-clock-and-wire.json']['contexts']:
            with self.subTest(context=row['file']):
                data = canonical(vectors[row['file']])
                self.assertEqual((len(data), digest(data)), (row['bytes'], row['sha256']))
        for row in vectors['key-preimages.json']['vectors']:
            with self.subTest(key=row['name']):
                data = canonical(row['preimage'])
                self.assertEqual(data, row['canonical_utf8'].encode('utf-8'))
                self.assertEqual(digest(data), row['sha256'])
        for row in vectors['child-result-cases.json']['cases']:
            with self.subTest(payload=row['payload_file']):
                result = row['result']
                payload = canonical(vectors[row['payload_file']])
                self.assertEqual(len(payload), result['payload_bytes'])
                self.assertEqual(digest(payload), result['payload_sha256'])
                self.assertEqual(len(canonical(result)), row['header_bytes'])
                self.assertEqual(digest(canonical(vectors[row['context_file']])),
                                 result['context_sha256'])
                self.assertEqual(digest(vectors['trade.csv'].encode()), result['raw_sha256'])
        for name in ('parser2', 'native', 'snapshot'):
            with self.subTest(profile=name):
                profile = vectors[f'wrapper-{name}.json'].copy()
                published = profile.pop('profile_digest')
                self.assertEqual(digest(canonical(profile)), published)
        self.assertEqual(digest(canonical(vectors['plan-first-use.json'])),
                         vectors['receipt-first-use.json']['plan_digest'])
        self.assertEqual(digest(canonical(vectors['mixed-set-plan.json'])),
                         vectors['mixed-set-expected.json']['expected_receipt']['plan_digest'])
        for variant, plan in (('parser2', 'plan-first-use.json'),
                              ('native', 'plan-native-first-use.json'),
                              ('metadata-native', 'metadata-native-plan.json')):
            with self.subTest(preview=variant):
                page = vectors[f'preview-{variant}-page.json']
                review = vectors[f'review-{variant}-ready.json']
                self.assertEqual(digest(canonical(review['content'])), page['content_digest'])
                self.assertEqual(digest(canonical(review)), page['review_digest'])
                self.assertEqual(digest(canonical(vectors[plan])), page['preview_digest'])
        self.assertEqual(digest(canonical(vectors['review-pagination-content.json'])),
                         vectors['review-pagination-expected.json']['one_content_digest'])
        history = vectors['snapshot-history-effects.json']
        self.assertEqual(digest(canonical(history['head_preimage'])), history['head_digest'])
        for stem in ('snapshot-t1', 'snapshot-t2-complete', 'snapshot-t2-empty-complete',
                     'snapshot-t2-partial', 'snapshot-t2-empty-partial',
                     'branch-equal_value_explicit_correction', 'branch-fresh_duplicate_only',
                     'branch-mapping_only_existing_issuer', 'branch-new_equal_meaning_revision',
                     'metadata-native'):
            with self.subTest(stage=stem):
                provenance = vectors[stem + '-minimal.json']['provenance']
                self.assertEqual(digest(vectors[stem + '.csv'].encode()), provenance['raw_sha256'])
                self.assertEqual(digest(canonical(vectors[stem + '-discovery.json'])),
                                 provenance['discovery_sha256'])
        for stem, (raw, discovery) in (
                ('minimal-parser2', ('trade.csv', 'parser2.json')),
                ('minimal-native', ('trade.csv', 'native-discovery.json')),
                ('large-basis-minimal', ('large-basis.csv', 'large-basis-parser2.json'))):
            with self.subTest(stage=stem):
                provenance = vectors[stem + '.json']['provenance']
                self.assertEqual(digest(vectors[raw].encode()), provenance['raw_sha256'])
                self.assertEqual(digest(canonical(vectors[discovery])),
                                 provenance['discovery_sha256'])
        self.assertEqual(digest(vectors['metadata-native.csv'].encode()),
                         vectors['metadata-legacy-parser2.json']['evidence']['raw_sha256'])
        for wrapper in sorted(name for name in vectors if name.startswith('wrapper-')):
            with self.subTest(profile=wrapper):
                profile = vectors[wrapper].copy()
                published = profile.pop('profile_digest')
                self.assertEqual(digest(canonical(profile)), published)
        for plan_name in sorted(name for name in vectors if name.endswith('-plan.json') or
                                name in ('plan-first-use.json', 'plan-native-first-use.json')):
            with self.subTest(plan=plan_name):
                plan = vectors[plan_name]
                decisions = [name for name, body in vectors.items()
                             if isinstance(body, dict) and 'operation_id' in body and 'mappings' in body
                             and name != plan_name]
                if plan.get('decision_digest') is not None:
                    self.assertIn(plan['decision_digest'],
                                  {digest(canonical(vectors[name])) for name in decisions})
                expected_plan_digest = digest(canonical(plan))
                reviews = [body for body in vectors.values()
                           if isinstance(body, dict) and body.get('id') == plan.get('preview_id')
                           and body.get('plan_digest') == expected_plan_digest]
                self.assertTrue(reviews, plan_name)
                for review in reviews:
                    self.assertEqual(review['content_digest'], digest(canonical(review['content'])))
        for page_name in sorted(name for name in vectors if name.endswith('-page.json')):
            with self.subTest(page=page_name):
                page = vectors[page_name]
                if 'review_digest' in page:
                    reviews = [body for body in vectors.values()
                               if isinstance(body, dict) and 'content' in body
                               and digest(canonical(body)) == page['review_digest']]
                    self.assertTrue(reviews)
                    review = reviews[0]
                    self.assertEqual(page['content_digest'], digest(canonical(review['content'])))
                if page.get('preview_digest') is not None:
                    plans = [body for body in vectors.values()
                             if isinstance(body, dict) and 'decision_digest' in body
                             and digest(canonical(body)) == page['preview_digest']]
                    self.assertTrue(plans)
        row = vectors['reordered-record-counterexample.json']
        for body, key in (('material', 'material_sha256'), ('original_record', 'original_typed_sha256'),
                          ('reordered_record', 'reordered_typed_sha256')):
            with self.subTest(body=body):
                self.assertEqual(digest(canonical(row[body])), row[key])

    def test_o4_a07_01_first_use_and_combined_counts(self):
        """O4, A07-01; AC-IMP-007G-01; raw and typed counts, not product execution."""
        vectors = load_vectors()
        literals = matrix()['A07-01']['expected']
        self.assertEqual(expected('A07-01'), literals)
        for branch in ('WS', 'Bull'):
            with self.subTest(branch=branch):
                self.assertEqual(expected('A07-01', branch), literals[branch])
        for branch in ('first_use', 'native_first_use'):
            with self.subTest(branch=branch):
                observed = expected('A07-01', branch)
                published = vectors[literals[branch]]['after_accept']
                for field in ('accounts', 'instruments', 'issuers'):
                    self.assertEqual(observed['foundation_' + field],
                                     published.get('foundation_' + field + '_inserted', 0))
                self.assertEqual(observed['mappings'], published['mappings_inserted'])
                self.assertEqual(observed['source_revisions'], len(published['source_revisions']))
                self.assertEqual(observed['lineage'], published['lineage_inserted'])
                self.assertEqual(observed['activity_heads'], len(published['activity_heads']))
                self.assertEqual(observed['snapshot_heads'], published['snapshot_heads_count'])
                for key in ('accepted_generation', 'mapping_generation'):
                    self.assertEqual(observed[key + '_delta'], int(published[key]))
        mixed = vectors['mixed-set-expected.json']
        self.assertEqual(expected('A07-01', 'mixed'), {
            key: mixed[key] for key in ('inserted_rows', 'accepted_generation_delta',
                                       'mapping_generation_delta')
        })
        self.assertEqual(expected('A07-01', 'four'), {
            'inserted_rows': {
                'accepted_inputs': 4, 'accepted_plans': 1, 'activity_heads': 4,
                'audit': 1, 'authority_links': 0, 'foundation_accounts': 8,
                'foundation_instruments': 12, 'foundation_issuers': 0, 'lineage': 23,
                'mappings': 20, 'outbox': 1, 'receipts': 1, 'snapshot_heads': 4,
                'source_revisions': 23,
            },
            'accepted_generation_delta': 1, 'mapping_generation_delta': 1,
        })

    def test_o4_every_matrix_case_main_expectation(self):
        """O4; AC-IMP-007G-01; every matrix case and its literal expectation.

        A07-13 to A07-36 qualitative literals are transcribed from the same r7
        matrix/oracle (oracle-vs-oracle transcription check), not independently
        derived; product acceptance rows assert product values directly.
        """
        for case_id, case in matrix().items():
            with self.subTest(case=case_id):
                self.assertEqual(expected(case_id), case['expected'], case_id)

    def test_o4_a07_07_scope_oracles(self):
        """O4, A07-07; AC-IMP-007G-01; compare independent state to Amendment 1."""
        for branch, heads in (('V1', ('s2-security', 's2-cash')), ('V2', ('s2-a', 's2-b'))):
            with self.subTest(branch=branch):
                self.assertEqual(expected('A07-07', branch), {
                    'set_1': 'COMMITTED', 'set_2': 'COMMITTED', 'receipts_per_set': (1, 1),
                    'partial_heads': heads, 'complete_base': 's1', 'A_latest': Decimal('7'),
                    'B_current': None, 'B_last_seen': Decimal('5'), 'empty_items': {},
                    'stored_synthetic_zero_rows': 0,
                })
        for branch in ('V3', 'V4', 'V5'):
            with self.subTest(branch=branch):
                self.assertEqual(expected('A07-07', branch), {
                    'set_1': 'COMMITTED', 'set_2': 'CONFLICT', 'set_2_deltas': DELTA_ZERO,
                })

    def test_o4_a07_07_amendment_input_validity(self):
        """O4, A07-07; AC-IMP-007G-01; three-way probe of nine distinct copies."""
        vectors = load_vectors()
        for variant in ('V1', 'V2', 'V3', 'V4', 'V5'):
            for index, row in enumerate(materialize('A07-07', variant)):
                if variant == 'V5' and index == 0:
                    continue  # V5a is V3a.
                with self.subTest(variant=variant, index=index):
                    stem = 'snapshot-t2-partial' if index == 0 else 'snapshot-t2-empty-partial'
                    self._check_snapshot_input(vectors, stem, row)

    def test_o4_a07_06_complete_scope_oracles(self):
        """O4, A07-06; AC-IMP-007G-01; Amendment 3 expectations and input validity."""
        vectors = load_vectors()
        for branch, suffix, populated in (
                ('C1', 'security', True), ('C2', 'cash', False),
                ('C3', 'a', True), ('C4', 'b', False)):
            with self.subTest(branch=branch):
                row, = materialize('A07-06', branch)
                stem = 'snapshot-t2-complete' if populated else 'snapshot-t2-empty-complete'
                self._check_snapshot_input(vectors, stem, row)
                self.assertEqual(expected('A07-06', branch), {
                    'latest': 's2-' + suffix, 'complete_base': 's2-' + suffix,
                    'items': {'A': Decimal('7')} if populated else {},
                    'all_latest': 's1', 'all_items': {'A': Decimal('10'), 'B': Decimal('5')},
                    'stored_synthetic_zero_rows': 0,
                })

    def _check_snapshot_input(self, vectors, stem, row):
        self.assertEqual(row['raw'], vectors[stem + '.csv'].encode())
        self.assertEqual(row['raw_digest'], digest(row['raw']))
        minimal = decode(canonical(row['minimal']), 'Minimal')
        decode_domain_v1(canonical(row['discovery']['domain']))
        projected = _native_projection(row['discovery'], row['context'],
                                       vectors['wrapper-snapshot.json'],
                                       digest(canonical(row['discovery'])))
        for key in ('accounts', 'assets', 'coverage', 'snapshots', 'records'):
            self.assertEqual(projected[key], minimal[key], key)

    def test_imp_133_supplement_replaces_three_values(self):
        """AC-IMP-133-01: the supplement names the three replaced values and recomputes both digests."""
        expected_table = {
            'descriptor-snapshot.json': {
                'plugin_id': {
                    'sealed': 'synthetic.qa',
                    'supplement': 'synthetic.qa.snapshot',
                },
            },
            'wrapper-snapshot.json': {
                'installation_id': {
                    'sealed': 'a77987c5324720176b566fbd763a9eb3f96d1757de755da7ca0ea2f2bcfb47c1',
                    'supplement': 'f6a77e909ae68227118dcd251361d32b6c9cdfbd9a38a8bcc560899a4eeb224a',
                },
                'profile_digest': {
                    'sealed': 'a7c73f09ca2c85304305ac523674fbc2ec87dd96ff2df33157aafaf7bf5c7b92',
                    'supplement': 'd2d50d4f471765f42e07aac040fb2073edeb4d66df435b600ed5c143399a3333',
                },
            },
        }
        self.assertEqual(catalog_identity(), expected_table)
        descriptor, profile = combined_snapshot_vectors()
        sealed = load_vectors()
        sealed_descriptor = sealed['descriptor-snapshot.json']
        sealed_profile = sealed['wrapper-snapshot.json']
        self.assertEqual(set(descriptor), set(sealed_descriptor))
        self.assertEqual(
            {key for key in descriptor if descriptor[key] != sealed_descriptor[key]},
            {'plugin_id'})
        self.assertEqual(sealed_descriptor['plugin_id'], 'synthetic.qa')
        self.assertEqual(descriptor['plugin_id'], 'synthetic.qa.snapshot')
        self.assertEqual(descriptor['provider_id'], 'synthetic.qa')
        self.assertEqual(set(profile), set(sealed_profile))
        self.assertEqual(
            {key for key in profile if profile[key] != sealed_profile[key]},
            {'installation_id', 'profile_digest'})
        self.assertEqual(profile['installation_id'], digest(canonical(descriptor)))
        self.assertEqual(profile['installation_id'],
                         expected_table['wrapper-snapshot.json']['installation_id']['supplement'])
        self.assertEqual(descriptor['plugin_id'],
                         expected_table['descriptor-snapshot.json']['plugin_id']['supplement'])
        body = {key: value for key, value in profile.items() if key != 'profile_digest'}
        self.assertEqual(profile['profile_digest'], digest(canonical(body)))
        self.assertEqual(profile['profile_digest'],
                         expected_table['wrapper-snapshot.json']['profile_digest']['supplement'])
        self.assertEqual(profile['installation_id'],
                         installation_id(decode_contract(Descriptor, descriptor)))
        text = CATALOG_IDENTITY_FILE.read_text(encoding='utf-8')
        for needle in ('../imp-007-r7/README.md', 'Part 1', 'Part 2',
                       'mixed-set-plan.json', 'mixed-set-expected.json'):
            self.assertIn(needle, text)

    def test_imp_133_supplement_tampering_is_refused(self):
        """AC-IMP-133-01: malformed or altered supplement text raises ValueError."""
        original = catalog_identity()

        def copy():
            return json.loads(json.dumps(original))

        def rendered(table):
            return '```json\n' + json.dumps(table, indent=2) + '\n```\n'

        def flip(value):
            return value[:-1] + ('0' if value[-1] != '0' else '1')

        cases = {}
        table = copy()
        table['descriptor-snapshot.json']['plugin_id']['sealed'] = 'synthetic.other'
        cases['wrong sealed value'] = rendered(table)
        table = copy()
        table['descriptor-snapshot.json']['plugin_id']['supplement'] = 'synthetic.qa.other'
        cases['changed plugin_id supplement'] = rendered(table)
        table = copy()
        entry = table['wrapper-snapshot.json']['installation_id']
        entry['supplement'] = flip(entry['supplement'])
        cases['changed installation_id digit'] = rendered(table)
        table = copy()
        entry = table['wrapper-snapshot.json']['profile_digest']
        entry['supplement'] = flip(entry['supplement'])
        cases['changed profile_digest digit'] = rendered(table)
        table = copy()
        entry = table['wrapper-snapshot.json']['installation_id']
        entry['sealed'] = flip(entry['sealed'])
        cases['changed sealed installation_id digit'] = rendered(table)
        table = copy()
        table['wrapper-snapshot.json']['image_digest'] = {'sealed': 'a', 'supplement': 'b'}
        cases['extra field'] = rendered(table)
        table = copy()
        del table['wrapper-snapshot.json']
        cases['missing vector'] = rendered(table)
        cases['second json block'] = CATALOG_IDENTITY_FILE.read_text(encoding='utf-8') + '\n```json\n{}\n```\n'
        duplicate = json.dumps(original).replace(
            '"plugin_id": {"sealed": "synthetic.qa"',
            '"plugin_id": {"sealed": "synthetic.qa", "sealed": "synthetic.qa"', 1)
        self.assertNotEqual(json.dumps(original), duplicate)
        cases['duplicate json key'] = '```json\n' + duplicate + '\n```\n'
        for name, text in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(ValueError):
                    combined_snapshot_vectors(text)

    def test_imp_133_catalog_keeps_one_active_installation(self):
        """AC-IMP-133-06: catalog v1 refuses two ACTIVE installations of one plugin and capability."""
        vectors = load_vectors()
        parser_descriptor = decode_contract(Descriptor, vectors['descriptor-parser2.json'])
        snapshot_descriptor = decode_contract(Descriptor, vectors['descriptor-snapshot.json'])
        supplement_descriptor, _ = combined_snapshot_vectors()
        supplement_snapshot = decode_contract(Descriptor, supplement_descriptor)

        def catalog(entries):
            definitions = {}
            for descriptor, _ in entries:
                definitions.setdefault(descriptor.plugin_id, Definition(
                    descriptor.plugin_id, descriptor.provider_id,
                    'Synthetic', 'Synthetic test', None))
            ordered = sorted(entries, key=lambda item: installation_id(item[0]))
            return CatalogSnapshot(
                1, '1',
                tuple(definitions[name] for name in sorted(definitions)),
                tuple(descriptor for descriptor, _ in ordered),
                tuple(Availability(installation_id(descriptor), status, '1')
                      for descriptor, status in ordered))

        conflicting = catalog(((parser_descriptor, 'ACTIVE'),
                               (snapshot_descriptor, 'ACTIVE')))
        with self.assertRaises(ContractError) as caught:
            validate_catalog(conflicting)
        self.assertEqual('source_context_invalid', caught.exception.code)
        retired = catalog(((parser_descriptor, 'ACTIVE'),
                           (snapshot_descriptor, 'RETIRED')))
        self.assertIs(validate_catalog(retired), retired)
        supplemented = catalog(((parser_descriptor, 'ACTIVE'),
                                (supplement_snapshot, 'ACTIVE')))
        self.assertIs(validate_catalog(supplemented), supplemented)
        self.assertEqual(supplement_snapshot.provider_id, 'synthetic.qa')
        self.assertEqual(supplement_snapshot.plugin_id, 'synthetic.qa.snapshot')
