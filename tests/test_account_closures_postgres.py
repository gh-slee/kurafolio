"""Synthetic holdings fixtures for the account closure acceptance cases."""
from copy import deepcopy
import unittest

from kurafolio.ingestion.codec import validate
from kurafolio.ingestion.review_bundle import build_review_bundle

from tests.test_ingestion_review_bundle import (
    ORACLE, oracle_basis, proposed_ready, replace_minimal, sequential_allocator,
)


def holdings_minimal(name, snapshots):
    """Build synthetic Minimal evidence from (account, scope, tickers) groups."""
    minimal = deepcopy(ORACLE['snapshot-t1-minimal.json'])
    account_template, asset_template, position_template, coverage_template, snapshot_template = (
        minimal[key][0] for key in ('accounts', 'assets', 'records', 'coverage', 'snapshots')
    )
    for key in ('accounts', 'assets', 'records', 'coverage', 'snapshots'):
        minimal[key] = []
    accounts, assets = {}, {}
    for number, groups in enumerate(snapshots):
        source_id = f'{name}-{number}'
        snapshot = {**snapshot_template, 'local_id': str(number), 'source_id': source_id,
                    'revision': source_id, 'account_local_ids': [],
                    'coverage_local_ids': [], 'position_local_ids': []}
        for account, tag, tickers in groups:
            if account not in accounts:
                accounts[account] = str(len(accounts))
                minimal['accounts'].append({**account_template, 'local_id': accounts[account],
                                            'label': f'Synthetic {account}', 'source_account_key': account})
            account_id = accounts[account]
            snapshot['account_local_ids'].append(account_id)
            asset_ids = []
            for ticker in tickers:
                if ticker not in assets:
                    assets[ticker] = str(len(assets))
                    asset = {**asset_template, 'local_id': assets[ticker], 'ticker': ticker,
                             'source_descriptor': f'Synthetic {ticker}'}
                    if ticker == 'CAD':
                        asset.update(kind='CASH', ticker=None, mic=None, symbol='CAD')
                    minimal['assets'].append(asset)
                asset_ids.append(assets[ticker])
                position_id = str(len(minimal['records']))
                snapshot['position_local_ids'].append(position_id)
                minimal['records'].append({
                    **position_template, 'local_id': position_id,
                    'source_account_local_id': account_id, 'asset_local_id': assets[ticker],
                    'identity': {**position_template['identity'], 'source_id': f'{account}-{ticker}',
                                 'observation_id': source_id, 'revision': source_id},
                })
            coverage_id = str(len(minimal['coverage']))
            snapshot['coverage_local_ids'].append(coverage_id)
            category = ('CASH' if tickers == ('CAD',) else 'SECURITY') if tag == 'category' else None
            minimal['coverage'].append({
                **coverage_template, 'local_id': coverage_id, 'account_local_id': account_id,
                'observation_id': source_id, 'revision': source_id,
                'instrument_scope': {'tag': tag, 'category': category,
                                     'asset_local_ids': asset_ids if tag == 'instruments' else []},
            })
        minimal['snapshots'].append(snapshot)
    validate(minimal, 'Minimal')
    return minimal


class ClosureFixtureAdmissionTests(unittest.TestCase):
    def test_proposed_target_declarations(self):
        """AC-IMP-007T-01, AC-IMP-007T-03, AC-IMP-007T-06: first files fit decisions."""
        tickers = tuple(f'Z{i:02}' for i in range(1, 66))
        fixtures = (
            ('F1', [[('P', 'all', ('PA', 'PB')), ('Q', 'category', ('QA', 'QB'))]], 6, 2),
            ('Q2', [[('Q2', 'category', ('QA',))], [('Q2', 'category', ('CAD',))]], 3, 2),
            ('ZF1', [[(f'Z{n}', 'instruments', (ticker,))]
                     for n in (60, 61, 64) for ticker in tickers[:n]], 67, 185),
            ('Z65', [[('Z65', 'instruments', (ticker,))] for ticker in tickers], 66, 65),
        )
        for name, groups, count, heads in fixtures:
            with self.subTest(fixture=name):
                minimal = holdings_minimal(name, groups)
                pages, review, _, _ = oracle_basis('snapshot-seed-t2')
                pages = proposed_ready(replace_minimal(pages, minimal))
                built = build_review_bundle(pages, preview_id=review['id'], allocate_id=sequential_allocator())
                self.assertEqual(built['review']['state'], 'READY')
                plan = built['plan']
                self.assertEqual(len(plan['mappings']), count)
                declarations = {(x['kind'], x['id'], x['version']) for x in plan['new_entities']}
                self.assertEqual(len(plan['new_entities']), count)
                self.assertEqual(declarations, {
                    (x['entity_kind'], x['target']['id'], x['target']['version'])
                    for x in plan['mappings'] if x['target']['mode'] == 'proposed'
                })
                self.assertEqual(len(plan['heads']), heads)
