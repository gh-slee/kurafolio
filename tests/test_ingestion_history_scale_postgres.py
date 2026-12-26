"""AC-IMP-117-07 accepted-history basis growth on synthetic PostgreSQL 18.

This is a separate opt-in from the measuring suite: set
KURAFOLIO_INGESTION_SCALE_TEST=1 and KURAFOLIO_INGESTION_TEST=1. The number of
history sets is read from KURAFOLIO_INGESTION_SCALE_SETS (default 520). The
25% comparison with 108 heads in seven accepted sets applies only to the full
520-set run; the 52-set smoke asserts first-lease preparation and a basis total
under 30 seconds.
"""
from collections import defaultdict
from copy import deepcopy
import json
import os
import time
import unittest
import uuid

from kurafolio.ingestion.codec import validate

from test_account_closures_postgres import ClosureImportPostgresTests, holdings_minimal


INGESTION_OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
SCALE_OPT_IN = os.environ.get('KURAFOLIO_INGESTION_SCALE_TEST') == '1'
PEAK_KIB = 524_288
ACCOUNTS = tuple(f'HIST{number:02}' for number in range(10))


def history_file(sets_index, tickers, *, day=1, accounts=ACCOUNTS):
    """A holdings file whose instruments snapshots cover ``accounts`` per ticker."""
    snapshots = []
    for ticker, covered in zip(tickers, accounts if isinstance(accounts[0], (list, tuple))
                                  else [accounts] * len(tickers), strict=True):
        snapshots.append([(account, 'instruments', (ticker,)) for account in covered])
    return holdings_minimal(f'HISTORY-{sets_index}-{uuid.uuid4().hex[:8]}', snapshots, day=day)


def seven_set_files():
    """Seven sets adding 108 distinct heads with instruments-scope snapshots."""
    files = []
    for number in range(6):
        files.append(history_file(number, [f'H7-{number:03}']))
    snapshots = [
        [(account, 'instruments', (f'H7-tail-{pos:02}',)) for account in ACCOUNTS]
        for pos in range(4)
    ]
    snapshots.append([(account, 'instruments', ('H7-tail-04',)) for account in ACCOUNTS[:8]])
    files.append(holdings_minimal('HISTORY-7-tail', snapshots, day=1))
    return files


def scale_file(number, *, day=1):
    return history_file(number, [f'HS-{number:04}'], day=day)


@unittest.skipUnless(INGESTION_OPT_IN and SCALE_OPT_IN,
                     'Opt-in isolated ingestion history-scale acceptance')
class ImportHistoryScalePostgresTests(ClosureImportPostgresTests):
    def touch_session(self):
        """Record deliberate activity through the product route so the login stays live."""
        f = self.fixture
        response = f.client.post('/api/v2/auth/activity', json={}, headers=f.headers)
        self.assertEqual(response.status_code, 204, response.text)
        self.principal = f.app.state.auth.resolve(f.client.cookies.get(f.settings.cookie_name))

    def assert_memory_bound(self, label):
        max_sampled = max_bound = 0
        for pid, calls in self.memory.calls.items():
            for role, name, peak, elapsed, sqlstate, closing, reading in calls:
                self.assertLessEqual(peak, PEAK_KIB,
                                     f'{label} {role}.{name} sampled peak {peak}')
                self.assertLessEqual(reading['bound_kib'], PEAK_KIB,
                                     f'{label} {role}.{name} bound {reading["bound_kib"]} '
                                     f'sampled {peak}')
                max_sampled = max(max_sampled, peak)
                max_bound = max(max_bound, reading['bound_kib'])
        print(f'HISTORY memory label={label} max_sampled_KiB={max_sampled} '
              f'max_bound_KiB={max_bound}', flush=True)

    def book_history(self, files, *, accounts_existing=None, assets_existing=None):
        existing = dict(accounts_existing or {})
        assets = dict(assets_existing or {})
        accounts = {}
        heads = set()
        for index, minimal in enumerate(files, 1):
            self.touch_session()
            self.wait_for_raw_window()
            self.touch_session()
            tickers = [row['ticker'] for row in minimal['assets']]
            mapped_existing = dict(existing)
            for local, ticker in enumerate(tickers):
                if ticker in assets:
                    mapped_existing[('instrument', str(local))] = assets[ticker]
            if index == 1 or index == 52 or (index - 1) % 52 == 0:
                print(f'HISTORY set={index} tickers={len(tickers)} '
                      f'accounts={len(minimal["accounts"])}', flush=True)

            def timing(prepare_s, confirm_s, status, number=index):
                if number % 52 == 0:
                    print(f'HISTORY timing set={number} prepare_s={prepare_s:.3f} '
                          f'confirm_s={confirm_s:.3f} basis_s={self.basis_seconds:.3f} '
                          f'http={status}', flush=True)

            mapped, _, review, plan = self.paid(
                minimal, existing=mapped_existing if accounts else None, timing=timing)
            self.worker._cleanup_once()
            self.assertEqual(plan['version'], 1)
            if not accounts:
                accounts = {key: mapped[key] for key in
                            (('account', str(number)) for number in range(len(minimal['accounts'])))}
                existing.update(accounts)
            else:
                existing.update({key: value for key, value in mapped.items()
                                 if key[0] == 'account'})
            for local, ticker in enumerate(tickers):
                assets[ticker] = mapped[('instrument', str(local))]
            head_keys = {head['key_digest'] for head in plan['heads']}
            heads.update(head_keys)
            print(f'HISTORY accepted set={index} heads={len(head_keys)} total_heads={len(heads)}',
                  flush=True)
        return existing, assets, heads

    def measure_new_one_snapshot_set(self, existing, accounts_existing):
        minimal = history_file('new', ['HISTORY-NEW'], day=22)
        self.touch_session()
        self.wait_for_raw_window()
        self.touch_session()
        set_id, _ = self.upload(minimal)
        original = self.sql.call
        per_resource = defaultdict(float)
        rows = defaultdict(list)
        phase = {'value': 'mapping'}

        def measured(name, request, *args, **kwargs):
            if name != 'read_plan_basis_v1':
                return original(name, request, *args, **kwargs)
            started = time.monotonic()
            result = original(name, request, *args, **kwargs)
            elapsed = time.monotonic() - started
            per_resource[request['resource']] += elapsed
            if phase['value'] == 'ready':
                rows[request['resource']].extend(result.get('rows', []))
            return result

        from unittest.mock import patch
        with patch.object(self.sql, 'call', measured):
            initial, _ = self.prepare(set_id)
            self.assertEqual(initial['state'], 'NEEDS_MAPPING')
            mapped = self.decide(set_id, initial, existing=existing)
            phase['value'] = 'ready'
            review, plan = self.prepare(set_id)
        basis_total = sum(per_resource.values())
        self.assertEqual(review['state'], 'READY')
        self.assertEqual(len(plan['heads']), len(ACCOUNTS))
        holdings = [row for row in rows['heads'] if row.get('kind') == 'holdings_account']
        self.assertEqual(len(holdings), len(ACCOUNTS))
        entities = [row for row in rows['entities'] if row.get('kind') == 'entity']
        self.assertGreaterEqual(len({row['candidate']['entity_kind'] for row in entities}), 1)
        self.assertEqual({row['candidate']['entity_kind'] for row in entities}, {'account'})
        print('HISTORY measured basis_s=%.3f per_resource=%s confirm_pending_heads=%d'
              % (basis_total, {key: round(value, 3) for key, value in sorted(per_resource.items())},
                 len(plan['heads'])), flush=True)
        return basis_total, per_resource, mapped, review, plan

    def test_ac_imp_117_07_history_basis_growth(self):
        """AC-IMP-117-07: basis work stays independent of accepted history."""
        sets = int(os.environ.get('KURAFOLIO_INGESTION_SCALE_SETS', '520'))
        self.assertIn(sets, (7, 52, 520))
        reference = None
        if sets == 520:
            # The reference measurement uses a separate fresh portfolio with 7 sets
            # and 108 heads, so only the accepted history differs.
            ref_files = seven_set_files()
            existing, assets, heads = self.book_history(ref_files)
            self.assertEqual(len(heads), 108)
            reference, _, _, _, _ = self.measure_new_one_snapshot_set(existing, assets)
            self.new_portfolio()

        if sets == 7:
            files = seven_set_files()
        elif sets == 52:
            files = [scale_file(number) for number in range(52)]
        else:
            files = [scale_file(number) for number in range(500)]
            for number in range(500, 520):
                files.append(history_file(number, [f'HS-{(number - 500) * 7:04}'],
                                          day=2 + (number % 19)))
        existing, assets, heads = self.book_history(files)
        self.assertEqual(len(heads), 108 if sets == 7 else 5000 if sets == 520 else sets * 10)
        basis_total, per_resource, mapped, review, plan = self.measure_new_one_snapshot_set(
            existing, assets)
        print(f'HISTORY result sets={sets} heads={len(heads)} basis_s={basis_total:.3f} '
              f'per_resource={json.dumps({k: round(v, 3) for k, v in sorted(per_resource.items())})}',
              flush=True)
        self.assertLess(basis_total, 30.0)
        if sets == 520:
            self.assertLessEqual(basis_total, 1.25 * reference)
            self.assertGreater(reference, 0.0)
        # Record (not assert) the confirmation after the measured prepare.
        response = self.confirm(review, plan)
        self.assertEqual(response.status_code, 200, response.text)
        self.assert_memory_bound(f'sets={sets}')


for _name in tuple(name for name in dir(ClosureImportPostgresTests) if name.startswith('test_')):
    setattr(ImportHistoryScalePostgresTests, _name, None)
# Keep discovery from collecting the imported closure suite in this opt-in module.
del ClosureImportPostgresTests
