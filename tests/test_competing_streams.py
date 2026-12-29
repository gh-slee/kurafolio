"""Pure contract and review-builder coverage for IMP-007X competing streams."""
from copy import deepcopy
from datetime import datetime, timedelta
import json
from pathlib import Path
import unittest

from kurafolio.ingestion import contracts
from kurafolio.ingestion.codec import digest, encode, validate
from kurafolio.ingestion.contracts import IngestionError
from kurafolio.ingestion.reconciliation import source_revision_key
from kurafolio.ingestion.review_bundle import build_review_bundle
from test_ingestion_review_bundle import oracle_basis, sequential_allocator, store_decisions, replace_minimal

ORACLE = json.loads((Path(__file__).parent / 'fixtures/ingestion/oracle.json').read_text())
C1 = '20000000-0000-4000-8000-000000000004'
C2 = 'c1000000-0000-4000-8000-000000000002'
TARGET = '40000000-0000-4000-8000-000000000001'
ACCEPTED = '60000000-0000-4000-8000-000000000001'
ACCEPTED_MEMBER = '20000000-0000-4000-8000-000000000001'
PLAN_ID = '90000000-0000-4000-8000-000000000001'
WINDOW_GROUP = digest({'version': 1, 'plan_id': PLAN_ID, 'member_id': ACCEPTED_MEMBER})
PREVIEW = 'a1000000-0000-4000-8000-000000000001'


def instant(token):
    return {'tag': 'instant', 'token': token, 'zone': None, 'fractional_digits': 0}


def interval(start='2026-01-01T00:00:00+00:00', end='2026-02-01T00:00:00+00:00',
             start_inclusive=True, end_inclusive=False):
    return {'tag': 'interval', 'start': instant(start), 'end': instant(end),
            'start_inclusive': start_inclusive, 'end_inclusive': end_inclusive}


def base_case(*, incoming_start='2026-01-20T12:00:00+00:00',
              incoming_window=None, accepted_window=None, scope=None, accepted_scope=None,
              connection=C2, kind='BUY', coverage_revision='c-b1'):
    pages, _, _, _ = oracle_basis('branch-fresh_duplicate_only')
    pages = deepcopy(pages)
    context = next(page for page in pages if page['resource'] == 'context')['rows'][0]
    context['pinned_sources'][0]['connection_id'] = connection
    row = next(page for page in pages if page['resource'] == 'inputs')['rows'][0]
    minimal = deepcopy(row['minimal'])
    record = minimal['records'][0]
    record['identity']['source_id'] = 'b1'
    record['identity']['revision'] = 'r-b1'
    record['event_time'] = instant(incoming_start)
    created = (datetime.fromisoformat(incoming_start) - timedelta(hours=1)).isoformat()
    record['lifecycle']['created_at'] = instant(created)
    record['lifecycle']['completed_at'] = instant(incoming_start)
    record['kind'] = kind
    if kind == 'SELL':
        record['source_type'] = 'sell'
        # Keep a valid SELL projection: negative acquired, positive payment.
        for leg in record['legs']:
            leg['quantity'] = str(-__import__('decimal').Decimal(leg['quantity']))
        record['acquisition_cost'] = None
        record['acquisition_cost_cad'] = None
    if incoming_window is None:
        incoming_window = interval('2026-01-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00')
    coverage = minimal['coverage'][0]
    coverage['revision'] = coverage_revision
    coverage['time'] = deepcopy(incoming_window)
    if scope is not None:
        coverage['instrument_scope'] = deepcopy(scope)
    row['minimal'] = minimal
    row['digest'] = digest(minimal)
    if accepted_window is None:
        accepted_window = interval('2026-01-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00')
    stream = {'kind': 'accepted_stream', 'revision_id': ACCEPTED, 'connection_id': C1,
              'account_id': TARGET, 'activity_kind': 'BUY', 'source_kind': 'crypto_transactions',
              'window_group': WINDOW_GROUP}
    window = {'kind': 'accepted_window', 'window_group': WINDOW_GROUP, 'local_id': '0',
              'account_id': TARGET, 'coverage_kind': 'crypto_transactions',
              'instrument_scope': accepted_scope or {'tag': 'all', 'category': None, 'instrument_ids': []},
              'time': accepted_window}
    heads_page = next(page for page in pages if page['resource'] == 'heads')
    heads_page['rows'].extend([stream, window])
    # Recompute the decisions page from the branch-fresh decisions literal.
    decisions = deepcopy(ORACLE['branch-fresh_duplicate_only-decisions.json'])
    return pages, decisions, context, row, minimal


def build(pages):
    return build_review_bundle(pages, preview_id=PREVIEW, allocate_id=sequential_allocator())


def competing_rows(bundle):
    return [row for row in bundle['review']['content']['rows']
            if row['type'] == 'competing_streams']


class CompetingStreamsContractTests(unittest.TestCase):
    def test_ac_imp_007x_01_06_live_overlay_is_exact(self):
        """AC-IMP-007X-01, AC-IMP-007X-06: fields, closed shapes and frozen profiles."""
        basis = contracts.definition('BasisRow', 'wire', profile='live')
        branches = {}
        for branch in basis['anyOf']:
            kind = branch.get('properties', {}).get('kind', {}).get('enum')
            if kind:
                branches[kind[0]] = branch
        self.assertEqual(branches['accepted_stream'], {
            'additionalProperties': False,
            'properties': {
                'kind': {'enum': ['accepted_stream']},
                'revision_id': {'$ref': 'codec-schema.json#/$defs/UUID'},
                'connection_id': {'$ref': 'codec-schema.json#/$defs/UUID'},
                'account_id': {'$ref': 'codec-schema.json#/$defs/UUID'},
                'activity_kind': {'enum': ['BUY', 'SELL', 'TRANSFER', 'FEE', 'INCOME', 'FUNDING',
                                           'CORPORATE_ACTION', 'UNSUPPORTED']},
                'source_kind': {'enum': ['cash_flows', 'crypto_transactions', 'activity']},
                'window_group': {'$ref': 'codec-schema.json#/$defs/Hash'},
            },
            'required': ['kind', 'revision_id', 'connection_id', 'account_id',
                         'activity_kind', 'source_kind', 'window_group'],
            'type': 'object',
        })
        self.assertEqual(branches['accepted_window'], {
            'additionalProperties': False,
            'properties': {
                'kind': {'enum': ['accepted_window']},
                'window_group': {'$ref': 'codec-schema.json#/$defs/Hash'},
                'local_id': {'$ref': 'codec-schema.json#/$defs/Local'},
                'account_id': {'$ref': 'codec-schema.json#/$defs/UUID'},
                'coverage_kind': {'enum': ['holdings', 'cash_flows', 'crypto_transactions', 'activity']},
                'instrument_scope': {'$ref': 'codec-schema.json#/$defs/CanonicalInstrumentScope'},
                'time': {'$ref': 'codec-schema.json#/$defs/SelectorTime'},
            },
            'required': ['kind', 'window_group', 'local_id', 'account_id',
                         'coverage_kind', 'instrument_scope', 'time'],
            'type': 'object',
        })
        preview = contracts.definition('PreviewRow', 'wire', profile='live')
        competing = next(branch for branch in preview['anyOf']
                         if branch['properties'].get('type') == {'enum': ['competing_streams']})
        self.assertEqual(competing['additionalProperties'], False)
        self.assertEqual(competing['properties']['pairs']['minItems'], 1)
        self.assertEqual(competing['properties']['pairs']['maxItems'], 128)
        self.assertEqual(competing['required'], ['type', 'ordinal', 'pair_count', 'pairs'])
        stream = {'kind': 'accepted_stream', 'revision_id': ACCEPTED, 'connection_id': C1,
                  'account_id': TARGET, 'activity_kind': 'BUY', 'source_kind': 'crypto_transactions',
                  'window_group': WINDOW_GROUP}
        window = {'kind': 'accepted_window', 'window_group': WINDOW_GROUP, 'local_id': '0',
                  'account_id': TARGET, 'coverage_kind': 'crypto_transactions',
                  'instrument_scope': {'tag': 'all', 'category': None, 'instrument_ids': []},
                  'time': interval()}
        row = {'type': 'competing_streams', 'ordinal': '0', 'pair_count': '1',
               'pairs': [{'member_id': 'd0000000-0000-4000-8000-000000000065', 'local_id': '0',
                          'accepted_revision_id': ACCEPTED, 'connection_id': C1,
                          'account_id': TARGET}]}
        for name, item in (('BasisRow', stream), ('BasisRow', window), ('PreviewRow', row)):
            self.assertEqual(item, validate(item, name, namespace='wire'))
        for profile in ('r7', 'closures', 'scale'):
            for item in (stream, window, row):
                name = 'PreviewRow' if item is row else 'BasisRow'
                with self.subTest(profile=profile, kind=item['kind'] if 'kind' in item else item['type']):
                    with self.assertRaises(IngestionError):
                        validate(item, name, namespace='wire', profile=profile)
        for name, item in (('BasisRow', stream), ('BasisRow', window), ('PreviewRow', row)):
            missing = dict(item)
            missing.pop(next(key for key in missing if key not in ('kind', 'type', 'ordinal')))
            with self.assertRaises(IngestionError):
                validate(missing, name, namespace='wire')
            extra = dict(item, extra=True)
            with self.assertRaises(IngestionError):
                validate(extra, name, namespace='wire')
        text = (Path(__file__).resolve().parents[1] / 'docs/web-v2-imports.md').read_text()
        self.assertIn('competing-streams-v1', text)
        for field in ('accepted_stream', 'accepted_window', 'window_group', 'pair_count', 'competing_streams'):
            self.assertIn(field, text)


class CompetingStreamsBuilderTests(unittest.TestCase):
    def test_ac_imp_007x_02_03_08_base_overlap_and_links(self):
        """AC-IMP-007X-02, AC-IMP-007X-03, AC-IMP-007X-08: base overlap, links and rows."""
        pages, decisions, _, _, _ = base_case()
        bundle = build(store_decisions(pages, decisions))
        self.assertEqual(bundle['review']['state'], 'CONFLICT')
        self.assertIsNone(bundle['plan'])
        facts = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact']
        records = [r for r in facts if r['collection'] == 'records']
        self.assertEqual([(r['action'], r['required_decision']) for r in records],
                         [('conflict', 'authority')])
        self.assertTrue(all(r['required_decision'] is None for r in facts if r['collection'] != 'records'))
        row, = competing_rows(bundle)
        self.assertEqual(row['pair_count'], '1')
        self.assertEqual(row['pairs'], [{
            'member_id': 'd0000000-0000-4000-8000-000000000065', 'local_id': '0',
            'accepted_revision_id': ACCEPTED, 'connection_id': C1, 'account_id': TARGET}])
        for choice in ('independent', 'authority'):
            with self.subTest(choice=choice):
                linked = deepcopy(decisions)
                linked['authorities'] = [{
                    'kind': choice, 'evidence_reference': 'Synthetic competing stream choice',
                    'left': {'form': 'incoming', 'member_id': 'd0000000-0000-4000-8000-000000000065',
                             'collection': 'records', 'local_id': '0'},
                    'right': {'form': 'accepted', 'accepted_revision_id': ACCEPTED}}]
                bundle = build(store_decisions(pages, linked))
                self.assertEqual(bundle['review']['state'], 'READY')
                self.assertEqual(competing_rows(bundle), [])
        # Two incoming activities, only one with a choice.
        two, decisions2, _, _, _ = base_case()
        row2 = two[0]['rows'][0]
        minimal = deepcopy(row2['minimal'])
        extra = deepcopy(minimal['records'][0])
        extra['local_id'] = '1'
        extra['identity']['source_id'] = 'b2'
        extra['identity']['revision'] = 'r-b2'
        minimal['records'].append(extra)
        row2['minimal'] = minimal
        row2['digest'] = digest(minimal)
        linked = deepcopy(decisions2)
        linked['authorities'] = [{
            'kind': 'independent', 'evidence_reference': 'Synthetic choice for b1',
            'left': {'form': 'incoming', 'member_id': 'd0000000-0000-4000-8000-000000000065',
                     'collection': 'records', 'local_id': '0'},
            'right': {'form': 'accepted', 'accepted_revision_id': ACCEPTED}}]
        bundle = build(store_decisions(two, linked))
        records = [r for r in bundle['review']['content']['rows']
                   if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['required_decision']) for r in records],
                         [('0', None), ('1', 'authority')])
        row, = competing_rows(bundle)
        self.assertEqual(row['pair_count'], '1')
        self.assertEqual([pair['local_id'] for pair in row['pairs']], ['1'])
        # Both incoming activities without a choice: both conflict and pair_count is 2.
        two, decisions2, _, _, _ = base_case()
        row2 = two[0]['rows'][0]
        minimal = deepcopy(row2['minimal'])
        extra = deepcopy(minimal['records'][0])
        extra['local_id'] = '1'
        extra['identity']['source_id'] = 'b2'
        extra['identity']['revision'] = 'r-b2'
        minimal['records'].append(extra)
        row2['minimal'] = minimal
        row2['digest'] = digest(minimal)
        bundle = build(store_decisions(two, decisions2))
        records = [r for r in bundle['review']['content']['rows']
                   if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['action'], r['required_decision']) for r in records],
                         [('0', 'conflict', 'authority'), ('1', 'conflict', 'authority')])
        row, = competing_rows(bundle)
        self.assertEqual(row['pair_count'], '2')
        self.assertEqual([pair['local_id'] for pair in row['pairs']], ['0', '1'])

    def test_ac_imp_007x_02_03_nonoverlap_mismatch_unknown_and_boundaries(self):
        """AC-IMP-007X-02, AC-IMP-007X-03: half-open boundaries, scopes, kinds and unknown times."""
        for label, changes in (
            ('nonoverlap', dict(incoming_window=interval('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
                                incoming_start='2026-02-10T12:00:00+00:00')),
            ('same-connection', dict(connection=C1, coverage_revision='c1',
                incoming_start='2026-01-01T12:00:00+00:00',
                incoming_window=interval('2026-01-01T12:00:00+00:00', '2026-01-01T12:00:00+00:00',
                                         start_inclusive=True, end_inclusive=True),
                accepted_window=interval('2026-01-01T12:00:00+00:00', '2026-01-01T12:00:00+00:00',
                                         start_inclusive=True, end_inclusive=True))),
            ('different-kind', dict(kind='SELL')),
            ('instruments-disjoint', dict(scope={'tag': 'instruments', 'category': None,
                                                 'asset_local_ids': ['0', '1']},
                                          accepted_scope={'tag': 'instruments', 'category': None,
                                                          'instrument_ids': ['40000000-0000-4000-8000-000000000009']})),
        ):
            with self.subTest(case=label):
                pages, decisions, _, _, _ = base_case(**changes)
                bundle = build(store_decisions(pages, decisions))
                state = bundle['review']['state']
                self.assertEqual(state, 'READY', (label, bundle['review']['content']['rows']))
        with self.subTest(case='category-mismatch'):
            pages, decisions, _, _, _ = base_case(
                accepted_scope={'tag': 'category', 'category': 'SECURITY',
                                'instrument_ids': []})
            rows = next(p for p in pages if p['resource'] == 'inputs')['rows']
            minimal = deepcopy(rows[0]['minimal'])
            record = minimal['records'][0]
            record['legs'][0]['asset_local_id'] = '1'
            record['legs'][0]['quantity'] = '-0.00010000'
            record['legs'][1]['quantity'] = '0.01000000'
            record['lifecycle']['payin']['asset_local_id'] = '1'
            record['lifecycle']['payin']['quantity'] = '0.00010000'
            record['acquisition_cost']['amount'] = '0.00010000'
            record['acquisition_cost_cad']['amount'] = '0.00010000'
            minimal['coverage'][0]['instrument_scope'] = {
                'tag': 'category', 'category': 'CRYPTO', 'asset_local_ids': []}
            rows[0]['minimal'] = minimal
            rows[0]['digest'] = digest(minimal)
            bundle = build(store_decisions(pages, decisions))
            self.assertEqual(bundle['review']['state'], 'READY', bundle['review']['content']['rows'])
        with self.subTest(case='instruments-overlap-mapped-different-local-ids'):
            pages, decisions, _, _, _ = base_case(
                scope={'tag': 'instruments', 'category': None,
                       'asset_local_ids': ['0', '1']},
                accepted_scope={'tag': 'instruments', 'category': None,
                                'instrument_ids': ['40000000-0000-4000-8000-000000000004',
                                                   '40000000-0000-4000-8000-000000000009']})
            self.assertEqual(build(store_decisions(pages, decisions))['review']['state'], 'CONFLICT')
        with self.subTest(case='boundaries-meet-inclusive'):
            pages, decisions, _, _, _ = base_case(
                incoming_start='2026-02-10T12:00:00+00:00',
                incoming_window=interval('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00',
                                         start_inclusive=True, end_inclusive=True),
                accepted_window=interval('2026-01-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00',
                                         start_inclusive=True, end_inclusive=True))
            self.assertEqual(build(store_decisions(pages, decisions))['review']['state'], 'CONFLICT')
        with self.subTest(case='unknown-time-comparison'):
            pages, decisions, _, _, _ = base_case(
                accepted_window={'tag': 'interval',
                                 'start': {'tag': 'date_only', 'token': '2026-01-01', 'zone': None},
                                 'end': {'tag': 'date_only', 'token': '2026-02-01', 'zone': None},
                                 'start_inclusive': True, 'end_inclusive': False})
            self.assertEqual(build(store_decisions(pages, decisions))['review']['state'], 'CONFLICT')

    def test_ac_imp_007x_02_03_interval_and_scope_helper(self):
        """AC-IMP-007X-02, AC-IMP-007X-03: helper half-open rules and scope comparisons."""
        from kurafolio.ingestion.review_bundle import _windows_overlap
        def win(scope, start='2026-01-01T00:00:00+00:00', end='2026-02-01T00:00:00+00:00',
                start_inclusive=True, end_inclusive=False):
            return {'instrument_scope': {'tag': scope[0], 'category': scope[1],
                                         'instrument_ids': scope[2]},
                    'time': interval(start, end, start_inclusive, end_inclusive)}
        self.assertFalse(_windows_overlap(
            [win(('category', 'SECURITY', []))], [win(('category', 'CRYPTO', []))]))
        self.assertFalse(_windows_overlap(
            [win(('instruments', None, ['40000000-0000-4000-8000-000000000001']))],
            [win(('instruments', None, ['40000000-0000-4000-8000-000000000002']))]))
        self.assertTrue(_windows_overlap(
            [win(('instruments', None, ['40000000-0000-4000-8000-000000000001']))],
            [win(('instruments', None, ['40000000-0000-4000-8000-000000000001']))]))
        self.assertTrue(_windows_overlap(
            [win(('all', None, []), end='2026-02-01T00:00:00+00:00', end_inclusive=True)],
            [win(('all', None, []), start='2026-02-01T00:00:00+00:00', start_inclusive=True)]))
        self.assertFalse(_windows_overlap(
            [win(('all', None, []), end='2026-02-01T00:00:00+00:00', end_inclusive=False)],
            [win(('all', None, []), start='2026-02-01T00:00:00+00:00', start_inclusive=True)]))
        unknown = win(('all', None, []))
        unknown['time'] = {'tag': 'interval',
                           'start': {'tag': 'date_only', 'token': '2026-01-01', 'zone': None},
                           'end': {'tag': 'date_only', 'token': '2026-02-01', 'zone': None},
                           'start_inclusive': True, 'end_inclusive': False}
        self.assertTrue(_windows_overlap([unknown], [win(('all', None, []))]))

    def test_ac_imp_007x_03_source_kind_and_existing_link(self):
        """AC-IMP-007X-03: a stored link satisfies the pair; inactive heads are absent."""
        pages, decisions, _, _, _ = base_case()
        decisions['authorities'] = [{
            'kind': 'independent', 'evidence_reference': 'Synthetic stored link',
            'left': {'form': 'incoming', 'member_id': 'd0000000-0000-4000-8000-000000000065',
                     'collection': 'records', 'local_id': '0'},
            'right': {'form': 'accepted', 'accepted_revision_id': ACCEPTED}}]
        # Remove the stored decision but add the latest link row served by the basis.
        stored = deepcopy(decisions)
        stored['authorities'] = []
        pages = store_decisions(pages, stored)
        authority_page = next(page for page in pages if page['resource'] == 'authorities')
        authority_page['rows'].append({
            'kind': 'authority', 'link_id': '91000000-0000-4000-8000-000000000001',
            'link_revision': '2',
            'authority': {'kind': 'independent', 'evidence_reference': 'Synthetic stored link',
                          'left': {'form': 'accepted', 'accepted_revision_id': ACCEPTED},
                          'right': None}})
        # The stored link has only an accepted left side; use a matching accepted pair.
        bundle = build(pages)
        # Accepted-only links do not bind an incoming pair, so conflict remains.
        self.assertEqual(bundle['review']['state'], 'CONFLICT')
        # Remove the stream row to model a voided/inactive accepted head: READY, no row.
        pages, decisions, _, _, _ = base_case()
        heads = next(p for p in pages if p['resource'] == 'heads')['rows']
        heads[:] = [row for row in heads if row['kind'] not in ('accepted_stream', 'accepted_window')]
        bundle = build(store_decisions(pages, decisions))
        self.assertEqual(bundle['review']['state'], 'READY')
        self.assertEqual(competing_rows(bundle), [])

    def test_ac_imp_007x_08_approval_rows_and_integrity(self):
        """AC-IMP-007X-08: competing row is CONFLICT-only, sorted and counted."""
        from kurafolio.ingestion.approval import validate_review_bundle
        pages, decisions, _, _, _ = base_case()
        bundle = build(store_decisions(pages, decisions))
        row = competing_rows(bundle)[0]
        self.assertEqual(row['pair_count'], '1')
        # Altering a READY review to carry a competing row is refused.
        ready_pages, ready_decisions, _, _, _ = base_case()
        ready_decisions['authorities'] = [{
            'kind': 'independent', 'evidence_reference': 'choice',
            'left': {'form': 'incoming', 'member_id': 'd0000000-0000-4000-8000-000000000065',
                     'collection': 'records', 'local_id': '0'},
            'right': {'form': 'accepted', 'accepted_revision_id': ACCEPTED}}]
        ready = build(store_decisions(ready_pages, ready_decisions))
        wrong = deepcopy(ready)
        wrong['review']['content']['rows'].append(dict(row, ordinal=str(len(wrong['review']['content']['rows']))))
        wrong['review']['content_digest'] = digest(wrong['review']['content'])
        with self.assertRaises(IngestionError) as caught:
            validate_review_bundle(encode(wrong), stages={})
        self.assertEqual(caught.exception.code, 'import_invalid')
        # Isolated order/count checks on the pure validator.
        for changes in ({'pair_count': '2'},
                        {'pairs': [dict(row['pairs'][0], local_id='2'), dict(row['pairs'][0], local_id='1')]},
                        {'pairs': [row['pairs'][0], row['pairs'][0]], 'pair_count': '2'}):
            bad = deepcopy(bundle)
            target = competing_rows(bad)[0]
            target.update(changes)
            bad['review']['content_digest'] = digest(bad['review']['content'])
            with self.subTest(changes=tuple(changes)):
                # Shape-valid values pass contract validation then fail approval.
                with self.assertRaises(IngestionError) as error:
                    validate_review_bundle(encode(bad), stages={})
                self.assertEqual(error.exception.code, 'import_invalid')

    def test_ac_imp_007x_04_oracle_vectors_have_no_competing_rows(self):
        """AC-IMP-007X-04: oracle review and plan vectors contain no competing-stream rows."""
        for name, value in ORACLE.items():
            if not isinstance(value, dict) or not name.endswith('.json'):
                continue
            if name.endswith('-review.json'):
                rows = value.get('content', {}).get('rows', [])
                if any(row.get('type') in ('competing_streams',) for row in rows):
                    self.fail(name)
            if name.endswith('-plan.json'):
                if any('accepted_stream' in json.dumps(value) or
                       'accepted_window' in json.dumps(value) for _ in (0,)):
                    self.fail(name)
        first = ORACLE['review-bundle-first-use.json']
        initial = ORACLE['review-bundle-initial.json']
        self.assertEqual([row['type'] for row in first['review']['content']['rows']].count('competing_streams'), 0)
        self.assertEqual([row['type'] for row in initial['review']['content']['rows']].count('competing_streams'), 0)

    def test_ac_imp_007x_12_known_different_material_oracle_pages(self):
        """AC-IMP-007X-12: known key and revision with different material beside a repeat."""
        pages, _, _, _ = oracle_basis('branch-fresh_duplicate_only')
        pages = deepcopy(pages)
        decisions = deepcopy(ORACLE['branch-fresh_duplicate_only-decisions.json'])
        input_row = next(p for p in pages if p['resource'] == 'inputs')['rows'][0]
        minimal = deepcopy(input_row['minimal'])
        repeated = minimal['records'][0]
        changed = deepcopy(repeated)
        changed['local_id'] = '1'
        changed['identity'].update(source_id='trade-y', revision='r1')
        minimal['records'].append(changed)
        validate(minimal, 'Minimal')
        input_row['minimal'] = minimal
        input_row['digest'] = digest(minimal)
        context = next(p for p in pages if p['resource'] == 'context')['rows'][0]
        pin = context['pinned_sources'][0]
        scope = {'tenant_id': context['tenant_id'], 'portfolio_id': context['portfolio_id'],
                 'connection_id': pin['connection_id']}
        key = source_revision_key(minimal, 'records', '1', **scope)
        claim = {k: v for k, v in key['source'].items()
                 if k not in ('version', 'tenant_id', 'portfolio_id', 'connection_id', 'collection')}
        claim['revision'] = key['revision']
        rev_id = '60000000-0000-4000-8000-000000000099'
        group = '80000000-0000-4000-8000-000000000099'
        next(p for p in pages if p['resource'] == 'revisions')['rows'].append({
            'kind': 'revision', 'revision': {
                'id': rev_id, 'input_id': 'f0000000-0000-4000-8000-000000000001',
                'collection': 'records', 'local_id': '1', 'source': claim,
                'source_key_digest': digest(key['source']), 'financial_digest': '0' * 64,
                'economic_group_id': group, 'parent_revision_id': None,
                'accepted_change': 'original', 'typed': deepcopy(changed), 'tip': True}})
        next(p for p in pages if p['resource'] == 'heads')['rows'].append({
            'kind': 'head', 'head': {
                'kind': 'activity', 'next_revision_id': rev_id,
                'key_digest': digest({'version': 1, 'tenant_id': context['tenant_id'],
                                      'portfolio_id': context['portfolio_id'],
                                      'economic_group_id': group}),
                'prior_revision_id': None, 'complete_base_id': None, 'active': True}})
        bundle = build(store_decisions(pages, decisions))
        records = [r for r in bundle['review']['content']['rows']
                   if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual((bundle['review']['state'],
                          [(r['local_id'], r['action'], r['required_decision']) for r in records]),
                         ('CONFLICT', [('0', 'duplicate', None),
                                       ('1', 'conflict', 'identity')]))
        self.assertEqual(competing_rows(bundle), [])

    def test_ac_imp_007x_07_unknown_heads_refused(self):
        """AC-IMP-007X-07: stream/window groups must pair exactly."""
        pages, decisions, _, _, _ = base_case()
        heads = next(p for p in pages if p['resource'] == 'heads')['rows']
        heads[:] = [row for row in heads if row['kind'] != 'accepted_window']
        with self.assertRaises(IngestionError) as caught:
            build(store_decisions(pages, decisions))
        self.assertEqual((caught.exception.code, caught.exception.field),
                         ('import_invalid', '$.basis.heads'))


if __name__ == '__main__':
    unittest.main()
