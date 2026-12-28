"""Independent literal bases and acceptance checks for the pure review builder."""
from copy import deepcopy
import json
from pathlib import Path
import unittest

from kurafolio.ingestion.codec import digest, encode, validate
from kurafolio.ingestion.mapping import MappingIndex
from kurafolio.ingestion.reconciliation import financial_projection, source_revision_key

ORACLE = json.loads((Path(__file__).parent / 'fixtures/ingestion/oracle.json').read_text())
RESOURCES = ('inputs', 'entities', 'mappings', 'revisions', 'heads', 'authorities', 'decisions', 'context')
CASES = {
    'first-use': ('plan-first-use.json', 'review-parser2-ready.json', 'decisions-first-use.json', None),
    'native-first-use': ('plan-native-first-use.json', 'review-native-ready.json', 'decisions-native-first-use.json', None),
    'metadata-native': ('metadata-native-plan.json', 'review-metadata-native-ready.json', 'metadata-native-decisions.json', None),
    'mixed-set': ('mixed-set-plan.json', 'mixed-set-review.json', 'mixed-set-decisions.json', None),
    'snapshot-seed-t2': ('snapshot-seed-t2-plan.json', 'snapshot-seed-t2-review.json', 'snapshot-seed-t2-decisions.json', None),
    'snapshot-historical-t1': ('snapshot-historical-t1-plan.json', 'snapshot-historical-t1-review.json', 'snapshot-historical-t1-decisions.json', 'snapshot-seed-t2-plan.json'),
    **{c: (c + '-plan.json', c + '-review.json', c + '-decisions.json', 'plan-native-first-use.json' if c.endswith('existing_issuer') else 'plan-first-use.json') for c in (
        'branch-fresh_duplicate_only', 'branch-new_equal_meaning_revision',
        'branch-equal_value_explicit_correction', 'branch-mapping_only_existing_issuer')},
    'authority-only': ('authority-only-plan.json', 'authority-only-review.json', 'authority-only-decisions.json', 'plan-first-use.json'),
}
INITIALS = {'first-use': 'review-parser2-initial.json', 'native-first-use': 'review-native-initial.json',
            'metadata-native': 'review-metadata-native-initial.json'}


def _minimal(input_):
    return next(v for v in ORACLE.values() if isinstance(v, dict) and 'provenance' in v
                and 'accounts' in v and digest(v) == input_['stage_digest'])


def _bodies(value):
    if isinstance(value, dict):
        if isinstance(value.get('id'), dict) and 'value' in value['id']:
            yield value
        for v in value.values():
            yield from _bodies(v)
    elif isinstance(value, list):
        for v in value:
            yield from _bodies(v)


def oracle_basis(case, *, page_size=50, order=None, initial=False):
    """Build trusted pages from literals, without importing the implementation."""
    plan_name, review_name, decisions_name, baseline_name = CASES[case]
    plan = deepcopy(ORACLE[plan_name])
    review = deepcopy(ORACLE[INITIALS[case] if initial else review_name])
    rows = {r: [] for r in RESOURCES}
    for input_ in plan['inputs']:
        rows['inputs'].append({'kind': 'input', 'id': input_['member_id'],
                              'digest': input_['stage_digest'], 'minimal': deepcopy(_minimal(input_))})
    rows['context'] = [{'kind': 'prepare_context', **{k: deepcopy(plan[k]) for k in (
        'tenant_id', 'portfolio_id', 'set_id', 'realm_digest', 'incarnation', 'restore_epoch', 'pinned_sources')},
        'set_expires_at': plan['expires_at']}]
    if not initial:
        decisions = deepcopy(ORACLE[decisions_name])
        rows['decisions'] = [{'kind': 'decisions_header', 'decision_revision': str(int(plan['expected_set_revision']) - 1),
            'digest': digest(decisions), **{k: decisions[k] for k in ('version', 'operation_id', 'expected_set_revision')},
            'counts': {k: len(decisions[k]) for k in ('authorities', 'mappings', 'new_entities', 'parents')}}]
        rows['decisions'] += [{'kind': 'decision_item', 'collection': k, 'ordinal': i, 'value': v}
                             for k in ('authorities', 'mappings', 'new_entities', 'parents')
                             for i, v in enumerate(decisions[k])]
        bodies = list(_bodies(ORACLE))
        for m in decisions['mappings']:
            if m['target']['mode'] == 'existing':
                body = next(b for b in bodies if b['id']['value'] == m['target']['id'] and digest(b) == m['target']['version'])
                rows['entities'].append({'kind': 'entity', 'candidate': {**m, 'body': deepcopy(body)}})
    if baseline_name and not initial:
        baseline = ORACLE[baseline_name]
        for input_ in baseline['inputs']:
            minimal = _minimal(input_)
            member = input_['member_id']
            scope = {k: baseline[k] for k in ('tenant_id', 'portfolio_id')}
            scope['connection_id'] = next(p['connection_id'] for p in baseline['pinned_sources'] if p['member_id'] == member)
            index = MappingIndex(baseline['mappings'], member)
            for fact in baseline['facts']:
                collection, local = fact['collection'], fact['local_id']
                typed = minimal['membership'] if collection == 'membership' else minimal[collection][int(local)]
                key = source_revision_key(minimal, collection, local, **scope)
                assert digest(financial_projection(minimal, collection, local, index, scope=scope)) == fact['financial_digest']
                for vector in ORACLE['key-preimages.json']['vectors']:
                    if vector['preimage'] == key['source']:
                        assert vector['sha256'] == digest(key['source'])
                claim = {k: v for k, v in key['source'].items() if k not in ('version', 'tenant_id', 'portfolio_id', 'connection_id', 'collection')}
                claim['revision'] = key['revision']
                rows['revisions'].append({'kind': 'revision', 'revision': {
                    'id': fact['accepted_revision_id'], 'input_id': 'f0000000-0000-4000-8000-000000000001',
                    'collection': collection, 'local_id': local, 'source': claim, 'source_key_digest': digest(key['source']),
                    'financial_digest': fact['financial_digest'], 'economic_group_id': fact['economic_group_id'],
                    'parent_revision_id': None, 'accepted_change': 'original', 'typed': deepcopy(typed),
                    'tip': False}})
        rows['heads'] = [{'kind': 'head', 'head': deepcopy(h)} for h in baseline['heads']]
        incoming = plan['inputs'][0]['member_id']
        rows['mappings'] = [{'kind': 'mapping', 'mapping': {**deepcopy(m), 'member_id': incoming,
                            'target': {**m['target'], 'mode': 'existing'}}} for m in baseline['mappings']]
    if case == 'authority-only':
        prestate = ORACLE['authority-only-prestate.json']
        peer = deepcopy(prestate['peer_revision'])
        rows['revisions'].append({'kind': 'revision', 'revision': peer})
        key = {'version': 1, 'tenant_id': plan['tenant_id'], 'portfolio_id': plan['portfolio_id'], 'economic_group_id': peer['economic_group_id']}
        rows['heads'].append({'kind': 'head', 'head': {'kind': 'activity', 'key_digest': digest(key),
            'prior_revision_id': None, 'next_revision_id': peer['id'], 'complete_base_id': None, 'active': True}})
        rows['authorities'] = [{'kind': 'authority', 'authority': deepcopy(prestate['prior_authority']),
            'link_id': prestate['prior_link_id'], 'link_revision': prestate['prior_link_revision']}]
    chains = {}
    for row in rows['revisions']:
        revision = row['revision']
        chains.setdefault(revision['source_key_digest'], []).append(revision)
    for revisions in chains.values():
        children = {r['parent_revision_id'] for r in revisions}
        leaves = [r for r in revisions if r['id'] not in children]
        if len(leaves) == 1:
            leaves[0]['tip'] = True
    pins = {'version': 1, 'job_id': 'a0000000-0000-4000-8000-000000000001', 'fence': '1',
        'set_revision': review['set_revision'] if initial else str(int(review['set_revision']) - 1),
        **{k: review[k] for k in ('accepted_generation', 'mapping_generation', 'control_generation')}}
    pages = []
    for resource, resource_rows in rows.items():
        chunks = [resource_rows[i:i + page_size] for i in range(0, len(resource_rows), page_size)] or [[]]
        for i, chunk in enumerate(chunks):
            cursor = None if i == len(chunks) - 1 else {k: pins[k] for k in (
                'job_id', 'fence', 'set_revision', 'accepted_generation', 'mapping_generation', 'control_generation')}
            if cursor is not None:
                cursor.update(resource=resource, after_key=str(i), expires_at=review['expires_at'])
            pages.append({**pins, 'resource': resource, 'rows': chunk, 'next_cursor': cursor})
    if order == 'reversed':
        pages.reverse()
    elif order == 'interleaved':
        pages = pages[::2] + pages[1::2]
    slots = {}
    if initial:
        for row in review['content']['rows']:
            if row['type'] == 'target_candidate' and row['candidate']['target']['mode'] == 'proposed':
                c = row['candidate']
                slots['entity', c['member_id'], c['entity_kind'], c['local_id']] = c['target']['id']
    else:
        for fact in plan['facts']:
            if fact['action'] != 'duplicate':
                slots['revision', fact['member_id'], fact['collection'], fact['local_id']] = fact['accepted_revision_id']
            if fact['action'] == 'append' and fact['economic_group_id'] is not None:
                slots['group', fact['member_id'], 'records', fact['local_id']] = fact['economic_group_id']
    return pages, review, None if initial else plan, slots


def replace_minimal(pages, minimal, member=None):
    member = member or next(r['id'] for p in pages if p['resource'] == 'inputs' for r in p['rows'])
    for page in pages:
        if page['resource'] == 'inputs':
            for row in page['rows']:
                if row['id'] == member:
                    row.update(minimal=deepcopy(minimal), digest=digest(minimal))
    return pages


def store_decisions(pages, decisions):
    pages = deepcopy(pages)
    template = next(p for p in pages if p['resource'] == 'decisions')
    pages = [p for p in pages if p['resource'] != 'decisions']
    rows = []
    if decisions is not None:
        collections = ('authorities', 'mappings', 'new_entities', 'parents')
        if decisions['version'] == 2:
            collections += ('closures',)
        rows.append({'kind': 'decisions_header', 'decision_revision': template['set_revision'],
            'digest': digest(decisions), **{k: decisions[k] for k in ('version', 'operation_id', 'expected_set_revision')},
            'counts': {k: len(decisions[k]) for k in collections}})
        rows += [{'kind': 'decision_item', 'collection': k, 'ordinal': i, 'value': v}
                 for k in collections for i, v in enumerate(decisions[k])]
    review = next(r for p in pages if p['resource'] == 'context' for r in p['rows'])
    chunks = [rows[i:i + 50] for i in range(0, len(rows), 50)] or [[]]
    for i, chunk in enumerate(chunks):
        cursor = None
        if i < len(chunks) - 1:
            cursor = {k: template[k] for k in (
                'job_id', 'fence', 'set_revision', 'accepted_generation', 'mapping_generation',
                'control_generation')}
            cursor.update(resource='decisions', after_key=str(i), expires_at=review['set_expires_at'])
        pages.append({**template, 'rows': chunk, 'next_cursor': cursor})
    return pages



def time_order_key(head):
    return (head['revision_id'],)


def sequential_allocator():
    count = 0
    def allocate(slot):
        nonlocal count
        count += 1
        return {'entity': 'b1000000', 'revision': 'b2000000', 'group': 'b3000000'}[slot.purpose] + '-0000-4000-8000-' + format(count, '012x')
    return allocate


def proposed_ready(pages):
    from kurafolio.ingestion.review_bundle import build_review_bundle
    preview = 'a1000000-0000-4000-8000-000000000001'
    initial = build_review_bundle(store_decisions(pages, None), preview_id=preview, allocate_id=sequential_allocator())
    candidates = [r['candidate'] for r in initial['review']['content']['rows'] if r['type'] == 'target_candidate' and r['candidate']['target']['mode'] == 'proposed']
    decisions = {'version': 1, 'operation_id': 'a2000000-0000-4000-8000-000000000001',
        'expected_set_revision': pages[0]['set_revision'],
        'mappings': [{k: c[k] for k in ('member_id', 'entity_kind', 'local_id', 'target')} for c in candidates],
        'new_entities': [{'member_id': c['member_id'], 'kind': c['entity_kind'], 'local_id': c['local_id'],
                          'id': c['target']['id'], 'version': c['target']['version']} for c in candidates],
        'authorities': [], 'parents': []}
    return store_decisions(pages, decisions)


class ClosureReviewTests(unittest.TestCase):
    def test_head_budget_counts_closure_pins(self):
        """AC-IMP-007T-03: closure pins share the 40,000-key facts event budget."""
        from kurafolio.ingestion.contracts import IngestionError
        from kurafolio.ingestion.review_bundle import _head_budget

        _head_budget(39_998, [2])
        with self.assertRaises(IngestionError) as caught:
            _head_budget(39_999, [2])
        self.assertEqual(caught.exception.code, 'import_limit')

    def setUp(self):
        self.pages, self.review, self.plan, _ = oracle_basis('snapshot-historical-t1')
        self.decisions = ORACLE['snapshot-historical-t1-decisions.json']
        self.connection = self.plan['pinned_sources'][0]['connection_id']
        self.member = self.plan['inputs'][0]['member_id']
        self.account = 'b5000000-0000-4000-8000-000000000001'
        self.at = self.review['expires_at']
        self.as_of = self.page('revisions')['rows'][-1]['revision']['typed']['as_of']
        self._head_meta = []

    def page(self, resource):
        return next(p for p in self.pages if p['resource'] == resource)

    def add_head(self, *, key='f' * 64, account=None, connection=None, revision_id=None,
                 version='a' * 64, label='Synthetic Q', accepted_at=None, closure=None):
        revision = next(r['revision'] for r in self.page('revisions')['rows']
                        if r['revision']['collection'] == 'snapshots')
        if revision_id is not None:
            self.page('revisions')['rows'].append({'kind': 'revision', 'revision': {
                **revision, 'id': revision_id, 'source_key_digest': digest(revision_id)}})
        revision_id = revision_id or revision['id']
        head = {'kind': 'holdings_head', 'key_digest': key, 'revision_id': revision_id,
                'account_id': account or self.account, 'account_version': version, 'label': label,
                'connection_id': connection or self.connection, 'as_of': self.as_of,
                'accepted_at': accepted_at or self.at, 'position_count': 2, 'closure': closure}
        self.page('heads')['rows'].append(
            {'kind': 'head', 'head': {'kind': 'snapshot', 'key_digest': key, 'prior_revision_id': None,
                                     'next_revision_id': revision_id, 'complete_base_id': None, 'active': True}})
        self._head_meta.append(head)
        return head

    def _sync_holdings_accounts(self):
        pages = [p for p in self.pages if p['resource'] == 'heads']
        template = pages[0]
        rows = [r for p in pages for r in p['rows'] if r['kind'] != 'holdings_account']
        by_account = {}
        for head in self._head_meta:
            by_account.setdefault(head['account_id'], []).append(head)
        for account, heads in sorted(by_account.items()):
            selected = max(heads, key=lambda h: (h['accepted_at']['token'], time_order_key(h),
                                                 h['key_digest']))
            connections = {h['connection_id'] for h in heads}
            closed = all(h['closure'] is not None for h in heads)
            closing_time = None
            if closed:
                latest = max((h['closure'] for h in heads),
                             key=lambda c: (c['closing_time']['token'], c['closure_id']))
                closing_time = latest['closing_time']
            pins = [{'key_digest': h['key_digest'], 'revision_id': h['revision_id']}
                    for h in sorted(heads, key=lambda h: h['key_digest'])] if len(heads) <= 64 else []
            rows.append({'kind': 'holdings_account', 'account_id': account,
                         'account_version': selected['account_version'], 'label': selected['label'],
                         'connection_id': next(iter(connections)) if len(connections) == 1 else None,
                         'as_of': selected['as_of'], 'head_count': len(heads),
                         'position_count': sum(h['position_count'] for h in heads),
                         'heads': pins, 'closed': closed, 'closing_time': closing_time})
        chunks = [rows[i:i + 50] for i in range(0, len(rows), 50)] or [[]]
        cursor_keys = ('job_id', 'fence', 'set_revision', 'accepted_generation',
                       'mapping_generation', 'control_generation')
        rebuilt = [
            dict({k: template[k] for k in ('version', *cursor_keys)}, resource='heads', rows=chunk,
                 next_cursor=None if i == len(chunks) - 1 else dict(
                     {k: template[k] for k in cursor_keys}, resource='heads', after_key=str(i),
                     expires_at=self.review['expires_at']))
            for i, chunk in enumerate(chunks)
        ]
        first = self.pages.index(pages[0])
        last = self.pages.index(pages[-1])
        self.pages[first:last + 1] = rebuilt

    def build(self, decisions=None):
        from kurafolio.ingestion.review_bundle import build_review_bundle
        self._sync_holdings_accounts()
        pages = self.pages if decisions is None else store_decisions(self.pages, decisions)
        return build_review_bundle(pages, preview_id=self.review['id'], allocate_id=sequential_allocator())

    def rows(self, bundle, kind):
        return [r for r in bundle['review']['content']['rows'] if r['type'] == kind]

    def test_absent_default_keep_and_plan_closure(self):
        """AC-IMP-007T-01, AC-IMP-007T-03, AC-IMP-007T-04: one absent account."""
        account = next(m['target']['id'] for m in self.decisions['mappings'] if m['entity_kind'] == 'account')
        self.add_head(account=account, key='e' * 64, label='Synthetic P')
        q = self.add_head()
        default = self.build()
        row, = self.rows(default, 'absent_account')
        expected = {'type': 'absent_account', 'ordinal': row['ordinal'],
                    'account_id': self.account, 'account_version': 'a' * 64, 'label': 'Synthetic Q',
                    'connection_id': self.connection, 'last_snapshot_at': self.as_of,
                    'position_count': 2, 'head_count': 1, 'choice': 'keep',
                    'heads': [{'key_digest': 'f' * 64, 'revision_id': q['revision_id']}]}
        self.assertEqual(row, expected)
        self.assertEqual(default['plan']['version'], 1)
        for entries in ([], [{'account_id': self.account, 'choice': 'keep'}]):
            decisions = dict(self.decisions, version=2, closures=entries)
            kept = self.build(decisions)
            self.assertEqual(self.rows(kept, 'absent_account'), [expected])
            self.assertEqual(kept['plan'], dict(default['plan'], decision_digest=digest(decisions)))
        closed = self.build(dict(self.decisions, version=2, closures=[
            {'account_id': self.account, 'choice': 'close'}]))
        self.assertEqual(self.rows(closed, 'absent_account'), [dict(expected, choice='close')])
        self.assertEqual(closed['plan']['version'], 2)
        self.assertEqual(closed['plan']['closures'], [{
            **{k: expected[k] for k in ('account_id', 'account_version', 'connection_id', 'heads')},
            'closing_member_id': self.member,
            'closing_time': self.page('inputs')['rows'][0]['minimal']['provenance']['evidence_at'],
        }])

    def test_mixed_connection_and_incomplete_mappings(self):
        """AC-IMP-007T-02, AC-IMP-007T-06: connection and mapping guards."""
        self.add_head()
        self.add_head(key='e' * 64, connection='b5000000-0000-4000-8000-000000000002')
        self.assertEqual(self.rows(self.build(), 'absent_account'), [])
        v1 = dict(self.decisions, mappings=self.decisions['mappings'][1:])
        v2 = dict(v1, version=2, closures=[{'account_id': self.account, 'choice': 'close'}])
        incomplete = self.build(v2)
        self.assertEqual(incomplete['review']['state'], 'NEEDS_MAPPING')
        self.assertEqual(incomplete['review']['content'], self.build(v1)['review']['content'])
        refused = self.build(dict(v2, mappings=self.decisions['mappings']))
        self.assertEqual(refused['review']['state'], 'CONFLICT')
        self.assertEqual([r['closure'] for r in self.rows(refused, 'closure_refused')], v2['closures'])

    def test_closes_with_60_61_and_64_sorted_head_pins(self):
        """AC-IMP-007T-03: closure reviews and Plans retain the same bounded pins."""
        for n, length in ((60, 8101), (61, 8236), (64, 8641)):
            with self.subTest(heads=n):
                self.setUp()
                pins = []
                for i in reversed(range(n)):
                    head = self.add_head(key=f'{i:064x}')
                    pins.append({k: head[k] for k in ('key_digest', 'revision_id')})
                pins.reverse()
                template = self.page('heads')
                rows = template['rows']
                start = self.pages.index(template)
                chunks = [rows[i:i + 50] for i in range(0, len(rows), 50)]
                cursor_keys = ('job_id', 'fence', 'set_revision', 'accepted_generation',
                               'mapping_generation', 'control_generation')
                self.pages[start:start + 1] = [
                    dict(template, rows=chunk, next_cursor=None if i == len(chunks) - 1 else
                         dict({k: template[k] for k in cursor_keys}, resource='heads',
                              after_key=str(i), expires_at=self.at))
                    for i, chunk in enumerate(chunks)
                ]
                closed = self.build(dict(self.decisions, version=2, closures=[
                    {'account_id': self.account, 'choice': 'close'},
                ]))
                row, = self.rows(closed, 'absent_account')
                self.assertEqual((row['head_count'], row['choice'], row['heads']), (n, 'close', pins))
                self.assertEqual(closed['review']['state'], 'READY')
                self.assertEqual(closed['plan']['version'], 2)
                closure, = closed['plan']['closures']
                self.assertEqual(closure['heads'], pins)
                self.assertEqual(len(encode(closure['heads'])), length)

    def test_holdings_account_reference_bounds(self):
        """AC-IMP-117-04: holdings_account pins and closure state are checked."""
        from kurafolio.ingestion.contracts import IngestionError
        for name, mutate in (
            ('unsorted', lambda row: row.update(heads=list(reversed(row['heads'])))),
            ('count', lambda row: row.update(heads=[])),
            ('duplicate', lambda row: row.update(heads=row['heads'] * 2, head_count=2)),
            ('closed_without_time', lambda row: row.update(closed=True, closing_time=None)),
            ('limit_with_pins', lambda row: row.update(
                head_count=65, heads=[{'key_digest': f'{i:064x}',
                                       'revision_id': 'b5000000-0000-4000-8000-000000000001'}
                                      for i in range(65)])),
        ):
            with self.subTest(case=name):
                from kurafolio.ingestion.review_bundle import build_review_bundle
                self.setUp()
                self.add_head()
                if name == 'unsorted':
                    self.add_head(key='e' * 64)
                self._sync_holdings_accounts()
                row = next(r for r in self.page('heads')['rows']
                           if r['kind'] == 'holdings_account')
                mutate(row)
                with self.assertRaises(IngestionError) as caught:
                    build_review_bundle(self.pages, preview_id=self.review['id'],
                                        allocate_id=sequential_allocator())
                self.assertEqual((caught.exception.code, caught.exception.field),
                                 ('import_invalid', '$.basis.heads'))
        from kurafolio.ingestion.review_bundle import build_review_bundle
        self.setUp()
        self.add_head()
        self._sync_holdings_accounts()
        row = next(r for r in self.page('heads')['rows'] if r['kind'] == 'holdings_account')
        row.update(head_count=65, heads=[])
        bundle = build_review_bundle(self.pages, preview_id=self.review['id'],
                                     allocate_id=sequential_allocator())
        self.assertEqual(bundle['review']['state'], 'READY')

    def test_selected_head_version_and_ties(self):
        """AC-IMP-007T-01: compare acceptance time, revision UUID, then head key."""
        later = {**self.at, 'token': '2090-01-01T00:00:00+00:00'}
        larger_revision = 'f9000000-0000-4000-8000-000000000001'
        for name, options, winner in (
            ('time', {'accepted_at': later}, 'second'),
            ('revision', {'revision_id': larger_revision}, 'second'),
            ('key', {}, 'first'),
        ):
            with self.subTest(tiebreaker=name):
                self.setUp()
                first = self.add_head()
                second = self.add_head(key='e' * 64, label='Synthetic Q renamed', version='b' * 64, **options)
                second['as_of'] = later
                chosen = first if winner == 'first' else second
                row, = self.rows(self.build(), 'absent_account')
                self.assertEqual(row['account_version'], chosen['account_version'])
                self.assertEqual(row['label'], chosen['label'])
                self.assertEqual(row['last_snapshot_at'], chosen['as_of'])
                self.assertEqual(row['position_count'], 4)
                self.assertEqual([h['key_digest'] for h in row['heads']], ['e' * 64, 'f' * 64])

    def test_new_scope_reopening_requires_later_evidence(self):
        """AC-IMP-007T-06: new head key cannot bypass the account closing time."""
        closing = {'tag': 'instant', 'token': '2026-03-01T08:00:01+00:00',
                   'zone': None, 'fractional_digits': 0}
        for second, closed, state in ((1, True, 'CONFLICT'), (0, True, 'CONFLICT'),
                                       (2, True, 'READY'), (0, False, 'READY')):
            with self.subTest(second=second, closed=closed):
                self.setUp()
                self.page('heads')['rows'].clear()
                account = next(m['target']['id'] for m in self.decisions['mappings'] if m['entity_kind'] == 'account')
                self.add_head(account=account, closure={
                    'closure_id': self.account, 'closing_time': closing} if closed else None)
                minimal = deepcopy(self.page('inputs')['rows'][0]['minimal'])
                minimal['provenance']['evidence_at'] = {**closing, 'token': f'2026-03-01T08:00:0{second}+00:00'}
                replace_minimal(self.pages, minimal)
                built = self.build()
                self.assertEqual(built['review']['state'], state)
                if state == 'CONFLICT':
                    facts = [r for r in self.rows(built, 'fact') if r['collection'] == 'snapshots']
                    self.assertEqual([r['required_decision'] for r in facts], ['unsupported'])
                    self.assertEqual(self.rows(built, 'head'), [])
                else:
                    row, = self.rows(built, 'head')
                    self.assertIsNone(row['head']['prior_revision_id'])


class OracleBasisTests(unittest.TestCase):
    def test_every_oracle_basis_is_expressible(self):
        """AC-IMP-007P-01: every planned vector has independent valid basis pages."""
        for case in CASES:
            for initial in (False, True) if case in INITIALS else (False,):
                with self.subTest(case=case, initial=initial):
                    pages, _, _, _ = oracle_basis(case, page_size=1, initial=initial)
                    for page in pages:
                        validate(page, 'BasisPage', namespace='wire')


class ReviewBundleTests(unittest.TestCase):
    def build_case(self, case, **options):
        from kurafolio.ingestion.review_bundle import build_review_bundle
        pages, review, plan, slots = oracle_basis(case, **options)
        requested = []
        def allocate(slot):
            self.assertNotIn(slot, requested)
            requested.append(slot)
            return slots[slot]
        actual = build_review_bundle(pages, preview_id=review['id'], allocate_id=allocate)
        self.assertEqual(set(slots), set(requested))
        self.assertEqual(encode(review), encode(actual['review']))
        self.assertEqual(encode(plan), encode(actual['plan']))
        return actual

    def test_oracle_vectors(self):
        """AC-IMP-007P-01: every READY and initial literal matches byte for byte."""
        for case in CASES:
            for initial in (False, True) if case in INITIALS else (False,):
                with self.subTest(case=case, initial=initial):
                    self.build_case(case, initial=initial)


class ReviewBundleSafetyTests(unittest.TestCase):
    def build(self, pages, allocate=None):
        from kurafolio.ingestion.review_bundle import build_review_bundle
        return build_review_bundle(pages, preview_id='a1000000-0000-4000-8000-000000000001',
                                   allocate_id=allocate or sequential_allocator())

    def refusal(self, pages, code, field, allocate=None):
        from kurafolio.ingestion.contracts import IngestionError
        with self.assertRaises(IngestionError) as caught:
            self.build(pages, allocate)
        self.assertEqual((code, field), (caught.exception.code, caught.exception.field))

    def test_integrity_refusals(self):
        """AC-IMP-007P-05: incomplete or untrusted bases return fixed refusals."""
        original = oracle_basis('first-use')[0]
        for resource in RESOURCES:
            with self.subTest(missing=resource):
                self.refusal([p for p in original if p['resource'] != resource], 'import_invalid', '$.basis.' + resource)
            pages = deepcopy(original)
            page = next(p for p in pages if p['resource'] == resource)
            pages.append(deepcopy(page))
            with self.subTest(two_terminals=resource):
                self.refusal(pages, 'import_invalid', '$.basis.' + resource)
            pages = deepcopy(original)
            page = next(p for p in pages if p['resource'] == resource)
            if page['rows']:
                page['rows'].append(deepcopy(page['rows'][0]))
                with self.subTest(duplicate=resource):
                    self.refusal(pages, 'import_invalid', '$.basis.' + resource)
        pages = deepcopy(original)
        pages[0]['rows'][0]['digest'] = '0' * 64
        self.refusal(pages, 'import_stale', '$.basis.inputs')
        for pin in ('job_id', 'fence', 'set_revision', 'accepted_generation', 'mapping_generation', 'control_generation'):
            pages = deepcopy(original)
            pages[-1][pin] = 'a3000000-0000-4000-8000-000000000001' if pin == 'job_id' else '4'
            with self.subTest(pin=pin):
                self.refusal(pages, 'import_stale', '$.basis')
        pages = deepcopy(original)
        next(p for p in pages if p['resource'] == 'context')['rows'][0]['pinned_sources'] = []
        self.refusal(pages, 'import_invalid', '$.basis.context')
        for mutate in ('unknown_member', 'unknown_entity', 'digest', 'ordinal', 'count'):
            pages = deepcopy(original)
            d = deepcopy(ORACLE['decisions-first-use.json'])
            if mutate == 'unknown_member':
                d['mappings'][0]['member_id'] = 'a4000000-0000-4000-8000-000000000001'
            elif mutate == 'unknown_entity':
                d['mappings'][0]['local_id'] = '99'
            pages = store_decisions(pages, d)
            rows = next(p for p in pages if p['resource'] == 'decisions')['rows']
            if mutate == 'digest':
                rows[0]['digest'] = '0' * 64
            elif mutate == 'ordinal':
                rows[1]['ordinal'] = 9
            elif mutate == 'count':
                rows[0]['counts']['mappings'] += 1
            self.refusal(pages, 'import_invalid', '$.decisions' if mutate.startswith('unknown') else '$.basis.decisions')
        for value in ('BAD', original[0]['rows'][0]['id'], 'a1000000-0000-4000-8000-000000000001'):
            self.refusal(original, 'import_conflict', '$.ids', lambda slot: value)
        self.refusal(original, 'import_conflict', '$.ids', lambda slot: 'b1000000-0000-4000-8000-000000000001')
        pages = oracle_basis('branch-fresh_duplicate_only')[0]
        next(p for p in pages if p['resource'] == 'heads')['rows'][0]['head']['next_revision_id'] = 'a5000000-0000-4000-8000-000000000001'
        self.refusal(pages, 'import_invalid', '$.basis.revisions')

    def test_remaining_intake_refusals(self):
        """AC-IMP-007P-05: terminal, schema, context, revision and decision integrity bounds."""
        original = oracle_basis('first-use', page_size=1)[0]
        for mutation in ('no_terminal', 'wrong_cursor_resource', 'bad_shape'):
            pages = deepcopy(original)
            resource_pages = [p for p in pages if p['resource'] == 'inputs']
            page = resource_pages[0]
            cursor = {k: page[k] for k in ('job_id', 'fence', 'set_revision', 'accepted_generation', 'mapping_generation', 'control_generation')}
            cursor.update(resource='inputs', after_key='0', expires_at=ORACLE['review-parser2-initial.json']['expires_at'])
            if mutation == 'no_terminal':
                page['next_cursor'] = cursor
            elif mutation == 'wrong_cursor_resource':
                page['next_cursor'] = dict(cursor, resource='entities')
            else:
                page['unrecognized'] = True
            self.refusal(pages, 'import_invalid', '$.basis.inputs')
        pages = oracle_basis('first-use')[0]
        context = next(p for p in pages if p['resource'] == 'context')['rows'][0]
        context['pinned_sources'][0]['member_id'] = 'a7000000-0000-4000-8000-000000000001'
        self.refusal(pages, 'import_invalid', '$.basis.context')
        pages = oracle_basis('first-use')[0]
        next(p for p in pages if p['resource'] == 'inputs')['rows'] = []
        self.refusal(pages, 'import_invalid', '$.basis.context')
        for mutation in ('unknown_fact', 'unknown_parent', 'unknown_proposal'):
            pages = oracle_basis('branch-equal_value_explicit_correction')[0]
            d = deepcopy(ORACLE['branch-equal_value_explicit_correction-decisions.json'])
            if mutation == 'unknown_fact':
                d['parents'][0]['local_id'] = '99'
            elif mutation == 'unknown_parent':
                d['parents'][0]['parent_revision_id'] = 'a7000000-0000-4000-8000-000000000001'
            else:
                d['new_entities'] = [{'kind': 'account', 'id': d['mappings'][0]['target']['id'],
                                     'version': d['mappings'][0]['target']['version'],
                                     'member_id': d['mappings'][0]['member_id'], 'local_id': '99'}]
            self.refusal(store_decisions(pages, d), 'import_invalid', '$.decisions')
        for mutation in ('two_groups', 'two_tips'):
            pages = oracle_basis('branch-fresh_duplicate_only')[0]
            revision_page = next(p for p in pages if p['resource'] == 'revisions')
            baseline = next(r for r in revision_page['rows'] if r['revision']['collection'] == 'coverage')
            extra = deepcopy(baseline)
            extra['revision']['id'] = 'a8000000-0000-4000-8000-000000000001'
            extra['revision']['source']['revision'] = 'other'
            if mutation == 'two_groups':
                extra['revision']['economic_group_id'] = 'a9000000-0000-4000-8000-000000000001'
            revision_page['rows'].append(extra)
            self.refusal(pages, 'import_invalid', '$.basis.revisions')
        pages = oracle_basis('branch-fresh_duplicate_only')[0]
        m = next(p for p in pages if p['resource'] == 'mappings')['rows'][0]
        m['mapping']['local_id'] = '99'
        self.refusal(pages, 'import_invalid', '$.basis.mappings')
        pages = oracle_basis('authority-only')[0]
        links = next(p for p in pages if p['resource'] == 'authorities')['rows']
        extra = deepcopy(links[0])
        extra['link_id'] = 'aa000000-0000-4000-8000-000000000001'
        links.append(extra)
        self.refusal(pages, 'import_conflict', '$.basis.authorities')

    def test_whole_bundle_literals_and_cross_checks(self):
        """AC-IMP-007P-01: whole bundles and independent head/link preimages remain pinned."""
        self.assertEqual(encode(ORACLE['review-bundle-first-use.json']), encode(ReviewBundleTests().build_case('first-use')))
        self.assertEqual(encode(ORACLE['review-bundle-initial.json']), encode(ReviewBundleTests().build_case('first-use', initial=True)))
        preimage = {'version': 1, 'tenant_id': '30000000-0000-4000-8000-000000000001',
                    'portfolio_id': '30000000-0000-4000-8000-000000000002',
                    'economic_group_id': '80000000-0000-4000-8000-000000000001'}
        self.assertEqual('ab5991be98d9085b8f4a48cc3d5433ea49c6f99a13a81eb40b8d96edeac6dbe7', digest(preimage))
        snapshot = ORACLE['snapshot-history-effects.json']
        self.assertEqual(snapshot['head_digest'], digest(snapshot['head_preimage']))
        self.assertEqual(snapshot['head_digest'], ReviewBundleTests().build_case('snapshot-seed-t2')['plan']['heads'][0]['key_digest'])
        authority = next(r for r in ReviewBundleTests().build_case('authority-only')['review']['content']['rows'] if r['type'] == 'authority')
        pre = ORACLE['authority-only-prestate.json']
        self.assertEqual((pre['prior_link_id'], pre['prior_link_revision']), (authority['prior_link_id'], authority['prior_link_revision']))
        baseline = ORACLE['plan-first-use.json']['facts']
        duplicates = ReviewBundleTests().build_case('branch-fresh_duplicate_only')['plan']['facts']
        self.assertEqual([(f['accepted_revision_id'], f['financial_digest']) for f in baseline],
                         [(f['accepted_revision_id'], f['financial_digest']) for f in duplicates])

    def test_page_and_delivery_determinism(self):
        """AC-IMP-007P-04: page sizes, delivery order and repeat builds cannot change bytes."""
        for case in CASES:
            for initial in (False, True) if case in INITIALS else (False,):
                baseline = encode(ReviewBundleTests().build_case(case, initial=initial))
                for size in (1, 7, 50):
                    for order in (None, 'reversed', 'interleaved'):
                        with self.subTest(case=case, initial=initial, size=size, order=order):
                            for _ in range(2):
                                self.assertEqual(baseline, encode(ReviewBundleTests().build_case(case, initial=initial, page_size=size, order=order)))

    def test_no_ambient_io(self):
        """AC-IMP-007P-06: static imports and runtime traps prohibit ambient inputs."""
        import ast
        import builtins
        import io
        import os
        import random
        import secrets
        import socket
        import time
        import uuid
        from contextlib import ExitStack
        from unittest.mock import patch
        from kurafolio.ingestion import review_bundle
        tree = ast.parse(Path(review_bundle.__file__).read_text())
        allowed = {'__future__', 'collections', 'copy', 'dataclasses', 'functools', 'itertools', 'operator', 'typing',
                   'approval', 'codec', 'contracts', 'mapping', 'reconciliation'}
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                self.assertTrue(all(n.name in allowed for n in node.names))
            if isinstance(node, ast.ImportFrom):
                self.assertIn(node.module, allowed)
            if isinstance(node, ast.Name):
                self.assertNotIn(node.id, {'open', 'eval', 'exec', 'compile', '__import__'})
        cases = [(case, initial, oracle_basis(case, initial=initial)) for case in CASES
                 for initial in ((False, True) if case in INITIALS else (False,))]
        def forbidden(*args, **kwargs):
            raise AssertionError('Ambient input read')
        class NoEnvironment(dict):
            __getitem__ = get = __iter__ = __contains__ = keys = items = values = forbidden
        with ExitStack() as stack:
            for module, names in ((time, ('time', 'time_ns', 'monotonic', 'perf_counter')),
                    (random, ('random', 'getrandbits')), (os, ('urandom', 'getenv')),
                    (secrets, ('token_bytes',)), (uuid, ('uuid1', 'uuid4')),
                    (builtins, ('open',)), (io, ('open',)), (socket, ('socket', 'create_connection'))):
                for name in names:
                    stack.enter_context(patch.object(module, name, forbidden))
            stack.enter_context(patch.object(os, 'environ', NoEnvironment()))
            for case, initial, (pages, review, plan, slots) in cases:
                actual = review_bundle.build_review_bundle(pages, preview_id=review['id'], allocate_id=slots.__getitem__)
                self.assertEqual(encode(review), encode(actual['review']))
                self.assertEqual(encode(plan), encode(actual['plan']))

    def test_conflict_literals_and_unknown_authority_refusal(self):
        """AC-IMP-007P-05: valid blocked facts are disclosed without any ID allocation."""
        def no_ids(slot):
            raise AssertionError('CONFLICT reserved an ID')
        pages = oracle_basis('branch-new_equal_meaning_revision')[0]
        minimal = deepcopy(next(r['minimal'] for p in pages if p['resource'] == 'inputs' for r in p['rows']))
        r = minimal['records'][0]
        r['acquisition_cost']['amount'] = r['acquisition_cost_cad']['amount'] = '701.00'
        r['legs'][0]['quantity'] = '-701.00'
        r['lifecycle']['payin']['quantity'] = '701.00'
        r['lifecycle']['exchange_rate']['amount'] = '70100.0000'
        replace_minimal(pages, minimal)
        bundle = self.build(pages, no_ids)
        expected = [('records', '0', 'conflict', 'parent', None),
                    ('coverage', '0', 'duplicate', None, '60000000-0000-4000-8000-000000000002'),
                    ('membership', '0', 'duplicate', None, '60000000-0000-4000-8000-000000000003')]
        self.assertEqual('CONFLICT', bundle['review']['state'])
        self.assertIsNone(bundle['plan'])
        facts = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact']
        self.assertEqual(expected, [(r['collection'], r['local_id'], r['action'], r['required_decision'], r['accepted_revision_id']) for r in facts])
        pages = oracle_basis('snapshot-historical-t1')[0]
        decisions = deepcopy(ORACLE['snapshot-historical-t1-decisions.json'])
        decisions['authorities'] = []
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        facts = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact']
        self.assertEqual([('records', '0'), ('records', '1'), ('coverage', '0'), ('snapshots', '0')], [(r['collection'], r['local_id']) for r in facts])
        self.assertEqual([('conflict', 'authority', None)] * 4,
                         [(r['action'], r['required_decision'], r['accepted_revision_id']) for r in facts])
        pages = oracle_basis('authority-only')[0]
        decisions = deepcopy(ORACLE['authority-only-decisions.json'])
        member = decisions['mappings'][0]['member_id']
        decisions['authorities'][0]['left'] = {'form': 'incoming', 'member_id': member, 'collection': 'records', 'local_id': '0'}
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        fact = next(r for r in bundle['review']['content']['rows'] if r['type'] == 'fact')
        self.assertEqual(('conflict', 'unsupported', None), (fact['action'], fact['required_decision'], fact['accepted_revision_id']))
        decisions['authorities'][0]['right']['accepted_revision_id'] = 'a6000000-0000-4000-8000-000000000001'
        self.refusal(store_decisions(pages, decisions), 'import_invalid', '$.decisions')

    def test_cross_member_collision_and_interleaved_decisions(self):
        """AC-IMP-007P-05: collisions block both sides and interleaving preserves decision order."""
        pages = oracle_basis('first-use')[0]
        original = deepcopy(pages[0]['rows'][0])
        second = deepcopy(original)
        second['id'] = 'e0000000-0000-4000-8000-000000000001'
        r = second['minimal']['records'][0]
        r['acquisition_cost']['amount'] = r['acquisition_cost_cad']['amount'] = '701.00'
        r['legs'][0]['quantity'] = '-701.00'
        r['lifecycle']['payin']['quantity'] = '701.00'
        r['lifecycle']['exchange_rate']['amount'] = '70100.0000'
        second['digest'] = digest(second['minimal'])
        pages[0]['rows'].append(second)
        context = next(p for p in pages if p['resource'] == 'context')['rows'][0]
        context['pinned_sources'].append({**context['pinned_sources'][0], 'member_id': second['id']})
        decisions = deepcopy(ORACLE['decisions-first-use.json'])
        decisions['mappings'] += [{**m, 'member_id': second['id']} for m in deepcopy(decisions['mappings'])]
        def no_ids(slot):
            raise AssertionError('CONFLICT reserved an ID')
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        records = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([('conflict', 'identity', None)] * 2, [(r['action'], r['required_decision'], r['accepted_revision_id']) for r in records])
        pages = oracle_basis('mixed-set')[0]
        d = deepcopy(ORACLE['mixed-set-decisions.json'])
        mappings = d['mappings']
        left = [m for m in mappings if m['member_id'] == mappings[0]['member_id']]
        right = [m for m in mappings if m['member_id'] != mappings[0]['member_id']]
        d['mappings'] = [v for pair in zip(left, right) for v in pair] + left[len(right):]
        pages = store_decisions(pages, d)
        bundle = self.build(pages)
        self.assertEqual('READY', bundle['review']['state'])
        rows = bundle['review']['content']['rows']
        self.assertEqual(d['mappings'], [r['mapping'] for r in rows if r['type'] == 'mapping'])
        self.assertEqual(d['mappings'], bundle['plan']['mappings'])
        source_indices = [i for i, r in enumerate(rows) if r['type'] == 'source_entity']
        candidate_indices = [i for i, r in enumerate(rows) if r['type'] == 'target_candidate']
        self.assertLess(max(source_indices), min(candidate_indices))

    def test_accepted_historical_authority_conflicts(self):
        """AC-IMP-007P-05 (i): accepted historical_only marks all duplicate facts unsupported."""
        pages = oracle_basis('authority-only')[0]
        decisions = deepcopy(ORACLE['authority-only-decisions.json'])
        decisions['authorities'][0].update(kind='historical_only', right=None)
        def no_ids(slot):
            raise AssertionError('CONFLICT reserved an ID')
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        self.assertEqual('CONFLICT', bundle['review']['state'])
        self.assertIsNone(bundle['plan'])
        facts = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact']
        member = next(p for p in pages if p['resource'] == 'inputs')['rows'][0]['id']
        self.assertEqual(3, len(facts))
        self.assertEqual([(member, 'conflict', 'unsupported', None)] * 3,
            [(r['member_id'], r['action'], r['required_decision'], r['accepted_revision_id']) for r in facts])

    def test_accepted_historical_authority_without_facts_conflicts(self):
        """AC-IMP-007P-05 (ii): an unsupported authority blocks even a member with no facts."""
        pages = oracle_basis('authority-only')[0]
        row = next(p for p in pages if p['resource'] == 'inputs')['rows'][0]
        row['minimal'].update(records=[], coverage=[], snapshots=[], membership=None)
        row['digest'] = digest(row['minimal'])
        decisions = deepcopy(ORACLE['authority-only-decisions.json'])
        decisions['authorities'][0].update(kind='historical_only', right=None)
        def no_ids(slot):
            raise AssertionError('CONFLICT reserved an ID')
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        self.assertEqual('CONFLICT', bundle['review']['state'])
        self.assertIsNone(bundle['plan'])
        rows = bundle['review']['content']['rows']
        self.assertFalse(any(r['type'] == 'fact' for r in rows))
        self.assertEqual(decisions['authorities'], [r['authority'] for r in rows if r['type'] == 'authority'])

    def test_historical_snapshot_with_right_conflicts_with_children(self):
        """AC-IMP-007P-05 (iii): a historical snapshot with a right side blocks its children."""
        pages = oracle_basis('snapshot-historical-t1')[0]
        decisions = deepcopy(ORACLE['snapshot-historical-t1-decisions.json'])
        revision = next(p for p in pages if p['resource'] == 'revisions')['rows'][0]['revision']['id']
        decisions['authorities'][0]['right'] = {'form': 'accepted', 'accepted_revision_id': revision}
        def no_ids(slot):
            raise AssertionError('CONFLICT reserved an ID')
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        self.assertEqual('CONFLICT', bundle['review']['state'])
        self.assertIsNone(bundle['plan'])
        facts = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact']
        self.assertEqual(4, len(facts))
        self.assertEqual({'records', 'coverage', 'snapshots'}, {r['collection'] for r in facts})
        for r in facts:
            self.assertEqual(('conflict', 'unsupported', None), (r['action'], r['required_decision'], r['accepted_revision_id']))

    def cross_member_correction_basis(self):
        case = 'branch-equal_value_explicit_correction'
        pages = oracle_basis(case)[0]
        first = next(p for p in pages if p['resource'] == 'inputs')['rows'][0]
        second = deepcopy(first)
        second['id'] = 'e0000000-0000-4000-8000-000000000001'
        next(p for p in pages if p['resource'] == 'inputs')['rows'].append(second)
        context = next(p for p in pages if p['resource'] == 'context')['rows'][0]
        context['pinned_sources'].append({**context['pinned_sources'][0], 'member_id': second['id']})
        for page in pages:
            if page['resource'] in ('mappings', 'entities'):
                name = 'mapping' if page['resource'] == 'mappings' else 'candidate'
                page['rows'] += [{'kind': page['rows'][0]['kind'], name: {**deepcopy(r[name]), 'member_id': second['id']}}
                                 for r in page['rows'] if r[name]['member_id'] == first['id']]
        decisions = deepcopy(ORACLE[CASES[case][2]])
        for name in ('mappings', 'parents', 'new_entities'):
            decisions[name] += [{**deepcopy(v), 'member_id': second['id']} for v in decisions[name]]
        return pages, decisions, first['id'], second['id']

    def test_cross_member_parent_decision_conflicts(self):
        """AC-IMP-007P-05 (iv): only the later fact with its own parent decision conflicts."""
        pages, decisions, first, second = self.cross_member_correction_basis()
        def no_ids(slot):
            raise AssertionError('CONFLICT reserved an ID')
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        self.assertEqual('CONFLICT', bundle['review']['state'])
        self.assertIsNone(bundle['plan'])
        facts = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact']
        records = [r for r in facts if r['collection'] == 'records']
        self.assertEqual([(first, 'correction', None, None), (second, 'conflict', 'parent', None)],
            [(r['member_id'], r['action'], r['required_decision'], r['accepted_revision_id']) for r in records])
        baseline = {f['collection']: f['accepted_revision_id'] for f in ORACLE['plan-first-use.json']['facts']}
        self.assertEqual([(c, 'duplicate', None, baseline[c]) for _ in range(2) for c in ('coverage', 'membership')],
            [(r['collection'], r['action'], r['required_decision'], r['accepted_revision_id']) for r in facts if r['collection'] != 'records'])

    def test_cross_member_duplicate_without_parent_stays_ready(self):
        """AC-IMP-007P-05 (v): the later duplicate without a parent keeps no parent or head."""
        pages, decisions, first, second = self.cross_member_correction_basis()
        decisions['parents'] = [p for p in decisions['parents'] if p['member_id'] == first]
        bundle = self.build(store_decisions(pages, decisions), sequential_allocator())
        self.assertEqual('READY', bundle['review']['state'])
        effects = [f for f in bundle['plan']['facts'] if f['collection'] == 'records']
        self.assertEqual(['correction', 'duplicate'], [f['action'] for f in effects])
        self.assertEqual(effects[0]['accepted_revision_id'], effects[1]['accepted_revision_id'])
        self.assertIsNotNone(effects[0]['parent_revision_id'])
        self.assertIsNone(effects[1]['parent_revision_id'])
        self.assertEqual(1, len([h for h in bundle['plan']['heads'] if h['kind'] == 'activity']))

    def test_incoming_stream_authority_and_half_open_boundaries(self):
        """AC-IMP-007P-05: mapped competing streams require choices only for overlapping scopes."""
        pages = oracle_basis('first-use')[0]
        first = pages[0]['rows'][0]
        second = deepcopy(first)
        second['id'] = 'e0000000-0000-4000-8000-000000000001'
        pages[0]['rows'].append(second)
        context = next(p for p in pages if p['resource'] == 'context')['rows'][0]
        context['pinned_sources'].append({**context['pinned_sources'][0], 'member_id': second['id'],
                                         'connection_id': 'e1000000-0000-4000-8000-000000000001'})
        decisions = deepcopy(ORACLE['decisions-first-use.json'])
        decisions['mappings'] += [{**m, 'member_id': second['id']} for m in deepcopy(decisions['mappings'])]
        def no_ids(slot):
            raise AssertionError('CONFLICT reserved an ID')
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        records = [r for r in bundle['review']['content']['rows'] if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([('conflict', 'authority')] * 2, [(r['action'], r['required_decision']) for r in records])
        decisions['authorities'] = [{'kind': 'independent', 'evidence_reference': 'Synthetic explicit stream choice',
            'left': {'form': 'incoming', 'member_id': first['id'], 'collection': 'records', 'local_id': '0'},
            'right': {'form': 'incoming', 'member_id': second['id'], 'collection': 'records', 'local_id': '0'}}]
        self.assertEqual('READY', self.build(store_decisions(pages, decisions))['review']['state'])
        decisions['authorities'] = []
        left_time = first['minimal']['coverage'][0]['time']
        right_time = second['minimal']['coverage'][0]['time']
        right_time['start'] = deepcopy(left_time['end'])
        left_time['start']['token'] = '2026-01-01T11:00:00+00:00'
        first['minimal']['records'][0]['event_time']['token'] = '2026-01-01T11:59:00+00:00'
        first['minimal']['records'][0]['lifecycle']['completed_at']['token'] = '2026-01-01T11:59:00+00:00'
        second['digest'] = digest(second['minimal'])
        left_time['end_inclusive'] = False
        first['digest'] = digest(first['minimal'])
        self.assertEqual('READY', self.build(store_decisions(pages, decisions))['review']['state'])
        left_time['end_inclusive'] = True
        first['digest'] = digest(first['minimal'])
        bundle = self.build(store_decisions(pages, decisions), no_ids)
        self.assertEqual('CONFLICT', bundle['review']['state'])

    def test_claim_resolution_counts_distinct_revisions(self):
        """AC-IMP-007P-05: incoming duplicate lineage and its accepted row are one claim target."""
        pages = oracle_basis('branch-fresh_duplicate_only')[0]
        minimal = deepcopy(next(r['minimal'] for p in pages if p['resource'] == 'inputs' for r in p['rows']))
        claim = next(r['revision']['source'] for p in pages if p['resource'] == 'revisions' for r in p['rows'] if r['revision']['collection'] == 'records')
        record = deepcopy(minimal['records'][0])
        record['local_id'] = '1'
        record['identity']['source_id'] = 'new-explicit-trade'
        record['economic_references'] = [deepcopy(claim)]
        minimal['records'].append(record)
        replace_minimal(pages, minimal)
        bundle = self.build(pages)
        self.assertEqual('READY', bundle['review']['state'])
        effects = [f for f in bundle['plan']['facts'] if f['collection'] == 'records']
        self.assertEqual(['duplicate', 'append'], [f['action'] for f in effects])

    def test_builtin_examples(self):
        """AC-IMP-007P-03: public parser stages retain literal facts and unknown boundaries."""
        from decimal import Decimal
        from test_ingestion_discovery import IngestionDiscoveryTests
        for provider, expected_name in (('wealthsimple', 'wealthsimple_expected'), ('bullbitcoin', 'bull_expected')):
            with self.subTest(provider=provider):
                minimal = IngestionDiscoveryTests().builtin(provider)
                pages = oracle_basis('first-use', initial=True)[0]
                replace_minimal(pages, minimal)
                pin = next(p for p in pages if p['resource'] == 'context')['rows'][0]['pinned_sources'][0]
                pin.update(installation_id=minimal['provenance']['installation_id'],
                    wrapper_profile_digest=minimal['provenance']['wrapper_profile_digest'],
                    format_version=minimal['provenance']['format_selection'])
                bundle = self.build(proposed_ready(pages))
                rows = bundle['review']['content']['rows']
                facts = [r for r in rows if r['type'] == 'fact']
                records = [r['record'] for r in facts if r['collection'] == 'records']
                expected = ORACLE['builtin-inputs.json'][expected_name]
                accounts = [r for r in rows if r['type'] == 'source_entity' and r['entity_kind'] == 'account']
                self.assertEqual(expected['accounts'], len(accounts))
                self.assertEqual(minimal['records'], records)
                heads = [r['head'] for r in rows if r['type'] == 'head']
                if provider == 'wealthsimple':
                    self.assertEqual(expected['positions'], len(records))
                    for currency, key in (('CAD', 'cad_native_positions_sum'), ('USD', 'usd_native_positions_sum')):
                        self.assertEqual(Decimal(expected[key]), sum(Decimal(r['market_value']['amount']) for r in records if r['market_value']['currency'] == currency))
                    coverage = [r for r in facts if r['collection'] == 'coverage']
                    self.assertEqual(['partial'] * 3, [r['scope']['status'] for r in coverage])
                    self.assertEqual('unknown', next(r['scope']['status'] for r in facts if r['collection'] == 'membership'))
                    self.assertEqual(expected['as_of'], next(r['scope']['as_of']['token'] for r in facts if r['collection'] == 'snapshots'))
                    self.assertEqual([('snapshot', None, None)] * 3, [(h['kind'], h['prior_revision_id'], h['complete_base_id']) for h in heads])
                    self.assertTrue(all(f['economic_group_id'] is None for f in bundle['plan']['facts']))
                else:
                    buys = [r for r in records if r['kind'] == 'BUY']
                    self.assertEqual(expected['completed_buys'], len(buys))
                    for symbol, key in (('BTC', 'btc'), ('LBTC', 'lbtc')):
                        local = next(a['local_id'] for a in minimal['assets'] if a['symbol'] == symbol)
                        self.assertEqual(Decimal(expected[key]), sum(Decimal(leg['quantity']) for r in buys for leg in r['legs'] if leg['role'] == 'ACQUISITION' and leg['asset_local_id'] == local))
                    self.assertEqual(Decimal(expected['purchase_cost_cad']), sum(Decimal(r['acquisition_cost_cad']['amount']) for r in buys))
                    funding = next(r for r in records if r['kind'] == 'FUNDING')
                    self.assertEqual(Decimal(expected['funding_cad']), Decimal(funding['cash_flow']['cash_amount']['amount']))
                    self.assertEqual('unclassified', funding['cash_flow']['boundary'])
                    self.assertEqual([], funding['legs'])
                    self.assertEqual(['completed'] * 3, [r['status'] for r in records])
                    self.assertEqual(['activity'] * 3, [h['kind'] for h in heads])
                    groups = [f['economic_group_id'] for f in bundle['plan']['facts'] if f['collection'] == 'records']
                    self.assertEqual(3, len(set(groups)))
                    self.assertNotIn(None, groups)
                self.assertEqual(minimal['provenance']['diagnostics'], [r['diagnostic'] for r in rows if r['type'] == 'diagnostic'])
                wire = encode(bundle).replace(b'wallet_balance_unverified', b'').replace(b'wallet_fees_unknown', b'')
                self.assertNotIn(b'contribution', wire)
                self.assertNotIn(b'wallet_balance', wire)

    def test_real_encoded_bundle_limit_and_maximum_valid_basis(self):
        """AC-IMP-007P-05: four admitted near-4-MiB stages exceed the real 16-MiB bundle bound."""
        import time
        from kurafolio.ingestion.codec import decode
        from kurafolio.ingestion.contracts import MAX_MINIMAL
        minimal = deepcopy(ORACLE['large-basis-minimal.json'])
        prototype = deepcopy(minimal['records'][0])
        # Fill legal typed records rather than patching the limit or adding archive fields.
        count = (MAX_MINIMAL - 20000) // (len(encode(prototype)) + 16)
        minimal['records'] = []
        for i in range(count):
            row = deepcopy(prototype)
            row['local_id'] = str(i)
            row['identity']['source_id'] = 'maximum-' + str(i)
            minimal['records'].append(row)
        while len(encode(minimal)) > MAX_MINIMAL - 1000:
            minimal['records'].pop()
        self.assertGreater(len(encode(minimal)), MAX_MINIMAL * .95)
        self.assertLess(len(minimal['records']), 10000)
        decode(encode(minimal))
        pages = oracle_basis('first-use', initial=True)[0]
        replace_minimal(pages, minimal)
        input_page = next(p for p in pages if p['resource'] == 'inputs')
        context = next(p for p in pages if p['resource'] == 'context')['rows'][0]
        original_pin = deepcopy(context['pinned_sources'][0])
        original_row = deepcopy(input_page['rows'][0])
        context['pinned_sources'] = []
        pages = [p for p in pages if p['resource'] != 'inputs']
        for i in range(4):
            member = 'c0000000-0000-4000-8000-' + format(i + 1, '012x')
            pin = {**original_pin, 'member_id': member,
                   'connection_id': 'c1000000-0000-4000-8000-' + format(i + 1, '012x')}
            context['pinned_sources'].append(pin)
            page = {**deepcopy(input_page), 'rows': [{**deepcopy(original_row), 'id': member}]}
            if i < 3:
                page['next_cursor'] = {k: page[k] for k in ('job_id', 'fence', 'set_revision', 'accepted_generation', 'mapping_generation', 'control_generation')}
                page['next_cursor'].update(resource='inputs', after_key=str(i), expires_at=context['set_expires_at'])
            pages.append(page)
        pages = proposed_ready(pages)
        started = time.perf_counter()
        self.refusal(pages, 'import_limit', '$')
        elapsed = time.perf_counter() - started
        print(f'maximum-valid basis members=4 records/member={len(minimal["records"])} stage_bytes={len(encode(minimal))} refusal={elapsed:.3f}s')
        self.assertLess(elapsed, 30)

    def test_large_basis_performance(self):
        """AC-IMP-007P-07: both large-basis review states finish within 10 seconds."""
        import time
        pages = oracle_basis('first-use', initial=True)[0]
        replace_minimal(pages, ORACLE['large-basis-minimal.json'])
        started = time.perf_counter()
        initial = self.build(pages)
        initial_elapsed = time.perf_counter() - started
        self.assertEqual('NEEDS_MAPPING', initial['review']['state'])
        pages = proposed_ready(pages)
        started = time.perf_counter()
        ready = self.build(pages)
        ready_elapsed = time.perf_counter() - started
        self.assertEqual('READY', ready['review']['state'])
        print(f'large-basis NEEDS_MAPPING={initial_elapsed:.3f}s READY={ready_elapsed:.3f}s')
        self.assertLess(initial_elapsed, 10)
        self.assertLess(ready_elapsed, 10)


if __name__ == '__main__':
    unittest.main()
