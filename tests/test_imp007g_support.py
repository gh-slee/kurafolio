"""Independent fixture checks for AC-IMP-007G-01."""

import csv
from decimal import Decimal
import hashlib
import json
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
BUNDLE = ROOT / 'docs/specs/imp-007-r7'
VECTORS_FILE = ROOT / 'tests/fixtures/ingestion/oracle.json'
CATALOG_IDENTITY_FILE = ROOT / 'docs/specs/imp-007-r7-catalog-identity/README.md'
_CATALOG_IDENTITY_FIELDS = {
    'descriptor-snapshot.json': {'plugin_id'},
    'wrapper-snapshot.json': {'installation_id', 'profile_digest'},
}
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


def _supplement_json_block(text):
    if type(text) is not str:
        raise ValueError('Supplement text must be a string')
    lines = text.splitlines()
    fences = [index for index, line in enumerate(lines) if line.startswith('```')]
    if len(fences) != 2:
        raise ValueError('Supplement must contain exactly one fenced json block')
    start, end = fences
    if lines[start] != '```json' or lines[end] != '```' or end <= start:
        raise ValueError('Supplement must contain exactly one fenced json block')
    return '\n'.join(lines[start + 1:end])


def _reject_duplicate_keys(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError(f'Duplicate JSON key: {key}')
        result[key] = value
    return result


def catalog_identity(text=None):
    """Return the supplement's {vector: {field: {'sealed', 'supplement'}}} table."""
    if text is None:
        text = CATALOG_IDENTITY_FILE.read_text(encoding='utf-8')
    table = json.loads(_supplement_json_block(text), object_pairs_hook=_reject_duplicate_keys)
    if type(table) is not dict or set(table) != set(_CATALOG_IDENTITY_FIELDS):
        raise ValueError('Unexpected catalog identity vectors')
    for vector, fields in _CATALOG_IDENTITY_FIELDS.items():
        entries = table[vector]
        if type(entries) is not dict or set(entries) != fields:
            raise ValueError('Unexpected catalog identity fields')
        for field, pair in entries.items():
            if type(pair) is not dict or set(pair) != {'sealed', 'supplement'}:
                raise ValueError('Catalog identity entry must have sealed and supplement')
            if type(pair['sealed']) is not str or type(pair['supplement']) is not str:
                raise ValueError('Catalog identity values must be text')
    return table


def combined_snapshot_vectors(text=None):
    """Return (descriptor, profile) dicts with the supplement identity applied."""
    table = catalog_identity(text)
    vectors = load_vectors()
    descriptor = vectors['descriptor-snapshot.json']
    profile = vectors['wrapper-snapshot.json']
    for name, value in (('descriptor-snapshot.json', descriptor),
                        ('wrapper-snapshot.json', profile)):
        for field, pair in table[name].items():
            if value.get(field) != pair['sealed']:
                raise ValueError(f'Sealed value mismatch: {name} {field}')
            value[field] = pair['supplement']
    if profile['installation_id'] != digest(canonical(descriptor)):
        raise ValueError('Supplement installation_id does not match descriptor')
    body = {key: value for key, value in profile.items() if key != 'profile_digest'}
    if profile['profile_digest'] != digest(canonical(body)):
        raise ValueError('Supplement profile_digest does not match profile')
    return descriptor, profile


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
    instruments = {row[key] for row in rows for key in ('PAYIN_CURRENCY', 'PAYOUT_CURRENCY')}
    # Derive account roles from the observed order flow: a CAD funding account for
    # incoming fiat/funding rows and a crypto delivery account for crypto payouts.
    accounts = set()
    for row in rows:
        if row['ORDER_TYPE'] == 'Funding' or row['PAYIN_METHOD'] != 'CAD Balance':
            accounts.add(('funding', row['PAYIN_CURRENCY']))
        if row['ORDER_TYPE'] == 'Buy Bitcoin' or row['PAYOUT_CURRENCY'] != 'CAD':
            accounts.add(('crypto', 'bullbitcoin'))
    # The example has one funding and one crypto account, with separate scope
    # evidence for those two activity collections and one membership declaration.
    return {
        'accounts': len(accounts), 'instruments': len(instruments),
        'new_mapping_rows': len(accounts) + len(instruments),
        'activity_heads': len({row['ORDER_ID'] for row in rows}),
        'eligible_BUYs': sum(row['ORDER_TYPE'] == 'Buy Bitcoin' for row in rows),
        'source_revisions': len(rows) + len(accounts) + 1,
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


def _oracle_by_acceptance():
    """Index the published r7 elementary oracles by acceptance case ID."""
    result = {}
    for case in json.loads((BUNDLE / 'oracle.json').read_bytes())['cases']:
        for acceptance in case.get('acceptance', ()):
            result.setdefault(acceptance, []).append(case)
    return result


def _eight(value):
    return format(Decimal(value).quantize(Decimal('0.00000001')), 'f')


def _matrix_expected(case_id):
    return matrix()[case_id]['expected']


def _main_expected(case_id):
    """Build the matrix-literal outcome for the main branch of every case.

    For A07-13 to A07-36 the qualitative entries are literal transcriptions from
    the frozen r7 case matrix and oracle, checked only by O4 transcription tests;
    they are not independent derivation. Product verdicts in this file's other
    checks assert observed product values directly.
    """
    vectors = load_vectors()
    if case_id == 'A07-01':
        ws, bull = _public_example('WS'), _public_example('Bull')
        return {
            'Bull': {key: bull[source] for key, source in (
                ('ACCEPT_receipts', 'ACCEPT_receipts'), ('accounts', 'accounts'),
                ('activity_heads', 'activity_heads'), ('eligible_BUYs', 'eligible_BUYs'),
                ('instruments', 'instruments'), ('new_mapping_rows', 'new_mapping_rows'),
                ('outbox', 'outbox'), ('source_revisions', 'source_revisions'))},
            'WS': {key: ws[source] for key, source in (
                ('ACCEPT_receipts', 'ACCEPT_receipts'), ('accounts', 'accounts'),
                ('activity_heads', 'activity_heads'), ('complete_base_heads', 'complete_base_heads'),
                ('instruments', 'instruments'), ('new_mapping_rows', 'new_mapping_rows'),
                ('outbox', 'outbox'), ('positions', 'positions'),
                ('snapshot_heads', 'snapshot_heads'), ('source_revisions', 'source_revisions'))},
            'first_use': 'expected-first-use.json',
            'native_first_use': 'expected-native-first-use.json',
        }
    if case_id == 'A07-02':
        return {
            'exact_replay': dict(DELTA_ZERO),
            'new_duplicate_only': {
                'ACCEPT_audit': 1, 'ACCEPT_receipts': 1, 'accepted_financial_rows': 0,
                'accepted_generation': 0, 'mapping_generation': 0, 'outbox': 0,
                'permanent_evidence': 'See effect-oracles.json: separate accepted_inputs/plans/lineage '
                                      'deltas from source fact rows; actual new Receipt is retained.',
            },
            'parser_reruns': 0,
        }
    if case_id == 'A07-03':
        given = _oracle_by_acceptance()['A07-03'][0]['given']['facts']
        quantities = [Decimal(row['quantity_btc']) for row in given.values()]
        revisions = [row['source_revision'] for row in given.values()]
        return {
            'authoritative_source_ids': sorted(given),
            'future_008_quantity_btc': _eight(sum(quantities)),
            'second_y_added': len(revisions) != len(set(revisions)),
            'unique_BUY_heads': len(set(revisions)),
        }
    if case_id == 'A07-04':
        given = _oracle_by_acceptance()['A07-04'][0]['given']['facts']
        return {
            'first_heads': len(given),
            'future_008_quantity_btc': _eight(sum(Decimal(row['quantity_btc']) for row in given)),
            # Reimporting an existing stable source ID creates no additional fact or head.
            'repeat_fact_delta': len(given) - len({row['id'] for row in given}),
        }
    if case_id == 'A07-05':
        oracle = _oracle_by_acceptance()['A07-05'][0]['expected']
        return {
            'deltas': {
                'ACCEPT_audit': oracle['deltas']['accept_audits'],
                'ACCEPT_receipts': oracle['deltas']['accept_receipts'],
                'accepted_financial_rows': len(oracle.get('new_fact_revision_keys', ())),
                'accepted_generation': oracle['deltas']['accepted_generation'],
                'mapping_generation': oracle['deltas']['mapping_generation'],
                'outbox': oracle['deltas']['financial_outbox'],
            },
            'implicit_merge': oracle['deltas']['accepted_generation'] != 0,
            'state': oracle['state'],
        }
    if case_id == 'A07-06':
        complete = _positions(vectors['snapshot-t2-complete.csv'].encode())
        empty = _positions(vectors['snapshot-t2-empty-complete.csv'].encode())
        t1 = _positions(vectors['snapshot-t1.csv'].encode())
        text = lambda rows: {key: format(value, 'f') for key, value in rows.items()}
        return {
            'T1_retained': bool(t1), 'T2_items': text(complete), 'complete_base': 's2',
            'empty_complete_items': text(empty), 'latest': 's2',
            'stored_synthetic_zero_rows': sum(
                value == 0 for rows in (complete, empty) for value in rows.values()),
        }
    if case_id == 'A07-07':
        t1 = _positions(vectors['snapshot-t1.csv'].encode())
        partial = _positions(vectors['snapshot-t2-partial.csv'].encode())
        empty = _positions(vectors['snapshot-t2-empty-partial.csv'].encode())
        return {
            'B_current': partial.get('B'), 'B_last_seen': format(t1['B'], 'f'),
            'complete_base': vectors['snapshot-t1-minimal.json']['snapshots'][0]['source_id'],
            'disjoint_domains': 'coexist',
            'empty_partial_not_zero': len(empty) == 0 and sum(
                value == 0 for value in partial.values()) == 0,
            'latest': vectors['snapshot-t2-partial-minimal.json']['snapshots'][0]['source_id'],
            'unresolved_overlap': 'CONFLICT',
        }
    if case_id == 'A07-08':
        oracle = {item['id']: item for item in _oracle_by_acceptance()[case_id]}
        older, unlinked = oracle['O07-09']['expected_older'], oracle['O07-09']['expected_unlinked']
        relation = oracle['O07-10']['expected']['a_b_relation']
        correction = oracle['O07-09']['expected_correction']
        # The elementary oracle names snapshots sN; the matrix names them TN.
        matrix_head = lambda value: 'T' + value[1:] if value.startswith('s') else value
        return {
            'corrected_A': correction['A'],
            'corrected_head': matrix_head(correction['head']),
            'equal_offsets': {'equal_instant': 'same instant'}.get(relation, relation),
            'head_after_older': matrix_head(older['head']),
            'invalid_parent_deltas': dict(DELTA_ZERO),
            'older': 'historical_only' if older['new_historical'] else 'current',
            'unlinked_same_time': unlinked['state'],
        }
    if case_id == 'A07-09':
        # O07-11 carries branch keys expected_mirror/expected_independent/expected_unresolved.
        oracle = _oracle_by_acceptance()['A07-09'][0]
        return {
            'display_label_merge': False,
            'independent_economic_groups': oracle['expected_independent']['economic_group_count'],
            'mirror_economic_groups': oracle['expected_mirror']['economic_group_count'],
            'real_accounts': len(set(oracle['given']['connections'])),
            'unresolved': oracle['expected_unresolved']['state'],
        }
    if case_id == 'A07-10':
        expected = _oracle_by_acceptance()['A07-10'][0]['expected']
        return {
            'distinct_instruments': expected['distinct_instrument_mappings'],
            'implicit_network_or_ticker_merge': expected['ticker_only_merge'] or expected['network_collapse'],
        }
    if case_id == 'A07-11':
        o = {item['id']: item for item in _oracle_by_acceptance()['A07-11']}
        records = o['O07-12']['given']['records']
        eligible = sorted(key for key, row in records.items() if row['kind'] == 'BUY')
        extras = sorted(set(eligible) | set(o['O07-01']['given']['facts']))
        fee = o['O07-22']['expected']
        return {
            'base_eligible': eligible,
            'extra_independent_eligible': extras,
            'fee_cost_double_add': not (fee['fee_flags'][0] and fee['fee_flags'][1]),
            'future_base_btc': o['O07-12']['expected']['future_008_quantity_btc'],
            'future_extra_btc': o['O07-01']['expected']['future_008_quantity_btc'],
            'inferred_contribution': o['O07-12']['expected']['contribution_inference'],
            'transfer_balance_funding_extra_buy': any(
                records[key]['kind'] == 'BUY' for key in ('t', 'b', 'f')),
            'unlinked_cancel': o['O07-13']['expected_unlinked_cancel']['state'],
        }
    if case_id == 'A07-12':
        o = {item['id']: item for item in _oracle_by_acceptance()['A07-12']}
        return {
            'fees_null_is_empty': o['O07-14']['expected']['fees'] is not None,
            'invented_timestamp': o['O07-10']['expected']['invented_midnight'],
            'lifecycle_exact': 'fixture typed fields',
            'null_is_zero': o['O07-14']['expected']['cost'] == '0',
            'one_sat': o['O07-15']['given']['whole_sat'],
            'subsat': o['O07-15']['expected']['sub_sat'],
        }
    if case_id == 'A07-13':
        return {
            'PULL_API': 'unavailable', 'reference_calls': 0, 'renderer_calls': 0,
            'supported_CSV': 'accepts facts only', 'unknown_format': 'rejected',
            'unsupported_profile': 'unavailable',
        }
    if case_id == 'A07-14':
        return {
            'compatible_mapping': 'new immutable plan/digest without child call',
            'legacy_archive_reconstructed': False,
            'real_reparse': 'new raw upload required',
        }
    if case_id == 'A07-15':
        return {'caller_financial_json': 'REJECTED', 'cross_scope': 'REJECTED',
                'deltas': dict(DELTA_ZERO)}
    if case_id == 'A07-16':
        return {'deltas': dict(DELTA_ZERO), 'new_effect': 'import_stale',
                'old_matching_receipt': 'historical replay allowed after current auth'}
    if case_id == 'A07-17':
        return {'deltas': dict(DELTA_ZERO), 'new_effect': 'import_stale',
                'old_plan_recomputed': False}
    if case_id == 'A07-18':
        return {'deltas': dict(DELTA_ZERO), 'expiry_equality': 'expired',
                'new_effect': 'DENIED', 'private_error_body': False}
    if case_id == 'A07-19':
        return {'cross_scope_rows': 0, 'foreign_missing_status': 'same nondisclosing result',
                'stale_role_or_scope': False}
    if case_id == 'A07-20':
        return {'admissible_effects': 1, 'cancel_first': 'CANCELLED/no ACCEPT effect',
                'commit_first': 'COMMITTED/original receipt', 'late_worker': 'DENIED',
                'same_op_receipts': 1}
    if case_id == 'A07-21':
        return {'changed_payload': 'operation_conflict',
                'fresh_GET': 'historical receipt allowed', 'old_realm_POST': 'no effect',
                'same_realm_authenticated_retry': 'original bytes/zero new effect'}
    if case_id == 'A07-22':
        return {'deltas': dict(DELTA_ZERO), 'financial_relations': 'EXACT_PRESTATE'}
    if case_id == 'A07-23':
        return {'attempt_max': 3, 'new_invalid_effect': False, 'total_deadline_s': 20,
                'wrap': False}
    if case_id == 'A07-24':
        o = _oracle_by_acceptance()['A07-24'][0]['expected']
        return {'blocked_set_deltas': dict(DELTA_ZERO),
                'hidden_partial_acceptance': o['deltas']['accepted_generation'] != 0,
                'mixed_duplicate_new': 'single ACCEPT receipt/event and one accepted-generation increment'}
    if case_id == 'A07-25':
        o = {item['id']: item for item in _oracle_by_acceptance()['A07-25']}
        return {'old_fence_publish': False, 'proven_stage': 'recover by digest within TTL',
                'terminal_revival': False, 'unproven_raw': 'reupload_required'}
    if case_id == 'A07-26':
        o = _oracle_by_acceptance()['A07-26'][0]['expected']
        return {'allowed_typed_values': 'exact retained', 'expired_live_payloads': 'purged',
                'forbidden_canaries_in_DB_WAL_dump_logs_backups':
                    o['forbidden_canary_occurrences_in_durable_surfaces'],
                'historical_backup_erasure_claim': False,
                'raw_durable_writes': o['raw_blob_writes'],
                'raw_insert_then_delete_allowed': False}
    if case_id == 'A07-27':
        return {'arbitrary_file_read': False, 'deltas': dict(DELTA_ZERO),
                'private_path_or_payload_response': False}
    if case_id == 'A07-28':
        limits = _oracle_by_acceptance()['A07-28'][0]
        return {
            'bad_framing': 400, 'decode_overflowed_output': False, 'encoding_type': 415,
            'missing_CL': 411, 'oversize': 413, 'payload_limit_bytes': 4194304,
            'raw_limit_bytes': limits['given']['raw_max_bytes'], 'timeout': 408,
        }
    if case_id == 'A07-29':
        return {'API_Docker_socket': False, 'missing_control': 'readiness fail',
                'required_denials': 'all verified', 'untested_platform': 'NOT_RUN',
                'worker_Docker_socket': False}
    if case_id == 'A07-30':
        return {'CPU_rlimit_s': 2, 'PIDs': 16, 'memory_MiB': 256,
                'owned_descendants_reaped': True,
                'quota_released_after_failed_cleanup': False, 'stderr_bytes': 65536,
                'unrelated_child_touched': False, 'wall_s': 10}
    if case_id == 'A07-31':
        return {'arbitrary_pull_build': False, 'journal_financial_bytes': 0,
                'same_start_context': 'one child/status recovery only',
                'unauthorized_launches': 0, 'wrong_child_cancel': False}
    if case_id == 'A07-32':
        return {'frozen_source_bytes': 'unchanged', 'legacy_archive_cleanup': False,
                'new_profile_automatic_enable': False, 'old_behavior_regression': False}
    if case_id == 'A07-33':
        return {'auto_repair_or_stamp': False, 'direct_reader_financial_write': False,
                'drift_ready': False, 'immutable_history_rewrite': False,
                'only_exact_declared_grants': 'allowed'}
    if case_id == 'A07-34':
        return {'accepted_input_plan_bytes': 'exact dump', 'bad_target_ready': False,
                'distinct_new_realms': True, 'expired_unaccepted_payloads': 'purged before ready',
                'later_write_invented': False, 'old_forms_jobs_sessions': 'invalid'}
    if case_id == 'A07-35':
        return {'accepted_effect': 'preserved', 'financial_outbox_per_effect': 1,
                'render_inside_commit': False, 'second_acceptance': False}
    if case_id == 'A07-36':
        limits = _oracle_by_acceptance()['A07-36'][0]
        return {'instance_parallel': limits['given']['instance_parallel_max'],
                'no_float_finance': True,
                'rate_reset_releases_live_storage': limits['release_on_cleanup_failure'],
                'raw_or_secret_error_copy': False,
                'same_user_parallel': limits['given']['user_parallel_max'],
                'sets_instance': 64, 'sets_user': 8}
    raise KeyError(case_id)


def a07_11_chain():
    o = {item['id']: item for item in _oracle_by_acceptance()['A07-11']}
    return {
        'unlinked_cancel_deltas': o['O07-13']['expected_unlinked_cancel']['deltas'],
        'chain_after_each': o['O07-13']['expected_after_each'],
    }
def expected(case_id, branch='main'):
    """Derive expected outcomes from independent inputs."""
    if branch == 'main':
        return _main_expected(case_id)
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
