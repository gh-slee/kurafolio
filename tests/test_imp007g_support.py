"""Independent fixture checks for AC-IMP-007G-01."""

import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / 'docs/specs/imp-007-r7'
VECTORS_FILE = ROOT / 'tests/fixtures/ingestion/oracle.json'
INDEX_DIGEST = '75a859f65d7ee4564a20220b756b88ff44cf4449644167e2df2a87fd081e7fe7'
DELTA_ZERO = {
    'ACCEPT_audit': 0, 'ACCEPT_receipts': 0, 'accepted_financial_rows': 0,
    'accepted_generation': 0, 'mapping_generation': 0, 'outbox': 0,
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def canonical(value):
    """Encode contract JSON without floats or coercion of object keys."""
    def check(node):
        if type(node) is dict:
            for key, child in node.items():
                if type(key) is not str:
                    raise TypeError('JSON object key must be text')
                check(child)
        elif type(node) is list:
            for child in node:
                check(child)
        elif node is not None and type(node) not in (str, int, bool):
            raise TypeError('Unsupported canonical JSON value')

    check(value)
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(',', ':'), allow_nan=False).encode('utf-8')


def bundle_hashes():
    index = (BUNDLE / 'README.md').read_bytes()
    if digest(index) != INDEX_DIGEST:
        raise ValueError('Unexpected r7 bundle index digest')
    hashes = {}
    for line in index.decode('utf-8').splitlines():
        if line.startswith('| ['):
            name = line.split('](', 1)[1].split(')', 1)[0]
            published = line.split('`')[-2]
            observed = digest((BUNDLE / name).read_bytes())
            if observed != published:
                raise ValueError(f'Unexpected r7 bundle digest: {name}')
            hashes[name] = observed
    return hashes


def load_vectors():
    return json.loads(VECTORS_FILE.read_bytes())


def matrix():
    return {case['acceptance_id']: case for case in
            json.loads((BUNDLE / 'fixtures/case-matrix.json').read_bytes())['cases']}


def elementary_oracles():
    return {case['id']: case for case in json.loads((BUNDLE / 'oracle.json').read_bytes())['cases']}


_CONNECTION = '10000000-0000-4000-8000-000000000030'
_SECOND_CONNECTION = '10000000-0000-4000-8000-000000000031'
_VARIANTS = {
    # Each pair is (scope tag, category, local IDs, identity suffix, connection).
    'V1': (('category', 'SECURITY', (), 'security', _CONNECTION),
           ('category', 'CASH', (), 'cash', _CONNECTION)),
    'V2': (('instruments', None, ('0',), 'a', _CONNECTION),
           ('instruments', None, ('1',), 'b', _CONNECTION)),
    'V3': (('instruments', None, ('0', '1'), 'ab', _CONNECTION),
           ('instruments', None, ('0',), 'a', _SECOND_CONNECTION)),
    'V4': (('category', 'SECURITY', (), 'security', _CONNECTION),
           ('instruments', None, ('0',), 'a', _SECOND_CONNECTION)),
    'V5': (('instruments', None, ('0', '1'), 'ab', _CONNECTION),
           ('instruments', None, ('0',), 'a', _CONNECTION)),
}
_COMPLETE_VARIANTS = {
    'C1': ('snapshot-t2-complete', ('category', 'SECURITY', (), 'security', _CONNECTION)),
    'C2': ('snapshot-t2-empty-complete', ('category', 'CASH', (), 'cash', _CONNECTION)),
    'C3': ('snapshot-t2-complete', ('instruments', None, ('0',), 'a', _CONNECTION)),
    'C4': ('snapshot-t2-empty-complete', ('instruments', None, ('1',), 'b', _CONNECTION)),
}


def _snapshot_variant(fixtures, stem, spec):
    tag, category, local_ids, suffix, connection = spec
    scope_id, observation_id = 'positions-' + suffix, 's2-' + suffix
    raw = fixtures[stem + '.csv'].encode('utf-8')
    minimal = fixtures[stem + '-minimal.json']
    discovery = fixtures[stem + '-discovery.json']
    domain = discovery['domain']
    if domain != fixtures[stem + '-native.json']:
        raise ValueError('Snapshot domain and discovery fixture disagree')
    native_refs = {}
    for index, (local, native) in enumerate(zip(minimal['assets'], domain['instruments'], strict=True)):
        if local['local_id'] != str(index) or any(
                local[key] != native[key] for key in ('ticker', 'mic', 'currency', 'kind')):
            raise ValueError('Snapshot instrument references are not one-to-one')
        native_refs[str(index)] = native['id']
    if len({item['value'] for item in native_refs.values()}) != len(native_refs):
        raise ValueError('Snapshot instrument references are not unique')

    common = {'scope_id': scope_id, 'observation_id': observation_id}
    minimal['coverage'][0].update(common, instrument_scope={
        'tag': tag, 'category': category, 'asset_local_ids': list(local_ids),
    })
    for row in minimal['snapshots']:
        row['source_id'] = observation_id
    for row in minimal['records']:
        row['identity']['observation_id'] = observation_id

    domain['coverage'][0].update(common, instrument_scope={
        'tag': tag, 'category': category,
        'instruments': sorted((native_refs[key] for key in local_ids), key=lambda ref: ref['value']),
    })
    connection_refs = [row['id'] for row in domain['connections']]
    connection_refs.extend(row['connection'] for row in domain['aliases'])
    connection_refs.extend(row['connection'] for row in domain['coverage'])
    for row in domain['snapshots']:
        row['source_id'] = observation_id
        connection_refs.append(row['connection'])
        for link in row['coverage']:
            selector = link['selector']
            selector.update(source_id=scope_id, observation_id=observation_id)
            connection_refs.append(selector['connection'])
        for item in row['items']:
            selector = item['identity']['source']
            selector['observation_id'] = observation_id
            connection_refs.append(selector['connection'])
    for ref in connection_refs:
        if ref['value'] != _CONNECTION:
            raise ValueError('Unexpected snapshot connection reference')
        ref['value'] = connection

    raw_digest = digest(raw)
    if raw_digest != minimal['provenance']['raw_sha256'] or raw_digest != domain['provenance']['raw_sha256']:
        raise ValueError('Snapshot raw digest mismatch')
    payload = canonical(discovery)
    minimal['provenance']['discovery_sha256'] = digest(payload)
    context = fixtures['snapshot-seed-t2-context.json']
    context['namespace']['connection_id'] = connection
    return {
        'raw': raw, 'raw_digest': raw_digest, 'discovery': discovery,
        'discovery_digest': digest(payload), 'minimal': minimal,
        'stage_digest': digest(canonical(minimal)), 'context': context,
        'context_digest': digest(canonical(context)),
    }


def materialize(case_id, branch):
    """Materialize the planner-authored snapshot scope branches in memory."""
    if case_id == 'A07-06' and branch in _COMPLETE_VARIANTS:
        stem, spec = _COMPLETE_VARIANTS[branch]
        return (_snapshot_variant(load_vectors(), stem, spec),)
    if case_id != 'A07-07' or branch not in _VARIANTS:
        raise KeyError((case_id, branch))
    first, second = _VARIANTS[branch]
    return (_snapshot_variant(load_vectors(), 'snapshot-t2-partial', first),
            _snapshot_variant(load_vectors(), 'snapshot-t2-empty-partial', second))


def _positions(raw):
    return {row['symbol']: Decimal(row['quantity'])
            for row in csv.DictReader(raw.decode('utf-8').splitlines()) if row['symbol']}


def _member_effects(minimal):
    return {
        'foundation_accounts': len(minimal['accounts']),
        'foundation_instruments': len(minimal['assets']),
        'foundation_issuers': len(minimal['issuers']),
        'mappings': sum(len(minimal[key]) for key in ('accounts', 'assets', 'issuers')),
        'source_revisions': (sum(len(minimal[key]) for key in ('records', 'snapshots', 'coverage'))
                             + int(minimal['membership'] is not None)),
        'snapshot_heads': sum(row['kind'] == 'holdings' for row in minimal['coverage']),
        'activity_heads': sum(row['record_type'] == 'activity' for row in minimal['records']),
    }


def _public_rows(index):
    source = load_vectors()['builtin-inputs.json']['inputs'][index]
    raw = (ROOT / source['path']).read_bytes()
    if (len(raw), digest(raw)) != (source['bytes'], source['sha256']):
        raise ValueError(f'Public example changed: {source["path"]}')
    return list(csv.DictReader(raw.decode('utf-8').splitlines()))


def _public_example(branch):
    if branch == 'WS':
        rows = _public_rows(0)
        positions = [row for row in rows if row['Account Number']]
        accounts = {row['Account Number'] for row in positions}
        instruments = {(row['Symbol'], row['MIC'], row['Market Value Currency'])
                       for row in positions}
        # One coverage observation/head per account, one snapshot header for
        # the export's single as-of observation, and one membership declaration.
        return {
            'accounts': len(accounts), 'instruments': len(instruments),
            'new_mapping_rows': len(accounts) + len(instruments), 'positions': len(positions),
            'snapshot_heads': len(accounts), 'complete_base_heads': 0, 'activity_heads': 0,
            'source_revisions': len(positions) + len(accounts) + 1 + 1,
            'ACCEPT_receipts': 1, 'outbox': 1,
        }
    rows = [row for row in _public_rows(1) if row['ORDER_STATUS'] == 'Completed']
    kinds = {row['ORDER_TYPE'] for row in rows}
    instruments = {row[key] for row in rows for key in ('PAYIN_CURRENCY', 'PAYOUT_CURRENCY')}
    # The example has one funding and one crypto account, with separate scope
    # evidence for those two activity collections and one membership declaration.
    return {
        'accounts': len(kinds), 'instruments': len(instruments),
        'new_mapping_rows': len(kinds) + len(instruments),
        'activity_heads': len({row['ORDER_ID'] for row in rows}),
        'eligible_BUYs': sum(row['ORDER_TYPE'] == 'Buy Bitcoin' for row in rows),
        'source_revisions': len(rows) + len(kinds) + 1,
        'ACCEPT_receipts': 1, 'outbox': 1,
    }


def _first_use(branch):
    if branch in ('WS', 'Bull'):
        return _public_example(branch)
    vectors = load_vectors()
    if branch in ('first_use', 'native_first_use'):
        effects = _member_effects(vectors['minimal-parser2.json' if branch == 'first_use'
                                          else 'minimal-native.json'])
        return {**effects, 'lineage': effects['source_revisions'],
                'accepted_generation_delta': 1, 'mapping_generation_delta': 1}
    if branch not in ('mixed', 'four'):
        raise KeyError(('A07-01', branch))
    base = [_member_effects(vectors[name]) for name in
            ('minimal-parser2.json', 'snapshot-t2-complete-minimal.json')]
    totals = {key: sum(member[key] for member in base) for key in base[0]}
    totals.update(accepted_inputs=len(base), accepted_plans=1, authority_links=0,
                  receipts=1, audit=1, outbox=1, lineage=totals['source_revisions'])
    if branch == 'four':
        for source in map(_public_example, ('WS', 'Bull')):
            for dest, key in (
                    ('foundation_accounts', 'accounts'), ('foundation_instruments', 'instruments'),
                    ('mappings', 'new_mapping_rows'), ('source_revisions', 'source_revisions'),
                    ('snapshot_heads', 'snapshot_heads'), ('activity_heads', 'activity_heads')):
                totals[dest] += source.get(key, 0)
        totals.update(accepted_inputs=4, lineage=totals['source_revisions'])
    return {'inserted_rows': totals, 'accepted_generation_delta': 1, 'mapping_generation_delta': 1}


def expected(case_id, branch):
    """Derive expected outcomes from independent inputs."""
    if case_id == 'A07-01':
        return _first_use(branch)
    members = materialize(case_id, branch)
    seed = load_vectors()
    prior = _positions(seed['snapshot-t1.csv'].encode('utf-8'))
    prior_head = seed['snapshot-t1-minimal.json']['snapshots'][0]['source_id']
    if case_id == 'A07-06':
        member, = members
        source_id = member['minimal']['snapshots'][0]['source_id']
        return {
            'latest': source_id, 'complete_base': source_id, 'items': _positions(member['raw']),
            'all_latest': prior_head, 'all_items': prior, 'stored_synthetic_zero_rows': 0,
        }
    first, second = members
    scope1, scope2 = (row['minimal']['coverage'][0]['instrument_scope']
                      for row in (first, second))
    category_disjoint = (scope1['tag'] == scope2['tag'] == 'category'
                         and scope1['category'] != scope2['category'])
    explicit_disjoint = (scope1['tag'] == scope2['tag'] == 'instruments'
                         and set(scope1['asset_local_ids']).isdisjoint(scope2['asset_local_ids']))
    if not (category_disjoint or explicit_disjoint):
        return {'set_1': 'COMMITTED', 'set_2': 'CONFLICT', 'set_2_deltas': dict(DELTA_ZERO)}
    return {
        'set_1': 'COMMITTED', 'set_2': 'COMMITTED', 'receipts_per_set': (1, 1),
        'partial_heads': tuple(row['minimal']['snapshots'][0]['source_id']
                               for row in (first, second)),
        'complete_base': prior_head,
        'A_latest': _positions(first['raw'])['A'], 'B_current': None, 'B_last_seen': prior['B'],
        'empty_items': _positions(second['raw']),
        'stored_synthetic_zero_rows': 0,
    }
