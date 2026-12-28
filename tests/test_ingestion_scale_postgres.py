"""IMP-117 measuring and differential acceptance on synthetic PostgreSQL 18.

Acceptance IDs: AC-IMP-117-01, AC-IMP-117-02, AC-IMP-117-03, AC-IMP-117-04,
AC-IMP-117-06, AC-IMP-117-07.

All files are synthetic. The PostgreSQL suite is opt-in with
KURAFOLIO_INGESTION_TEST=1 and uses the isolated fixture of
tests/test_account_closures_postgres.py. The accepted-content comparator has
one no-Docker unit case.
"""
from __future__ import annotations

import base64
from collections import defaultdict
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
import json
import os
import secrets
import time
from types import SimpleNamespace
import unittest
import uuid

from kurafolio.ingestion.codec import encode, validate
from kurafolio.ingestion.worker_sql import REQUEST_TIMEOUT_MS, WorkerCallError

from test_account_closures_postgres import (
    ClosureImportPostgresTests, holdings_minimal,
)


PEAK_KIB = 524_288
LIMIT_MODE_ENV = 'KURAFOLIO_INGESTION_SCALE_LIMITS'
DEFAULT_WORKER_LIMIT_S = 15.0
DEFAULT_GATEWAY_LIMIT_S = 2.5
SHIPPED_WORKER_LIMIT_S = REQUEST_TIMEOUT_MS / 1000.0
# IngestionStore._run caps each gateway statement at min(5000, remaining) ms.
SHIPPED_GATEWAY_LIMIT_S = 5.0


def scale_limits(environ=None):
    """Return (mode, worker limit seconds, gateway limit seconds)."""
    environ = os.environ if environ is None else environ
    mode = environ.get(LIMIT_MODE_ENV)
    if mode is None:
        return 'headroom', DEFAULT_WORKER_LIMIT_S, DEFAULT_GATEWAY_LIMIT_S
    if mode == 'shipped':
        return 'shipped', SHIPPED_WORKER_LIMIT_S, SHIPPED_GATEWAY_LIMIT_S
    raise ValueError(f'{LIMIT_MODE_ENV} must be unset or "shipped", got {mode!r}')


LIMIT_MODE, WORKER_LIMIT_S, GATEWAY_LIMIT_S = scale_limits()
OLD_PREPARE_HEADS = 8_000
D5_LIMIT_MIB = 1_792
OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'


def _json_key(value):
    return json.dumps(value, sort_keys=True, separators=(',', ':'), default=str)


def _account_natural(row):
    return [row.get('source_account_key'), row.get('label'), row.get('category'), row.get('role')]


def _asset_natural(row):
    return [row.get('kind'), row.get('currency'), row.get('ticker'), row.get('mic'),
            row.get('symbol'), row.get('network'), row.get('settlement_identity')]


def _distinct_positions(minimal):
    """Give every position its own values derived from its (account, asset) pair."""
    accounts = {row['local_id']: row for row in minimal['accounts']}
    assets = {row['local_id']: row for row in minimal['assets']}
    pairs = sorted({(row['source_account_local_id'], row['asset_local_id'])
                    for row in minimal['records'] if row.get('record_type') == 'position'},
                   key=lambda pair: _json_key([_account_natural(accounts[pair[0]]),
                                               _asset_natural(assets[pair[1]])]))
    ordinals = {pair: number for number, pair in enumerate(pairs, start=1)}
    for row in minimal['records']:
        if row.get('record_type') != 'position':
            continue
        number = ordinals[(row['source_account_local_id'], row['asset_local_id'])]
        row['quantity'] = f'{number}.2500'
        market = row.get('market_value')
        currency = market.get('currency') if isinstance(market, dict) else 'CAD'
        row['market_value'] = {'amount': f'{number}.5000', 'currency': currency}
        for field, fraction in (('cost_native', '7500'), ('cost_cad', '1250')):
            existing = row.get(field)
            cost_currency = existing.get('currency') if isinstance(existing, dict) else currency
            row[field] = {'amount': f'{number}.{fraction}', 'currency': cost_currency}
    return minimal


def _file_minimal(name, groups, *, day=1):
    return _distinct_positions(holdings_minimal(name, groups, day=day))


def rows_file(accounts, tickers, *, name='rows', day=1, full=None):
    """One all-scope snapshot per account.

    With 16 accounts and 61 tickers the default is eight accounts with all 61
    tickers and eight with the first 60, paired two and two inside every block
    of four accounts for split_file. Pass full=N for N full-ticker accounts
    followed by the rest with the first 60.
    """
    if isinstance(tickers, int):
        tickers = tuple(f'T{number:03}' for number in range(tickers))
    tickers = tuple(tickers)
    if isinstance(accounts, int):
        labels = [f'Account {number:02}' for number in range(accounts)]
    else:
        labels = list(accounts)
    if full is None:
        full = 8 if len(labels) == 16 and len(tickers) == 61 else len(labels)
    groups = []
    for index, label in enumerate(labels):
        if len(labels) == 16 and full == 8 and len(tickers) == 61:
            use_full = index % 4 < 2
        else:
            use_full = index < full
        chosen = tickers if use_full else tickers[:60]
        groups.append([(label, 'all', chosen)])
    return _file_minimal(name, groups, day=day)


def snapshots_file(accounts, tickers, *, name='snapshots', day=1):
    """One instruments-scope snapshot per (account, ticker)."""
    if isinstance(accounts, int):
        labels = [f'Account {number:02}' for number in range(accounts)]
    else:
        labels = list(accounts)
    if isinstance(tickers, int):
        tickers = tuple(f'T{number:03}' for number in range(tickers))
    tickers = tuple(tickers)
    groups = [[(label, 'instruments', (ticker,))] for label in labels for ticker in tickers]
    return _file_minimal(name, groups, day=day)


def file_counts(minimal):
    rows = len(minimal['records']) + len(minimal['coverage']) + len(minimal['snapshots'])
    if minimal['membership'] is not None:
        rows += 1
    snapshots = len(minimal['snapshots'])
    mappings = len(minimal['accounts']) + len(minimal['assets']) + len(minimal['issuers'])
    return rows, snapshots, mappings


def split_file(minimal, groups):
    """Derive split Minimals by account, renumbering only local IDs and references."""
    subfiles = []
    for group in groups:
        def matches(row, key):
            return key in (row['local_id'], row['label'], row['source_account_key'])
        selected = [next(row for row in minimal['accounts'] if matches(row, key)) for key in group]
        old_accounts = {row['local_id'] for row in selected}
        account_map = {row['local_id']: str(index) for index, row in enumerate(selected)}
        record_by_id = {row['local_id']: row for row in minimal['records']}
        coverage_by_id = {row['local_id']: row for row in minimal['coverage']}
        kept_snapshots, used_records, used_coverage = [], set(), set()
        for snapshot in minimal['snapshots']:
            snapshot_accounts = [local for local in snapshot['account_local_ids'] if local in old_accounts]
            if not snapshot_accounts:
                continue
            positions = [local for local in snapshot['position_local_ids']
                         if record_by_id[local]['source_account_local_id'] in old_accounts]
            coverages = [local for local in snapshot['coverage_local_ids']
                         if coverage_by_id[local]['account_local_id'] in old_accounts]
            used_records.update(positions)
            used_coverage.update(coverages)
            kept_snapshots.append((snapshot, snapshot_accounts, positions, coverages))
        records = [row for row in minimal['records'] if row['local_id'] in used_records]
        coverages = [row for row in minimal['coverage'] if row['local_id'] in used_coverage]
        used_assets = {row['asset_local_id'] for row in records}
        for row in coverages:
            used_assets.update(row['instrument_scope']['asset_local_ids'])
        assets = [row for row in minimal['assets'] if row['local_id'] in used_assets]
        asset_map = {row['local_id']: str(index) for index, row in enumerate(assets)}
        record_map = {row['local_id']: str(index) for index, row in enumerate(records)}
        coverage_map = {row['local_id']: str(index) for index, row in enumerate(coverages)}

        new_accounts = []
        for index, row in enumerate(selected):
            copy = deepcopy(row)
            copy['local_id'] = str(index)
            new_accounts.append(copy)
        new_assets = []
        for index, row in enumerate(assets):
            copy = deepcopy(row)
            copy['local_id'] = str(index)
            new_assets.append(copy)
        new_records = []
        for index, row in enumerate(records):
            copy = deepcopy(row)
            copy['local_id'] = str(index)
            copy['source_account_local_id'] = account_map[row['source_account_local_id']]
            copy['asset_local_id'] = asset_map[row['asset_local_id']]
            for leg in copy.get('legs') or ():
                leg['account_local_id'] = account_map[leg['account_local_id']]
                leg['asset_local_id'] = asset_map[leg['asset_local_id']]
            for fee in copy.get('fees') or ():
                fee['account_local_id'] = account_map[fee['account_local_id']]
                fee['asset_local_id'] = asset_map[fee['asset_local_id']]
            if copy.get('lifecycle') is not None:
                for key in ('payin', 'payout'):
                    copy['lifecycle'][key]['asset_local_id'] = asset_map[
                        copy['lifecycle'][key]['asset_local_id']]
            new_records.append(copy)
        new_coverages = []
        for index, row in enumerate(coverages):
            copy = deepcopy(row)
            copy['local_id'] = str(index)
            copy['account_local_id'] = account_map[row['account_local_id']]
            scope = copy['instrument_scope']
            scope['asset_local_ids'] = [asset_map[local] for local in scope['asset_local_ids']]
            new_coverages.append(copy)
        new_snapshots = []
        for index, (row, snapshot_accounts, positions, coverages_in) in enumerate(kept_snapshots):
            copy = deepcopy(row)
            copy['local_id'] = str(index)
            copy['account_local_ids'] = [account_map[local] for local in snapshot_accounts]
            copy['position_local_ids'] = [record_map[local] for local in positions]
            copy['coverage_local_ids'] = [coverage_map[local] for local in coverages_in]
            new_snapshots.append(copy)
        result = {
            'version': minimal['version'],
            'provenance': deepcopy(minimal['provenance']),
            'accounts': new_accounts,
            'assets': new_assets,
            'issuers': deepcopy(minimal['issuers']),
            'membership': deepcopy(minimal['membership']),
            'coverage': new_coverages,
            'snapshots': new_snapshots,
            'records': new_records,
        }
        if result['membership'] is not None:
            result['membership']['account_local_ids'] = [
                account_map[local] for local in result['membership']['account_local_ids']
                if local in account_map]
        validate(result, 'Minimal')
        subfiles.append(result)
    return subfiles


def assert_distinct_values(test, minimal, label=''):
    positions = [row for row in minimal['records'] if row.get('record_type') == 'position']
    quantities = [row['quantity'] for row in positions]
    values = [row['market_value']['amount'] for row in positions]
    costs = [row['cost_native']['amount'] for row in positions]
    costs_cad = [row['cost_cad']['amount'] for row in positions]
    for name, items in (('quantity', quantities), ('market_value', values),
                        ('cost_native', costs), ('cost_cad', costs_cad)):
        test.assertEqual(len(items), len(set(items)), f'{label} duplicate {name}')


def _normalize_typed(typed, minimal):
    accounts = {row['local_id']: row['source_account_key'] for row in minimal['accounts']}
    assets = {row['local_id']: _asset_natural(row) for row in minimal['assets']}
    records = {row['local_id']: row for row in minimal['records']}
    coverages = {row['local_id']: row for row in minimal['coverage']}

    def record_key(row):
        identity = row.get('identity') or {}
        key = ['record', row.get('record_type'), identity.get('source_id'),
               identity.get('observation_id'), identity.get('revision'),
               accounts.get(row.get('source_account_local_id')),
               assets.get(row.get('asset_local_id'))]
        if row.get('record_type') == 'activity':
            legs = sorted(([accounts.get(leg.get('account_local_id')),
                            assets.get(leg.get('asset_local_id')), leg.get('role')]
                           for leg in row.get('legs') or ()), key=_json_key)
            key.append(legs)
        return key

    def coverage_key(row):
        scope = row.get('instrument_scope') or {}
        return ['coverage', row.get('kind'), row.get('scope_id'), row.get('observation_id'),
                row.get('revision'), accounts.get(row.get('account_local_id')),
                sorted((assets.get(local) for local in scope.get('asset_local_ids') or ()),
                       key=_json_key)]

    def convert(value):
        if isinstance(value, dict):
            out = {}
            for key, item in value.items():
                if key == 'local_id':
                    continue
                if key in ('source_account_local_id', 'account_local_id'):
                    out[key] = accounts.get(item, item)
                elif key == 'asset_local_id':
                    out[key] = assets.get(item, item)
                elif key == 'account_local_ids':
                    out[key] = sorted((accounts.get(local, local) for local in item), key=_json_key)
                elif key == 'asset_local_ids':
                    out[key] = sorted((assets.get(local, local) for local in item), key=_json_key)
                elif key == 'position_local_ids':
                    out[key] = sorted((record_key(records[local]) for local in item), key=_json_key)
                elif key == 'coverage_local_ids':
                    out[key] = sorted((coverage_key(coverages[local]) for local in item),
                                      key=_json_key)
                else:
                    out[key] = convert(item)
            return out
        if isinstance(value, list):
            return [convert(item) for item in value]
        return value

    return convert(typed)


def normalized_source_entry(collection, source_revision, source_change, accepted_change,
                            typed, minimal):
    return (collection, source_revision, source_change, accepted_change,
            _json_key(_normalize_typed(typed, minimal)))


def _money_content(value):
    return None if value is None else (value.amount, value.currency)


def accepted_state_content(state):
    instruments = {}
    for head in state.holdings:
        for position in head.positions:
            instruments[position.instrument.id] = _asset_natural({
                'kind': position.instrument.kind, 'currency': position.instrument.currency,
                'ticker': position.instrument.ticker, 'mic': position.instrument.mic,
                'symbol': position.instrument.symbol, 'network': position.instrument.network,
                'settlement_identity': position.instrument.settlement_identity})
    account_map = defaultdict(list)
    for head in state.holdings:
        scope = head.scope
        scope_key = (scope.get('tag'), scope.get('category'),
                     tuple(sorted((instruments.get(item, ['unknown', item])
                                   for item in scope.get('instrument_ids') or ()),
                                  key=_json_key)))
        positions = []
        for position in head.positions:
            instrument = position.instrument
            positions.append((
                instrument.kind, instrument.currency, instrument.ticker, instrument.mic,
                instrument.symbol, instrument.network, position.quantity,
                _money_content(position.market_value), _money_content(position.cost_native),
                _money_content(position.cost_cad), _json_key(position.observed_at),
                tuple(sorted(position.unsupported_reasons))))
        positions.sort(key=_json_key)
        heads = (scope_key, _json_key(head.observed_at), head.coverage_status, tuple(positions))
        account_key = (head.account.label, head.account.category, head.account.role)
        account_map[account_key].append(heads)
    return tuple(sorted(
        (key, tuple(sorted(heads, key=_json_key))) for key, heads in account_map.items()))


def accepted_content_parts(state, source_rows):
    """Build both accepted-content values without database access."""
    sources = tuple(sorted(
        normalized_source_entry(collection, source_revision, source_change, accepted_change,
                                typed, minimal)
        for collection, source_revision, source_change, accepted_change, typed, minimal
        in source_rows))
    return accepted_state_content(state), sources


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion scale acceptance')
class IngestionScalePostgresTests(ClosureImportPostgresTests):
    """Measured supported-size sets and refusal boundaries (AC-01, 02, 03)."""

    @contextmanager
    def measured(self, phase, *, rows, snapshots):
        starts = {pid: len(calls) for pid, calls in self.memory.calls.items()}
        record = {}
        try:
            yield record
        finally:
            calls = []
            for pid, history in self.memory.calls.items():
                calls.extend(history[starts.get(pid, 0):])
            functions = {}
            for role, name, peak, elapsed, sqlstate, closing, reading in calls:
                item = functions.setdefault(name, {'calls': 0, 'total': 0.0, 'max': 0.0,
                                                   'peak': 0, 'bound': 0, 'roles': set()})
                item['calls'] += 1
                item['total'] += elapsed
                item['max'] = max(item['max'], elapsed)
                item['peak'] = max(item['peak'], peak)
                item['bound'] = max(item['bound'], reading['bound_kib'])
                item['roles'].add(role)
            max_s = max((item['max'] for item in functions.values()), default=0.0)
            peak = max((item['peak'] for item in functions.values()), default=0)
            bound = max((item['bound'] for item in functions.values()), default=0)
            basis_s = self.basis_seconds if phase.startswith('prepare') else 0.0
            record.update(calls=calls, functions=functions, max_s=max_s, peak_kib=peak,
                          bound_kib=bound, basis_s=basis_s)
            print(f'IMP-117 row={self._testMethodName} phase={phase} rows={rows} '
                  f'snapshots={snapshots} max_s={max_s:.3f} peak_kib={peak} '
                  f'bound_kib={bound} basis_s={basis_s:.3f} '
                  f'limit_mode={LIMIT_MODE} worker_limit_s={WORKER_LIMIT_S:.1f} '
                  f'gateway_limit_s={GATEWAY_LIMIT_S:.1f} '
                  f'state={record.get("state", "-")} http={record.get("http", "-")}',
                  flush=True)

    def assert_phase(self, record, *, peak=PEAK_KIB, worker_limit=None, gateway_limit=None):
        for role, name, call_peak, elapsed, sqlstate, closing, reading in record['calls']:
            self.assertIsNone(sqlstate, f'{role}.{name} was cancelled or failed: {sqlstate}')
            self.assertLessEqual(call_peak, peak, f'{role}.{name} sampled peak {call_peak}')
            self.assertLessEqual(reading['bound_kib'], peak,
                                 f'{role}.{name} bound {reading["bound_kib"]} sampled {call_peak}')
            if worker_limit is not None and role == 'worker':
                self.assertLess(elapsed, worker_limit, f'worker {name} took {elapsed:.3f}s')
            if gateway_limit is not None and role == 'gateway':
                self.assertLess(elapsed, gateway_limit, f'gateway {name} took {elapsed:.3f}s')

    def scalar(self, statement, **params):
        f = self.fixture
        with f.owner.engine.begin() as conn:
            return f.execute(conn, statement, **params).scalar_one()

    def rows(self, statement, **params):
        f = self.fixture
        with f.owner.engine.begin() as conn:
            return f.execute(conn, statement, **params).all()

    def set_state(self, set_id):
        f = self.fixture
        return self.scalar('SELECT state FROM wl_ingestion.sets WHERE tenant_id=:t '
                           'AND portfolio_id=:p AND id=:id', t=f.tenant, p=f.portfolio, id=set_id)

    def holdings_views(self):
        """Return stored head facts, old 0009 holdings rows, summary rows and old fold."""
        from kurafolio.persistence import ingestion_schema as schema
        f = self.fixture
        tenant = f"'{f.tenant}'::uuid"
        portfolio = f"'{f.portfolio}'::uuid"
        legacy = schema._current_holdings_sql(tenant, portfolio)
        summary = schema._holdings_summary_sql(tenant, portfolio)
        legacy_rows = [json.loads(row[0]) for row in self.rows(
            f'SELECT to_jsonb(h)::text FROM ({legacy}) h ORDER BY h.account_id,h.key_digest')]
        stored = [tuple(row) for row in self.rows(f"""
            SELECT sh.key_digest,e.connection_id::text,e.position_count::bigint
            FROM wl_ingestion.snapshot_heads sh
            JOIN wl_ingestion.head_effects e ON e.tenant_id=sh.tenant_id AND e.portfolio_id=sh.portfolio_id
             AND e.kind='snapshot' AND e.key_digest=sh.key_digest
             AND e.next_revision_id=sh.latest_revision_id
            WHERE sh.tenant_id={tenant} AND sh.portfolio_id={portfolio} AND sh.fact_kind='holdings'
            ORDER BY sh.key_digest
        """)]
        summary_rows = [json.loads(row[0]) for row in self.rows(
            f'SELECT to_jsonb(a)::text FROM ({summary}) a ORDER BY a.account_id')]
        folded = [json.loads(row[0]) for row in self.rows(f"""
            WITH holdings AS MATERIALIZED ({legacy})
            SELECT to_jsonb(a)::text FROM ({schema._HOLDINGS_ACCOUNTS_SQL}) a ORDER BY a.account_id
        """)]
        return legacy_rows, stored, summary_rows, folded

    def assert_holdings_views_equal(self, label=''):
        legacy_rows, stored, summary_rows, folded = self.holdings_views()
        stored_map = {key: (connection, count) for key, connection, count in stored}
        legacy_map = {row['key_digest']: (row['connection_id'], row['position_count'])
                      for row in legacy_rows}
        self.assertEqual(stored_map, legacy_map, label)
        expected = []
        for row in folded:
            item = dict(row)
            item['connection_id'] = (item['connection_id'] if item['connection_count'] == 1
                                     and item['all_pinned'] else None)
            expected.append(item)
        actual = [{key: value for key, value in row.items() if key != 'closing_time'}
                  for row in summary_rows]
        self.assertEqual(actual, expected, label)
        return legacy_rows, summary_rows

    def accept_capturing_heads(self, minimal, *, existing=None, closures=None, connection=None):
        """Accept one small set and capture the holdings_account basis rows for its READY prepare."""
        from unittest.mock import patch
        set_id, _ = self.upload(minimal, connection=connection)
        initial, _ = self.prepare(set_id)
        self.assertEqual(initial['state'], 'NEEDS_MAPPING')
        mapped = self.decide(set_id, initial, existing=existing, closures=closures)
        captured = []
        original = self.sql.call

        def capture(name, request, *args, **kwargs):
            result = original(name, request, *args, **kwargs)
            if name == 'read_plan_basis_v1' and request.get('resource') == 'heads':
                captured.extend(row for row in result.get('rows', [])
                                if row.get('kind') == 'holdings_account')
            return result

        with patch.object(self.sql, 'call', capture):
            review, plan = self.prepare(set_id)
        self.assertEqual(review['state'], 'READY')
        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        self.worker._cleanup_once()
        return mapped, review, plan, captured

    def test_ac_imp_117_04_position_count_uses_booked_instrument_version(self):
        """AC-IMP-117-04: position counts follow the booked instrument version."""
        from kurafolio.ingestion.codec import digest as value_digest
        f = self.fixture
        first = holdings_minimal('position', [
            [('PC01', 'category', ('PCAT',))],
            [('PC01', 'all', ('PALL',))],
        ], day=1)
        mapped, _, _, _ = self.accept_capturing_heads(first)
        before = self.assert_holdings_views_equal('before instrument version')
        instrument_id, version, body_text = self.rows("""
            SELECT id::text,version,body::text FROM wl_pg.instruments
            WHERE tenant_id=:t AND portfolio_id=:p AND ticker='PCAT'
        """, t=f.tenant, p=f.portfolio)[0]
        body = json.loads(body_text)
        changed = dict(body, kind='CASH', ticker=None, mic=None, symbol=None, network=None,
                       settlement_identity=None)
        changed_version = value_digest(changed)
        self.assertNotEqual(changed_version, version)
        with f.owner.engine.begin() as conn:
            f.execute(conn, """
                INSERT INTO wl_pg.instruments(tenant_id,portfolio_id,id,version,body,kind,currency,
                 ticker,mic,symbol,network,settlement_identity,issuer_id,issuer_version,identifiers)
                VALUES(:t,:p,CAST(:id AS uuid),:version,CAST(:body AS jsonb),:kind,:currency,
                 :ticker,:mic,:symbol,:network,:settlement_identity,NULL,NULL,CAST(:identifiers AS jsonb))
            """, t=f.tenant, p=f.portfolio, id=instrument_id, version=changed_version,
                body=json.dumps(changed), kind=changed['kind'], currency=changed['currency'],
                ticker=changed['ticker'], mic=changed['mic'], symbol=changed['symbol'],
                network=changed['network'], settlement_identity=changed['settlement_identity'],
                identifiers=json.dumps(changed['identifiers']))
        self.assertEqual(self.rows("""
            SELECT count(*) FROM wl_pg.instruments WHERE tenant_id=:t AND portfolio_id=:p
             AND id=CAST(:id AS uuid)
        """, t=f.tenant, p=f.portfolio, id=instrument_id)[0][0], 2)
        after_insert = self.assert_holdings_views_equal('after instrument version insert')
        self.assertEqual(after_insert, before)

        second = holdings_minimal('position-next', [
            [('PC01', 'category', ('PCAT',))],
        ], day=2)
        second['assets'][0].update(kind='CASH', ticker=None, mic=None, symbol='CAD')
        second['coverage'][0]['instrument_scope']['category'] = 'CASH'
        validate(second, 'Minimal')
        existing = {key: mapped[key] for key in (('account', '0'), ('instrument', '0'))}
        self.accept_capturing_heads(second, existing=existing)
        after_accept = self.assert_holdings_views_equal('after newer snapshot')
        self.assertNotEqual(after_accept, before)
        legacy_rows, summary_rows = after_accept
        self.assertEqual(sum(row['position_count'] for row in summary_rows), 3)
        self.assertEqual(sum(row['position_count'] for row in legacy_rows), 3)

    def test_ac_imp_117_04_holdings_account_summary_cases(self):
        """AC-IMP-117-04: summary equals the old fold across head, closure and scope cases."""
        f = self.fixture
        first = holdings_minimal('summary-base', [
            [('P', 'all', ('PA', 'PB')), ('Q', 'all', ('QA',))],
            [('P', 'category', ('PC',))],
            [('P', 'instruments', ('PD',))],
        ], day=1)
        mapped, _, _, _ = self.accept_capturing_heads(first)
        rows = self.assert_holdings_views_equal('several heads')
        p_account, q_account = mapped[('account', '0')], mapped[('account', '1')]
        p_row = next(row for row in rows[1] if row['account_id'] == p_account)
        self.assertEqual((p_row['head_count'], p_row['connection_count']), (3, 1))

        # A second connection adds another head to P; an account with heads from two
        # connections reports a null connection_id.
        other = self.new_connection('Synthetic summary C2')
        p_extra = holdings_minimal('summary-p2', [[('P', 'instruments', ('PE',))]], day=2)
        mapped_p_extra, _, _, _ = self.accept_capturing_heads(
            p_extra, existing={('account', '0'): p_account}, connection=other)
        pe_instrument = mapped_p_extra[('instrument', '0')]
        rows = self.assert_holdings_views_equal('heads from two connections')
        p_row = next(row for row in rows[1] if row['account_id'] == p_account)
        self.assertEqual((p_row['head_count'], p_row['connection_count'], p_row['connection_id']),
                         (4, 2, None))

        # Close Q while another set on Q's connection touches P.
        closing_file = holdings_minimal('summary-close', [[('P', 'all', ('PF',))]], day=3)
        mapped_pf, review_close, plan_close, _ = self.accept_capturing_heads(
            closing_file, existing={('account', '0'): p_account},
            closures=[{'account_id': q_account, 'choice': 'close'}])
        self.assertEqual(plan_close['version'], 2)
        self.assertTrue(any(row['type'] == 'absent_account' and row['choice'] == 'close'
                            for row in review_close['content']['rows']))
        rows = self.assert_holdings_views_equal('closed account')
        q_row = next(row for row in rows[1] if row['account_id'] == q_account)
        self.assertTrue(q_row['closed'])
        self.assertEqual(q_row['closing_time'], plan_close['closures'][0]['closing_time'])
        closing_time = plan_close['closures'][0]['closing_time']

        # Reopen Q on its original connection with later evidence.
        self.after_evidence(closing_time)
        reopen_file = holdings_minimal('summary-q-reopen', [[('Q', 'all', ('QA',))]], day=4)
        mapped_q, _, _, captured = self.accept_capturing_heads(
            reopen_file, existing={('account', '0'): q_account,
                                   ('instrument', '0'): mapped[('instrument', '2')]})
        self.assertTrue(any(row['account_id'] == q_account for row in captured))
        rows = self.assert_holdings_views_equal('reopened account')
        q_row = next(row for row in rows[1] if row['account_id'] == q_account)
        self.assertFalse(q_row['closed'])
        self.assertIsNone(q_row['closing_time'])

        # A set on another connection that does not touch Q does not return Q, even
        # though Q is closed; a closed Q covered by mapping is returned.
        unseen_file = holdings_minimal('summary-c2', [[('P', 'all', ('PG',))]], day=5)
        _, _, _, captured = self.accept_capturing_heads(
            unseen_file, existing={('account', '0'): p_account}, connection=other)
        self.assertTrue(any(row['account_id'] == p_account for row in captured))
        self.assertFalse(any(row['account_id'] == q_account for row in captured))

        # Re-importing an existing snapshot head leaves the summary equal too.
        reimport = holdings_minimal('summary-base', [
            [('P', 'all', ('PA', 'PB')), ('Q', 'all', ('QA',))],
            [('P', 'category', ('PC',))],
            [('P', 'instruments', ('PD',))],
        ], day=1)
        before_reimport = self.assert_holdings_views_equal('before reimport')
        self.accept_capturing_heads(reimport, existing={
            ('account', '0'): p_account, ('account', '1'): q_account,
            ('instrument', '0'): mapped[('instrument', '0')],
            ('instrument', '1'): mapped[('instrument', '1')],
            ('instrument', '2'): mapped[('instrument', '2')],
            ('instrument', '3'): mapped[('instrument', '3')],
            ('instrument', '4'): mapped[('instrument', '4')],
        })
        self.assertEqual(self.assert_holdings_views_equal('reimported heads'), before_reimport)

        # Close Q again, then a set on the other connection that covers Q returns
        # its closed summary through its account mapping.
        self.after_evidence({'token': datetime.now(timezone.utc).isoformat()})
        close_again = holdings_minimal('summary-close2', [[('P', 'all', ('PH',))]], day=8)
        _, _, plan_close2, _ = self.accept_capturing_heads(
            close_again, existing={('account', '0'): p_account},
            closures=[{'account_id': q_account, 'choice': 'close'}])
        second_closing = plan_close2['closures'][0]['closing_time']
        self.after_evidence(second_closing)
        cover_q = holdings_minimal('summary-q-c2', [[('Q', 'all', ('QNEW',))]], day=9)
        _, _, _, captured = self.accept_capturing_heads(
            cover_q, existing={('account', '0'): q_account}, connection=other)
        closed_q = next(row for row in captured if row['account_id'] == q_account)
        self.assertTrue(closed_q['closed'])
        self.assertEqual(closed_q['closing_time'], second_closing)
        self.assert_holdings_views_equal('covered closed account on another connection')

        # 64 heads in one supported set, then one more head in another set: 65 heads
        # have empty pins in the summary and still match the old fold.
        many = holdings_minimal('summary-many', [
            [('Z', 'instruments', (f'ZT{number:02}',))] for number in range(64)
        ], day=6)
        mapped_many, _, _, _ = self.accept_capturing_heads(many)
        rows = self.assert_holdings_views_equal('64 heads')
        z_account = mapped_many[('account', '0')]
        z_row = next(row for row in rows[1] if row['account_id'] == z_account)
        self.assertEqual((z_row['head_count'], len(z_row['heads'])), (64, 64))
        one_more = holdings_minimal('summary-many-next',
                                    [[('Z', 'instruments', ('ZT64',))]], day=7)
        self.accept_capturing_heads(one_more, existing={('account', '0'): z_account})
        rows = self.assert_holdings_views_equal('65 heads')
        z_row = next(row for row in rows[1] if row['account_id'] == z_account)
        self.assertEqual((z_row['head_count'], z_row['heads']), (65, []))

    def upload_measured(self, files, phase='admit'):
        minimal = files[0][0]
        rows, snapshots, _ = file_counts(minimal)
        with self.measured(phase, rows=rows, snapshots=snapshots) as record:
            result = self.post_set(files)
            record['state'] = self.set_state(result['id'])
        return result, record

    def post_set(self, files):
        f = self.fixture
        body = deepcopy(f.create_body)
        body['operation_id'] = str(uuid.uuid4())
        declared = body['members'][0]
        body['members'] = [dict(declared, connection_id=connection or declared['connection_id'])
                           for _, connection in files]
        response = f.client.post('/api/v2/import-sets', json=body, headers=f.headers)
        self.assertEqual(response.status_code, 201, response.text)
        result = response.json()
        evidence = []
        for (minimal, _), expected, member in zip(files, body['members'], result['members'], strict=True):
            self.assertEqual(member['connection_id'], expected['connection_id'])
            evidence.append(self.stage_or_refuse(result, member, minimal))
        return {'id': result['id'], 'revision': result['revision'], 'members': result['members'],
                'evidence': evidence, 'body': body}

    def stage_or_refuse(self, result, member, minimal):
        """Stage one member; an admission refusal goes through finish_member_v1 rejected."""
        ids = {'set_id': result['id'], 'member_id': member['id']}
        def gate(body):
            return self.gateway.call('reserve_member_v1', self.principal, ids | body,
                                     deadline=time.monotonic() + 30)
        current = gate({'action': 'reserve', 'expected_set_revision': result['revision']})
        token = secrets.token_hex(32)
        raw = b'synthetic-holdings-' + uuid.uuid4().bytes
        raw_digest = hashlib.sha256(raw).hexdigest()
        metadata = gate({'action': 'bind', 'fence': current['fence'], 'raw_sha256': raw_digest,
                         'raw_bytes': len(raw), 'handoff_token_digest': hashlib.sha256(bytes.fromhex(token)).hexdigest()})
        context = base64.b64decode(metadata['context_unpadded_base64'] + '===')
        child = json.loads(context)
        pins = child['parser_context']
        stage = deepcopy(minimal)
        evidence_at = {'tag': 'instant', 'token': pins['evidence_at'], 'zone': None, 'fractional_digits': 0}
        discovery = 'd' * 64
        stage['provenance'].update(parser_api=2, evidence_reference=pins['source_reference'],
                                   evidence_at=evidence_at, installation_id=child['installation_id'],
                                   image_digest=child['image_digest'], raw_sha256=raw_digest,
                                   discovery_sha256=discovery, wrapper_profile_digest=child['wrapper_profile_digest'],
                                   format_selection=child['format_version'])
        stage_bytes = encode(validate(stage, 'Minimal'))
        request = {**ids, 'version': 1, 'realm_digest': metadata['realm_digest'], 'credential_epoch': '1',
                   'job_id': metadata['job_id'], 'fence': metadata['fence'], 'work_kind': 'normalize'}
        self.sql.call('claim_member_v1', dict(request, request_id=str(uuid.uuid4()), raw_digest=raw_digest,
                                             context_digest=hashlib.sha256(context).hexdigest()), token=token)
        outcome, error_code = 'stage_admitted', None
        try:
            self.sql.call('admit_stage_v1', dict(request, request_id=str(uuid.uuid4()), raw_digest=raw_digest,
                         stage_digest=hashlib.sha256(stage_bytes).hexdigest(), discovery_digest=discovery,
                         payload_bytes=len(stage_bytes)), stage_bytes, token=token)
        except WorkerCallError as error:
            if error.code != 'import_limit':
                raise
            outcome, error_code = 'rejected', error.code
        now = datetime.now(timezone.utc).replace(microsecond=0)
        proof = {'job_id': metadata['job_id'], 'fence': metadata['fence'], 'state': 'not_created',
                 'launcher_instance_id': str(uuid.uuid4()), 'proof_digest': '1' * 64,
                 'checked_at': {'tag': 'instant', 'token': now.isoformat(), 'zone': None, 'fractional_digits': 0}}
        self.sql.call('finish_member_v1', dict(request, request_id=str(uuid.uuid4()), outcome=outcome,
                                             cleanup_proofs=[proof], error_code=error_code), token=token)
        self.worker = self.worker_type(SimpleNamespace(realm_digest=metadata['realm_digest'],
                                                       journal_directory=self.journal, credential_epoch='1'),
                                       sql=self.sql, profiles=[], descriptors=[])
        return {'evidence_at': evidence_at, 'outcome': outcome, 'error_code': error_code}

    def prepare_set(self, set_id, *, rows, snapshots, existing=None):
        with self.measured('prepare_mapping', rows=rows, snapshots=snapshots) as mapping_record:
            review, plan = self.prepare(set_id)
            mapping_record['state'] = review['state']
        self.assertEqual((review['state'], plan), ('NEEDS_MAPPING', None))
        mapped = self.decide(set_id, review, existing=existing)
        with self.measured('prepare_ready', rows=rows, snapshots=snapshots) as ready_record:
            review, plan = self.prepare(set_id)
            ready_record['state'] = review['state']
        self.assertEqual(review['state'], 'READY')
        return review, plan, mapping_record, ready_record, mapped

    def accepted_content(self):
        from kurafolio.persistence.context import Database, execute
        from kurafolio.projection.accepted import read_accepted_state
        f = self.fixture
        runtime = Database(f.configs['runtime'], schema_mode='ingestion')
        try:
            with runtime.engine.connect().execution_options(isolation_level='REPEATABLE READ') as conn, \
                    conn.begin():
                execute(conn, 'SET TRANSACTION READ ONLY')
                execute(conn, "SELECT set_config('ledger.tenant_id',:t,true),"
                              "set_config('ledger.portfolio_id',:p,true)", t=f.tenant, p=f.portfolio)
                state = read_accepted_state(conn, self.principal.context)
                inputs = {row[0]: json.loads(bytes(row[1])) for row in execute(conn, """
                    SELECT id,canonical_bytes FROM wl_ingestion.accepted_inputs
                    WHERE tenant_id=:tenant AND portfolio_id=:portfolio
                """, tenant=f.tenant, portfolio=f.portfolio).all()}
                rows = execute(conn, """
                    SELECT sr.collection,sr.source_revision,sr.source_change,sr.accepted_change,
                           sr.typed_bytes,sr.input_id
                    FROM wl_ingestion.source_revisions sr
                    WHERE sr.tenant_id=:tenant AND sr.portfolio_id=:portfolio
                """, tenant=f.tenant, portfolio=f.portfolio).all()
                source_rows = [
                    (row.collection, row.source_revision, row.source_change, row.accepted_change,
                     json.loads(bytes(row.typed_bytes)), inputs[row.input_id])
                    for row in rows]
                result = accepted_content_parts(state, source_rows)
                self._last_accepted_counts = (
                    sum(len(head.positions) for head in state.holdings),
                    len(state.holdings), len(rows))
                return result
        finally:
            runtime.close()

    def test_ac_imp_117_01_supported_sets_prepare_on_first_lease(self):
        """AC-IMP-117-01: both supported-size sets admit and prepare within limits."""
        tickers = tuple(f'SY{i:03}' for i in range(61))
        files = (
            ('rows', rows_file(16, tickers, name='large-rows', day=1), 1_000, 16, 77, 16),
            ('snapshots', snapshots_file(8, 8, name='large-snapshots', day=2), 192, 64, 16, 64),
        )
        for label, minimal, expected_rows, expected_snapshots, expected_mappings, heads in files:
            assert_distinct_values(self, minimal, label)
            rows, snapshots, mappings = file_counts(minimal)
            self.assertEqual((rows, snapshots, mappings),
                             (expected_rows, expected_snapshots, expected_mappings), label)
            result, admit = self.upload_measured([(minimal, None)], 'admit')
            self.assertEqual((result['evidence'][0]['outcome'], result['evidence'][0]['error_code']),
                             ('stage_admitted', None), label)
            self.assert_phase(admit, worker_limit=WORKER_LIMIT_S)
            review, plan, mapping, ready, _ = self.prepare_set(
                result['id'], rows=rows, snapshots=snapshots)
            self.assertEqual(len(plan['heads']), heads, label)
            self.assert_phase(mapping, worker_limit=WORKER_LIMIT_S)
            self.assert_phase(ready, worker_limit=WORKER_LIMIT_S)

    def test_ac_imp_117_02_confirm_and_split_equivalence(self):
        """AC-IMP-117-02: both supported-size sets confirm and equal split acceptance."""
        tickers = tuple(f'SY{i:03}' for i in range(61))
        rows_minimal = rows_file(16, tickers, name='large-rows', day=1)
        snapshots_minimal = snapshots_file(8, 8, name='large-snapshots', day=2)
        for minimal in (rows_minimal, snapshots_minimal):
            rows, snapshots, _ = file_counts(minimal)
            result, admit = self.upload_measured([(minimal, None)], 'admit')
            self.assertEqual(result['evidence'][0]['outcome'], 'stage_admitted')
            review, plan, mapping, ready, _ = self.prepare_set(
                result['id'], rows=rows, snapshots=snapshots)
            with self.measured('confirm', rows=rows, snapshots=snapshots) as record:
                response = self.confirm(review, plan)
                record['http'] = response.status_code
                record['state'] = self.set_state(result['id'])
            self.assertEqual(response.status_code, 200, response.text)
            self.assertEqual(record['state'], 'COMMITTED')
            self.assert_phase(record, gateway_limit=GATEWAY_LIMIT_S)
            if minimal is rows_minimal:
                large_content = self.accepted_content()
                self.assertEqual(self._last_accepted_counts, (968, 16, 1_000))

        groups = [['0', '1', '2', '3'], ['4', '5', '6', '7'],
                  ['8', '9', '10', '11'], ['12', '13', '14', '15']]
        parts = split_file(rows_minimal, groups)
        self.assertEqual(len(parts), 4)
        for part in parts:
            assert_distinct_values(self, part)
            self.assertEqual(file_counts(part), (250, 4, 65))

        self.new_portfolio()
        existing = None
        for part in parts:
            rows, snapshots, _ = file_counts(part)
            result, admit = self.upload_measured([(part, None)], 'admit')
            self.assertEqual(result['evidence'][0]['outcome'], 'stage_admitted')
            review, plan, mapping, ready, mapped = self.prepare_set(
                result['id'], rows=rows, snapshots=snapshots, existing=existing)
            response = self.confirm(review, plan)
            self.assertEqual(response.status_code, 200, response.text)
            if existing is None:
                existing = {key: value for key, value in mapped.items()
                            if key[0] == 'instrument'}
        split_content = self.accepted_content()
        self.assertEqual(self._last_accepted_counts, (968, 16, 1_000))
        self.assertEqual(split_content, large_content)

    def test_ac_imp_117_03_refuse_above_supported_size(self):
        """AC-IMP-117-03: 1001 rows, 65 snapshots and 600+401 rows refuse at admission."""
        tickers = tuple(f'SY{i:03}' for i in range(61))
        over_rows = rows_file(16, tickers, name='over-rows', day=1, full=9)
        over_snapshots = snapshots_file(5, tuple(f'SX{i:02}' for i in range(13)),
                                        name='over-snapshots', day=2)
        member_a = rows_file(12, tuple(f'SA{i:02}' for i in range(48)),
                             name='multi-a', day=3)
        member_b = _file_minimal('multi-b', [
            *[[(f'Account {number:02}', 'all', tuple(f'SB{i:02}' for i in range(39)))]
              for number in range(9)],
            [('Account 09', 'all', tuple(f'SB{i:02}' for i in range(30)))],
        ], day=4)
        self.assertEqual(file_counts(over_rows), (1_001, 16, 77))
        self.assertEqual(file_counts(over_snapshots)[1], 65)
        self.assertEqual((file_counts(member_a)[0], file_counts(member_b)[0]), (600, 401))
        cases = (
            ('rows', [(over_rows, None)], 1_001, 16),
            ('snapshots', [(over_snapshots, None)], 195, 65),
            ('two-member', [(member_a, None), (member_b, None)], 1_001, 22),
        )
        for label, files, rows, snapshots in cases:
            result = self.post_set(files)
            set_id = result['id']
            refused = [item for item in result['evidence'] if item['outcome'] == 'rejected']
            self.assertTrue(refused, label)
            for item in refused:
                self.assertEqual(item['error_code'], 'import_limit', label)
            self.assertEqual(self.set_state(set_id), 'REJECTED', label)
            for item, member in zip(result['evidence'], result['members'], strict=True):
                state, code = self.rows(
                    'SELECT state,error_code FROM wl_ingestion.members WHERE tenant_id=:t '
                    'AND portfolio_id=:p AND set_id=:id AND id=:m',
                    t=self.fixture.tenant, p=self.fixture.portfolio, id=set_id, m=member['id'])[0]
                if item['outcome'] == 'rejected':
                    self.assertEqual((state, code), ('rejected', 'import_limit'), label)
                    stages = self.scalar('SELECT count(*) FROM wl_ingestion.stages WHERE '
                                         'tenant_id=:t AND portfolio_id=:p AND set_id=:id AND member_id=:m',
                                         t=self.fixture.tenant, p=self.fixture.portfolio,
                                         id=set_id, m=member['id'])
                    self.assertEqual(stages, 0, label)
                else:
                    self.assertEqual(state, 'rejected', label)
            previews = self.scalar('SELECT count(*) FROM wl_ingestion.previews WHERE '
                                   'tenant_id=:t AND portfolio_id=:p AND set_id=:id',
                                   t=self.fixture.tenant, p=self.fixture.portfolio, id=set_id)
            self.assertEqual(previews, 0, label)
            self.assertEqual(self.worker._prepare_once(), 'no_work', label)
            self.assertEqual(self.worker._prepare_once(), 'no_work', label)


    def test_ac_imp_117_03_real_normalize_import_limit_rejects_member(self):
        """AC-IMP-117-03: real _normalize and WorkerSQL map admission import_limit to rejected."""
        from types import SimpleNamespace
        from unittest import mock
        from test_ingestion_worker import FakeLauncher, InlineExecutor
        from kurafolio.ingestion.codec import encode, validate
        from kurafolio.ingestion.worker import ImportWorker
        f = self.fixture
        tickers = tuple(f'SY{i:03}' for i in range(61))
        minimal = rows_file(16, tickers, name='over-rows', day=1, full=9)
        self.assertEqual(file_counts(minimal), (1_001, 16, 77))
        body = deepcopy(f.create_body)
        body['operation_id'] = str(uuid.uuid4())
        body['members'] = [dict(body['members'][0])]
        response = f.client.post('/api/v2/import-sets', json=body, headers=f.headers)
        self.assertEqual(response.status_code, 201, response.text)
        created = response.json()
        member = created['members'][0]
        ids = {'set_id': created['id'], 'member_id': member['id']}
        def gate(payload):
            return self.gateway.call('reserve_member_v1', self.principal, ids | payload,
                                     deadline=time.monotonic() + 30)
        current = gate({'action': 'reserve', 'expected_set_revision': created['revision']})
        token = secrets.token_hex(32)
        raw = b'synthetic-holdings-' + uuid.uuid4().bytes
        raw_digest = hashlib.sha256(raw).hexdigest()
        metadata = gate({'action': 'bind', 'fence': current['fence'],
                         'raw_sha256': raw_digest, 'raw_bytes': len(raw),
                         'handoff_token_digest': hashlib.sha256(bytes.fromhex(token)).hexdigest()})
        context = base64.b64decode(metadata['context_unpadded_base64'] + '===')
        child = json.loads(context)
        pins = child['parser_context']
        stage = deepcopy(minimal)
        evidence_at = {'tag': 'instant', 'token': pins['evidence_at'], 'zone': None,
                       'fractional_digits': 0}
        discovery = 'd' * 64
        stage['provenance'].update(
            parser_api=2, evidence_reference=pins['source_reference'],
            evidence_at=evidence_at, installation_id=child['installation_id'],
            image_digest=child['image_digest'], raw_sha256=raw_digest,
            discovery_sha256=discovery, wrapper_profile_digest=child['wrapper_profile_digest'],
            format_selection=child['format_version'])
        stage_bytes = encode(validate(stage, 'Minimal'))
        fields = ('version', 'job_id', 'set_id', 'member_id', 'fence', 'raw_sha256',
                  'raw_bytes', 'context_sha256', 'context_bytes', 'realm_digest',
                  'expires_at', 'raw_deadline')
        handoff = {key: metadata[key] for key in fields}
        handoff['handoff_token'] = token
        journal = f.path / ('scale-normalize-' + uuid.uuid4().hex)
        journal.mkdir(mode=0o700)
        launcher = FakeLauncher(handoff, payload=b'synthetic')
        config = SimpleNamespace(instance_id=str(uuid.uuid4()), credential_epoch='1',
                                 realm_digest=metadata['realm_digest'],
                                 journal_directory=journal)
        worker = ImportWorker(config, sql=self.sql, launcher=launcher,
                              profiles=[], descriptors=[])
        worker._executor = InlineExecutor()
        with mock.patch.object(worker, '_admit', return_value=stage_bytes):
            ack = worker.handoff(handoff, context, raw)
            self.assertEqual(ack['outcome'], 'owned', ack)
            worker._executor.run()
        state = self.rows(
            'SELECT x.state, m.state, m.error_code FROM wl_ingestion.sets x '
            'JOIN wl_ingestion.members m ON (m.tenant_id,m.portfolio_id,m.set_id)='
            '(x.tenant_id,x.portfolio_id,x.id) WHERE x.id=:id', id=created['id'])[0]
        self.assertEqual(tuple(state), ('REJECTED', 'rejected', 'import_limit'))
        self.assertEqual(self.scalar(
            'SELECT count(*) FROM wl_ingestion.stages WHERE tenant_id=:t '
            'AND portfolio_id=:p AND set_id=:id',
            t=f.tenant, p=f.portfolio, id=created['id']), 0)

    def test_ac_imp_117_06_jit_scope(self):
        """AC-IMP-117-06: no project function sets jit; session jit stays on."""
        import psycopg
        from unittest.mock import patch
        from test_ingestion_review_bundle import ORACLE
        f = self.fixture
        tickers = tuple(f'JT{i:02}' for i in range(4))
        minimal = holdings_minimal('jit-scope', [
            [('J', 'all', tickers)],
        ], day=1)
        set_id, _ = self.upload(minimal)
        captured = {}
        original = self.sql.call

        def capture(name, request, raw=None, **kwargs):
            result = original(name, request, raw, **kwargs)
            if name == 'prepare_preview_v1':
                captured.update(request=request, raw=raw, token=kwargs['token'])
            return result

        with patch.object(self.sql, 'call', capture):
            initial, _ = self.prepare(set_id)
            self.assertEqual(initial['state'], 'NEEDS_MAPPING')
            self.decide(set_id, initial)
            review, plan = self.prepare(set_id)
        self.assertEqual(review['state'], 'READY')
        self.assertIsNotNone(plan)
        self.assertIn('raw', captured)
        plan_bytes = self.scalar(
            'SELECT plan_bytes FROM wl_ingestion.previews WHERE tenant_id=:t '
            'AND portfolio_id=:p AND set_id=:id ORDER BY created_at DESC LIMIT 1',
            t=f.tenant, p=f.portfolio, id=set_id)
        plan_bytes = bytes(plan_bytes)

        with psycopg.connect(**f.admin_target) as conn:
            self.assertEqual(conn.execute("SELECT pg_catalog.current_setting('jit')").fetchone()[0], 'on')
            self.assertEqual(conn.execute(
                "SELECT count(*) FROM pg_catalog.pg_db_role_setting s "
                "WHERE EXISTS (SELECT 1 FROM pg_catalog.unnest(s.setconfig) c "
                "WHERE c LIKE 'jit=%')").fetchone()[0], 0)
            rows = conn.execute("""
                SELECT n.nspname,p.proname,p.proconfig
                FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                WHERE n.nspname IN ('wl_pg','wl_identity','wl_sources','wl_ingestion','wl_market')
                 AND EXISTS (SELECT 1 FROM pg_catalog.unnest(p.proconfig) c WHERE c LIKE 'jit=%')
                ORDER BY n.nspname,p.proname
            """).fetchall()
            self.assertEqual(rows, [])

        holder = psycopg.connect(**f.admin_target)
        tester = psycopg.connect(**f.admin_target)
        try:
            holder.execute('BEGIN')
            holder.execute('SELECT 1 FROM wl_pg.instance_state WHERE id=1 FOR UPDATE')
            tester.execute('BEGIN')
            self.assertEqual(tester.execute(
                "SELECT pg_catalog.current_setting('jit')").fetchone()[0], 'on')
            tester.execute('SAVEPOINT plan_raise')
            with self.assertRaises(psycopg.Error) as raised:
                tester.execute(
                    'SELECT wl_ingestion._validate_plan_v1(%s::uuid,%s::uuid,%s::uuid,%s::bytea)',
                    (f.tenant, f.portfolio, set_id, b'{}')).fetchone()
            self.assertEqual(raised.exception.sqlstate, '22023')
            tester.execute('ROLLBACK TO SAVEPOINT plan_raise')
            self.assertEqual(tester.execute(
                "SELECT pg_catalog.current_setting('jit')").fetchone()[0], 'on')
            value = tester.execute(
                'SELECT wl_ingestion._validate_plan_v1(%s::uuid,%s::uuid,%s::uuid,%s::bytea)',
                (f.tenant, f.portfolio, set_id, plan_bytes)).fetchone()[0]
            self.assertIsInstance(value, dict)
            self.assertEqual(tester.execute(
                "SELECT pg_catalog.current_setting('jit')").fetchone()[0], 'on')

            tester.execute('SAVEPOINT prepare_return')
            value = tester.execute(
                'SELECT wl_ingestion.prepare_preview_v1(%s::uuid,%s::text,%s::jsonb,%s::bytea)',
                (str(uuid.uuid4()), '0' * 64, json.dumps({'version': 1}), b'')).fetchone()[0]
            self.assertEqual(value, {'ok': False, 'code': 'import_invalid'})
            tester.execute('RELEASE SAVEPOINT prepare_return')
            self.assertEqual(tester.execute(
                "SELECT pg_catalog.current_setting('jit')").fetchone()[0], 'on')

            tester.execute('SAVEPOINT prepare_raise')
            tester.execute("SET LOCAL lock_timeout = '1ms'")
            tester.execute("SET LOCAL statement_timeout = '5s'")
            with self.assertRaises(psycopg.Error) as raised:
                tester.execute(
                    'SELECT wl_ingestion.prepare_preview_v1(%s::uuid,%s::text,%s::jsonb,%s::bytea)',
                    (self.sql.worker_id, captured['token'],
                     json.dumps(captured['request']), captured['raw'])).fetchone()
            self.assertEqual(raised.exception.sqlstate, '55P03')
            tester.execute('ROLLBACK TO SAVEPOINT prepare_raise')
            self.assertEqual(tester.execute(
                "SELECT pg_catalog.current_setting('jit')").fetchone()[0], 'on')
            tester.execute('ROLLBACK')
        finally:
            holder.rollback()
            tester.rollback()
            holder.close()
            tester.close()

    def _install_origin_scale_functions(self):
        """Install origin/main (0009) renders under temporary names for AC-06."""
        from kurafolio.persistence import ingestion_schema as schema
        f = self.fixture
        old_minimal = schema.minimal_validator_ddl(bounded=True).replace(
            'wl_ingestion._validate_minimal_v1', 'wl_ingestion._validate_minimal_origin_v1')
        old_plan = schema.plan_validator_ddl(closures=True, bounded=True).replace(
            'wl_ingestion._validate_plan_v1', 'wl_ingestion._validate_plan_origin_v1')
        old_refs = schema.reference_validator_ddl(closures=True).replace(
            'wl_ingestion._references_v1', 'wl_ingestion._references_origin_v1').replace(
            'wl_ingestion._validate_plan_v1', 'wl_ingestion._validate_plan_origin_v1').replace(
            'wl_ingestion._validate_minimal_v1', 'wl_ingestion._validate_minimal_origin_v1')
        old_prepare = schema.prepare_preview_ddl(closures=True).replace(
            'wl_ingestion.prepare_preview_v1', 'wl_ingestion.prepare_preview_origin_v1').replace(
            'wl_ingestion._references_v1', 'wl_ingestion._references_origin_v1')
        statements = [ddl.replace('CREATE FUNCTION ', 'CREATE OR REPLACE FUNCTION ', 1)
                      for ddl in (old_minimal, old_plan, old_refs, old_prepare)]
        statements.append('GRANT EXECUTE ON FUNCTION wl_ingestion.prepare_preview_origin_v1'
                          '(uuid,text,jsonb,bytea) TO "' + f.worker_role + '";')
        with f.owner.engine.begin() as conn:
            for sql in statements:
                conn.exec_driver_sql(sql.replace('%', '%%'))

    def _measured_direct_call(self, label, function, request, payload, token, *, role='origin'):
        import psycopg
        f = self.fixture
        options = dict(f.admin_target, user=f.worker_role, password='example-worker-only')
        conn = psycopg.connect(**options)
        error = None
        value = None
        try:
            conn.execute("SET LOCAL statement_timeout = '30000'")
            pid = conn.execute('SELECT pg_catalog.pg_backend_pid()').fetchone()[0]
            call = self.memory.begin_call(role, function, pid)
            try:
                value = conn.execute(
                    'SELECT wl_ingestion.' + function +
                    '(CAST(%s AS uuid),CAST(%s AS text),CAST(%s AS jsonb),CAST(%s AS bytea))',
                    (self.sql.worker_id, token, json.dumps(request), payload)).fetchone()[0]
            except psycopg.Error as exc:
                error = (exc.sqlstate, exc.diag.message_primary)
            finally:
                peak, seconds = self.memory.end_call(call, error[0] if error else None)
                reading = call.reading
            conn.rollback()
            return {'value': value, 'error': error, 'peak_kib': peak, 'seconds': seconds,
                    'reading': reading}
        finally:
            conn.close()

    def _measured_plan_validator(self, function, tenant, portfolio, set_id, raw):
        import psycopg
        f = self.fixture
        conn = psycopg.connect(f.configs['migration'].conninfo)
        error = None
        value = None
        try:
            conn.execute("SET LOCAL statement_timeout = '30000'")
            pid = conn.execute('SELECT pg_catalog.pg_backend_pid()').fetchone()[0]
            call = self.memory.begin_call('direct', function, pid)
            try:
                value = conn.execute(
                    'SELECT wl_ingestion.' + function +
                    '(CAST(%s AS uuid),CAST(%s AS uuid),CAST(%s AS uuid),CAST(%s AS bytea))',
                    (tenant, portfolio, set_id, raw)).fetchone()[0]
            except psycopg.Error as exc:
                error = (exc.sqlstate, exc.diag.message_primary)
            finally:
                peak, seconds = self.memory.end_call(call, error[0] if error else None)
                reading = call.reading
            conn.rollback()
            return {'value': value, 'error': error, 'peak_kib': peak, 'seconds': seconds,
                    'reading': reading}
        finally:
            conn.close()

    def test_ac_imp_117_06_large_plan_matches_origin_within_memory(self):
        """AC-IMP-117-06: 40,000-head Plan, live prepare bundle, JIT and H comparison."""
        import subprocess
        from unittest.mock import patch
        from kurafolio.ingestion.codec import digest, encode, validate as codec_validate
        from kurafolio.ingestion.worker_sql import WorkerCallError
        from test_ingestion_review_bundle import ORACLE
        f = self.fixture
        container = f.fixture['container']
        with f.owner.engine.begin() as conn:
            self.assertEqual(f.execute(conn,
                "SELECT pg_catalog.current_setting('jit')").scalar_one(), 'on')
            self.assertEqual(f.execute(conn,
                "SELECT count(*) FROM pg_catalog.pg_db_role_setting s "
                "WHERE EXISTS (SELECT 1 FROM pg_catalog.unnest(s.setconfig) c "
                "WHERE c LIKE 'jit=%')").scalar_one(), 0)
        available_kib = int(subprocess.check_output(
            ['docker', 'exec', container, 'awk', '/^MemAvailable:/ {print $2}', '/proc/meminfo'],
            text=True).strip())
        required_kib = (D5_LIMIT_MIB + 1_024) * 1_024
        if available_kib < required_kib:
            self.fail(f'D5 VM MemAvailable {available_kib} KiB is below '
                      f'L + 1,024 MiB ({required_kib} KiB) on {container}')
        limit_bytes = D5_LIMIT_MIB * 1_024 * 1_024
        subprocess.run(['docker', 'update', '--memory', str(limit_bytes),
                        '--memory-swap', str(limit_bytes), container],
                       check=True, capture_output=True, text=True)
        self.assertEqual(subprocess.check_output(
            ['docker', 'inspect', '--format',
             '{{.HostConfig.Memory}}|{{.HostConfig.MemorySwap}}', container],
            text=True).strip(), f'{limit_bytes}|{limit_bytes}')

        self._install_origin_scale_functions()
        seed = deepcopy(ORACLE['snapshot-seed-t2-plan.json'])
        seed_head = seed['heads'][0]
        huge_plan = deepcopy(seed)
        huge_plan['heads'] = [dict(seed_head, key_digest=f'{i:064x}') for i in range(40_000)]
        codec_validate(huge_plan, 'Plan')
        raw_plan = encode(huge_plan)
        self.assertLess(len(raw_plan), 16_777_216)
        old_plan = self._measured_plan_validator(
            '_validate_plan_origin_v1', seed['tenant_id'], seed['portfolio_id'],
            seed['set_id'], raw_plan)
        new_plan = self._measured_plan_validator(
            '_validate_plan_v1', seed['tenant_id'], seed['portfolio_id'],
            seed['set_id'], raw_plan)
        self.assertEqual(old_plan['error'], new_plan['error'])
        self.assertEqual(new_plan['error'], ('22023', 'import_stale'))
        for record in (old_plan, new_plan):
            self.assertLess(record['seconds'], 30.0)
            self.assertLessEqual(record['peak_kib'], PEAK_KIB)
        print('AC-06 validator old_peak=%d old_B=%d old_s=%.3f new_peak=%d new_B=%d '
              'new_BP=%d new_BP_used=%s new_s=%.3f code=%s' % (
                  old_plan['peak_kib'], old_plan['reading']['b_kib'], old_plan['seconds'],
                  new_plan['peak_kib'], new_plan['reading']['b_kib'],
                  new_plan['reading']['bp_kib'], new_plan['reading']['bp_used'],
                  new_plan['seconds'], new_plan['error']), flush=True)
        self.assertLessEqual(new_plan['reading']['b_kib'], PEAK_KIB)

        minimal = holdings_minimal('ac06', [[('A', 'all', ('AC1',))]], day=1)
        set_id, _ = self.upload(minimal)
        initial, _ = self.prepare(set_id)
        self.assertEqual(initial['state'], 'NEEDS_MAPPING')
        self.decide(set_id, initial)
        call = self.sql.call
        captured = {}
        before_calls = {pid: len(rows) for pid, rows in self.memory.calls.items()}

        def build_bundle(baseline, request, *, heads):
            plan = deepcopy(seed)
            plan['heads'] = [dict(seed_head, key_digest=f'{i:064x}') for i in range(heads)]
            review = deepcopy(baseline['review'])
            plan['review_content_digest'] = review['content_digest']
            review['plan_digest'] = digest(plan)
            bundle = {'version': 1, 'review': review, 'plan': plan}
            codec_validate(bundle, 'ReviewBundle')
            payload = encode(bundle)
            request = dict(request, payload_bytes=len(payload),
                           bundle_digest=hashlib.sha256(payload).hexdigest())
            return bundle, payload, request

        def intercept(name, request, raw=None, **kwargs):
            if name != 'prepare_preview_v1':
                return call(name, request, raw, **kwargs)
            baseline = json.loads(raw)
            _, forged, forged_request = build_bundle(baseline, request, heads=40_000)
            assert len(forged) < 16_777_216
            assert len(encode(json.loads(forged)['review'])) < 1_000_000
            captured['forged_size'] = len(forged)
            failure = None
            try:
                result = call(name, forged_request, forged, **kwargs)
            except WorkerCallError as error:
                captured['new_code'] = error.code
                failure = error
            else:
                captured['new_value'] = result
            comparisons = {}
            for heads in (OLD_PREPARE_HEADS, 1):
                _, body, compare_request = build_bundle(baseline, request, heads=heads)
                old_value = self._measured_direct_call(
                    'origin-prepare', 'prepare_preview_origin_v1',
                    compare_request, body, kwargs['token'], role='origin-prepare')
                new_value = self._measured_direct_call(
                    'new-prepare', 'prepare_preview_v1',
                    compare_request, body, kwargs['token'], role='new-prepare')
                comparisons[heads] = (old_value, new_value)
                print('AC-06 compare heads=%d old=%s new=%s' % (
                    heads, old_value, new_value), flush=True)
            captured['comparisons'] = comparisons
            if failure is not None:
                raise failure
            return result

        with patch.object(self.sql, 'call', intercept):
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                outcome = self.worker._prepare_once()
        self.assertEqual(outcome, 'refused', logs.output)
        self.assertEqual(captured.get('new_code'), 'import_invalid', captured)
        self.assertNotEqual(captured.get('new_code'), 'import_limit', captured)
        for heads, (old_value, new_value) in captured['comparisons'].items():
            for record in (old_value, new_value):
                self.assertLess(record['seconds'], 30.0, (heads, record))
            if old_value['error'] is None:
                self.assertIsNone(new_value['error'], (heads, new_value))
                self.assertEqual(old_value['value'], {'ok': False, 'code': 'import_invalid'},
                                 (heads, old_value))
                self.assertEqual(new_value['value'], old_value['value'], (heads, new_value))
            else:
                self.assertEqual(new_value['error'], old_value['error'], (heads, new_value))
                self.assertEqual(old_value['error'][1], 'import_invalid', (heads, old_value))
            self.assertLessEqual(new_value['peak_kib'], PEAK_KIB, (heads, new_value))
            self.assertLessEqual(new_value['reading']['b_kib'], PEAK_KIB, (heads, new_value))
        new_calls = []
        for pid, rows in self.memory.calls.items():
            for record in rows[before_calls.get(pid, 0):]:
                if record[0] == 'worker' and record[1] == 'prepare_preview_v1':
                    new_calls.append(record)
        self.assertEqual(len(new_calls), 1, (new_calls, logs.output))
        role, name, peak, elapsed, sqlstate, closing, reading = new_calls[0]
        print('AC-06 prepare new_code=%s new_peak=%d new_B=%d new_BP=%d new_BP_used=%s '
              'new_s=%.3f forged_bytes=%d' % (
                  captured.get('new_code'), peak, reading['b_kib'], reading['bp_kib'],
                  reading['bp_used'], elapsed, captured['forged_size']), flush=True)
        self.assertLess(elapsed, 30.0)
        self.assertLessEqual(peak, PEAK_KIB)
        self.assertLessEqual(reading['b_kib'], PEAK_KIB)

    def _install_fence_pair_functions(self):
        from kurafolio.persistence import ingestion_schema as schema
        f = self.fixture
        plan_sql = schema.plan_validator_ddl(closures=True, bounded=True, scale=True)
        prepare_sql = schema.prepare_preview_ddl(closures=True, scale=True)
        for text in (plan_sql, prepare_sql):
            self.assertIn('(SELECT $1 OFFSET 0)', text)
        unfenced_plan = plan_sql.replace('(SELECT $1 OFFSET 0)', '(SELECT $1)')
        unfenced_prepare = prepare_sql.replace('(SELECT $1 OFFSET 0)', '(SELECT $1)')

        def renamed(text, old, new):
            self.assertIn(old, text)
            return text.replace(old, new).replace(
                'CREATE FUNCTION ', 'CREATE OR REPLACE FUNCTION ', 1)

        statements = (
            renamed(plan_sql, 'wl_ingestion._validate_plan_v1',
                    'wl_ingestion._validate_plan_fenced_v1'),
            renamed(unfenced_plan, 'wl_ingestion._validate_plan_v1',
                    'wl_ingestion._validate_plan_unfenced_v1'),
            renamed(prepare_sql, 'wl_ingestion.prepare_preview_v1',
                    'wl_ingestion.prepare_preview_fenced_v1'),
            renamed(unfenced_prepare, 'wl_ingestion.prepare_preview_v1',
                    'wl_ingestion.prepare_preview_unfenced_v1'),
        )
        with f.owner.engine.begin() as conn:
            for sql in statements:
                conn.exec_driver_sql(sql.replace('%', '%%'))
            for name, signature in (
                ('_validate_plan_fenced_v1', 'uuid,uuid,uuid,bytea'),
                ('_validate_plan_unfenced_v1', 'uuid,uuid,uuid,bytea'),
                ('prepare_preview_fenced_v1', 'uuid,text,jsonb,bytea'),
                ('prepare_preview_unfenced_v1', 'uuid,text,jsonb,bytea'),
            ):
                conn.exec_driver_sql(
                    f'GRANT EXECUTE ON FUNCTION wl_ingestion.{name}({signature}) '
                    f'TO "{f.worker_role}"')

    def test_ac_imp_117_06_fence_equivalence(self):
        """AC-IMP-117-06: fenced and unfenced shapes give identical results."""
        import psycopg
        from kurafolio.ingestion import contracts
        from kurafolio.ingestion.codec import validate as codec_validate
        from test_ingestion_review_bundle import ORACLE
        from kurafolio.ingestion.worker_sql import WorkerCallError
        from unittest.mock import patch
        f = self.fixture
        self._install_fence_pair_functions()

        seed = deepcopy(ORACLE['snapshot-seed-t2-plan.json'])
        codec_validate(deepcopy(seed), 'Plan')
        seed_head = seed['heads'][0]
        closure_plan = deepcopy(seed)
        closure_plan['version'] = 2
        closure_plan['mappings'] = []
        closure_plan['new_entities'] = []
        closure_plan['heads'] = [dict(seed_head)]
        closure_plan['closures'] = [{
            'account_id': 'c0000000-0000-4000-8000-000000000001',
            'account_version': 'a' * 64,
            'closing_member_id': seed['inputs'][0]['member_id'],
            'connection_id': seed['pinned_sources'][0]['connection_id'],
            'closing_time': {'tag': 'instant', 'token': '2026-02-02T13:00:00+00:00',
                             'zone': None, 'fractional_digits': 0},
            'heads': [{'key_digest': seed_head['key_digest'],
                       'revision_id': seed_head['next_revision_id']}],
        }]
        codec_validate(deepcopy(closure_plan), 'Plan')
        plan_definition = contracts.definition('Plan', profile='live')
        plan_branches = {branch['properties']['version']['enum'][0]: branch
                         for branch in plan_definition['anyOf']}
        review_definition = contracts.definition('ReviewDocument', 'wire', profile='live')

        def resolve(schema, namespace):
            if '$ref' not in schema:
                return schema
            ref = schema['$ref']
            if ref.startswith('codec-schema.json#/$defs/'):
                return contracts.definition(ref.rsplit('/', 1)[1], 'core', profile='live')
            if ref.startswith('#/$defs/'):
                return contracts.definition(ref.rsplit('/', 1)[1], namespace, profile='live')
            raise AssertionError(f'unexpected ref {ref}')

        def wrong_value(schema, namespace):
            resolved = resolve(schema, namespace)
            if 'anyOf' in resolved:
                return {'synthetic': 'wrong-type'}
            kind = resolved.get('type')
            if kind == 'string' or 'maxLength' in resolved or 'pattern' in resolved:
                return 12345
            if kind in ('integer', 'number'):
                return 'not-a-number'
            if kind == 'boolean':
                return 'not-a-boolean'
            if kind == 'array':
                return {'not': 'an-array'}
            if kind == 'object':
                return ['not-an-object']
            if 'enum' in resolved:
                return 12345 if isinstance(resolved['enum'][0], str) else 'wrong-type'
            return {'wrong': 'type'}

        def over_value(value, schema, namespace):
            resolved = resolve(schema, namespace)
            if 'maxItems' in resolved and isinstance(value, list):
                return [None] * (resolved['maxItems'] + 1)
            if 'maxLength' in resolved and isinstance(value, str):
                return 'a' * (resolved['maxLength'] + 1)
            if ('maximum' in resolved and isinstance(value, int)
                    and not isinstance(value, bool)):
                return resolved['maximum'] + 1
            if 'anyOf' in resolved:
                for branch in resolved['anyOf']:
                    replacement = over_value(value, branch, namespace)
                    if replacement is not None:
                        return replacement
            if isinstance(value, dict):
                for key, child in resolved.get('properties', {}).items():
                    if key in value:
                        replacement = over_value(value[key], child, namespace)
                        if replacement is not None:
                            copy = deepcopy(value)
                            copy[key] = replacement
                            return copy
            return None

        def mutated(base, prop, schema, namespace, kind):
            obj = deepcopy(base)
            if kind == 'missing':
                del obj[prop]
            elif kind == 'wrong_type':
                obj[prop] = wrong_value(schema, namespace)
            elif kind == 'null':
                obj[prop] = None
            elif kind == 'over':
                replacement = over_value(obj[prop], schema, namespace)
                if replacement is None:
                    return None
                obj[prop] = replacement
            else:
                raise AssertionError(kind)
            return obj

        def payload_bytes(value):
            return json.dumps(value, ensure_ascii=False, sort_keys=True,
                              separators=(',', ':'), allow_nan=False).encode('utf-8')

        def capture_ready_bundle():
            minimal = holdings_minimal('fence', [[('F', 'all', ('FT',))]], day=1)
            set_id, _ = self.upload(minimal)
            initial, _ = self.prepare(set_id)
            self.assertEqual(initial['state'], 'NEEDS_MAPPING')
            self.decide(set_id, initial)
            captured = {}
            call = self.sql.call

            def intercept(name, request, raw=None, **kwargs):
                if name == 'prepare_preview_v1':
                    captured.update(request=deepcopy(request), raw=raw, token=kwargs['token'])
                    raise WorkerCallError('import_invalid')
                return call(name, request, raw, **kwargs)

            with patch.object(self.sql, 'call', intercept):
                with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                    outcome = self.worker._prepare_once()
            self.assertEqual(outcome, 'refused')
            return json.loads(captured['raw']), captured['request'], captured['token']

        stats = {'plan_cases': 0, 'review_cases': 0, 'comparisons': 0, 'diffs': []}

        def compare(label, left, right):
            stats['comparisons'] += 1
            if left != right:
                stats['diffs'].append((label, left, right))

        def rebuild(bundle, request):
            payload = payload_bytes(bundle)
            changed = dict(request)
            changed['payload_bytes'] = len(payload)
            changed['bundle_digest'] = hashlib.sha256(payload).hexdigest()
            return changed, payload

        worker_options = dict(f.admin_target, user=f.worker_role,
                              password='example-worker-only')
        baseline = None
        baseline_request = None
        token = None

        def call_plan(function, raw, tenant, portfolio, set_id):
            try:
                conn.execute("SET LOCAL statement_timeout = '30000'")
                value = conn.execute(
                    'SELECT wl_ingestion.' + function + '('
                    'CAST(%s AS uuid),CAST(%s AS uuid),CAST(%s AS uuid),CAST(%s AS bytea))',
                    (tenant, portfolio, set_id, raw)).fetchone()[0]
                return {'value': value}
            except psycopg.Error as error:
                return {'sqlstate': error.sqlstate, 'message': error.diag.message_primary}
            finally:
                conn.rollback()

        def call_prepare(function, request, raw):
            try:
                conn.execute("SET LOCAL statement_timeout = '30000'")
                value = conn.execute(
                    'SELECT wl_ingestion.' + function + '('
                    'CAST(%s AS uuid),CAST(%s AS text),CAST(%s AS jsonb),CAST(%s AS bytea))',
                    (self.sql.worker_id, token, json.dumps(request), raw)).fetchone()[0]
                return {'value': value}
            except psycopg.Error as error:
                return {'sqlstate': error.sqlstate, 'message': error.diag.message_primary}
            finally:
                conn.rollback()

        plan_cases = []
        for label, base, branch in (
            ('seed-v1', seed, plan_branches[1]),
            ('closure-v2', closure_plan, plan_branches[2]),
        ):
            plan_cases.append((f'valid:{label}', base))
            for prop, child in branch['properties'].items():
                for kind in ('missing', 'wrong_type', 'null'):
                    case = mutated(base, prop, child, 'core', kind)
                    plan_cases.append((f'{label}:{prop}:{kind}', case))
                case = mutated(base, prop, child, 'core', 'over')
                if case is not None:
                    plan_cases.append((f'{label}:{prop}:over', case))
            dual = deepcopy(base)
            del dual['tenant_id']
            dual['preview_id'] = 12345
            plan_cases.append((f'{label}:dual-invalid', dual))

        huge = deepcopy(seed)
        huge['heads'] = [dict(seed_head, key_digest=f'{i:064x}') for i in range(40_000)]
        codec_validate(deepcopy(huge), 'Plan')
        for position, tag in ((0, 'first'), (39_999, 'last')):
            case = deepcopy(huge)
            case['heads'] = list(huge['heads'])
            case['heads'][position] = dict(case['heads'][position], next_revision_id=12345)
            plan_cases.append((f'40000-heads:{tag}-invalid', case))

        with psycopg.connect(**worker_options) as conn:
            for label, plan in plan_cases:
                raw = payload_bytes(plan)
                tenant = seed['tenant_id']
                portfolio = seed['portfolio_id']
                set_id = seed['set_id']
                left = call_plan('_validate_plan_fenced_v1', raw, tenant, portfolio, set_id)
                right = call_plan('_validate_plan_unfenced_v1', raw, tenant, portfolio, set_id)
                compare(f'plan-validate:{label}', left, right)
                stats['plan_cases'] += 1
                if label == 'valid:seed-v1':
                    self.assertEqual(left, {'sqlstate': '22023', 'message': 'import_stale'})

            # Capture a live READY lease only for prepare equivalence cases.
            baseline, baseline_request, token = capture_ready_bundle()
            started = time.monotonic()
            review_base = baseline['review']

            def prepare_pair(label, bundle):
                request, raw = rebuild(bundle, baseline_request)
                left = call_prepare('prepare_preview_fenced_v1', request, raw)
                right = call_prepare('prepare_preview_unfenced_v1', request, raw)
                compare(f'prepare:{label}', left, right)
                return left, right

            for label, plan in plan_cases:
                bundle = deepcopy(baseline)
                bundle['plan'] = deepcopy(plan)
                raw_plan = payload_bytes(plan)
                bundle['review']['plan_digest'] = hashlib.sha256(raw_plan).hexdigest()
                prepare_pair(f'plan:{label}', bundle)

            review_cases = [('review:valid', deepcopy(review_base))]
            for prop, child in review_definition['properties'].items():
                for kind in ('missing', 'wrong_type', 'null'):
                    review_cases.append(
                        (f'review:{prop}:{kind}',
                         mutated(review_base, prop, child, 'wire', kind)))
                over = mutated(review_base, prop, child, 'wire', 'over')
                if over is not None:
                    review_cases.append((f'review:{prop}:over', over))
            dual = deepcopy(review_base)
            del dual['id']
            dual['set_id'] = 12345
            review_cases.append(('review:dual-invalid', dual))
            for label, review in review_cases:
                bundle = deepcopy(baseline)
                bundle['review'] = review
                prepare_pair(label, bundle)
                stats['review_cases'] += 1
            prepare_seconds = time.monotonic() - started

        print('FENCE summary plan_cases=%d review_cases=%d comparisons=%d '
              'prepare_s=%.3f differences=%d' % (
                  stats['plan_cases'], stats['review_cases'], stats['comparisons'],
                  prepare_seconds, len(stats['diffs'])), flush=True)
        if stats['diffs']:
            for item in stats['diffs'][:20]:
                print('FENCE diff ' + repr(item), flush=True)
            self.fail(f'Fence equivalence differences: {len(stats["diffs"])}')

for _name in tuple(name for name in dir(ClosureImportPostgresTests) if name.startswith('test_')):
    setattr(IngestionScalePostgresTests, _name, None)


class AcceptedContentComparatorTests(unittest.TestCase):
    """AC-IMP-117-02: comparator detects quantity, cost and account changes without Docker."""

    def test_ac_imp_117_02_comparator_detects_financial_and_account_changes(self):
        from kurafolio.projection.model import (
            AcceptedState, Account, HoldingsHead, Instrument, Money, PositionFact,
        )
        account = Account('account-id', 'v1', 'investment', 'investment', 'Account 00')
        instrument = Instrument('instrument-id', 'v1', 'SECURITY', 'CAD', 'T0', 'XTSE',
                                None, None, None)
        observed = {'tag': 'instant', 'token': '2026-01-01T12:00:00+00:00', 'zone': None,
                    'fractional_digits': 0}
        scope = {'tag': 'all', 'category': None, 'instrument_ids': []}

        def state(quantity='1', cost='2'):
            position = PositionFact(
                'revision', account, instrument, Decimal(quantity),
                Money(Decimal('10'), 'CAD'), Money(Decimal(cost), 'CAD'),
                Money(Decimal('3'), 'CAD'), observed, ())
            head = HoldingsHead('head', account, scope, 'snapshot', observed, 'complete',
                                (position,))
            return accepted_state_content(
                AcceptedState('tenant', 'portfolio', 1, 1, (head,), ()))

        base = state()
        self.assertEqual(base, state())
        self.assertNotEqual(base, state(quantity='2'))
        self.assertNotEqual(base, state(cost='4'))

        minimal = _file_minimal('unit', [
            [('Account 00', 'all', ('T0',))],
            [('Account 01', 'all', ('T1',))],
        ])
        typed = minimal['records'][0]
        base_entry = normalized_source_entry(
            'records', 'r1', 'original', 'original', typed, minimal)
        moved = deepcopy(typed)
        moved['source_account_local_id'] = '1'
        self.assertNotEqual(base_entry, normalized_source_entry(
            'records', 'r1', 'original', 'original', moved, minimal))
        changed_quantity = deepcopy(typed)
        changed_quantity['quantity'] = '99.0000'
        self.assertNotEqual(base_entry, normalized_source_entry(
            'records', 'r1', 'original', 'original', changed_quantity, minimal))
        changed_cost = deepcopy(typed)
        changed_cost['cost_cad'] = {'amount': '88.0000', 'currency': 'CAD'}
        self.assertNotEqual(base_entry, normalized_source_entry(
            'records', 'r1', 'original', 'original', changed_cost, minimal))


class ScaleLimitSelectionTests(unittest.TestCase):
    """AC-IMP-117-01/02: limit mode is explicit and invalid values fail loudly."""

    def test_scale_limit_selection(self):
        self.assertEqual(scale_limits({}), ('headroom', 15.0, 2.5))
        self.assertEqual(scale_limits({LIMIT_MODE_ENV: 'shipped'}),
                         ('shipped', REQUEST_TIMEOUT_MS / 1000.0, 5.0))
        for invalid in ('', '0', '1', 'headroom', 'SHIPPED'):
            with self.subTest(value=invalid):
                with self.assertRaisesRegex(ValueError, LIMIT_MODE_ENV):
                    scale_limits({LIMIT_MODE_ENV: invalid})


try:
    from test_imp007g_pg import Imp007gBookingPostgresTests as _ReferenceScopeBase
except unittest.SkipTest:
    _ReferenceScopeBase = unittest.TestCase


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion scale acceptance')
class ImportReferenceScopePostgresTests(_ReferenceScopeBase):
    """AC-IMP-117-04: the six literal reference-scope cases through 0009."""

    def _accept_trade(self, row, *, connection=None, existing=None, authorities=(),
                      minimal=None, expect=200):
        if minimal is None:
            minimal, raw, discovery = self._trade_fixture([row])
        else:
            raw = ('id,created_at,completed_at,payin_cad,payout_btc,unused\n'
                   + f"{row['id']},{row['created_at']},{row['completed_at']},"
                     f"{row['payin_cad']},{row['payout_btc']},synthetic\n").encode()
            discovery = deepcopy(self._trade_parser2([row], raw))
        result = self.accept_set(minimal=minimal, raw=raw, discovery=discovery,
                                 connection=connection, existing=existing,
                                 authorities=authorities)
        if expect is not None:
            response = result[3]
            self.assertIsNotNone(response, result[1])
            self.assertEqual(expect, response.status_code, response.text)
        return result

    def _first_pair(self):
        row = dict(id='trade-x', created_at='2026-01-01T11:00:00+00:00',
                   completed_at='2026-01-01T12:00:00+00:00',
                   payin_cad='700.00', payout_btc='0.01000000')
        self.provision('parser2')
        _, _, plan, response, decisions = self._accept_trade(row)
        existing = self.existing_targets(decisions)
        accepted = next(fact['accepted_revision_id'] for fact in plan['facts']
                        if fact['collection'] == 'records')
        return row, existing, accepted

    def _accept_new_account(self, row, connection):
        minimal, raw, discovery = self._trade_fixture([row])
        set_result = self.create_set(members=self.new_set_body(connection))
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', review['state'], review)
        self.decide_proposed(set_result['id'], review, prefer='proposed')
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'], review)
        return self.accept(review, plan)

    def _empty_portfolio_reference(self, plan, *, decisions=None, stages=None,
                                   code=None, extra=''):
        """Call 0010 _references_v1 directly with a seeded stored preview and no history."""
        from kurafolio.ingestion.codec import digest
        from test_postgres_migration import IngestionAppendOnlyPostgresTests as seed
        plan = deepcopy(plan)
        if decisions is None:
            decisions = {
                'version': 1, 'operation_id': '10000000-0000-4000-8000-000000000099',
                'expected_set_revision': '1',
                **{k: plan[k] for k in ('mappings', 'new_entities', 'authorities', 'parents')},
            }
        plan['decision_digest'] = digest(decisions)
        script = (seed._plan_seed(plan, decisions=decisions, stages=stages) + '\n'
                  + seed._preview_seed(plan) + '\n' + extra)
        call = ("wl_ingestion._references_v1('" + plan['tenant_id'] + "','"
                + plan['portfolio_id'] + "','" + plan['preview_id'] + "')")
        if code is None:
            check = 'SELECT ' + call + ';'
        else:
            check = ("DO $check$ BEGIN BEGIN PERFORM " + call
                     + "; RAISE EXCEPTION 'reference_expected_rejection'; "
                     + "EXCEPTION WHEN SQLSTATE '22023' THEN IF SQLERRM<>'" + code
                     + "' THEN RAISE; END IF; END; END $check$;")
        self.admin_target_sql(
            'BEGIN;\nSET LOCAL session_replication_role=replica;\n' + script
            + '\nSET LOCAL session_replication_role=origin;\n' + check + '\nROLLBACK;')

    def test_ac_imp_117_04_first_import_reference_checks_on_empty_portfolio(self):
        """AC-IMP-117-04: incoming reference checks run on an empty portfolio's first import."""
        from kurafolio.ingestion.codec import digest, validate
        from test_imp007g_pg import ORACLE
        self.provision('parser2')

        # A benign first import still passes every reference check.
        with self.subTest(case='benign-first-import'):
            self._empty_portfolio_reference(deepcopy(ORACLE['plan-native-first-use.json']))

        # Two connections mapped to one account, same activity kind and overlapping
        # windows: import_conflict without an authority choice, accepted with one.
        plan = deepcopy(ORACLE['plan-native-first-use.json'])
        first = plan['inputs'][0]['member_id']
        second = '20000000-0000-4000-8000-000000000099'
        for name in ('inputs', 'pinned_sources', 'mappings', 'facts'):
            extra = deepcopy(plan[name])
            for ordinal, row in enumerate(extra):
                row['member_id'] = second
                if name == 'pinned_sources':
                    row['connection_id'] = '20000000-0000-4000-8000-000000000098'
                if name == 'facts':
                    row['accepted_revision_id'] = (
                        'a0000000-0000-4000-8000-' + str(ordinal + 1).zfill(12))
                    if row['economic_group_id']:
                        row['economic_group_id'] = 'a0000000-0000-4000-8000-000000000099'
            plan[name].extend(extra)
        head = deepcopy(plan['heads'][0])
        head['next_revision_id'] = plan['facts'][2]['accepted_revision_id']
        head['key_digest'] = digest({
            'version': 1, 'tenant_id': plan['tenant_id'], 'portfolio_id': plan['portfolio_id'],
            'economic_group_id': plan['facts'][2]['economic_group_id'],
        })
        plan['heads'].append(head)
        with self.subTest(case='two-connections-no-choice'):
            self._empty_portfolio_reference(plan, code='import_conflict')

        independent = deepcopy(plan)
        independent['authorities'] = [{
            'kind': 'independent',
            'left': {'form': 'incoming', 'member_id': second,
                     'collection': 'records', 'local_id': '0'},
            'right': {'form': 'incoming', 'member_id': first,
                      'collection': 'records', 'local_id': '0'},
            'evidence_reference': 'Synthetic explicit stream choice',
        }]
        with self.subTest(case='two-connections-independent'):
            self._empty_portfolio_reference(independent)

        # An activity claim that matches no incoming fact is import_conflict.
        plan = deepcopy(ORACLE['plan-first-use.json'])
        minimal = deepcopy(ORACLE['minimal-parser2.json'])
        minimal['records'][0]['economic_references'] = [{
            'provider': 'synthetic.qa', 'source_account_key': 'crypto',
            'kind': 'crypto_transactions', 'source_id': 'missing', 'observation_id': '',
            'revision': 'r9', 'record_kind': None,
        }]
        validate(minimal, 'Minimal')
        stage_digest = digest(minimal)
        plan['inputs'][0]['stage_digest'] = stage_digest
        with self.subTest(case='claim-matching-nothing'):
            self._empty_portfolio_reference(plan, stages={stage_digest: minimal},
                                            code='import_conflict')

        # Two incoming facts with one source identity and revision but different
        # material are import_conflict.
        plan = deepcopy(ORACLE['plan-first-use.json'])
        minimal = deepcopy(ORACLE['minimal-parser2.json'])
        duplicate = deepcopy(minimal['records'][0])
        duplicate['local_id'] = '1'
        duplicate['acquisition_cost']['amount'] = '1.00'
        duplicate['acquisition_cost_cad']['amount'] = '1.00'
        minimal['records'].append(duplicate)
        validate(minimal, 'Minimal')
        stage_digest = digest(minimal)
        plan['inputs'][0]['stage_digest'] = stage_digest
        extra_fact = deepcopy(plan['facts'][0])
        extra_fact['local_id'] = '1'
        extra_fact['accepted_revision_id'] = 'c0000000-0000-4000-8000-000000000099'
        extra_fact['financial_digest'] = 'd' * 64
        plan['facts'].append(extra_fact)
        with self.subTest(case='duplicate-identity'):
            self._empty_portfolio_reference(plan, stages={stage_digest: minimal},
                                            code='import_conflict')

    def _conflict_with_forged_ready_refusal(self, *, minimal, raw, discovery,
                                             connection, existing, authorities=()):
        """Drive the worker to CONFLICT and submit a hand-built READY bundle without a choice."""
        from unittest.mock import patch
        from copy import deepcopy
        import hashlib
        import uuid
        from kurafolio.ingestion import review_bundle
        from kurafolio.ingestion.codec import encode
        from kurafolio.ingestion.worker_sql import WorkerCallError
        from kurafolio.persistence.context import execute
        from test_ingestion_review_bundle import sequential_allocator

        set_result = self.create_set(members=self.new_set_body(connection))
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, _ = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', review['state'], review)
        self.decide_proposed(set_result['id'], review, existing=existing,
                             authorities=authorities)
        sql = self.worker_sql()
        original = sql.call
        captured_pages, forged = [], []

        def intercept(name, request, payload=None, **kwargs):
            if name == 'read_plan_basis_v1':
                value = original(name, request, payload, **kwargs)
                captured_pages.append((request, value))
                return value
            if name == 'prepare_preview_v1':
                with self.owner_db.engine.begin() as conn:
                    before = execute(conn, """
                        SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id
                    """, id=set_result['id']).scalar_one()
                pages = [deepcopy(page) for _, page in captured_pages]
                for page in pages:
                    if page['resource'] == 'heads':
                        page['rows'] = [row for row in page['rows']
                                        if row.get('kind') not in
                                        ('accepted_stream', 'accepted_window')]
                bundle = review_bundle.build_review_bundle(
                    pages, preview_id=str(uuid.uuid4()), allocate_id=sequential_allocator())
                self.assertEqual('READY', bundle['review']['state'])
                self.assertIsNotNone(bundle['plan'])
                forged_raw = encode(bundle)
                try:
                    original(name, dict(
                        request, request_id=str(uuid.uuid4()),
                        payload_bytes=len(forged_raw),
                        bundle_digest=hashlib.sha256(forged_raw).hexdigest()),
                        forged_raw, **kwargs)
                except WorkerCallError as error:
                    code = error.code
                else:
                    code = 'accepted'
                with self.owner_db.engine.begin() as conn:
                    after = execute(conn, """
                        SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id
                    """, id=set_result['id']).scalar_one()
                forged.append((code, before, after))
                return original(name, request, payload, **kwargs)
            return original(name, request, payload, **kwargs)

        with patch.object(sql, 'call', intercept), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        self.assertEqual(len(forged), 1)
        self.assertEqual(forged[0][0], 'import_conflict')
        self.assertEqual(forged[0][1], forged[0][2])
        _, review, plan = self.preview(set_result['id'])
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        return set_result, review, plan

    def test_ac_imp_117_04_reference_scope_cases(self):
        """The six D4 literal outcomes through real worker and gateway functions."""
        from kurafolio.persistence.context import execute
        # 1. Two connections to one account, same kind, overlapping, no choice.
        row, existing, accepted = self._first_pair()
        connection2 = self.new_connection('Synthetic c2')
        minimal, raw, discovery = self._trade_fixture([row])
        set_result, review, plan = self._conflict_with_forged_ready_refusal(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing)
        rows = review['content']['rows']
        conflict = [r for r in rows if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['action'], r['required_decision']) for r in conflict],
                         [('conflict', 'authority')])
        competing = [r for r in rows if r['type'] == 'competing_streams']
        self.assertEqual(len(competing), 1)
        self.assertEqual(competing[0]['pair_count'], '1')
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(0, int(execute(conn, """SELECT count(*) FROM wl_ingestion.previews
                WHERE set_id=:id AND plan_bytes IS NOT NULL""", id=set_result['id']).scalar_one()))

        # 2a. Same with an independent choice is accepted.
        row, existing, accepted = self._first_pair()
        connection2 = self.new_connection('Synthetic c2')
        minimal, raw, discovery = self._trade_fixture([row])
        _, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing,
            authorities=[('independent', 'records', '0', accepted)])
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual('READY', review['state'])

        # 2b. A later import of the same connection's source uses the stored link.
        again = self._accept_trade(row, existing=existing)
        self.assertEqual(200, again[3].status_code, again[3].text)

        # 3a. Second connection mapped to another account is accepted.
        row, existing, accepted = self._first_pair()
        connection2 = self.new_connection('Synthetic other account')
        response = self._accept_new_account(row, connection2)
        self.assertEqual(200, response.status_code, response.text)

        # 3b. Same account, different activity kind is accepted.
        row, existing, accepted = self._first_pair()
        connection2 = self.new_connection('Synthetic other kind')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal['records'][0].update(kind='SELL', source_type='sell')
        _, review, plan, response, _ = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing)
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)

        # 4. Activity booked several sets earlier, no shared source key.
        row, existing, accepted = self._first_pair()
        connection2 = self.new_connection('Synthetic c2 later')
        for number in (1, 2):
            other = dict(row, id=f'trade-earlier-{number}',
                         created_at=f'2026-01-0{number}T11:00:00+00:00',
                         completed_at=f'2026-01-0{number}T12:00:00+00:00')
            self._accept_trade(other, existing=existing)
        later = dict(row, id='trade-later')
        minimal, raw, discovery = self._trade_fixture([later])
        set_result, review, plan = self._conflict_with_forged_ready_refusal(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing)
        rows = review['content']['rows']
        conflict = [r for r in rows if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['action'], r['required_decision']) for r in conflict],
                         [('conflict', 'authority')])
        competing = [r for r in rows if r['type'] == 'competing_streams']
        self.assertEqual((len(competing), competing[0]['pair_count']), (1, '3'))

        # 5. Incoming claim naming exactly one accepted activity with no shared key.
        row, existing, accepted = self._first_pair()
        claim_row = dict(row, id='trade-claim')
        minimal, raw, discovery = self._trade_fixture([claim_row])
        minimal['records'][0]['economic_references'] = [
            self._claim('crypto_transactions', 'trade-x', '', 'r1', account='crypto')]
        raw = ('id,created_at,completed_at,payin_cad,payout_btc,unused\n'
               f"{claim_row['id']},{claim_row['created_at']},{claim_row['completed_at']},"
               f"{claim_row['payin_cad']},{claim_row['payout_btc']},synthetic\n").encode()
        discovery = self._trade_parser2([claim_row], raw)
        _, review, plan, response, _ = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery,
            existing=existing)
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual('READY', review['state'])

        # 6. Claim naming no accepted or incoming fact is a CONFLICT review.
        row, existing, accepted = self._first_pair()
        connection2 = self.new_connection('Synthetic c2 missing claim')
        missing_row = dict(row, id='trade-missing-claim')
        minimal, raw, discovery = self._trade_fixture([missing_row])
        minimal['records'][0]['economic_references'] = [
            self._claim('crypto_transactions', 'missing', '', 'r9', account='crypto')]
        raw = ('id,created_at,completed_at,payin_cad,payout_btc,unused\n'
               f"{missing_row['id']},{missing_row['created_at']},{missing_row['completed_at']},"
               f"{missing_row['payin_cad']},{missing_row['payout_btc']},synthetic\n").encode()
        discovery = self._trade_parser2([missing_row], raw)
        _, review, plan, response, _ = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing)
        self.assertIsNotNone(review)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        self.assertIsNone(response)
        conflicts = [row for row in review['content']['rows']
                     if row['type'] == 'fact' and row['action'] == 'conflict']
        self.assertEqual(1, len(conflicts))
        self.assertEqual('identity', conflicts[0]['required_decision'])


for _name in tuple(name for name in dir(_ReferenceScopeBase) if name.startswith('test_')):
    setattr(ImportReferenceScopePostgresTests, _name, None)
# Keep discovery from collecting the imported closure/IMP-007G suites here.
del ClosureImportPostgresTests, _ReferenceScopeBase
