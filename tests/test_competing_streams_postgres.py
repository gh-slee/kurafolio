"""Opt-in real PostgreSQL acceptance for IMP-007X competing source streams."""
from __future__ import annotations

from copy import deepcopy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import time
import unittest
import uuid

if not all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'psycopg', 'fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional PostgreSQL and Web dependencies required')

from kurafolio.ingestion.codec import encode, digest
from kurafolio.persistence.context import execute
import test_imp007g_pg as impg
ORACLE = impg.ORACLE
_instant_dict = impg._instant_dict

OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
OWN_TESTS = {
    'test_ac_imp_007x_02_two_local_accounts_between_members',
    'test_ac_imp_007x_02_two_local_accounts_target_control',
    'test_ac_imp_007x_02_two_local_accounts_target',
    'test_ac_imp_007x_02_base_conflict_and_independent_accept',
    'test_ac_imp_007x_02_authority_choice',
    'test_ac_imp_007x_02_two_activities_and_one_decision',
    'test_ac_imp_007x_02_inclusive_boundary_conflict',
    'test_ac_imp_007x_03_nonoverlap_and_third_cases',
    'test_ac_imp_007x_03_target_and_scope_mismatches',
    'test_ac_imp_007x_03_duplicate_after_independent_with_new_activity',
    'test_ac_imp_007x_03_duplicate_only_wider_window',
    'test_ac_imp_007x_03_voided_head_and_historical_decision',
    'test_ac_imp_007x_07_active_accepted_stream_kind_is_buy',
    'test_ac_imp_007x_07_scope_and_account_kind_isolation',
    'test_ac_imp_007x_07_second_tenant_and_empty_portfolio',
    'test_ac_imp_007x_07_one_input_booked_by_two_plans',
    'test_ac_imp_007x_07_101_heads_paging_and_changed_cursor',
    'test_ac_imp_007x_08_tampered_competing_rows',
    'test_ac_imp_007x_08_144_pairs_and_earlier_decision',
    'test_ac_imp_007x_09_upgrade_faults_and_second_run',
    'test_ac_imp_007x_09_history_previews_and_refused_upgrade',
    'test_ac_imp_007x_cost_500_by_500',
    'test_ac_imp_007x_04_differential_500_cases',
    'test_ac_imp_007x_10_defect_cases',
    'test_ac_imp_007x_11_128_pairs_request_and_confirm',
    'test_ac_imp_007x_11_129_pairs_partial',
    'test_ac_imp_007x_12_repeated_imports_b1_b2',
    'test_ac_imp_007x_12_repeated_imports_claim',
    'test_ac_imp_007x_12_repeated_imports_two_members',
    'test_ac_imp_007x_12_repeated_imports_corrected',
    'test_ac_imp_007x_12_repeated_imports_rules',
    'test_ac_imp_007x_07_named_head_guard',
}


def window(start='2026-01-01T00:00:00+00:00', end='2026-02-01T00:00:00+00:00',
           start_inclusive=True, end_inclusive=False):
    return {'tag': 'interval', 'start': _instant_dict(start), 'end': _instant_dict(end),
            'start_inclusive': start_inclusive, 'end_inclusive': end_inclusive}


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion PostgreSQL acceptance')
class CompetingStreamsPostgresTests(impg.Imp007gBookingPostgresTests):
    def trade_row(self, source_id, completed='2026-01-20T12:00:00+00:00'):
        created = completed.replace('T12:', 'T11:')
        return dict(id=source_id, created_at=created, completed_at=completed,
                    payin_cad='700.00', payout_btc='0.01000000')

    def minimal_window(self, minimal, time_window, events=None):
        minimal = deepcopy(minimal)
        minimal['coverage'][0]['time'] = deepcopy(time_window)
        if events:
            for record, event in zip(minimal['records'], events, strict=True):
                record['event_time'] = _instant_dict(event)
                record['lifecycle']['completed_at'] = _instant_dict(event)
                created = event.replace('T12:', 'T11:')
                record['lifecycle']['created_at'] = _instant_dict(created)
        return minimal

    def first_pair(self, *, accepted_window=None, event='2026-01-01T12:00:00+00:00'):
        self.provision('parser2')
        row = self.trade_row('trade-a1', event)
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, accepted_window or window(), [event])
        set_result, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery)
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        accepted = next(f['accepted_revision_id'] for f in plan['facts']
                        if f['collection'] == 'records')
        return row, existing, accepted

    def second_set(self, connection, existing, *, rows, minimal=None, raw=None, discovery=None,
                   authorities=(), accept=False, prestate=None):
        if minimal is None:
            minimal, raw, discovery = self._trade_fixture(rows)
        set_result, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection,
            existing=existing, authorities=authorities, accept=accept, prestate=prestate)
        return set_result, review, plan, response, decisions

    def decide_modes(self, set_id, review, *, existing=None, proposed=(), authorities=(),
                     parents=(), omit=(), operation=None):
        """Submit decisions with explicit proposed targets for selected entity keys."""
        decisions = self.proposed_decisions(
            review, operation=operation, omit=omit, existing=existing,
            authorities=authorities, parents=parents)
        proposed = set(proposed)
        candidate_rows = [row['candidate'] for row in review['content']['rows']
                          if row['type'] == 'target_candidate']
        if proposed:
            mappings = []
            for mapping in decisions['mappings']:
                key = (mapping['entity_kind'], mapping['local_id'])
                if key in proposed:
                    candidate = next(c for c in candidate_rows
                                     if (c['entity_kind'], c['local_id']) == key
                                     and c['target']['mode'] == 'proposed')
                    mapping = {'member_id': candidate['member_id'],
                               **{k: candidate[k] for k in ('entity_kind', 'local_id', 'target')}}
                mappings.append(mapping)
            decisions['mappings'] = mappings
        new_entities = []
        for mapping in decisions['mappings']:
            if mapping['target']['mode'] != 'proposed':
                continue
            candidate = next(c for c in candidate_rows
                             if (c['entity_kind'], c['local_id']) ==
                                (mapping['entity_kind'], mapping['local_id'])
                             and c['target'] == mapping['target'])
            new_entities.append({'member_id': candidate['member_id'],
                                 'kind': mapping['entity_kind'],
                                 'local_id': mapping['local_id'],
                                 'id': mapping['target']['id'],
                                 'version': mapping['target']['version']})
        decisions['new_entities'] = new_entities
        self.gateway.call('decide_set_v1', self.principal,
                          {'set_id': set_id, 'decisions': decisions},
                          deadline=time.monotonic() + 30)
        return decisions

    def run_set(self, *, minimal, raw, discovery, connection=None, existing=None,
                proposed=(), authorities=(), parents=(), accept=True):
        connection = connection or self.connection['id']
        set_result = self.create_set(members=self.new_set_body(connection))
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        if outcome != 'prepared':
            with self.owner_db.engine.begin() as conn:
                row = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                              id=set_result['id']).one()
            return set_result, {'state': row[0], 'refused': logs.output}, None, None, None
        _, review, plan = self.preview(set_result['id'])
        decisions = None
        if review['state'] == 'NEEDS_MAPPING':
            member_id = set_result['members'][0]['id']
            authority_rows = []
            for item in authorities:
                kind, collection, local_id = item[:3]
                right_accepted = item[3] if len(item) > 3 else None
                right = (None if right_accepted is None else
                         {'form': 'accepted', 'accepted_revision_id': right_accepted})
                authority_rows.append({
                    'kind': kind, 'evidence_reference': 'synthetic-authority',
                    'left': {'form': 'incoming', 'member_id': member_id,
                             'collection': collection, 'local_id': local_id},
                    'right': right})
            parent_rows = [{
                'member_id': member_id, 'collection': collection,
                'local_id': local_id, 'parent_revision_id': parent_revision_id,
                'reason': reason} for collection, local_id, parent_revision_id, reason in parents]
            decisions = self.decide_modes(
                set_result['id'], review, existing=existing, proposed=proposed,
                authorities=authority_rows, parents=parent_rows)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                outcome = worker._prepare_once()
            if outcome != 'prepared':
                with self.owner_db.engine.begin() as conn:
                    row = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                  id=set_result['id']).one()
                return set_result, {'state': row[0], 'refused': logs.output}, None, None, decisions
            _, review, plan = self.preview(set_result['id'])
        response = None
        if accept and review['state'] == 'READY' and plan is not None:
            response = self.accept(review, plan)
        return set_result, review, plan, response, decisions

    def run_set_capture(self, *, minimal, raw, discovery, connection=None, existing=None,
                        proposed=(), authorities=(), capture_hook=None, accept=False):
        """Like run_set but returns the basis pages and rows captured on the final prepare."""
        from unittest.mock import patch
        connection = connection or self.connection['id']
        set_result = self.create_set(members=self.new_set_body(connection))
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        if outcome != 'prepared':
            with self.owner_db.engine.begin() as conn:
                row = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                              id=set_result['id']).one()
            return set_result, {'state': row[0], 'refused': logs.output}, None, None, None, []
        _, review, plan = self.preview(set_result['id'])
        decisions = None
        if review['state'] == 'NEEDS_MAPPING':
            member_id = set_result['members'][0]['id']
            authority_rows = []
            for item in authorities:
                kind, collection, local_id = item[:3]
                right_accepted = item[3] if len(item) > 3 else None
                right = (None if right_accepted is None else
                         {'form': 'accepted', 'accepted_revision_id': right_accepted})
                authority_rows.append({
                    'kind': kind, 'evidence_reference': 'synthetic-authority',
                    'left': {'form': 'incoming', 'member_id': member_id,
                             'collection': collection, 'local_id': local_id},
                    'right': right})
            decisions = self.decide_modes(
                set_result['id'], review, existing=existing, proposed=proposed,
                authorities=authority_rows)
        sql = self.worker_sql()
        original = sql.call
        pages = []

        def capture(name, request, *args, **kwargs):
            value = original(name, request, *args, **kwargs)
            if name == 'read_plan_basis_v1':
                pages.append((request, value))
                if capture_hook is not None:
                    capture_hook(request, value, original, args, kwargs)
            return value

        with patch.object(sql, 'call', capture), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        if outcome != 'prepared':
            with self.owner_db.engine.begin() as conn:
                row = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                              id=set_result['id']).one()
            return set_result, {'state': row[0], 'refused': logs.output}, None, None, decisions, pages
        _, review, plan = self.preview(set_result['id'])
        response = None
        if accept and review['state'] == 'READY' and plan is not None:
            response = self.accept(review, plan)
        return set_result, review, plan, response, decisions, pages

    def prepare_with_variants(self, set_id, variants, *, existing=None, proposed=(),
                              authorities=()):
        """Run one prepare lease and submit each forged bundle to prepare_preview_v1."""
        from unittest.mock import patch
        from kurafolio.ingestion.worker_sql import WorkerCallError
        # Drive to NEEDS_MAPPING first if decisions are still required.
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            outcome = worker._prepare_once()
        self.assertEqual('prepared', outcome)
        _, review, _ = self.preview(set_id)
        if review['state'] == 'NEEDS_MAPPING':
            member_id = next(row['member_id'] for row in review['content']['rows']
                             if row['type'] == 'source_entity')
            authority_rows = []
            for item in authorities:
                kind, collection, local_id = item[:3]
                right_accepted = item[3] if len(item) > 3 else None
                right = (None if right_accepted is None else
                         {'form': 'accepted', 'accepted_revision_id': right_accepted})
                authority_rows.append({
                    'kind': kind, 'evidence_reference': 'synthetic-authority',
                    'left': {'form': 'incoming', 'member_id': member_id,
                             'collection': collection, 'local_id': local_id},
                    'right': right})
            self.decide_modes(set_id, review, existing=existing, proposed=proposed,
                              authorities=authority_rows)
        sql = self.worker_sql()
        original = sql.call
        observed = []
        before = None
        with self.owner_db.engine.begin() as conn:
            before = execute(conn, 'SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id',
                             id=set_id).scalar_one()

        def intercept(name, request, raw=None, **kwargs):
            if name != 'prepare_preview_v1':
                return original(name, request, raw, **kwargs)
            baseline = json.loads(raw)
            nonlocal before
            for label, mutate, expected in variants:
                bundle = deepcopy(baseline)
                mutate(bundle)
                review_row, plan_row = bundle['review'], bundle['plan']
                for i, row in enumerate(review_row['content']['rows']):
                    row['ordinal'] = str(i)
                review_row['content_digest'] = digest(review_row['content'])
                if plan_row is not None:
                    plan_row['review_content_digest'] = review_row['content_digest']
                review_row['plan_digest'] = None if plan_row is None else digest(plan_row)
                forged = encode(bundle)
                try:
                    original(name, dict(request, request_id=str(uuid.uuid4()),
                                        payload_bytes=len(forged),
                                        bundle_digest=hashlib.sha256(forged).hexdigest()),
                             forged, **kwargs)
                except WorkerCallError as error:
                    code = error.code
                else:
                    code = 'accepted'
                with self.owner_db.engine.begin() as conn:
                    after = execute(conn, 'SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id',
                                    id=set_id).scalar_one()
                observed.append((label, code, after))
            return original(name, request, raw, **kwargs)

        with patch.object(sql, 'call', intercept), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        self.assertEqual(observed, [(label, expected, before)
                                    for label, _, expected in variants])
        self.assertGreaterEqual(before, 1)
        _, review, plan = self.preview(set_id)
        return review, plan

    @staticmethod
    def authority(kind, member_id, local_id, accepted_revision_id):
        return {'kind': kind, 'evidence_reference': 'Synthetic explicit competing stream choice',
                'left': {'form': 'incoming', 'member_id': member_id,
                         'collection': 'records', 'local_id': local_id},
                'right': {'form': 'accepted', 'accepted_revision_id': accepted_revision_id}}

    def _capture_import(self, members, *, existing=None, authorities=(), parents=(),
                        forged_ready=False, accept=False, expect_prepare='prepared'):
        """Run a set through the real gateway/worker and capture final basis pages.

        members: list of (connection_id, minimal, raw, discovery).
        authorities: list of (member_index, kind, collection, local_id, accepted_revision_id).
        parents: list of (member_index, collection, local_id, parent_revision_id, reason).
        """
        from unittest.mock import patch
        from kurafolio.ingestion import review_bundle
        from kurafolio.ingestion.codec import encode
        from kurafolio.ingestion.worker_sql import WorkerCallError
        from test_ingestion_review_bundle import sequential_allocator

        bodies = [dict(self.create_body['members'][0], connection_id=connection_id)
                  for connection_id, _, _, _ in members]
        set_result = self.create_set(members=bodies)
        for member, (_, minimal, raw, discovery) in zip(set_result['members'], members, strict=True):
            self.stage_member(set_result, member, minimal, raw, discovery)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        decisions = None
        if review['state'] == 'NEEDS_MAPPING':
            member_ids = [m['id'] for m in set_result['members']]
            authority_rows = []
            for idx, kind, collection, local_id, accepted in authorities:
                authority_rows.append({
                    'kind': kind, 'evidence_reference': 'synthetic-authority',
                    'left': {'form': 'incoming', 'member_id': member_ids[idx],
                             'collection': collection, 'local_id': local_id},
                    'right': None if accepted is None else
                             {'form': 'accepted', 'accepted_revision_id': accepted}})
            parent_rows = [{
                'member_id': member_ids[idx], 'collection': collection,
                'local_id': local_id, 'parent_revision_id': parent_id, 'reason': reason}
                for idx, collection, local_id, parent_id, reason in parents]
            decisions = self.decide_modes(set_result['id'], review, existing=existing,
                                         authorities=authority_rows, parents=parent_rows)
        sql = self.worker_sql()
        original = sql.call
        captured, forged = [], []

        def intercept(name, request, payload=None, **kwargs):
            if name == 'read_plan_basis_v1':
                value = original(name, request, payload, **kwargs)
                captured.append((deepcopy(request), deepcopy(value)))
                return value
            if name == 'prepare_preview_v1' and forged_ready:
                pages = [deepcopy(page) for _, page in captured]
                for page in pages:
                    if page['resource'] == 'heads':
                        page['rows'] = [row for row in page['rows']
                                        if row.get('kind') not in
                                        ('accepted_stream', 'accepted_window')]
                bundle = review_bundle.build_review_bundle(
                    pages, preview_id=str(uuid.uuid4()), allocate_id=sequential_allocator())
                if bundle['review']['state'] != 'READY' or bundle['plan'] is None:
                    forged.append(('not_ready', bundle['review']['state']))
                else:
                    forged_raw = encode(bundle)
                    try:
                        original(name, dict(
                            request, request_id=str(uuid.uuid4()),
                            payload_bytes=len(forged_raw),
                            bundle_digest=hashlib.sha256(forged_raw).hexdigest()),
                            forged_raw, **kwargs)
                    except WorkerCallError as error:
                        forged.append(error.code)
                    else:
                        forged.append('accepted')
            return original(name, request, payload, **kwargs)

        with patch.object(sql, 'call', intercept), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = self.worker()._prepare_once()
        if expect_prepare is not None:
            self.assertEqual(expect_prepare, outcome, logs.output)
        if forged_ready:
            self.assertEqual(forged, ['import_conflict'], forged)
        _, review, plan = self.preview(set_result['id'])
        response = None
        if accept and review['state'] == 'READY':
            response = self.accept(review, plan)
            self.assertEqual(200, response.status_code, response.text)
        return set_result, decisions, review, plan, response, captured

    @staticmethod
    def _page_rows(captured):
        return [row for _, page in captured for row in page.get('rows', [])]

    @staticmethod
    def _review_rows(review, row_type):
        return [row for row in review['content']['rows'] if row['type'] == row_type]

    def test_ac_imp_007x_02_base_conflict_and_independent_accept(self):
        """AC-IMP-007X-02: base overlap is CONFLICT authority; independent choice is READY."""
        row, existing, accepted = self.first_pair(accepted_window=window())
        connection2 = self.new_connection('Synthetic competing c2')
        fix = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([fix])
        minimal = self.minimal_window(minimal, window(), ['2026-01-20T12:00:00+00:00'])
        before = self.financial_rows()
        counts_before = self.counts()
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=[fix], minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        self.assertIsNone(response)
        facts = [r for r in review['content']['rows'] if r['type'] == 'fact']
        records = [r for r in facts if r['collection'] == 'records']
        self.assertEqual([('conflict', 'authority')],
                         [(r['action'], r['required_decision']) for r in records])
        self.assertTrue(all(r['required_decision'] is None for r in facts if r['collection'] != 'records'))
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '1')
        self.assertEqual(len(competing['pairs']), 1)
        pair = competing['pairs'][0]
        self.assertEqual((pair['local_id'], pair['accepted_revision_id']), ('0', accepted))
        self.assertEqual((pair['connection_id'], pair['account_id']),
                         (self.connection['id'], existing[('account', '0')]['id']))
        after = self.financial_rows()
        for table in ('accepted_inputs', 'accepted_plans', 'source_revisions', 'lineage',
                      'activity_heads', 'snapshot_heads', 'mappings', 'authority_links'):
            self.assertEqual(before[table], after[table], table)
        # The DECISIONS request advances control_generation only; accepted and mapping stay.
        self.assertEqual(json.loads(before['roots'][0])[:2], json.loads(after['roots'][0])[:2])
        self.assertEqual(json.loads(before['roots'][0])[0], json.loads(after['roots'][0])[0])
        # The accepted activity heads and roots are unchanged by preparing CONFLICT.
        with self.owner_db.engine.begin() as conn:
            heads_before = len(before['activity_heads'])
            heads_after = execute(conn, 'SELECT count(*) FROM wl_ingestion.activity_heads WHERE active').scalar_one()
        self.assertEqual(heads_before, heads_after)
        # Choose independent for the pair and confirm the READY preview.
        self.decide_proposed(set_result['id'], review, existing=existing,
                             authorities=[self.authority('independent', set_result['members'][0]['id'], '0', accepted)])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, ready, ready_plan = self.preview(set_result['id'])
        self.assertEqual('READY', ready['state'], ready)
        self.assertFalse(any(r['type'] == 'competing_streams' for r in ready['content']['rows']))
        response = self.accept(ready, ready_plan)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, """SELECT count(*) FROM wl_ingestion.activity_heads
                WHERE active""").scalar_one(), 2)
            self.assertEqual(execute(conn, """SELECT count(*) FROM wl_ingestion.authority_links
                WHERE decision_kind='independent'""").scalar_one(), 1)

    def _two_crypto_account_minimal(self, row, first_window, second_window):
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, first_window, [row['completed_at']])
        second = deepcopy(minimal['accounts'][0])
        second.update(local_id='1', source_account_key='crypto-second',
                      label='Synthetic second crypto')
        minimal['accounts'][1] = second
        extra_coverage = deepcopy(minimal['coverage'][0])
        extra_coverage.update(local_id='1', account_local_id='1',
                              scope_id='orders-second', time=deepcopy(second_window))
        minimal['coverage'].append(extra_coverage)
        minimal['membership'] = None
        return minimal, raw, discovery

    def test_ac_imp_007x_02_two_local_accounts_target(self):
        """AC-IMP-007X-02: two local accounts mapped to one target use the mapped account windows."""
        _, existing, accepted = self.first_pair()
        connection2 = self.new_connection('Synthetic two local accounts c2')
        row = self.trade_row('trade-b1', '2026-03-10T12:00:00+00:00')
        january = window('2026-01-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00')
        march = window('2026-03-01T00:00:00+00:00', '2026-04-01T00:00:00+00:00')
        minimal, raw, discovery = self._two_crypto_account_minimal(row, march, january)
        existing = dict(existing)
        existing[('account', '1')] = deepcopy(existing[('account', '0')])
        set_result, review, plan, response, _ = self.run_set(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing, accept=False)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        self.assertIsNone(response)
        records = [r for r in review['content']['rows']
                   if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['action'], r['required_decision']) for r in records],
                         [('0', 'conflict', 'authority')])
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '1')
        self.assertEqual(len(competing['pairs']), 1)
        pair = competing['pairs'][0]
        self.assertEqual((pair['local_id'], pair['accepted_revision_id']),
                         ('0', accepted))
        self.assertEqual((pair['connection_id'], pair['account_id']),
                         (self.connection['id'], existing[('account', '0')]['id']))
        member_id = set_result['members'][0]['id']
        self.decide_modes(
            set_result['id'], review, existing=existing,
            authorities=[self.authority('independent', member_id, '0', accepted)])
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, ready_review, ready_plan = self.preview(set_result['id'])
        self.assertEqual('READY', ready_review['state'], ready_review)
        self.assertIsNotNone(ready_plan)
        confirmed = self.accept(ready_review, ready_plan)
        self.assertEqual(200, confirmed.status_code, confirmed.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, """SELECT count(*) FROM wl_ingestion.activity_heads
                WHERE active""").scalar_one(), 2)

    def test_ac_imp_007x_02_two_local_accounts_target_control(self):
        """AC-IMP-007X-02 control: one local account with only the March window is READY and confirms."""
        _, existing, _ = self.first_pair()
        connection2 = self.new_connection('Synthetic two local accounts control c2')
        row = self.trade_row('trade-b1', '2026-03-10T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(
            minimal, window('2026-03-01T00:00:00+00:00', '2026-04-01T00:00:00+00:00'),
            [row['completed_at']])
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=[row], minimal=minimal, raw=raw, discovery=discovery,
            accept=False)
        self.assertEqual('READY', review['state'], review)
        self.assertIsNotNone(plan)
        self.assertFalse(any(r['type'] == 'competing_streams' for r in review['content']['rows']))
        confirmed = self.accept(review, plan)
        self.assertEqual(200, confirmed.status_code, confirmed.text)

    def test_ac_imp_007x_02_two_local_accounts_between_members(self):
        """AC-IMP-007X-02: two members of one set use mapped account windows across connections."""
        self.provision('parser2')
        existing = self.premap_set()
        existing = dict(existing)
        existing[('account', '1')] = deepcopy(existing[('account', '0')])
        connection2 = self.new_connection('Synthetic within-set c2')
        january = window('2026-01-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00')
        march = window('2026-03-01T00:00:00+00:00', '2026-04-01T00:00:00+00:00')
        row1 = self.trade_row('trade-set-a', '2026-03-10T12:00:00+00:00')
        row2 = self.trade_row('trade-set-b', '2026-01-10T12:00:00+00:00')
        minimal1, raw1, discovery1 = self._two_crypto_account_minimal(
            row1, march, january)
        minimal2, raw2, discovery2 = self._two_crypto_account_minimal(
            row2, january, january)
        set_result = self.create_set(members=[
            dict(self.create_body['members'][0]),
            dict(self.create_body['members'][0], connection_id=connection2)])
        self.stage_member(set_result, set_result['members'][0], minimal1, raw1, discovery1)
        self.stage_member(set_result, set_result['members'][1], minimal2, raw2, discovery2)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, initial, _ = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', initial['state'], initial)
        self.decide_proposed(set_result['id'], initial, existing=existing)
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        records = [r for r in review['content']['rows']
                   if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual(len(records), 2)
        self.assertTrue(all((r['action'], r['required_decision']) == ('conflict', 'authority')
                            for r in records), records)
        self.assertFalse(any(r['type'] == 'competing_streams' for r in review['content']['rows']))

    def test_ac_imp_007x_02_authority_choice(self):
        """AC-IMP-007X-02: an authority choice also satisfies the competing pair."""
        _, existing, accepted = self.first_pair()
        connection2 = self.new_connection('Synthetic competing authority c2')
        row = self.trade_row('trade-b1')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window(), ['2026-01-20T12:00:00+00:00'])
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=[row], minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual('CONFLICT', review['state'], review)
        self.decide_proposed(set_result['id'], review, existing=existing,
                             authorities=[self.authority('authority', set_result['members'][0]['id'], '0', accepted)])
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, ready, ready_plan = self.preview(set_result['id'])
        self.assertEqual('READY', ready['state'], ready)
        response = self.accept(ready, ready_plan)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, """SELECT count(*) FROM wl_ingestion.activity_heads
                WHERE active""").scalar_one(), 2)

    def test_ac_imp_007x_02_two_activities_and_one_decision(self):
        """AC-IMP-007X-02: two incoming activities, pair_count 2, one decided leaves one conflict."""
        _, existing, accepted = self.first_pair()
        connection2 = self.new_connection('Synthetic two activities c2')
        rows = [self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00'),
                self.trade_row('trade-b2', '2026-01-21T12:00:00+00:00')]
        minimal, raw, discovery = self._trade_fixture(rows)
        minimal = self.minimal_window(minimal, window(),
                                      [row['completed_at'] for row in rows])
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=rows, minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        self.assertIsNone(response)
        facts = [r for r in review['content']['rows']
                 if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['action'], r['required_decision']) for r in facts],
                         [('0', 'conflict', 'authority'), ('1', 'conflict', 'authority')])
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '2')
        self.assertEqual([pair['local_id'] for pair in competing['pairs']], ['0', '1'])
        # A choice for b1 leaves b2 as the only conflict and a single counted pair.
        self.decide_proposed(
            set_result['id'], review, existing=existing,
            authorities=[self.authority('independent', set_result['members'][0]['id'], '0', accepted)])
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, review2, plan2 = self.preview(set_result['id'])
        self.assertEqual('CONFLICT', review2['state'], review2)
        self.assertIsNone(plan2)
        facts = [r for r in review2['content']['rows']
                 if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['required_decision']) for r in facts],
                         [('0', None), ('1', 'authority')])
        competing, = [r for r in review2['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '1')
        self.assertEqual([(pair['local_id'], pair['accepted_revision_id'])
                          for pair in competing['pairs']], [('1', accepted)])

    def test_ac_imp_007x_02_inclusive_boundary_conflict(self):
        """AC-IMP-007X-02: inclusive boundary windows meet at 2026-02-01."""
        self.provision('parser2')
        row = self.trade_row('trade-a1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(
            minimal, window('2026-01-01T00:00:00+00:00', '2026-02-01T00:00:00+00:00',
                            end_inclusive=True), [row['completed_at']])
        _, _, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        accepted = next(f['accepted_revision_id'] for f in plan['facts']
                        if f['collection'] == 'records')
        connection2 = self.new_connection('Synthetic inclusive boundary c2')
        other = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        minimal2, raw2, discovery2 = self._trade_fixture([other])
        minimal2 = self.minimal_window(
            minimal2, window('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00',
                             start_inclusive=True, end_inclusive=True), [other['completed_at']])
        _, review, plan2, response2, _ = self.second_set(
            connection2, existing, rows=[other], minimal=minimal2, raw=raw2, discovery=discovery2)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan2)
        self.assertIsNone(response2)
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '1')
        self.assertEqual(competing['pairs'][0]['accepted_revision_id'], accepted)

    def test_ac_imp_007x_03_nonoverlap_and_third_cases(self):
        """AC-IMP-007X-03: non-overlap, same connection and a different kind are READY."""
        # Non-overlapping second window: accepted Jan 1 - Feb 1, incoming Feb 1 - Mar 1.
        _, existing, _ = self.first_pair(accepted_window=window('2026-01-01T00:00:00+00:00',
                                                                '2026-02-01T00:00:00+00:00'))
        connection2 = self.new_connection('Synthetic non-overlap c2')
        row = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window('2026-02-01T00:00:00+00:00',
                                                      '2026-03-01T00:00:00+00:00'),
                                      ['2026-02-10T12:00:00+00:00'])
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=[row], minimal=minimal, raw=raw, discovery=discovery,
            accept=True)
        self.assertEqual('READY', review['state'], review)
        self.assertEqual(200, response.status_code, response.text)
        # Same connection, new activity: READY.
        self.provision('parser2')
        first = self.trade_row('trade-a1', '2026-01-01T12:00:00+00:00')
        minimal1, raw1, discovery1 = self._trade_fixture([first])
        minimal1 = self.minimal_window(minimal1, window(), ['2026-01-01T12:00:00+00:00'])
        _, _, plan1, response1, decisions1 = self.accept_set(
            minimal=minimal1, raw=raw1, discovery=discovery1)
        self.assertEqual(200, response1.status_code, response1.text)
        existing2 = self.existing_targets(decisions1)
        second = self.trade_row('trade-a2', '2026-01-20T12:00:00+00:00')
        minimal2, raw2, discovery2 = self._trade_fixture([second])
        minimal2 = self.minimal_window(minimal2, window(), ['2026-01-20T12:00:00+00:00'])
        _, review2, plan2, response2, _ = self.accept_set(
            minimal=minimal2, raw=raw2, discovery=discovery2, existing=existing2)
        self.assertEqual('READY', review2['state'], review2)
        self.assertEqual(200, response2.status_code, response2.text)

    def test_ac_imp_007x_03_target_and_scope_mismatches(self):
        """AC-IMP-007X-03: another account, kind, category and mapped instruments are accepted."""
        for case in ('another-account', 'different-kind', 'category-mismatch', 'instruments-disjoint'):
            with self.subTest(case=case):
                self.provision('parser2')
                first = self.trade_row('trade-a1', '2026-01-20T12:00:00+00:00')
                first_minimal, first_raw, first_discovery = self._trade_fixture([first])
                if case == 'category-mismatch':
                    first_minimal['assets'][1].update(
                        kind='SECURITY', ticker='XYZ', mic='XTSE', symbol=None, network=None,
                        settlement_identity=None, source_descriptor='Synthetic security',
                        identifiers=[{'scheme': 'ISIN', 'value': 'CA0000000001'}])
                    right = first_minimal['records'][0]
                    right['legs'][0]['asset_local_id'] = '1'
                    right['legs'][1]['asset_local_id'] = '1'
                    right['legs'][0]['quantity'] = '-10.00'
                    right['legs'][1]['quantity'] = '10.00'
                    right['lifecycle']['payin']['asset_local_id'] = '1'
                    right['lifecycle']['payin']['quantity'] = '10.00'
                    right['lifecycle']['payout']['asset_local_id'] = '1'
                    right['lifecycle']['payout']['quantity'] = '10.00'
                    right['lifecycle']['exchange_rate'] = {'amount': '1.0000', 'unit': 'CAD/XYZ'}
                    right['acquisition_cost'] = {'amount': '10.00', 'currency': 'CAD'}
                    right['acquisition_cost_cad'] = {'amount': '10.00', 'currency': 'CAD'}
                    first_minimal['coverage'][0]['instrument_scope'] = {
                        'tag': 'category', 'category': 'SECURITY', 'asset_local_ids': []}
                elif case == 'instruments-disjoint':
                    first_minimal['coverage'][0]['instrument_scope'] = {
                        'tag': 'instruments', 'category': None, 'asset_local_ids': ['0', '1']}
                first_minimal = self.minimal_window(
                    first_minimal, window(), [first['completed_at']])
                _, first_review, first_plan, first_response, first_decisions = self.run_set(
                    minimal=first_minimal, raw=first_raw, discovery=first_discovery)
                self.assertEqual('READY', first_review['state'], (case, first_review))
                self.assertEqual(200, first_response.status_code, (case, first_response.text))
                existing = self.existing_targets(first_decisions)
                connection2 = self.new_connection('Synthetic mismatch c2 ' + case)
                row = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
                minimal, raw, discovery = self._trade_fixture([row])
                if case == 'instruments-disjoint':
                    minimal['coverage'][0]['instrument_scope'] = {
                        'tag': 'instruments', 'category': None, 'asset_local_ids': ['0', '1']}
                minimal = self.minimal_window(minimal, window(), [row['completed_at']])
                if case == 'different-kind':
                    minimal['records'][0].update(kind='SELL', source_type='sell')
                elif case == 'category-mismatch':
                    minimal['coverage'][0]['instrument_scope'] = {
                        'tag': 'category', 'category': 'CRYPTO', 'asset_local_ids': []}
                    record = minimal['records'][0]
                    record['legs'][0]['asset_local_id'] = '1'
                    record['legs'][0]['quantity'] = '-0.00010000'
                    record['legs'][1]['quantity'] = '0.01000000'
                    record['lifecycle']['payin']['asset_local_id'] = '1'
                    record['lifecycle']['payin']['quantity'] = '0.00010000'
                    record['acquisition_cost']['amount'] = '0.00010000'
                    record['acquisition_cost_cad']['amount'] = '0.00010000'
                pass_existing = dict(existing)
                proposed = ()
                if case == 'another-account':
                    proposed = (('account', '0'),)
                elif case == 'category-mismatch':
                    pass_existing = {k: v for k, v in pass_existing.items()
                                     if k in (('account', '0'), ('account', '1'),
                                              ('instrument', '0'))}
                    proposed = (('instrument', '1'),)
                elif case == 'instruments-disjoint':
                    pass_existing = {k: v for k, v in pass_existing.items()
                                     if k[0] == 'account'}
                    proposed = (('instrument', '0'), ('instrument', '1'))
                _, review, plan, response, _ = self.run_set(
                    minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
                    existing=pass_existing, proposed=proposed)
                self.assertEqual('READY', review['state'], (case, review))
                self.assertIsNotNone(plan)
                self.assertEqual(200, response.status_code, (case, response.text))

    def test_ac_imp_007x_03_duplicate_after_independent_with_new_activity(self):
        """AC-IMP-007X-03: a duplicate keeps the stored link; a new activity with its own choice."""
        _, existing, accepted = self.first_pair()
        connection2 = self.new_connection('Synthetic duplicate link c2')
        first = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([first])
        minimal = self.minimal_window(minimal, window(), [first['completed_at']])
        _, review, plan, response, decisions = self.second_set(
            connection2, existing, rows=[first], minimal=minimal, raw=raw, discovery=discovery,
            authorities=[('independent', 'records', '0', accepted)], accept=True)
        self.assertEqual('READY', review['state'], review)
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        # Import b1 again with a new activity b2; only b2 gets a new independent choice.
        second = self.trade_row('trade-b2', '2026-01-21T12:00:00+00:00')
        minimal2, raw2, discovery2 = self._trade_fixture([first, second])
        minimal2 = self.minimal_window(minimal2, window(),
                                       [first['completed_at'], second['completed_at']])
        _, review2, plan2, response2, _ = self.second_set(
            connection2, existing, rows=[first, second], minimal=minimal2, raw=raw2,
            discovery=discovery2,
            authorities=[('independent', 'records', '1', accepted)], accept=True)
        self.assertEqual('READY', review2['state'], review2)
        self.assertEqual(200, response2.status_code, response2.text)
        facts = [r for r in review2['content']['rows']
                 if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['action'], r['required_decision']) for r in facts],
                         [('0', 'duplicate', None), ('1', 'append', None)])
        self.assertFalse(any(r['type'] == 'competing_streams' for r in review2['content']['rows']))
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_ingestion.activity_heads WHERE active').scalar_one(), 3)

    def test_ac_imp_007x_03_duplicate_only_wider_window(self):
        """AC-IMP-007X-03: duplicate-only wider window is READY under the merged rule."""
        _, existing, _ = self.first_pair()
        connection2 = self.new_connection('Synthetic duplicate wider c2')
        accepted_row = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([accepted_row])
        minimal = self.minimal_window(
            minimal, window('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [accepted_row['completed_at']])
        _, review, plan, response, decisions = self.second_set(
            connection2, existing, rows=[accepted_row], minimal=minimal, raw=raw,
            discovery=discovery, accept=True)
        self.assertEqual('READY', review['state'], review)
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        wider, raw2, discovery2 = self._trade_fixture([accepted_row])
        wider = self.minimal_window(
            wider, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [accepted_row['completed_at']])
        wider['coverage'][0]['scope_id'] = 'orders-wide'
        # Capture the basis: b1 is known and has no named head, so no stream or
        # window row is served even though the review is READY.
        supplied = []
        sql = self.worker_sql()
        original = sql.call

        def capture(name, request, *args, **kwargs):
            value = original(name, request, *args, **kwargs)
            if name == 'read_plan_basis_v1' and request.get('resource') == 'heads':
                supplied.extend(value.get('rows', []))
            return value

        from unittest.mock import patch
        set_result = self.create_set(members=self.new_set_body(connection2))
        self.stage_member(set_result, set_result['members'][0], wider, raw2, discovery2)
        with patch.object(sql, 'call', capture), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        # NEEDS_MAPPING first; decide existing, then capture the READY prepare.
        _, initial, _ = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', initial['state'], initial)
        self.decide_proposed(set_result['id'], initial, existing=existing)
        supplied.clear()
        with patch.object(sql, 'call', capture), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, ready, ready_plan = self.preview(set_result['id'])
        self.assertEqual('READY', ready['state'], ready)
        self.assertFalse(any(r['type'] == 'competing_streams' for r in ready['content']['rows']))
        facts = [r for r in ready['content']['rows']
                 if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['action']) for r in facts], [('0', 'duplicate')])
        self.assertFalse(any(r['kind'] in ('accepted_stream', 'accepted_window')
                             for r in supplied), supplied)
        response2 = self.accept(ready, ready_plan)
        self.assertEqual(200, response2.status_code, response2.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_ingestion.activity_heads WHERE active').scalar_one(), 2)

    def test_ac_imp_007x_03_voided_head_and_historical_decision(self):
        """AC-IMP-007X-03, AC-IMP-007X-02: voided head is absent; historical_only keeps unsupported."""
        # Voided head of a1: no accepted_stream row and a competing incoming file is READY.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([a1])
        minimal = self.minimal_window(minimal, window(), [a1['completed_at']])
        _, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        facts = {(f['collection'], f['local_id']): f['accepted_revision_id']
                 for f in plan['facts']}
        void = dict(a1, revision='r2', status='cancelled', change='void', reason='void')
        void_min, void_raw, void_disc = self._trade_fixture([void])
        void_min['records'][0]['identity']['parent'] = self._claim(
            'crypto_transactions', 'trade-a1', '', 'r1', account='crypto')
        for field in ('status', 'source_status'):
            void_min['records'][0][field] = 'cancelled'
        for field in ('source_status', 'payin_status', 'payout_status'):
            void_min['records'][0]['lifecycle'][field] = 'cancelled'
        void_min = self.minimal_window(void_min, window(), [void['completed_at']])
        _, void_review, void_plan, void_response, _ = self.accept_set(
            minimal=void_min, raw=void_raw, discovery=void_disc, existing=existing,
            parents=[('records', '0', facts[('records', '0')], 'void')])
        self.assertEqual('READY', void_review['state'], void_review)
        self.assertEqual(200, void_response.status_code, void_response.text)
        # Capture the basis: no accepted_stream row for the voided a1.
        connection2 = self.new_connection('Synthetic void c2')
        incoming = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal2, raw2, discovery2 = self._trade_fixture([incoming])
        minimal2 = self.minimal_window(minimal2, window(), [incoming['completed_at']])
        from unittest.mock import patch
        sql = self.worker_sql()
        original = sql.call
        supplied = []

        def capture(name, request, *args, **kwargs):
            value = original(name, request, *args, **kwargs)
            if name == 'read_plan_basis_v1' and request.get('resource') == 'heads':
                supplied.extend(value.get('rows', []))
            return value

        set_result = self.create_set(members=self.new_set_body(connection2))
        self.stage_member(set_result, set_result['members'][0], minimal2, raw2, discovery2)
        with patch.object(sql, 'call', capture), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, initial, _ = self.preview(set_result['id'])
        self.decide_proposed(set_result['id'], initial, existing=existing)
        supplied.clear()
        with patch.object(sql, 'call', capture), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, ready, ready_plan = self.preview(set_result['id'])
        self.assertEqual('READY', ready['state'], ready)
        self.assertEqual([r for r in supplied if r.get('kind') in
                          ('accepted_stream', 'accepted_window')], [])
        self.assertEqual(200, self.accept(ready, ready_plan).status_code)

        # Stored independent link, then a new historical_only entry for (b1, a1).
        self.provision('parser2')
        _, existing, accepted = self.first_pair()
        connection2 = self.new_connection('Synthetic historical link c2')
        b1 = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([b1])
        minimal = self.minimal_window(minimal, window(), [b1['completed_at']])
        _, review, plan, response, decisions = self.second_set(
            connection2, existing, rows=[b1], minimal=minimal, raw=raw, discovery=discovery,
            authorities=[('independent', 'records', '0', accepted)], accept=True)
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        minimal3, raw3, discovery3 = self._trade_fixture([b1])
        minimal3 = self.minimal_window(minimal3, window(), [b1['completed_at']])
        _, review3, plan3, response3, _ = self.second_set(
            connection2, existing, rows=[b1], minimal=minimal3, raw=raw3, discovery=discovery3,
            authorities=[('historical_only', 'records', '0', accepted)])
        self.assertEqual('CONFLICT', review3['state'], review3)
        self.assertIsNone(plan3)
        self.assertIsNone(response3)
        records = [r for r in review3['content']['rows']
                   if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['action'], r['required_decision']) for r in records],
                         [('0', 'conflict', 'unsupported')])
        competing, = [r for r in review3['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '1')
        self.assertEqual(competing['pairs'][0]['accepted_revision_id'], accepted)

    def _foreign_scope(self, username, password='Synthetic foreign password 123'):
        from fastapi.testclient import TestClient
        from pwdlib import PasswordHash
        from kurafolio.web_v2.auth import digest as auth_digest
        user, portfolio = str(uuid.uuid4()), str(uuid.uuid4())
        encoded = PasswordHash.recommended().hash(password)
        with self.owner_db.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=user, p=portfolio)
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                    t=user, p=portfolio)
            execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                credential_incarnation,credential_epoch,created_at)
                SELECT :t,:p,:name,:key,:h,incarnation,restore_epoch,clock_timestamp()
                FROM wl_pg.instance_state WHERE id=1""", t=user, p=portfolio, name=username,
                    key=username.lower(), h=encoded)
        auth = self.app.state.auth
        client = self.enterContext(TestClient(self.app, base_url='http://localhost'))
        anonymous, token = __import__('secrets').token_urlsafe(32), __import__('secrets').token_urlsafe(32)
        auth.store.call('issue_anonymous_v1', auth_digest(anonymous))
        target = auth.store.call('login_target_v1', username.lower())
        auth.store.call('login_commit_v1', target['user_id'], target['credential_version'],
                        auth_digest(anonymous), auth_digest(token))
        client.cookies.set(self.settings.cookie_name, token)
        headers = {'Origin': self.settings.origin, 'X-CSRF-Token': auth.csrf(token)}
        realm = client.get('/api/v2/sources', headers=headers).json()['realm']
        common = dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm)
        enabled = client.put(
            f'/api/v2/sources/{self.plugin_id}/capabilities/FILE_IMPORT', headers=headers,
            json=common | dict(enabled=True, installation_id=self.installation))
        self.assertEqual(200, enabled.status_code, enabled.text)
        created = client.post(
            '/api/v2/source-connections', headers=headers,
            json=dict(common, operation_id=str(uuid.uuid4()), plugin_id=self.plugin_id,
                      capability='FILE_IMPORT', installation_id=self.installation,
                      display_label='Synthetic foreign ' + username, parser_source_alias=None))
        self.assertEqual(201, created.status_code, created.text)
        connection = created.json()['resource']
        return {'tenant': user, 'portfolio': portfolio, 'client': client, 'headers': headers,
                'principal': auth.resolve(token), 'connection': connection['id']}

    def _foreign_accept_activity(self, scope, row):
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window(), [row['completed_at']])
        body = {'operation_id': str(uuid.uuid4()), 'members': [{
            'connection_id': scope['connection'], 'installation_id': self.installation,
            'format_version': self.format_version, 'declared_bytes': None}]}
        created = scope['client'].post('/api/v2/import-sets', json=body, headers=scope['headers'])
        self.assertEqual(201, created.status_code, created.text)
        set_result = created.json()
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery,
                          principal=scope['principal'])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review, principal=scope['principal'])
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'], review)
        confirmed = scope['client'].post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=scope['headers'],
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': digest(plan)})
        self.assertEqual(200, confirmed.status_code, confirmed.text)
        return review, plan

    SNAPSHOT_TABLES = (
        'roots', 'sets', 'members', 'leases', 'stages', 'decisions', 'previews',
        'accepted_inputs', 'accepted_plans', 'source_revisions', 'lineage',
        'activity_heads', 'snapshot_heads', 'mappings', 'authority_links', 'receipts',
        'audit', 'outbox', 'revision_bookings', 'head_effects', 'account_closures',
    )

    def snapshot_ingestion(self):
        with self.owner_db.engine.begin() as conn:
            return {name: tuple(execute(conn, f"""
                SELECT count(*), pg_catalog.md5(pg_catalog.string_agg(t::text, ',' ORDER BY t::text))
                FROM wl_ingestion.{name} t
            """).one()) for name in self.SNAPSHOT_TABLES}

    def pg_tools(self):
        from pathlib import Path
        tools = Path(self.path) / ('tools-' + uuid.uuid4().hex[:8])
        tools.mkdir()
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\n'
                               'exec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                               '-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING '
                               + self.container + ' ' + name + ' "$@"\n')
            wrapper.chmod(0o700)
        return tools

    def set_state_replica(self, set_id, state):
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute('UPDATE wl_ingestion.sets SET state=%s WHERE id=%s', (state, set_id))
            conn.execute('COMMIT')

    def hide_pending(self, set_id):
        hidden = getattr(self, '_hidden_sets', {})
        with self.owner_db.engine.begin() as conn:
            session, version = execute(conn, """
                SELECT prepare_session_digest, prepare_credential_version
                FROM wl_ingestion.sets WHERE id=:id
            """, id=set_id).one()
        hidden[set_id] = (session, version)
        self._hidden_sets = hidden
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute("""UPDATE wl_ingestion.sets SET state='NEEDS_MAPPING',
                prepare_session_digest=NULL, prepare_credential_version=NULL WHERE id=%s""",
                (set_id,))
            conn.execute('COMMIT')

    def unhide_pending(self, set_id):
        session, version = self._hidden_sets.pop(set_id)
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute("""UPDATE wl_ingestion.sets SET state='RECONCILING',
                prepare_session_digest=%s, prepare_credential_version=%s WHERE id=%s""",
                (session, version, set_id))
            conn.execute('COMMIT')

    def empty_target_database(self):
        import psycopg
        from psycopg import sql
        name = 'wl_stream_restore_' + uuid.uuid4().hex[:10]
        with psycopg.connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(name), sql.Identifier(self.roles['migration'])))
            conn.execute(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(
                sql.Identifier(name)))
        self.addCleanup(lambda: self.admin_sql(
            sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name))
            .as_string()))
        return name, self.make_config('migration', name)

    def backup_restore(self, source_config, revision, *, expected_rows=None):
        import os
        import json
        from pathlib import Path
        from unittest.mock import patch
        from kurafolio.persistence import ingestion_restore, scale_migration, streams_migration
        from kurafolio.persistence.context import Database, execute
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        backup_dir = Path(self.path) / ('backup-' + uuid.uuid4().hex[:8])
        backup_dir.mkdir(mode=0o700)
        tools = self.pg_tools()
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = ingestion_restore.backup_ingestion(
                source_config, backup_dir.resolve(), roles)['manifest_sha256']
            manifest = json.loads((backup_dir / 'manifest.json').read_text())
            self.assertEqual(manifest['revision'], revision)
            target_name, target_config = self.empty_target_database()
            result = ingestion_restore.restore_ingestion(
                target_config, backup_dir.resolve(), receipt, roles)
        self.assertEqual(result, {'schema_revision': revision, 'ready': False,
                                  'quarantined': True})
        target_db = Database(target_config, schema_mode='ingestion')
        self.addCleanup(target_db.close)
        with target_db.engine.begin() as conn:
            if revision == '0010_import_scale':
                self.assertEqual(scale_migration.verify_inventory(
                    conn, **roles, quarantined=True),
                    {'schema_revision': '0010_import_scale', 'functions': 71})
            elif revision == '0011_competing_streams':
                self.assertEqual(streams_migration.verify_inventory(
                    conn, **roles, quarantined=True),
                    {'schema_revision': '0011_competing_streams', 'functions': 71})
            else:
                from kurafolio.persistence import fx_migration
                self.assertEqual(fx_migration.verify_inventory(
                    conn, **roles, quarantined=True),
                    {'schema_revision': '0012_market_fx', 'functions': 71})
            if expected_rows is not None:
                for table, count in expected_rows.items():
                    relation = table if '.' in table else 'wl_ingestion.' + table
                    self.assertEqual(execute(conn, f'SELECT count(*) FROM {relation}').scalar_one(),
                                     count, table)
        return target_name

    def convert_catalog_to_0010(self):
        from kurafolio.persistence import scale_migration, scale_schema
        with self.owner_db.engine.begin() as conn:
            conn.exec_driver_sql('DROP TABLE wl_market.fx_rates, wl_market.fx_checks',
                                 execution_options={'no_parameters': True})
            conn.exec_driver_sql('DROP FUNCTION wl_market.record_fx_v1(uuid,bigint,jsonb)',
                                 execution_options={'no_parameters': True})
            conn.exec_driver_sql(scale_schema.guard_replacements(),
                                 execution_options={'no_parameters': True})
            conn.exec_driver_sql(scale_schema.function_ddl(),
                                 execution_options={'no_parameters': True})
            execute(conn, "UPDATE wl_pg.alembic_version SET version_num='0010_import_scale'")
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(scale_migration.verify_inventory(
                conn, runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                worker_role=self.roles['worker'], market_role=self.roles['market']),
                {'schema_revision': '0010_import_scale', 'functions': 71})


    def convert_catalog_to_0011(self):
        from kurafolio.persistence import fx_migration, streams_migration, streams_schema
        with self.owner_db.engine.begin() as conn:
            conn.exec_driver_sql('DROP TABLE wl_market.fx_rates, wl_market.fx_checks',
                                 execution_options={'no_parameters': True})
            conn.exec_driver_sql('DROP FUNCTION wl_market.record_fx_v1(uuid,bigint,jsonb)',
                                 execution_options={'no_parameters': True})
            conn.exec_driver_sql(streams_schema.guard_replacements(),
                                 execution_options={'no_parameters': True})
            conn.exec_driver_sql(streams_schema.function_ddl(),
                                 execution_options={'no_parameters': True})
            execute(conn, "UPDATE wl_pg.alembic_version SET version_num='0011_competing_streams'")
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(streams_migration.verify_inventory(conn, **roles),
                             {'schema_revision': '0011_competing_streams', 'functions': 71})

    def test_ac_imp_007x_07_second_tenant_and_empty_portfolio(self):
        """AC-IMP-007X-07: another tenant/portfolio leaves no row in our basis; empty B is READY."""
        _, existing, accepted = self.first_pair()
        foreign = self._foreign_scope('SyntheticTwo')
        foreign_row = self.trade_row('foreign-a1', '2026-01-20T12:00:00+00:00')
        foreign_review, foreign_plan = self._foreign_accept_activity(foreign, foreign_row)
        foreign_ids = {foreign['tenant'], foreign['portfolio'], foreign['connection']}
        foreign_ids.add(next(f['accepted_revision_id'] for f in foreign_plan['facts']
                             if f['collection'] == 'records'))
        foreign_ids.update(m['target']['id'] for m in foreign_plan['mappings'])
        connection2 = self.new_connection('Synthetic isolation c2')
        row = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window(), [row['completed_at']])
        _, review, plan, response, _, pages = self.run_set_capture(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing)
        self.assertEqual('CONFLICT', review['state'], review)
        supplied = [r for _, page in pages for r in page['rows']
                    if r['kind'] in ('accepted_stream', 'accepted_window')]
        self.assertTrue(supplied)
        for row_data in supplied:
            for value in row_data.values():
                if isinstance(value, str):
                    self.assertNotIn(value, foreign_ids)
        self.assertEqual(len([r for r in supplied if r['kind'] == 'accepted_stream']), 1)
        self.assertEqual(len([r for r in supplied if r['kind'] == 'accepted_window']), 1)
        # Empty portfolio: the same B file without history is READY.
        empty = self._foreign_scope('SyntheticEmpty')
        empty_review, empty_plan = self._foreign_accept_activity(empty, row)
        self.assertEqual('READY', empty_review['state'], empty_review)
        self.assertFalse(any(r['type'] == 'competing_streams'
                             for r in empty_review['content']['rows']))
        self.assertIsNotNone(empty_plan)

    def test_ac_imp_007x_07_scope_and_account_kind_isolation(self):
        """AC-IMP-007X-07: C1's other account/kind are absent; a C1-only set serves none."""
        _, existing, a1 = self.first_pair()
        connection1 = self.connection['id']
        # Another account on C1: propose a new crypto account for a different source key.
        other = self.trade_row('trade-a2', '2026-01-22T12:00:00+00:00')
        other_min, other_raw, other_disc = self._trade_fixture([other])
        other_min = self.minimal_window(other_min, window(), [other['completed_at']])
        other_min['accounts'][0].update(source_account_key='crypto-other', label='Synthetic other')
        other_min['membership'] = None
        _, review_o, plan_o, response_o, decisions_o = self.run_set(
            minimal=other_min, raw=other_raw, discovery=other_disc, connection=connection1,
            existing=existing, proposed=(('account', '0'),))
        self.assertEqual('READY', review_o['state'], review_o)
        self.assertEqual(200, response_o.status_code, response_o.text)
        # Another kind on C1 in the same account T.
        sell = self.trade_row('trade-a3', '2026-01-23T12:00:00+00:00')
        sell_min, sell_raw, sell_disc = self._trade_fixture([sell])
        sell_min = self.minimal_window(sell_min, window(), [sell['completed_at']])
        sell_min['records'][0].update(kind='SELL', source_type='sell')
        _, review_s, plan_s, response_s, _ = self.run_set(
            minimal=sell_min, raw=sell_raw, discovery=sell_disc, connection=connection1,
            existing=existing)
        self.assertEqual('READY', review_s['state'], review_s)
        self.assertEqual(200, response_s.status_code, response_s.text)
        # Incoming B on C2 in T/BUY: exactly one stream row (a1) and one window row.
        connection2 = self.new_connection('Synthetic scope isolation c2')
        row = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window(), [row['completed_at']])
        _, review, plan, response, _, pages = self.run_set_capture(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection2,
            existing=existing)
        self.assertEqual('CONFLICT', review['state'], review)
        supplied = [r for _, page in pages for r in page['rows']
                    if r['kind'] in ('accepted_stream', 'accepted_window')]
        streams = [r for r in supplied if r['kind'] == 'accepted_stream']
        windows = [r for r in supplied if r['kind'] == 'accepted_window']
        self.assertEqual(len(streams), 1, supplied)
        self.assertEqual(len(windows), 1, supplied)
        self.assertEqual((streams[0]['revision_id'], streams[0]['connection_id'],
                          streams[0]['account_id'], streams[0]['activity_kind']),
                         (a1, connection1, existing[('account', '0')]['id'], 'BUY'))
        self.assertEqual(windows[0]['account_id'], existing[('account', '0')]['id'])
        self.assertEqual(windows[0]['window_group'], streams[0]['window_group'])
        # C1-only set serves no accepted stream or window row.
        own = self.trade_row('trade-b-own', '2026-01-24T12:00:00+00:00')
        own_min, own_raw, own_disc = self._trade_fixture([own])
        own_min = self.minimal_window(own_min, window(), [own['completed_at']])
        _, review_own, plan_own, response_own, _, pages_own = self.run_set_capture(
            minimal=own_min, raw=own_raw, discovery=own_disc, connection=connection1,
            existing=existing)
        self.assertEqual('READY', review_own['state'], review_own)
        own_rows = [r for _, page in pages_own for r in page['rows']
                    if r['kind'] in ('accepted_stream', 'accepted_window')]
        self.assertEqual(own_rows, [])

    def test_ac_imp_007x_07_101_heads_paging_and_changed_cursor(self):
        """AC-IMP-007X-07: 101 competing heads page once each and a changed cursor is stale."""
        from kurafolio.ingestion.worker_sql import WorkerCallError
        self.provision('parser2')
        rows = [self.trade_row(f'trade-a{i}', '2026-01-20T12:00:00+00:00') for i in range(101)]
        minimal, raw, discovery = self._trade_fixture(rows)
        minimal = self.minimal_window(minimal, window(), [r['completed_at'] for r in rows])
        _, review, plan, response, decisions = self.run_set(
            minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual('READY', review['state'], review)
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        accepted = [f['accepted_revision_id'] for f in plan['facts']
                    if f['collection'] == 'records']
        self.assertEqual(len(accepted), 101)
        connection2 = self.new_connection('Synthetic paging c2')
        row = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal2, raw2, discovery2 = self._trade_fixture([row])
        minimal2 = self.minimal_window(minimal2, window(), [row['completed_at']])
        corrupted = []

        def hook(request, value, original, args, kwargs):
            if corrupted or request.get('resource') != 'heads' or not value.get('next_cursor'):
                return
            corrupted.append(True)
            bad = deepcopy(request)
            bad['cursor'] = deepcopy(value['next_cursor'])
            bad['cursor']['after_key'] += 'x'
            bad['request_id'] = str(uuid.uuid4())
            try:
                original('read_plan_basis_v1', bad, token=kwargs['token'],
                         not_after=kwargs['not_after'])
            except WorkerCallError as error:
                corrupted.append(error.code)

        _, review2, plan2, response2, _, pages = self.run_set_capture(
            minimal=minimal2, raw=raw2, discovery=discovery2, connection=connection2,
            existing=existing, capture_hook=hook)
        self.assertEqual('CONFLICT', review2['state'], review2)
        self.assertEqual(corrupted, [True, 'import_stale'])
        heads_pages = [page for request, page in pages if request['resource'] == 'heads']
        self.assertGreaterEqual(len(heads_pages), 3)
        supplied = [r for page in heads_pages for r in page['rows']
                    if r['kind'] in ('accepted_stream', 'accepted_window')]
        streams = [r for r in supplied if r['kind'] == 'accepted_stream']
        windows = [r for r in supplied if r['kind'] == 'accepted_window']
        self.assertEqual(len(streams), 101)
        self.assertEqual({r['revision_id'] for r in streams}, set(accepted))
        self.assertEqual(len(windows), 1)
        self.assertTrue(all(r['window_group'] == windows[0]['window_group'] for r in streams))
        self.assertEqual(len(supplied), len({(r['kind'], r.get('revision_id'),
                                              r.get('window_group'), r.get('local_id'))
                                             for r in supplied}))

    def test_ac_imp_007x_07_one_input_booked_by_two_plans(self):
        """AC-IMP-007X-07: one accepted input in two plans gives two window groups and accounts."""
        self.provision('parser2')
        row = self.trade_row('trade-a1', '2026-01-20T12:00:00+00:00')
        minimal1, raw1, discovery1 = self._trade_fixture([row])
        minimal1 = self.minimal_window(minimal1, window(), [row['completed_at']])
        set1, review1, plan1, response1, decisions1 = self.accept_set(
            minimal=minimal1, raw=raw1, discovery=discovery1)
        self.assertEqual('READY', review1['state'], review1)
        self.assertEqual(200, response1.status_code, response1.text)
        existing1 = self.existing_targets(decisions1)
        a1 = next(f['accepted_revision_id'] for f in plan1['facts']
                  if f['collection'] == 'records')
        first_digest = plan1['inputs'][0]['stage_digest']
        # Second connection: admit a stage, then bind its bytes to the first input
        # so both accepted plans reference the same accepted_inputs row.
        connection2 = self.new_connection('Synthetic two plans c2')
        minimal2, raw2, discovery2 = self._trade_fixture([row])
        minimal2 = self.minimal_window(minimal2, window(), [row['completed_at']])
        set2 = self.create_set(members=self.new_set_body(connection2))
        self.stage_member(set2, set2['members'][0], minimal2, raw2, discovery2)
        with self.owner_db.engine.begin() as conn:
            stage_bytes, first_digest = execute(conn, """
                SELECT minimal_bytes, digest FROM wl_ingestion.stages WHERE set_id=:s
            """, s=set1['id']).one()
            stage_bytes = bytes(stage_bytes)
        # admin_sql passes no named params; use literals with the owner superuser.
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute("UPDATE wl_ingestion.stages SET digest=%s, minimal_bytes=%s WHERE set_id=%s",
                         (first_digest, stage_bytes, set2['id']))
            conn.execute("UPDATE wl_ingestion.members SET stage_digest=%s WHERE set_id=%s",
                         (first_digest, set2['id']))
            conn.execute('COMMIT')
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, initial2, _ = self.preview(set2['id'])
        self.assertEqual('NEEDS_MAPPING', initial2['state'], initial2)
        # Map account local 0 to a proposed new account T2; the rest maps existing.
        decisions2 = self.decide_modes(set2['id'], initial2, existing=existing1,
                                       proposed=(('account', '0'),))
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review2, plan2 = self.preview(set2['id'])
        self.assertEqual('READY', review2['state'], review2)
        response2 = self.accept(review2, plan2)
        self.assertEqual(200, response2.status_code, response2.text)
        a2 = next(f['accepted_revision_id'] for f in plan2['facts']
                  if f['collection'] == 'records')
        t1 = existing1[('account', '0')]['id']
        t2 = next(m['target']['id'] for m in decisions2['mappings']
                  if (m['entity_kind'], m['local_id']) == ('account', '0'))
        self.assertNotEqual(t1, t2)
        with self.owner_db.engine.begin() as conn:
            inputs = execute(conn, """SELECT count(*), min(id::text)
                FROM wl_ingestion.accepted_inputs""").one()
            self.assertEqual(inputs[0], 1)
            bookings = execute(conn, """SELECT rb.plan_id::text, rb.member_id::text, rb.revision_id::text
                FROM wl_ingestion.revision_bookings rb
                WHERE rb.revision_id IN (CAST(:a1 AS uuid), CAST(:a2 AS uuid))
                ORDER BY rb.revision_id""", a1=a1, a2=a2).all()
            self.assertEqual(len(bookings), 2)
        # Incoming C3 has two activities: one mapped to T1 and one to T2.
        connection3 = self.new_connection('Synthetic two plans c3')
        rows = [self.trade_row('trade-b1', '2026-01-21T12:00:00+00:00'),
                self.trade_row('trade-b2', '2026-01-22T12:00:00+00:00')]
        minimal3, raw3, discovery3 = self._trade_fixture(rows)
        minimal3 = self.minimal_window(minimal3, window(),
                                       [r['completed_at'] for r in rows])
        extra_account = deepcopy(minimal3['accounts'][0])
        extra_account.update(local_id='2', source_account_key='crypto-other',
                             label='Synthetic T2 source')
        minimal3['accounts'].append(extra_account)
        extra_coverage = deepcopy(minimal3['coverage'][0])
        extra_coverage.update(local_id='1', account_local_id='2', scope_id='orders-other')
        minimal3['coverage'].append(extra_coverage)
        minimal3['membership'] = None
        minimal3['records'][1]['source_account_local_id'] = '2'
        existing3 = dict(existing1)
        existing3[('account', '2')] = {
            'id': t2, 'mode': 'existing',
            'version': next(m['target']['version'] for m in decisions2['mappings']
                            if (m['entity_kind'], m['local_id']) == ('account', '0'))}
        _, review3, plan3, response3, _, pages = self.run_set_capture(
            minimal=minimal3, raw=raw3, discovery=discovery3, connection=connection3,
            existing=existing3)
        self.assertEqual('CONFLICT', review3['state'], review3)
        supplied = [r for _, page in pages for r in page['rows']
                    if r['kind'] in ('accepted_stream', 'accepted_window')]
        streams = {r['revision_id']: r for r in supplied if r['kind'] == 'accepted_stream'}
        windows = [r for r in supplied if r['kind'] == 'accepted_window']
        self.assertEqual(set(streams), {a1, a2})
        self.assertEqual(len(windows), 2)
        self.assertEqual({r['window_group'] for r in windows},
                         {s['window_group'] for s in streams.values()})
        by_group = {r['window_group']: r for r in windows}
        self.assertEqual(by_group[streams[a1]['window_group']]['account_id'], t1)
        self.assertEqual(by_group[streams[a2]['window_group']]['account_id'], t2)
        self.assertNotEqual(streams[a1]['window_group'], streams[a2]['window_group'])

    def test_ac_imp_007x_08_144_pairs_and_earlier_decision(self):
        """AC-IMP-007X-08: 12x12 is pair_count 144 with 128 sorted pairs; earlier decision kept."""
        set2, review, existing, accepted, rows = self._large_pair_setup(12, 12)
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '144')
        self.assertEqual(len(competing['pairs']), 128)
        member_id = set2['members'][0]['id']
        all_pairs = sorted([
            {'member_id': member_id, 'local_id': str(i), 'accepted_revision_id': rev}
            for i in range(12) for rev in accepted],
            key=lambda p: (p['member_id'], int(p['local_id']), p['accepted_revision_id']))
        self.assertEqual(
            [{k: p[k] for k in ('member_id', 'local_id', 'accepted_revision_id')}
             for p in competing['pairs']],
            all_pairs[:128])
        # Earlier required decision stays on the fact and prepare_preview_v1 accepts it.
        self.provision('parser2')
        _, existing, accepted = self.first_pair()
        connection2 = self.new_connection('Synthetic earlier decision c2')
        row = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window(), [row['completed_at']])
        minimal['records'][0]['economic_references'] = [
            self._claim('crypto_transactions', 'missing', '', 'r9', account='crypto')]
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=[row], minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        self.assertIsNone(response)
        facts = [r for r in review['content']['rows']
                 if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['local_id'], r['action'], r['required_decision']) for r in facts],
                         [('0', 'conflict', 'identity')])
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '1')
        self.assertEqual(competing['pairs'][0]['accepted_revision_id'], accepted)
        with self.owner_db.engine.begin() as conn:
            stored = execute(conn, """
                SELECT state FROM wl_ingestion.sets WHERE id=:id
            """, id=set_result['id']).scalar_one()
            previews = execute(conn, """
                SELECT count(*) FROM wl_ingestion.previews
                WHERE set_id=:id AND plan_bytes IS NOT NULL
            """, id=set_result['id']).scalar_one()
            self.assertEqual((stored, previews), ('CONFLICT', 0))

    def test_ac_imp_007x_08_tampered_competing_rows(self):
        """AC-IMP-007X-08: every tampered bundle gets its fixed code and stores no preview."""
        _, existing, accepted = self.first_pair()
        # A real inactive accepted head matching the listed pair's kind, account and connection.
        connection1 = self.connection['id']
        void_row = self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00')
        minimal_v, raw_v, discovery_v = self._trade_fixture([void_row])
        minimal_v = self.minimal_window(minimal_v, window(), [void_row['completed_at']])
        _, review_v, plan_v, response_v, decisions_v = self.run_set(
            minimal=minimal_v, raw=raw_v, discovery=discovery_v, connection=connection1,
            existing=existing)
        self.assertEqual('READY', review_v['state'], review_v)
        self.assertEqual(200, response_v.status_code, response_v.text)
        inactive_head = next(f['accepted_revision_id'] for f in plan_v['facts']
                             if f['collection'] == 'records')
        with self.owner_db.engine.begin() as conn:
            inactive = execute(conn, """
                SELECT sr.tenant_id, sr.portfolio_id, sr.id, sr.typed_bytes,
                       rb.account_target_bytes, rb.plan_id,
                       pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb#>>'{source,connection_id}' AS connection_id,
                       pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id' AS account_id
                FROM wl_ingestion.source_revisions sr
                JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=sr.tenant_id
                  AND rb.portfolio_id=sr.portfolio_id AND rb.revision_id=sr.id
                JOIN wl_ingestion.lineage l ON l.tenant_id=sr.tenant_id
                  AND l.portfolio_id=sr.portfolio_id AND l.source_revision_id=sr.id
                WHERE sr.id=:id
            """, id=inactive_head).mappings().one()
            inactive_kind = json.loads(bytes(inactive['typed_bytes']))['kind']
            self.assertEqual((inactive_kind, inactive['connection_id'], inactive['account_id']),
                             ('BUY', str(connection1), str(existing[('account', '0')]['id'])))
        # An active accepted head with a different kind on another connection.
        connection3 = self.new_connection('Synthetic wrong kind c3')
        sell_row = self.trade_row('trade-sell', '2026-01-20T12:00:00+00:00')
        sell_min, sell_raw, sell_disc = self._trade_fixture([sell_row])
        sell_min = self.minimal_window(sell_min, window(), [sell_row['completed_at']])
        sell_min['records'][0].update(kind='SELL', source_type='sell')
        _, review_sell, plan_sell, response_sell, _ = self.run_set(
            minimal=sell_min, raw=sell_raw, discovery=sell_disc, connection=connection3,
            existing=existing)
        self.assertEqual('READY', review_sell['state'], review_sell)
        self.assertEqual(200, response_sell.status_code, response_sell.text)
        sell_revision = next(f['accepted_revision_id'] for f in plan_sell['facts']
                             if f['collection'] == 'records')
        foreign = self._foreign_scope('SyntheticTamper')
        foreign_row = self.trade_row('foreign-b1', '2026-01-20T12:00:00+00:00')
        _, foreign_plan = self._foreign_accept_activity(foreign, foreign_row)
        foreign_rev = next(f['accepted_revision_id'] for f in foreign_plan['facts']
                           if f['collection'] == 'records')
        with self.owner_db.engine.begin() as conn:
            pass
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute('UPDATE wl_ingestion.activity_heads SET active=false WHERE revision_id=%s',
                         (inactive_head,))
            conn.execute('COMMIT')
        # Conflict baseline with two pairs.
        connection2 = self.new_connection('Synthetic tamper c2')
        rows = [self.trade_row('trade-b1', '2026-01-20T12:00:00+00:00'),
                self.trade_row('trade-b2', '2026-01-21T12:00:00+00:00')]
        minimal, raw, discovery = self._trade_fixture(rows)
        minimal = self.minimal_window(minimal, window(), [r['completed_at'] for r in rows])
        set_result = self.create_set(members=self.new_set_body(connection2))
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)

        def row_of(bundle):
            return next(row for row in bundle['review']['content']['rows']
                        if row['type'] == 'competing_streams')

        def pair_of(bundle):
            return row_of(bundle)['pairs'][0]

        def second_row(bundle):
            bundle['review']['content']['rows'].append(
                deepcopy(row_of(bundle)))

        def inactive_head_mut(bundle):
            pair_of(bundle)['accepted_revision_id'] = inactive_head

        def foreign_rev_mut(bundle):
            pair_of(bundle)['accepted_revision_id'] = foreign_rev

        def wrong_connection_mut(bundle):
            pair_of(bundle)['connection_id'] = foreign['connection']

        def wrong_account_mut(bundle):
            pair_of(bundle)['account_id'] = existing[('account', '1')]['id']

        def unsorted_mut(bundle):
            row = row_of(bundle)
            row['pairs'] = list(reversed(row['pairs']))

        def below_count_mut(bundle):
            row_of(bundle)['pair_count'] = '1'

        def different_count_mut(bundle):
            row_of(bundle)['pair_count'] = '3'

        def repeated_pairs_mut(bundle):
            row = row_of(bundle)
            row['pairs'] = [deepcopy(row['pairs'][0]), deepcopy(row['pairs'][0])]
            row['pair_count'] = '2'

        def null_required_mut(bundle):
            pair = pair_of(bundle)
            fact = next(row for row in bundle['review']['content']['rows']
                        if row['type'] == 'fact' and row['collection'] == 'records'
                        and row['member_id'] == pair['member_id']
                        and row['local_id'] == pair['local_id'])
            fact['required_decision'] = None

        def wrong_kind_mut(bundle):
            pair = pair_of(bundle)
            pair['accepted_revision_id'] = sell_revision
            pair['connection_id'] = connection3

        variants = [
            ('second-row', second_row, 'import_invalid'),
            ('inactive-head', inactive_head_mut, 'import_stale'),
            ('foreign-revision', foreign_rev_mut, 'import_stale'),
            ('wrong-connection', wrong_connection_mut, 'import_stale'),
            ('wrong-account', wrong_account_mut, 'import_stale'),
            ('unsorted-pairs', unsorted_mut, 'import_invalid'),
            ('pair-count-below-pairs', below_count_mut, 'import_invalid'),
            ('pair-count-mismatch', different_count_mut, 'import_invalid'),
            ('repeated-pairs', repeated_pairs_mut, 'import_invalid'),
            ('null-required-decision', null_required_mut, 'import_invalid'),
            ('wrong-kind-alone', wrong_kind_mut, 'import_stale'),
        ]
        review, plan = self.prepare_with_variants(
            set_result['id'], variants, existing=existing)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        # Row in a READY review is refused with import_invalid and stores no preview.
        nonoverlap = self.trade_row('trade-b3', '2026-02-10T12:00:00+00:00')
        ready_min, ready_raw, ready_disc = self._trade_fixture([nonoverlap])
        ready_min = self.minimal_window(
            ready_min, window('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [nonoverlap['completed_at']])
        ready_set = self.create_set(members=self.new_set_body(connection2))
        self.stage_member(ready_set, ready_set['members'][0], ready_min, ready_raw, ready_disc)
        # First prepare needs mapping; decide then prepare with the forged READY bundle.
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, initial, _ = self.preview(ready_set['id'])
        if initial['state'] == 'NEEDS_MAPPING':
            self.decide_modes(ready_set['id'], initial, existing=existing)
        # Create a fresh set so prepare_with_variants handles variants after decisions.
        # It drives NEEDS_MAPPING itself; we know decisions exist now only on this set,
        # so use a second prepare lease by re-deciding would change the revision.
        # Instead run the intercept directly here on this set's READY prepare.
        from unittest.mock import patch
        from kurafolio.ingestion.worker_sql import WorkerCallError
        sql = self.worker_sql()
        original = sql.call
        observed = []
        with self.owner_db.engine.begin() as conn:
            before = execute(conn, 'SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id',
                             id=ready_set['id']).scalar_one()
        member_id = ready_set['members'][0]['id']

        def add_row(bundle):
            rows_in = bundle['review']['content']['rows']
            rows_in.append({
                'type': 'competing_streams', 'ordinal': '0', 'pair_count': '1',
                'pairs': [{'member_id': member_id, 'local_id': '0',
                           'accepted_revision_id': accepted,
                           'connection_id': connection1,
                           'account_id': existing[('account', '0')]['id']}]})

        def intercept(name, request, raw=None, **kwargs):
            if name != 'prepare_preview_v1':
                return original(name, request, raw, **kwargs)
            bundle = json.loads(raw)
            add_row(bundle)
            review_row, plan_row = bundle['review'], bundle['plan']
            for i, row in enumerate(review_row['content']['rows']):
                row['ordinal'] = str(i)
            review_row['content_digest'] = digest(review_row['content'])
            if plan_row is not None:
                plan_row['review_content_digest'] = review_row['content_digest']
            review_row['plan_digest'] = None if plan_row is None else digest(plan_row)
            forged = encode(bundle)
            try:
                original(name, dict(request, request_id=str(uuid.uuid4()),
                                    payload_bytes=len(forged),
                                    bundle_digest=hashlib.sha256(forged).hexdigest()),
                         forged, **kwargs)
            except WorkerCallError as error:
                code = error.code
            else:
                code = 'accepted'
            with self.owner_db.engine.begin() as conn:
                after = execute(conn, 'SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id',
                                id=ready_set['id']).scalar_one()
            observed.append((code, after))
            return original(name, request, raw, **kwargs)

        with patch.object(sql, 'call', intercept), self.assertLogs(
                'kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        self.assertEqual(observed, [('import_invalid', before)])
        self.assertGreaterEqual(before, 1)
        # A listed pair must point to a staged activity record; a required
        # non-activity record is refused with import_invalid and stores nothing.
        self.provision('snapshot')
        first_snapshot = self._snapshot_minimal(
            's1', '2026-01-20T12:00:00+00:00', {'A': '1'})
        _, review_s1, plan_s1, response_s1, decisions_s1 = self.accept_set(
            minimal=first_snapshot, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'])
        self.assertEqual('READY', review_s1['state'], review_s1)
        self.assertEqual(200, response_s1.status_code, response_s1.text)
        existing_s1 = self.existing_targets(decisions_s1)
        accepted_snapshot = next(f['accepted_revision_id'] for f in plan_s1['facts']
                                 if f['collection'] == 'records')
        conflicting_snapshot = self._snapshot_minimal(
            's1', '2026-01-20T12:00:00+00:00', {'A': '2'})
        set_s2 = self.create_set(members=self.new_set_body(self.connection['id']))
        self.stage_member(set_s2, set_s2['members'][0], conflicting_snapshot,
                          ORACLE['snapshot-t2-complete.csv'].encode(),
                          ORACLE['snapshot-t2-complete-discovery.json'])

        def position_pair_mut(bundle):
            facts = [row for row in bundle['review']['content']['rows']
                     if row['type'] == 'fact' and row['collection'] == 'records']
            self.assertTrue(facts)
            self.assertTrue(all(row['record']['record_type'] == 'position' for row in facts))
            self.assertTrue(all(row['required_decision'] is not None for row in facts))
            pair = {'member_id': facts[0]['member_id'], 'local_id': facts[0]['local_id'],
                    'accepted_revision_id': accepted_snapshot,
                    'connection_id': self.connection['id'],
                    'account_id': existing_s1[('account', '0')]['id']}
            bundle['review']['content']['rows'].append({
                'type': 'competing_streams', 'ordinal': '0', 'pair_count': '1',
                'pairs': [pair]})

        review_s2, plan_s2 = self.prepare_with_variants(
            set_s2['id'], [('record-not-activity', position_pair_mut, 'import_invalid')],
            existing=existing_s1)
        self.assertEqual('CONFLICT', review_s2['state'], review_s2)
        self.assertIsNone(plan_s2)

    def test_ac_imp_007x_07_active_accepted_stream_kind_is_buy(self):
        """AC-IMP-007X-07: the active accepted activity head still has kind BUY."""
        _, existing, accepted = self.first_pair()
        connection2 = self.new_connection('Synthetic basis c2')
        row = self.trade_row('trade-b1')
        minimal, raw, discovery = self._trade_fixture([row])
        minimal = self.minimal_window(minimal, window(), ['2026-01-20T12:00:00+00:00'])
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=[row], minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual('CONFLICT', review['state'], review)
        # The accepted stream has one window group and the window row is emitted once.
        with self.owner_db.engine.begin() as conn:
            stream_rows = execute(conn, """
                SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'kind'
                FROM wl_ingestion.activity_heads ah
                JOIN wl_ingestion.source_revisions sr ON sr.id=ah.revision_id
                WHERE ah.tenant_id=:t AND ah.portfolio_id=:p AND ah.active
            """, t=self.tenant, p=self.portfolio).scalars().all()
            self.assertEqual(stream_rows, ['BUY'])

    def test_ac_imp_007x_10_defect_cases(self):
        """AC-IMP-007X-10: the A07-09 defect case is now a CONFLICT review with no effect."""
        _, existing, _ = self.first_pair()
        connection2 = self.new_connection('Synthetic defect c2')
        row = self.trade_row('trade-b1')
        minimal, raw, discovery = self._trade_fixture([row])
        before = self.financial_rows()
        counts = self.counts()
        set_result, review, plan, response, _ = self.second_set(
            connection2, existing, rows=[row], minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        self.assertIsNone(response)
        self.assertEqual(before['accepted_plans'], self.financial_rows()['accepted_plans'])

    def test_ac_imp_007x_09_history_previews_and_refused_upgrade(self):
        """AC-IMP-007X-09: full-state 0010 -> 0011 upgrade, faults, altered docs and restores."""
        import os
        import psycopg
        from kurafolio.persistence import (fx_migration, scale_migration, streams_migration,
                                          streams_schema)
        from kurafolio.persistence.errors import PersistenceError
        self.provision('parser2')
        connection1 = self.connection['id']
        a1_row = self.trade_row('trade-a1', '2026-01-20T12:00:00+00:00')
        a1_min, a1_raw, a1_disc = self._trade_fixture([a1_row])
        a1_min = self.minimal_window(a1_min, window(), [a1_row['completed_at']])
        _, review1, plan1, response1, decisions1 = self.run_set(
            minimal=a1_min, raw=a1_raw, discovery=a1_disc)
        self.assertEqual('READY', review1['state'], review1)
        self.assertEqual(200, response1.status_code, response1.text)
        existing = self.existing_targets(decisions1)
        accepted_a1 = next(f['accepted_revision_id'] for f in plan1['facts']
                           if f['collection'] == 'records')
        a2_row = self.trade_row('trade-a2', '2026-01-22T12:00:00+00:00')
        a2_min, a2_raw, a2_disc = self._trade_fixture([a2_row])
        a2_min = self.minimal_window(a2_min, window(), [a2_row['completed_at']])
        a2_min['records'][0].update(kind='SELL', source_type='sell')
        _, review2, plan2, response2, _ = self.run_set(
            minimal=a2_min, raw=a2_raw, discovery=a2_disc, existing=existing)
        self.assertEqual('READY', review2['state'], review2)
        self.assertEqual(200, response2.status_code, response2.text)

        def start_pending(connection, source_id, event, accepted=None):
            row = self.trade_row(source_id, event)
            minimal, raw, discovery = self._trade_fixture([row])
            minimal = self.minimal_window(minimal, window(), [row['completed_at']])
            set_result = self.create_set(members=self.new_set_body(connection))
            self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, _ = self.preview(set_result['id'])
            self.assertEqual('NEEDS_MAPPING', review['state'], review)
            self.decide_modes(set_result['id'], review, existing=accepted)
            return set_result

        connection2 = self.new_connection('Synthetic refused c2')
        refused_set = start_pending(connection2, 'trade-refused',
                                    '2026-01-20T12:00:00+00:00', existing)
        self.hide_pending(refused_set['id'])
        expired_set = start_pending(connection1, 'trade-expired',
                                    '2026-01-21T12:00:00+00:00', existing)
        self.hide_pending(expired_set['id'])
        open_set = start_pending(connection1, 'trade-open',
                                 '2026-01-23T12:00:00+00:00', existing)
        self.hide_pending(open_set['id'])

        def prepare_ready(set_result):
            self.unhide_pending(set_result['id'])
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
            self.assertEqual('READY', review['state'], review)
            self.assertIsNotNone(plan)
            return review, plan

        expired_review, expired_plan = prepare_ready(expired_set)
        open_review, open_plan = prepare_ready(open_set)
        # Expire only the preview row; review and plan bytes stay unchanged.
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute("""UPDATE wl_ingestion.previews
                SET expires_at=pg_catalog.clock_timestamp()-interval '1 day'
                WHERE set_id=%s""", (expired_set['id'],))
            conn.execute('COMMIT')
        self.unhide_pending(refused_set['id'])
        # Convert the catalog to the real 0010 predecessor functions and revision.
        self.convert_catalog_to_0010()
        recovered = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as refused_logs:
            outcome = recovered._prepare_once()
        self.assertEqual('refused', outcome, refused_logs.output)
        self.assertTrue(any('code=import_conflict' in line for line in refused_logs.output),
                        refused_logs.output)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                     id=refused_set['id']).scalar_one(), 'RECONCILING')
        before = self.snapshot_ingestion()
        roles = (self.roles['runtime'], self.roles['gateway'], self.roles['worker'],
                 self.roles['market'])
        arguments = (self.owner_db, self.roles['runtime'], self.roles['gateway'],
                     self.roles['worker'], self.roles['market'], self.key_digest, self.catalog)
        # Faults leave the predecessor intact.
        points = [name for name, _ in streams_schema.phases(
            roles[0], roles[3], self.roles['migration'])]
        points.append('before_commit')
        for point in points:
            with self.subTest(fault=point):
                def fault(name, expected=point):
                    if name == expected:
                        raise RuntimeError('synthetic streams fault')
                with self.assertRaisesRegex(RuntimeError, 'synthetic streams fault'):
                    streams_migration.migrate_competing_streams(*arguments, fault=fault)
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version')
                                     .scalar_one(), '0010_import_scale')
                    self.assertEqual(scale_migration.verify_inventory(
                        conn, runtime_role=roles[0], gateway_role=roles[1],
                        worker_role=roles[2], market_role=roles[3]),
                        {'schema_revision': '0010_import_scale', 'functions': 71})
                self.assertEqual(self.snapshot_ingestion(), before)

        def alter(sql, params, restore):
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                conn.execute('BEGIN')
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute(sql, params)
                conn.execute('COMMIT')
            try:
                with self.assertRaises(PersistenceError) as caught:
                    streams_migration.migrate_competing_streams(*arguments)
                self.assertEqual(caught.exception.code, 'migration_target_invalid')
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version')
                                     .scalar_one(), '0010_import_scale')
            finally:
                restore()
            self.assertEqual(self.snapshot_ingestion(), before)
            return caught.exception

        with self.owner_db.engine.begin() as conn:
            stage_bytes, stage_digest = execute(conn, """
                SELECT minimal_bytes, digest FROM wl_ingestion.stages WHERE set_id=:s LIMIT 1
            """, s=refused_set['id']).one()
            stage_bytes = bytes(stage_bytes)
            input_id, input_bytes, input_digest = execute(conn, """
                SELECT id, canonical_bytes, digest FROM wl_ingestion.accepted_inputs
                ORDER BY id LIMIT 1
            """).one()
            input_bytes = bytes(input_bytes)
            preview_id, plan_bytes, plan_digest = execute(conn, """
                SELECT id, plan_bytes, plan_digest FROM wl_ingestion.previews
                WHERE set_id=:s AND plan_bytes IS NOT NULL
                ORDER BY created_at DESC LIMIT 1
            """, s=open_set['id']).one()
            plan_bytes = bytes(plan_bytes)
        def restore_stage(original=stage_bytes, digest=stage_digest):
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                conn.execute('BEGIN')
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute('UPDATE wl_ingestion.stages SET minimal_bytes=%s, digest=%s WHERE set_id=%s',
                             (original, digest, refused_set['id']))
                conn.execute('COMMIT')
        with self.subTest(altered='stage'):
            error = alter('UPDATE wl_ingestion.stages SET minimal_bytes=%s, digest=%s WHERE set_id=%s',
                          (b'{}', hashlib.sha256(b'{}').hexdigest(), refused_set['id']),
                          restore_stage)
            self.assertEqual(getattr(error, 'refused_stages', None), 1)
        def restore_input(original=input_bytes, digest=input_digest, identifier=input_id):
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                conn.execute('BEGIN')
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute('UPDATE wl_ingestion.accepted_inputs SET canonical_bytes=%s, digest=%s WHERE id=%s',
                             (original, digest, identifier))
                conn.execute('COMMIT')
        with self.subTest(altered='accepted-input'):
            error = alter('UPDATE wl_ingestion.accepted_inputs SET canonical_bytes=%s, digest=%s WHERE id=%s',
                          (b'{}', hashlib.sha256(b'{}').hexdigest(), input_id), restore_input)
            self.assertEqual(getattr(error, 'refused_accepted_inputs', None), 1)
        altered_plan = json.loads(plan_bytes)
        altered_plan['facts'][0]['financial_digest'] = '0' * 64
        altered_bytes = encode(altered_plan)
        altered_digest = hashlib.sha256(altered_bytes).hexdigest()
        def restore_plan(original=plan_bytes, digest=plan_digest, identifier=preview_id):
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                conn.execute('BEGIN')
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute('UPDATE wl_ingestion.previews SET plan_bytes=%s, plan_digest=%s WHERE id=%s',
                             (original, digest, identifier))
                conn.execute('COMMIT')
        with self.subTest(altered='confirmable-plan'):
            alter('UPDATE wl_ingestion.previews SET plan_bytes=%s, plan_digest=%s WHERE id=%s',
                  (altered_bytes, altered_digest, preview_id), restore_plan)
        self.assertEqual(self.snapshot_ingestion(), before)
        # 0010 backup and restore into an empty database.
        self.backup_restore(self.configs['migration'], '0010_import_scale',
                            expected_rows={'accepted_plans': 2, 'accepted_inputs': 2})
        # Upgrade.
        result = streams_migration.migrate_competing_streams(*arguments)
        self.assertEqual(result, {
            'schema_revision': '0011_competing_streams', 'functions': 71,
            'refused_stages': 0, 'refused_accepted_inputs': 0, 'stale_plans': 0,
            'expired_plans': 1, 'validated_plans': 1, 'ready': True,
        })
        self.assertEqual(self.snapshot_ingestion(), before)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(streams_migration.verify_inventory(
                conn, runtime_role=roles[0], gateway_role=roles[1],
                worker_role=roles[2], market_role=roles[3]),
                {'schema_revision': '0011_competing_streams', 'functions': 71})
        second = streams_migration.migrate_competing_streams(*arguments)
        self.assertEqual(second, {
            'schema_revision': '0011_competing_streams', 'functions': 71,
            'refused_stages': 0, 'refused_accepted_inputs': 0, 'stale_plans': 0,
            'expired_plans': 0, 'validated_plans': 0, 'ready': True,
        })
        self.assertEqual(self.snapshot_ingestion(), before)
        # The previously refused set is prepared again on its next claim.
        # Let its old refused prepare lease expire as real time would.
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute("""UPDATE wl_ingestion.leases
                SET expires_at=pg_catalog.clock_timestamp()-interval '1 second'
                WHERE set_id=%s AND work_kind='prepare' AND state IN ('offered','active')""",
                (refused_set['id'],))
            conn.execute('COMMIT')
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, conflict_review, conflict_plan = self.preview(refused_set['id'])
        self.assertEqual('CONFLICT', conflict_review['state'], conflict_review)
        self.assertIsNone(conflict_plan)
        facts = [r for r in conflict_review['content']['rows']
                 if r['type'] == 'fact' and r['collection'] == 'records']
        self.assertEqual([(r['action'], r['required_decision']) for r in facts],
                         [('conflict', 'authority')])
        competing, = [r for r in conflict_review['content']['rows']
                      if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '1')
        self.assertEqual(competing['pairs'][0]['accepted_revision_id'], accepted_a1)
        # 0011 backup and restore into an empty database while still at 0011.
        with self.owner_db.engine.begin() as conn:
            counts = {table: execute(conn, f'SELECT count(*) FROM wl_ingestion.{table}').scalar_one()
                      for table in ('accepted_plans', 'accepted_inputs')}
        self.backup_restore(self.configs['migration'], '0011_competing_streams',
                            expected_rows=counts)
        # The served revision is 0012; the open READY preview still confirms there.
        fx_result = fx_migration.migrate_market_fx(*arguments)
        self.assertEqual(fx_result, {
            'schema_revision': '0012_market_fx', 'functions': 71,
            'refused_stages': 0, 'refused_accepted_inputs': 0, 'stale_plans': 0,
            'expired_plans': 1, 'validated_plans': 1, 'ready': True,
        })
        response = self.accept(open_review, open_plan)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                     id=open_set['id']).scalar_one(), 'COMMITTED')

    def test_ac_imp_007x_cost_500_by_500(self):
        """AC-IMP-007X cost: 500 accepted x 500 incoming with no choices, 128 choices and 500 links."""
        from unittest.mock import patch
        from kurafolio.ingestion.codec import encode
        from test_account_closures_postgres import BackendMemory
        self.provision('parser2')
        event = '2026-01-20T12:00:00+00:00'
        accepted_rows = [self.trade_row(f'trade-a{i}', event) for i in range(500)]
        accepted_min, accepted_raw, accepted_disc = self._trade_fixture(accepted_rows)
        accepted_min = self.minimal_window(accepted_min, window(), [event] * 500)
        self.assertLess(len(encode(accepted_min)), 4_000_000)
        _, review_a, plan_a, response_a, decisions_a = self.run_set(
            minimal=accepted_min, raw=accepted_raw, discovery=accepted_disc)
        self.assertEqual('READY', review_a['state'], review_a)
        self.assertEqual(200, response_a.status_code, response_a.text)
        accepted_revs = [f['accepted_revision_id'] for f in plan_a['facts']
                         if f['collection'] == 'records']
        self.assertEqual(len(accepted_revs), 500)
        existing = self.existing_targets(decisions_a)
        connection2 = self.new_connection('Synthetic cost c2')
        incoming_rows = [self.trade_row(f'trade-b{i}', event) for i in range(500)]
        incoming_min, incoming_raw, incoming_disc = self._trade_fixture(incoming_rows)
        incoming_min = self.minimal_window(incoming_min, window(), [event] * 500)
        self.assertLess(len(encode(incoming_min)), 4_000_000)
        # Stage the incoming set and decide mappings (not measured).
        set_result = self.create_set(members=self.new_set_body(connection2))
        self.stage_member(set_result, set_result['members'][0], incoming_min,
                          incoming_raw, incoming_disc)
        member_id = set_result['members'][0]['id']
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, initial, _ = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', initial['state'], initial)
        self.decide_modes(set_result['id'], initial, existing=existing)
        # Measure the competing prepare statements and backend peaks.
        memory = BackendMemory(self.container, self._testMethodName + '-cost')
        self.addCleanup(memory.close)
        memory.attach(self.worker_sql()._database.engine, 'worker')
        builder_times = []

        def measure(label):
            builder_times.clear()
            before = {pid: len(hist) for pid, hist in memory.calls.items()}
            original = __import__('kurafolio.ingestion.review_bundle', fromlist=['build_review_bundle']).build_review_bundle
            def timed(*args, **kwargs):
                started = time.perf_counter()
                try:
                    return original(*args, **kwargs)
                finally:
                    builder_times.append(time.perf_counter() - started)
            with patch('kurafolio.ingestion.review_bundle.build_review_bundle', timed), \
                    self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            calls = []
            for pid, hist in memory.calls.items():
                calls.extend(hist[before.get(pid, 0):])
            basis = [call for call in calls if call[1] == 'read_plan_basis_v1']
            prepares = [call for call in calls if call[1] == 'prepare_preview_v1']
            self.assertTrue(basis, label)
            self.assertEqual(len(prepares), 1, label)
            for role, name, peak, elapsed, sqlstate, closing, reading in calls:
                print(f'IMP-007X COST scenario={label} role={role} call={name} peak_kib={peak} '
                      f'bound_kib={reading["bound_kib"]} elapsed={elapsed:.3f}s '
                      f'sqlstate={sqlstate}', flush=True)
                self.assertIsNone(sqlstate, (label, name, sqlstate))
                self.assertLess(elapsed, 15.0, f'{label} {name} took {elapsed:.3f}s')
                self.assertLessEqual(peak, 524_288, f'{label} {name} peak {peak} KiB')
                self.assertLessEqual(reading['bound_kib'], 524_288,
                                     f'{label} {name} bound {reading["bound_kib"]} KiB')
            basis_total = sum(call[3] for call in basis)
            builder = sum(builder_times)
            self.assertEqual(len(builder_times), 1, (label, builder_times))
            print(f'IMP-007X COST scenario={label} builder_s={builder:.3f} '
                  f'basis_calls={len(basis)} basis_total_s={basis_total:.3f} '
                  f'prepare_s={prepares[0][3]:.3f} '
                  f'peak_kib={max(call[2] for call in calls)}', flush=True)
            self.assertLess(basis_total, 30.0, label)
            return builder, basis_total, prepares[0][3]

        # 1. No new choices, 500 x 500 competing.
        builder_none, basis_none, prepare_none = measure('no-choices')
        self.assertLess(builder_none, 60.0)
        _, conflict, plan = self.preview(set_result['id'])
        self.assertEqual('CONFLICT', conflict['state'], conflict)
        self.assertIsNone(plan)
        competing, = [r for r in conflict['content']['rows']
                      if r['type'] == 'competing_streams']
        self.assertEqual((competing['pair_count'], len(competing['pairs'])), ('250000', 128))
        # 2. 128 stored decisions on the same 500 x 500 set.
        authorities = [{
            'kind': 'independent', 'evidence_reference': 'Synthetic cost authority',
            'left': {'form': 'incoming', 'member_id': member_id,
                     'collection': 'records', 'local_id': str(i)},
            'right': {'form': 'accepted', 'accepted_revision_id': accepted_revs[i]},
        } for i in range(128)]
        self.decide_modes(set_result['id'], conflict, existing=existing,
                          authorities=authorities)
        builder_128, basis_128, prepare_128 = measure('128-decisions')
        self.assertLess(builder_128, 60.0)
        _, conflict_128, plan = self.preview(set_result['id'])
        self.assertEqual('CONFLICT', conflict_128['state'], conflict_128)
        self.assertIsNone(plan)
        # 3. Clear new choices and store 500 unrelated accepted links.
        self.decide_modes(set_result['id'], conflict_128, existing=existing)
        with self.owner_db.engine.begin() as conn:
            plan_id = execute(conn, 'SELECT id FROM wl_ingestion.accepted_plans LIMIT 1').scalar_one()
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            for index in range(500):
                conn.execute("""INSERT INTO wl_ingestion.authority_links
                    (tenant_id,portfolio_id,id,revision,left_revision_id,right_revision_id,
                     decision_kind,evidence_reference,evidence_digest,plan_id)
                    VALUES(%s,%s,%s,1,%s,%s,'independent','synthetic cost link',%s,%s)""",
                    (self.tenant, self.portfolio, str(uuid.uuid4()), accepted_revs[0],
                     accepted_revs[(index % 499) + 1], '1' * 64, plan_id))
            conn.execute('COMMIT')
        builder_links, basis_links, prepare_links = measure('500-links')
        self.assertLess(builder_links, 60.0)
        _, conflict_links, plan = self.preview(set_result['id'])
        self.assertEqual('CONFLICT', conflict_links['state'], conflict_links)
        self.assertIsNone(plan)
        print(f'IMP-007X COST builder_times_s no_choices={builder_none:.3f} '
              f'128_decisions={builder_128:.3f} 500_links={builder_links:.3f}', flush=True)

    def test_ac_imp_007x_04_differential_500_cases(self):
        """AC-IMP-007X-04: fixed-seed builder cases across all Build-plan dimensions agree with _references_v1."""
        import random
        import psycopg
        from datetime import datetime, timedelta
        from decimal import Decimal
        from kurafolio.ingestion.codec import validate as codec_validate
        from kurafolio.ingestion.mapping import MappingIndex, proposed_body
        from kurafolio.ingestion.reconciliation import financial_projection, source_revision_key
        from kurafolio.ingestion.review_bundle import build_review_bundle
        from test_ingestion_review_bundle import (
            oracle_basis, sequential_allocator, store_decisions)
        tenant = '30000000-0000-4000-8000-000000000001'
        portfolio = '30000000-0000-4000-8000-000000000002'
        member_in = 'd0000000-0000-4000-8000-000000000065'
        member_a = '20000000-0000-4000-8000-000000000001'
        member_b = '20000000-0000-4000-8000-000000000098'
        member_b1 = '20000000-0000-4000-8000-000000000099'
        member_c = '20000000-0000-4000-8000-000000000033'
        member_d = '20000000-0000-4000-8000-000000000044'
        member_e_old = '20000000-0000-4000-8000-000000000055'
        member_e_new = '20000000-0000-4000-8000-000000000056'
        conn1 = '20000000-0000-4000-8000-000000000004'
        conn2 = 'c1000000-0000-4000-8000-000000000002'
        conn3 = '20000000-0000-4000-8000-000000000005'
        conn4 = '20000000-0000-4000-8000-000000000006'
        conn5 = '20000000-0000-4000-8000-000000000007'
        conn6 = '20000000-0000-4000-8000-000000000008'
        conn7 = '20000000-0000-4000-8000-000000000009'
        account_t = '40000000-0000-4000-8000-000000000001'
        account_f = '40000000-0000-4000-8000-000000000002'
        inst_cash = '40000000-0000-4000-8000-000000000003'
        inst_crypto = '40000000-0000-4000-8000-000000000004'
        account_alt = '40000000-0000-4000-8000-000000000010'
        inst_cash_alt = '40000000-0000-4000-8000-000000000011'
        inst_crypto_alt = '40000000-0000-4000-8000-000000000012'
        rev_a = ('60000000-0000-4000-8000-000000000001',
                 '60000000-0000-4000-8000-000000000002',
                 '60000000-0000-4000-8000-000000000003')
        rev_b = ('63000000-0000-4000-8000-000000000001',
                 '63000000-0000-4000-8000-000000000002',
                 '63000000-0000-4000-8000-000000000003')
        rev_b1 = ('64000000-0000-4000-8000-000000000001',
                  '64000000-0000-4000-8000-000000000002',
                  '64000000-0000-4000-8000-000000000003')
        rev_c = ('65000000-0000-4000-8000-000000000001',
                 '65000000-0000-4000-8000-000000000002',
                 '65000000-0000-4000-8000-000000000003')
        rev_d = ('66000000-0000-4000-8000-000000000001',
                 '66000000-0000-4000-8000-000000000002',
                 '66000000-0000-4000-8000-000000000003')
        rev_e_old = ('67000000-0000-4000-8000-000000000001',
                     '67000000-0000-4000-8000-000000000002',
                     '67000000-0000-4000-8000-000000000003')
        rev_e_new = ('68000000-0000-4000-8000-000000000001',
                     '68000000-0000-4000-8000-000000000002',
                     '68000000-0000-4000-8000-000000000003')
        group_a = '80000000-0000-4000-8000-000000000001'
        group_b = '83000000-0000-4000-8000-000000000001'
        group_b1 = '84000000-0000-4000-8000-000000000001'
        group_c = '85000000-0000-4000-8000-000000000001'
        group_d = '86000000-0000-4000-8000-000000000001'
        group_e = '87000000-0000-4000-8000-000000000001'
        input_a = 'f0000000-0000-4000-8000-000000000001'
        input_b = 'f0000000-0000-4000-8000-000000000101'
        input_c = 'f0000000-0000-4000-8000-000000000133'
        input_d = 'f0000000-0000-4000-8000-000000000144'
        input_e_old = 'f0000000-0000-4000-8000-000000000155'
        input_e_new = 'f0000000-0000-4000-8000-000000000166'
        plan_a_id = 'f0000000-0000-4000-8000-000000000002'
        plan_b_id = 'f0000000-0000-4000-8000-000000000102'
        plan_b1_id = 'f0000000-0000-4000-8000-000000000202'
        plan_c_id = 'f0000000-0000-4000-8000-000000000303'
        plan_d_id = 'f0000000-0000-4000-8000-000000000404'
        plan_e_old_id = 'f0000000-0000-4000-8000-000000000505'
        plan_e_new_id = 'f0000000-0000-4000-8000-000000000606'
        preview_a = 'a1000000-0000-4000-8000-000000000001'
        preview_b = 'a1000000-0000-4000-8000-000000000101'
        preview_b1 = 'a1000000-0000-4000-8000-000000000201'
        preview_c = 'a1000000-0000-4000-8000-000000000301'
        preview_d = 'a1000000-0000-4000-8000-000000000401'
        preview_e_old = 'a1000000-0000-4000-8000-000000000501'
        preview_e_new = 'a1000000-0000-4000-8000-000000000601'
        created = '2026-02-02T13:00:00+00:00'

        def literal(value):
            if value is None:
                return 'NULL'
            if type(value) is bool:
                return 'true' if value else 'false'
            if type(value) is bytes:
                return "decode('" + value.hex() + "','hex')"
            if isinstance(value, (int, float)):
                return str(value)
            return "'" + str(value).replace("'", "''") + "'"

        def insert(table, values):
            prefix = 'wl_pg.' if table in ('accounts', 'instruments', 'issuers') else 'wl_ingestion.'
            return ('INSERT INTO ' + prefix + table + '(' + ','.join(values) + ') VALUES(' +
                    ','.join(literal(v) for v in values.values()) + ');')

        def accepted_docs(scope_tag, *, source_id='trade-x', membership_basis=None):
            minimal = deepcopy(ORACLE['minimal-parser2.json'])
            plan = deepcopy(ORACLE['plan-first-use.json'])
            minimal['records'][0]['identity']['source_id'] = source_id
            if membership_basis is not None:
                minimal['membership']['basis'] = membership_basis
            if scope_tag == 'instruments':
                minimal['coverage'][0]['instrument_scope'] = {
                    'tag': 'instruments', 'category': None, 'asset_local_ids': ['0', '1']}
            elif scope_tag == 'category':
                record = minimal['records'][0]
                record.update(kind='TRANSFER', source_type='transfer',
                              source_kind='crypto_transactions', status='completed',
                              lifecycle=None, cash_flow=None, acquisition_cost=None,
                              acquisition_cost_cad=None, economic_references=[],
                              legs=[
                                  {'account_local_id': '0', 'asset_local_id': '1',
                                   'quantity': '-1', 'role': 'TRANSFER'},
                                  {'account_local_id': '1', 'asset_local_id': '1',
                                   'quantity': '1', 'role': 'TRANSFER'},
                              ])
                minimal['coverage'][0]['instrument_scope'] = {
                    'tag': 'category', 'category': 'CRYPTO', 'asset_local_ids': []}
            codec_validate(minimal, 'Minimal')
            member = plan['inputs'][0]['member_id']
            index = MappingIndex(plan['mappings'], member)
            scope = {'tenant_id': tenant, 'portfolio_id': portfolio,
                     'connection_id': plan['pinned_sources'][0]['connection_id']}
            for fact in plan['facts']:
                material = financial_projection(
                    minimal, fact['collection'], fact['local_id'], index, scope=scope)
                fact['financial_digest'] = digest(material)
            plan['inputs'][0]['stage_digest'] = digest(minimal)
            return minimal, plan

        def replace_strings(value, old, new):
            if isinstance(value, dict):
                return {k: replace_strings(v, old, new) for k, v in value.items()}
            if isinstance(value, list):
                return [replace_strings(v, old, new) for v in value]
            return new if value == old else value

        def accepted_variant(base_plan, minimal, *, input_id, plan_id, rev_ids,
                             group_id, member_id, connection_id, preview_id):
            plan = deepcopy(base_plan)
            plan = replace_strings(plan, base_plan['inputs'][0]['member_id'], member_id)
            plan['set_id'] = str(uuid.uuid5(uuid.NAMESPACE_URL, plan_id + '-set'))
            plan['preview_id'] = preview_id
            plan['inputs'][0].update(member_id=member_id, stage_digest=digest(minimal))
            plan['pinned_sources'][0].update(member_id=member_id, connection_id=connection_id)
            old_revs = {fact['collection']: fact['accepted_revision_id']
                        for fact in base_plan['facts']}
            new_map = {'records': rev_ids[0], 'coverage': rev_ids[1], 'membership': rev_ids[2]}
            old_group = next((fact['economic_group_id'] for fact in plan['facts']
                              if fact['economic_group_id'] is not None), None)
            for fact in plan['facts']:
                fact['accepted_revision_id'] = new_map[fact['collection']]
                if fact['economic_group_id'] is not None:
                    fact['economic_group_id'] = group_id
            for head in plan['heads']:
                if head['kind'] == 'activity':
                    head['next_revision_id'] = rev_ids[0]
                    head['key_digest'] = digest({
                        'version': 1, 'tenant_id': tenant, 'portfolio_id': portfolio,
                        'economic_group_id': group_id})
            plan['decision_digest'] = plan['decision_digest']
            return plan

        minimal_a, plan_a_base = accepted_docs('all')
        minimal_b, plan_b_base = accepted_docs('instruments')
        plan_a = accepted_variant(plan_a_base, minimal_a, input_id=input_a,
                                  plan_id=plan_a_id, rev_ids=rev_a, group_id=group_a,
                                  member_id=member_a, connection_id=conn1,
                                  preview_id=preview_a)
        plan_b = accepted_variant(plan_b_base, minimal_b, input_id=input_b,
                                  plan_id=plan_b_id, rev_ids=rev_b, group_id=group_b,
                                  member_id=member_b, connection_id=conn3,
                                  preview_id=preview_b)
        plan_b1 = accepted_variant(plan_a_base, minimal_a, input_id=input_a,
                                   plan_id=plan_b1_id, rev_ids=rev_b1, group_id=group_b1,
                                   member_id=member_b1, connection_id=conn2,
                                   preview_id=preview_b1)
        minimal_c, plan_c_base = accepted_docs('category')
        plan_c = accepted_variant(plan_c_base, minimal_c, input_id=input_c,
                                  plan_id=plan_c_id, rev_ids=rev_c, group_id=group_c,
                                  member_id=member_c, connection_id=conn5,
                                  preview_id=preview_c)
        minimal_d, plan_d_base = accepted_docs('all', source_id='trade-d')
        plan_d = accepted_variant(plan_d_base, minimal_d, input_id=input_d,
                                  plan_id=plan_d_id, rev_ids=rev_d, group_id=group_d,
                                  member_id=member_d, connection_id=conn4,
                                  preview_id=preview_d)
        minimal_e_old, plan_e_old_base = accepted_docs('all', source_id='trade-e')
        plan_e_old = accepted_variant(plan_e_old_base, minimal_e_old, input_id=input_e_old,
                                      plan_id=plan_e_old_id, rev_ids=rev_e_old,
                                      group_id=group_e, member_id=member_e_old,
                                      connection_id=conn6, preview_id=preview_e_old)
        minimal_e_new, plan_e_new_base = accepted_docs(
            'all', source_id='trade-e', membership_basis='Synthetic successor membership')
        plan_e_new = accepted_variant(plan_e_new_base, minimal_e_new, input_id=input_e_new,
                                      plan_id=plan_e_new_id, rev_ids=rev_e_new,
                                      group_id=group_e, member_id=member_e_new,
                                      connection_id=conn7, preview_id=preview_e_new)

        def accepted_seed(plan, minimal, input_id, plan_id, *, include_input=True,
                          include_head=True):
            statements = []
            member = plan['inputs'][0]['member_id']
            pin = plan['pinned_sources'][0]
            if include_input:
                statements.append(insert('accepted_inputs', {
                    'tenant_id': tenant, 'portfolio_id': portfolio, 'id': input_id,
                    'codec': 'minimal-evidence-v1', 'canonical_bytes': encode(minimal),
                    'digest': digest(minimal),
                    'raw_digest': plan['inputs'][0]['raw_digest'],
                    'discovery_digest': plan['inputs'][0]['discovery_digest'],
                    'installation_id': pin['installation_id'], 'created_at': created}))
            statements.append(insert('accepted_plans', {
                'tenant_id': tenant, 'portfolio_id': portfolio, 'id': plan_id,
                'preview_id': plan['preview_id'], 'codec': 'acceptance-plan-v1',
                'canonical_bytes': encode(plan), 'digest': digest(plan),
                'receipt_id': str(uuid.uuid5(uuid.NAMESPACE_URL, 'receipt-' + plan_id)),
                'created_at': created}))
            index = MappingIndex(plan['mappings'], member)
            scope = {'tenant_id': tenant, 'portfolio_id': portfolio,
                     'connection_id': pin['connection_id']}
            for fact in plan['facts']:
                collection, local = fact['collection'], fact['local_id']
                typed = (minimal['membership'] if collection == 'membership'
                         else minimal[collection][int(local)])
                key = source_revision_key(minimal, collection, local, **scope)
                material = financial_projection(minimal, collection, local, index, scope=scope)
                assert digest(material) == fact['financial_digest'], (plan_id, collection, local)
                statements.append(insert('source_revisions', {
                    'tenant_id': tenant, 'portfolio_id': portfolio,
                    'id': fact['accepted_revision_id'],
                    'source_key': digest(key['source']), 'source_revision': key['revision'],
                    'financial_digest': fact['financial_digest'],
                    'source_change': 'original', 'accepted_change': 'original',
                    'parent_id': None, 'input_id': input_id, 'collection': collection,
                    'local_id': local, 'typed_bytes': encode(typed),
                    'typed_digest': digest(typed), 'created_at': created}))
                statements.append(insert('lineage', {
                    'tenant_id': tenant, 'portfolio_id': portfolio,
                    'source_revision_id': fact['accepted_revision_id'],
                    'raw_digest': plan['inputs'][0]['raw_digest'],
                    'installation_id': pin['installation_id'],
                    'evidence_digest': digest(typed), 'input_id': input_id,
                    'collection': collection, 'local_id': local,
                    'source_claim_bytes': encode(key)}))
                account_target = None
                if collection == 'records':
                    local_account = typed['source_account_local_id']
                    account_target = next(
                        m['target'] for m in plan['mappings']
                        if m['member_id'] == member and m['entity_kind'] == 'account'
                        and m['local_id'] == local_account)
                statements.append(insert('revision_bookings', {
                    'tenant_id': tenant, 'portfolio_id': portfolio,
                    'revision_id': fact['accepted_revision_id'], 'plan_id': plan_id,
                    'plan_created_at': created, 'member_id': member,
                    'fact_bytes': encode(fact), 'fact_digest': digest(fact),
                    'account_target_bytes': None if account_target is None else encode(account_target),
                    'instrument_target_bytes': None, 'created_at': created}))
                if (include_head and collection == 'records'
                        and fact['economic_group_id'] is not None):
                    statements.append(insert('activity_heads', {
                        'tenant_id': tenant, 'portfolio_id': portfolio,
                        'economic_group_id': fact['economic_group_id'],
                        'revision_id': fact['accepted_revision_id'], 'active': False}))
            return statements

        accepted_a_rows = accepted_seed(plan_a, minimal_a, input_a, plan_a_id)
        accepted_b_rows = accepted_seed(plan_b, minimal_b, input_b, plan_b_id)
        accepted_b1_rows = accepted_seed(plan_b1, minimal_a, input_a, plan_b1_id,
                                         include_input=False)
        accepted_c_rows = accepted_seed(plan_c, minimal_c, input_c, plan_c_id)
        accepted_d_rows = accepted_seed(plan_d, minimal_d, input_d, plan_d_id)
        accepted_e_old_rows = accepted_seed(plan_e_old, minimal_e_old, input_e_old,
                                            plan_e_old_id, include_head=False)
        accepted_e_new_rows = accepted_seed(plan_e_new, minimal_e_new, input_e_new,
                                            plan_e_new_id)

        # wl_pg entity bodies for base and alternate mappings.
        entity_rows = []
        base_index = MappingIndex(plan_a_base['mappings'], plan_a_base['inputs'][0]['member_id'])
        base_min = ORACLE['minimal-parser2.json']
        entities = {}
        for mapping in plan_a_base['mappings']:
            kind, local, target = mapping['entity_kind'], mapping['local_id'], mapping['target']
            body = proposed_body(base_min, kind, local, target['id'], tenant, portfolio, base_index)
            assert digest(body) == target['version']
            entities[(kind, local, target['id'])] = (body, target['version'])
        for kind, local, new_id in (
                ('account', '0', account_alt),
                ('instrument', '0', inst_cash_alt),
                ('instrument', '1', inst_crypto_alt)):
            body = proposed_body(base_min, kind, local, new_id, tenant, portfolio, base_index)
            entities[(kind, local, new_id)] = (body, digest(body))
        # A second local account can map to the same existing target account.
        entities[('account', '1', account_t)] = entities[('account', '0', account_t)]
        seeded_entities = set()
        for (kind, local, target_id), (body, version) in entities.items():
            if (kind, target_id, version) in seeded_entities:
                continue
            seeded_entities.add((kind, target_id, version))
            if kind == 'account':
                entity_rows.append(insert('accounts', {
                    'tenant_id': tenant, 'portfolio_id': portfolio, 'id': target_id,
                    'version': version, 'body': encode(body).decode(),
                    'category': body['category'], 'role': body['role'], 'label': body['label']}))
            elif kind == 'issuer':
                entity_rows.append(insert('issuers', {
                    'tenant_id': tenant, 'portfolio_id': portfolio, 'id': target_id,
                    'version': version, 'body': encode(body).decode(), 'label': body['label']}))
            else:
                issuer = body['issuer']
                entity_rows.append(insert('instruments', {
                    'tenant_id': tenant, 'portfolio_id': portfolio, 'id': target_id,
                    'version': version, 'body': encode(body).decode(),
                    'kind': body['kind'], 'currency': body['currency'],
                    'ticker': body['ticker'], 'mic': body['mic'], 'symbol': body['symbol'],
                    'network': body['network'],
                    'settlement_identity': body['settlement_identity'],
                    'issuer_id': None if issuer is None else issuer['value'],
                    'issuer_version': None if issuer is None else next(
                        m['target']['version'] for m in plan_a_base['mappings']
                        if m['entity_kind'] == 'issuer' and m['target']['id'] == issuer['value']),
                    'identifiers': encode(body['identifiers']).decode()}))

        entity_versions = {key: version for key, (_, version) in entities.items()}
        base_pages = deepcopy(oracle_basis('branch-fresh_duplicate_only')[0])
        base_decisions = deepcopy(ORACLE['branch-fresh_duplicate_only-decisions.json'])
        accepted_time = minimal_a['coverage'][0]['time']
        accepted_scope_all = {'tag': 'all', 'category': None, 'instrument_ids': []}
        accepted_scope_inst = {'tag': 'instruments', 'category': None,
                               'instrument_ids': sorted([inst_cash, inst_crypto])}
        accepted_scope_cat = {'tag': 'category', 'category': 'CRYPTO',
                              'instrument_ids': []}
        window_group_a = digest({'version': 1, 'plan_id': plan_a_id, 'member_id': member_a})
        window_group_b = digest({'version': 1, 'plan_id': plan_b_id, 'member_id': member_b})
        window_group_b1 = digest({'version': 1, 'plan_id': plan_b1_id, 'member_id': member_b1})
        window_group_c = digest({'version': 1, 'plan_id': plan_c_id, 'member_id': member_c})
        window_group_d = digest({'version': 1, 'plan_id': plan_d_id, 'member_id': member_d})
        window_group_e_old = digest({'version': 1, 'plan_id': plan_e_old_id,
                                     'member_id': member_e_old})
        window_group_e_new = digest({'version': 1, 'plan_id': plan_e_new_id,
                                     'member_id': member_e_new})
        accepted_meta = {
            'A': (rev_a[0], conn1, member_a, window_group_a, accepted_scope_all, 'BUY'),
            'B': (rev_b[0], conn3, member_b, window_group_b, accepted_scope_inst, 'BUY'),
            'C': (rev_c[0], conn5, member_c, window_group_c, accepted_scope_cat,
                  'TRANSFER'),
            'D': (rev_d[0], conn4, member_d, window_group_d, accepted_scope_all, 'BUY'),
            'E_new': (rev_e_new[0], conn7, member_e_new, window_group_e_new,
                      accepted_scope_all, 'BUY'),
        }

        def records_revision_row(plan, minimal, member, connection, group_id, rev_id,
                                 input_id):
            key = source_revision_key(minimal, 'records', '0', tenant_id=tenant,
                                      portfolio_id=portfolio, connection_id=connection)
            index = MappingIndex(plan['mappings'], member)
            material = financial_projection(
                minimal, 'records', '0', index,
                scope={'tenant_id': tenant, 'portfolio_id': portfolio,
                       'connection_id': connection})
            fact = next(f for f in plan['facts'] if f['collection'] == 'records')
            assert digest(material) == fact['financial_digest'], rev_id
            claim = {k: v for k, v in key['source'].items()
                     if k not in ('version', 'tenant_id', 'portfolio_id',
                                  'connection_id', 'collection')}
            claim['revision'] = key['revision']
            return {'kind': 'revision', 'revision': {
                'id': rev_id, 'input_id': input_id, 'collection': 'records',
                'local_id': '0', 'source': claim,
                'source_key_digest': digest(key['source']),
                'financial_digest': fact['financial_digest'],
                'economic_group_id': group_id, 'parent_revision_id': None,
                'accepted_change': 'original',
                'typed': deepcopy(minimal['records'][0]), 'tip': True}}

        variant_revision_rows = {
            'B': records_revision_row(plan_b, minimal_b, member_b, conn3, group_b,
                                      rev_b[0], input_b),
            'D': records_revision_row(plan_d, minimal_d, member_d, conn4, group_d,
                                      rev_d[0], input_d),
            'E_old': records_revision_row(plan_e_old, minimal_e_old, member_e_old,
                                          conn6, group_e, rev_e_old[0], input_e_old),
            'E_new': records_revision_row(plan_e_new, minimal_e_new, member_e_new,
                                          conn7, group_e, rev_e_new[0], input_e_new),
        }
        def head_row(group_id, rev_id):
            return {'kind': 'head', 'head': {
                'kind': 'activity', 'next_revision_id': rev_id,
                'key_digest': digest({'version': 1, 'tenant_id': tenant,
                                      'portfolio_id': portfolio,
                                      'economic_group_id': group_id}),
                'prior_revision_id': None, 'complete_base_id': None, 'active': True}}
        variant_head_rows = {
            'D': head_row(group_d, rev_d[0]),
            'E_new': head_row(group_e, rev_e_new[0]),
        }

        # B1 accepted revision/head rows for builder link cases.
        key_b1 = source_revision_key(minimal_a, 'records', '0',
                                     tenant_id=tenant, portfolio_id=portfolio,
                                     connection_id=conn2)
        idx_b1 = MappingIndex(plan_b1['mappings'], member_b1)
        material_b1 = financial_projection(
            minimal_a, 'records', '0', idx_b1,
            scope={'tenant_id': tenant, 'portfolio_id': portfolio, 'connection_id': conn2})
        fact_b1 = next(f for f in plan_b1['facts'] if f['collection'] == 'records')
        assert digest(material_b1) == fact_b1['financial_digest']
        claim_b1 = {k: v for k, v in key_b1['source'].items()
                    if k not in ('version', 'tenant_id', 'portfolio_id',
                                 'connection_id', 'collection')}
        claim_b1['revision'] = key_b1['revision']
        revision_b1_row = {'kind': 'revision', 'revision': {
            'id': rev_b1[0], 'input_id': input_a, 'collection': 'records', 'local_id': '0',
            'source': claim_b1, 'source_key_digest': digest(key_b1['source']),
            'financial_digest': fact_b1['financial_digest'],
            'economic_group_id': group_b1, 'parent_revision_id': None,
            'accepted_change': 'original', 'typed': deepcopy(minimal_a['records'][0]),
            'tip': True}}
        head_b1_row = {'kind': 'head', 'head': {
            'kind': 'activity', 'next_revision_id': rev_b1[0],
            'key_digest': digest({'version': 1, 'tenant_id': tenant, 'portfolio_id': portfolio,
                                  'economic_group_id': group_b1}),
            'prior_revision_id': None, 'complete_base_id': None, 'active': True}}
        claim_a = {k: v for k, v in key_b1['source'].items()
                   if k not in ('version', 'tenant_id', 'portfolio_id',
                                'connection_id', 'collection')}
        # Claim for accepted A1 uses connection C1.
        key_a = source_revision_key(minimal_a, 'records', '0',
                                    tenant_id=tenant, portfolio_id=portfolio,
                                    connection_id=conn1)
        claim_a = {k: v for k, v in key_a['source'].items()
                   if k not in ('version', 'tenant_id', 'portfolio_id',
                                'connection_id', 'collection')}
        claim_a['revision'] = key_a['revision']

        def entity_candidate(kind, local, target_id):
            body, version = entities[(kind, local, target_id)]
            return {'kind': 'entity', 'candidate': {
                'member_id': member_in, 'entity_kind': kind, 'local_id': local,
                'target': {'mode': 'existing', 'id': target_id, 'version': version},
                'body': deepcopy(body)}}

        def make_incoming_minimal(*, source_id='b1', local_id_extra=None, connection=conn2,
                                  kind='BUY', time_choice='overlap', scope='all',
                                  claim=None, link_duplicate=False):
            if link_duplicate:
                minimal = deepcopy(ORACLE['branch-fresh_duplicate_only-minimal.json'])
                minimal['membership'] = None
                minimal['coverage'][0]['scope_id'] = 'orders-link'
                record = minimal['records'][0]
                record['local_id'] = '0'
                record['event_time'] = _instant_dict('2026-01-01T12:00:00+00:00')
                record['lifecycle']['completed_at'] = _instant_dict('2026-01-01T12:00:00+00:00')
                record['lifecycle']['created_at'] = _instant_dict('2026-01-01T11:00:00+00:00')
                record['identity'].update(source_id='trade-x', revision='r1', change='original')
                # Coverage excludes the accepted degenerate interval so it appends.
                minimal['coverage'][0]['time'] = {
                    'tag': 'interval',
                    'start': _instant_dict('2025-01-01T00:00:00+00:00'),
                    'end': _instant_dict('2027-01-01T00:00:00+00:00'),
                    'start_inclusive': True, 'end_inclusive': False}
                extra = deepcopy(record)
                extra['local_id'] = '1'
                extra['identity'].update(source_id='b2', revision='r1')
                minimal['records'].append(extra)
                return minimal
            minimal = deepcopy(ORACLE['branch-fresh_duplicate_only-minimal.json'])
            minimal['membership'] = None
            minimal['coverage'][0]['scope_id'] = 'orders-new'
            record = minimal['records'][0]
            record['local_id'] = '0'
            if time_choice == 'overlap-point':
                event = '2026-01-01T12:00:00+00:00'
                coverage_time = {'tag': 'point', 'at': _instant_dict(event)}
            elif time_choice == 'overlap-interval':
                event = '2026-01-01T13:00:00+00:00'
                coverage_time = {
                    'tag': 'interval',
                    'start': _instant_dict('2026-01-01T12:00:00+00:00'),
                    'end': _instant_dict('2026-02-01T00:00:00+00:00'),
                    'start_inclusive': True, 'end_inclusive': False}
            elif time_choice == 'disjoint-exclusive':
                event = '2026-01-01T13:00:00+00:00'
                coverage_time = {
                    'tag': 'interval',
                    'start': _instant_dict('2026-01-01T12:00:00+00:00'),
                    'end': _instant_dict('2026-01-02T00:00:00+00:00'),
                    'start_inclusive': False, 'end_inclusive': True}
            elif time_choice == 'disjoint-after':
                event = '2026-01-02T12:00:00+00:00'
                coverage_time = {'tag': 'point', 'at': _instant_dict(event)}
            elif time_choice == 'overlap-interval-inclusive':
                event = '2026-01-01T13:00:00+00:00'
                coverage_time = {
                    'tag': 'interval',
                    'start': _instant_dict('2026-01-01T12:00:00+00:00'),
                    'end': _instant_dict('2026-01-02T00:00:00+00:00'),
                    'start_inclusive': True, 'end_inclusive': True}
            elif time_choice == 'date-only':
                event = '2026-01-20'
                date = {'tag': 'date_only', 'token': event, 'zone': 'America/Toronto'}
                record['event_time'] = date
                record['lifecycle']['completed_at'] = date
                record['lifecycle']['created_at'] = date
                coverage_time = {'tag': 'interval', 'start': date, 'end': date,
                                 'start_inclusive': True, 'end_inclusive': True}
            elif time_choice == 'legacy-unknown':
                legacy = {'tag': 'legacy_unspecified', 'token': '2026-01-20 12:00:00',
                          'zone': None, 'legacy': None}
                record['event_time'] = legacy
                record['lifecycle']['completed_at'] = legacy
                record['lifecycle']['created_at'] = legacy
                coverage_time = {'tag': 'point', 'at': legacy}
            else:
                raise AssertionError(time_choice)
            if time_choice not in ('date-only', 'legacy-unknown'):
                record['event_time'] = _instant_dict(event)
                record['lifecycle']['completed_at'] = _instant_dict(event)
                created_time = (datetime.fromisoformat(event) - timedelta(hours=1)).isoformat()
                record['lifecycle']['created_at'] = _instant_dict(created_time)
            record['identity'].update(source_id=source_id, revision='r1', change='original')
            if kind == 'SELL':
                record['kind'] = 'SELL'
                record['source_type'] = 'sell'
                for leg in record['legs']:
                    leg['quantity'] = str(-Decimal(leg['quantity']))
                record['acquisition_cost'] = None
                record['acquisition_cost_cad'] = None
            if claim is not None:
                record['economic_references'] = [deepcopy(claim)]
            minimal['coverage'][0]['time'] = coverage_time
            if scope == 'all':
                minimal['coverage'][0]['instrument_scope'] = {
                    'tag': 'all', 'category': None, 'asset_local_ids': []}
            elif scope in ('category-crypto', 'category-security'):
                minimal['coverage'][0]['instrument_scope'] = {
                    'tag': 'category',
                    'category': 'CRYPTO' if scope == 'category-crypto' else 'SECURITY',
                    'asset_local_ids': []}
            else:
                minimal['coverage'][0]['instrument_scope'] = {
                    'tag': 'instruments', 'category': None,
                    'asset_local_ids': ['0', '1']}
            if local_id_extra is not None:
                extra = deepcopy(record)
                extra['local_id'] = local_id_extra
                extra['identity'].update(source_id='b2', revision='r1')
                minimal['records'].append(extra)
            codec_validate(minimal, 'Minimal')
            return minimal

        def duplicate_like(source_id):
            minimal = deepcopy(ORACLE['minimal-parser2.json'])
            minimal['membership'] = None
            minimal['records'][0]['identity']['source_id'] = source_id
            minimal['coverage'][0]['scope_id'] = 'orders-' + source_id
            minimal['coverage'][0]['time'] = {
                'tag': 'interval',
                'start': _instant_dict('2025-01-01T00:00:00+00:00'),
                'end': _instant_dict('2027-01-01T00:00:00+00:00'),
                'start_inclusive': True, 'end_inclusive': False}
            codec_validate(minimal, 'Minimal')
            return minimal

        def category_transfer_minimal(category, source_id):
            minimal = deepcopy(ORACLE['minimal-parser2.json'])
            minimal['membership'] = None
            record = minimal['records'][0]
            record['identity'].update(source_id=source_id, revision='r1')
            record.update(kind='TRANSFER', source_type='transfer',
                          source_kind='crypto_transactions', status='completed',
                          lifecycle=None, cash_flow=None, acquisition_cost=None,
                          acquisition_cost_cad=None, economic_references=[],
                          legs=[
                              {'account_local_id': '0', 'asset_local_id':
                                  '0' if category == 'CASH' else '1',
                               'quantity': '-1', 'role': 'TRANSFER'},
                              {'account_local_id': '1', 'asset_local_id':
                                  '0' if category == 'CASH' else '1',
                               'quantity': '1', 'role': 'TRANSFER'},
                          ])
            minimal['coverage'][0]['scope_id'] = 'orders-' + source_id
            minimal['coverage'][0]['instrument_scope'] = {
                'tag': 'category', 'category': category, 'asset_local_ids': []}
            minimal['coverage'][0]['time'] = deepcopy(accepted_time)
            codec_validate(minimal, 'Minimal')
            return minimal

        def rule_c_minimal(*, claim=True):
            minimal = duplicate_like('trade-d')
            extra = deepcopy(minimal['records'][0])
            extra['local_id'] = '1'
            extra['identity'].update(source_id='trade-y', revision='r1')
            extra['kind'] = 'SELL'
            extra['source_type'] = 'sell'
            for leg in extra['legs']:
                leg['quantity'] = str(-Decimal(leg['quantity']))
            extra['acquisition_cost'] = None
            extra['acquisition_cost_cad'] = None
            extra['economic_references'] = [deepcopy(claim_a)] if claim else []
            minimal['records'].append(extra)
            codec_validate(minimal, 'Minimal')
            return minimal

        def two_account_minimal(*, overlap_second):
            minimal = deepcopy(ORACLE['minimal-parser2.json'])
            minimal['membership'] = None
            second = deepcopy(minimal['accounts'][0])
            second.update(local_id='1', source_account_key='crypto-second',
                          label='Synthetic crypto second')
            minimal['accounts'][1] = second
            march = {'tag': 'interval',
                     'start': _instant_dict('2026-03-01T00:00:00+00:00'),
                     'end': _instant_dict('2026-04-01T00:00:00+00:00'),
                     'start_inclusive': True, 'end_inclusive': False}
            january = {
                'tag': 'interval',
                'start': _instant_dict('2026-01-01T00:00:00+00:00'),
                'end': _instant_dict('2026-02-01T00:00:00+00:00'),
                'start_inclusive': True, 'end_inclusive': False}
            old = {'tag': 'interval',
                   'start': _instant_dict('2025-01-01T00:00:00+00:00'),
                   'end': _instant_dict('2025-02-01T00:00:00+00:00'),
                   'start_inclusive': True, 'end_inclusive': False}
            record = minimal['records'][0]
            record['identity'].update(source_id='trade-two', revision='r1')
            record['event_time'] = _instant_dict('2026-03-10T12:00:00+00:00')
            record['lifecycle']['completed_at'] = _instant_dict('2026-03-10T12:00:00+00:00')
            record['lifecycle']['created_at'] = _instant_dict('2026-03-10T11:00:00+00:00')
            first = deepcopy(minimal['coverage'][0])
            first.update(local_id='0', account_local_id='0', scope_id='orders-two',
                         time=march, observation_id='', revision='c1')
            second_coverage = deepcopy(first)
            second_coverage.update(local_id='1', account_local_id='1',
                                   scope_id='orders-two-second',
                                   time=january if overlap_second else old)
            minimal['coverage'] = [first, second_coverage]
            minimal['snapshots'] = []
            codec_validate(minimal, 'Minimal')
            return minimal

        def build_case(case):
            kind_case = case['type']
            pages = deepcopy(base_pages)
            decisions = deepcopy(base_decisions)
            # Context and input.
            context = next(p for p in pages if p['resource'] == 'context')['rows'][0]
            connection = case.get('connection', conn2)
            context['pinned_sources'][0]['connection_id'] = connection
            incoming_minimal = case['minimal']
            input_row = next(p for p in pages if p['resource'] == 'inputs')['rows'][0]
            input_row['minimal'] = deepcopy(incoming_minimal)
            input_row['digest'] = digest(incoming_minimal)
            if case.get('seed') is not None:
                # Branch duplicate preserving source identity and coverage window.
                pass
            # Accepted streams/windows.
            heads_rows = next(p for p in pages if p['resource'] == 'heads')['rows']
            active_variant = case.get('accepted', 'A')
            active_names = ([] if active_variant == 'void' else [active_variant])
            active_names.extend(case.get('extra_active', ()))
            for active_name in active_names:
                rev, accepted_conn, _, wg, scope_data, activity_kind = accepted_meta[active_name]
                heads_rows.extend([
                    {'kind': 'accepted_stream', 'revision_id': rev,
                     'connection_id': accepted_conn, 'account_id': account_t,
                     'activity_kind': activity_kind, 'source_kind': 'crypto_transactions',
                     'window_group': wg},
                    {'kind': 'accepted_window', 'window_group': wg, 'local_id': '0',
                     'account_id': account_t, 'coverage_kind': 'crypto_transactions',
                     'instrument_scope': deepcopy(scope_data),
                     'time': deepcopy(accepted_time)}])
                if active_name in variant_head_rows:
                    heads_rows.append(deepcopy(variant_head_rows[active_name]))
            revisions_page = next(p for p in pages if p['resource'] == 'revisions')['rows']
            for variant_name in case.get('revision_variants', ()):
                revisions_page.append(deepcopy(variant_revision_rows[variant_name]))
            if kind_case == 'link':
                heads_rows.extend([
                    {'kind': 'accepted_stream', 'revision_id': rev_b1[0],
                     'connection_id': conn2, 'account_id': account_t,
                     'activity_kind': 'BUY', 'source_kind': 'crypto_transactions',
                     'window_group': window_group_b1},
                    {'kind': 'accepted_window', 'window_group': window_group_b1,
                     'local_id': '0', 'account_id': account_t,
                     'coverage_kind': 'crypto_transactions',
                     'instrument_scope': deepcopy(accepted_scope_all),
                     'time': deepcopy(accepted_time)}])
                next(p for p in pages if p['resource'] == 'revisions')['rows'].append(
                    deepcopy(revision_b1_row))
                heads_rows.append(deepcopy(head_b1_row))
                if case['link']:
                    authorities_page = next(p for p in pages if p['resource'] == 'authorities')
                    authorities_page['rows'].append({
                        'kind': 'authority',
                        'link_id': '91000000-0000-4000-8000-000000000001',
                        'link_revision': '1',
                        'authority': {
                            'kind': 'independent',
                            'evidence_reference': 'synthetic stored link',
                            'left': {'form': 'accepted', 'accepted_revision_id': rev_a[0]},
                            'right': {'form': 'accepted', 'accepted_revision_id': rev_b1[0]}}})
            # Mapping targets.
            account_target = case.get('account_target', account_t)
            instrument_targets = case.get('instrument_targets', 'base')
            targets = {}
            for mapping in decisions['mappings']:
                kind, local = mapping['entity_kind'], mapping['local_id']
                if kind == 'account' and local == '0':
                    target_id = account_target
                elif kind == 'account' and local == '1' and case.get('two_accounts'):
                    target_id = account_target
                elif kind == 'account':
                    target_id = account_f
                elif kind == 'instrument' and local == '0':
                    target_id = inst_cash if instrument_targets == 'base' else inst_cash_alt
                elif kind == 'instrument' and local == '1':
                    target_id = inst_crypto if instrument_targets == 'base' else inst_crypto_alt
                else:
                    raise AssertionError((kind, local))
                target_version = entity_versions[(kind, local, target_id)]
                mapping['target'] = {'mode': 'existing', 'id': target_id,
                                     'version': target_version}
                targets[(kind, local)] = (target_id, target_version)
            # Ensure entity candidate rows for used targets.
            entities_page = next(p for p in pages if p['resource'] == 'entities')
            for (kind, local), (target_id, _) in targets.items():
                if not any(row['candidate']['entity_kind'] == kind
                           and row['candidate']['local_id'] == local
                           and row['candidate']['target']['id'] == target_id
                           for row in entities_page['rows']):
                    entities_page['rows'].append(entity_candidate(kind, local, target_id))
            decisions['authorities'] = []
            decisions['parents'] = []
            if kind_case in ('decision',):
                decisions['authorities'] = [{
                    'kind': case['decision'], 'evidence_reference': 'synthetic choice',
                    'left': {'form': 'incoming', 'member_id': member_in,
                             'collection': 'records', 'local_id': '0'},
                    'right': {'form': 'accepted', 'accepted_revision_id': rev_a[0]}}]
            if kind_case == 'link':
                decisions['authorities'] = [{
                    'kind': 'independent', 'evidence_reference': 'synthetic b2 choice',
                    'left': {'form': 'incoming', 'member_id': member_in,
                             'collection': 'records', 'local_id': '1'},
                    'right': {'form': 'accepted', 'accepted_revision_id': rev_a[0]}}]
            if kind_case == 'rule_b' and case.get('trigger'):
                decisions['authorities'] = [{
                    'kind': 'independent', 'evidence_reference': 'synthetic rule b choice',
                    'left': {'form': 'accepted', 'accepted_revision_id': rev_a[0]},
                    'right': {'form': 'accepted', 'accepted_revision_id': rev_b[0]}}]
            pages = store_decisions(pages, decisions)
            preview_id = str(uuid.uuid5(uuid.NAMESPACE_URL, f'diff-preview-{case["index"]}'))
            bundle = build_review_bundle(pages, preview_id=preview_id,
                                         allocate_id=sequential_allocator())
            state = bundle['review']['state']
            if state not in ('READY', 'CONFLICT'):
                raise AssertionError(('unexpected builder state', state, case))
            clean_pages = deepcopy(pages)
            for page in clean_pages:
                if page['resource'] == 'heads':
                    page['rows'] = [row for row in page['rows']
                                    if row.get('kind') not in
                                    ('accepted_stream', 'accepted_window')]
            clean = build_review_bundle(clean_pages, preview_id=preview_id,
                                        allocate_id=sequential_allocator())
            if clean['review']['state'] != 'READY' or clean['plan'] is None:
                raise AssertionError(('clean plan not READY', case, clean['review']))
            return state, clean['plan'], decisions, incoming_minimal, pages

        def seed_incoming(plan, decisions, minimal):
            statements = []
            scope = {'tenant_id': tenant, 'portfolio_id': portfolio}
            statements.append(insert('roots', {**scope, **{
                'accepted_generation': int(plan['expected_accepted_generation']),
                'mapping_generation': int(plan['expected_mapping_generation']),
                'control_generation': int(plan['expected_control_generation'])}}))
            expires = plan['expires_at']['token']
            created_at = '2026-02-02T13:00:00+00:00'
            statements.append(insert('sets', {
                **scope, 'id': plan['set_id'], 'actor_user_id': tenant,
                'creation_operation_id': '10000000-0000-4000-8000-000000000001',
                'request_digest': '1' * 64, 'incarnation': plan['incarnation'],
                'restore_epoch': int(plan['restore_epoch']),
                'realm_digest': plan['realm_digest'], 'state': 'READY',
                'revision': int(plan['expected_set_revision']),
                'created_at': created_at, 'expires_at': expires,
                'member_count': len(plan['inputs']), 'reserved_bytes': 16777216,
                'receipt_id': None, 'cleanup_state': 'not_needed'}))
            statements.append(insert('decisions', {
                **scope, 'set_id': plan['set_id'],
                'revision': int(plan['expected_set_revision']) - 1,
                'request_digest': digest(decisions),
                'canonical_bytes': encode(decisions), 'digest': digest(decisions),
                'created_at': created_at, 'purge_at': expires}))
            for ordinal, input_ in enumerate(plan['inputs']):
                pin = next(x for x in plan['pinned_sources']
                           if x['member_id'] == input_['member_id'])
                statements.append(insert('members', {
                    **scope, 'set_id': plan['set_id'], 'id': input_['member_id'],
                    'ordinal': ordinal,
                    **{k: v for k, v in pin.items() if k != 'member_id'},
                    'context_bytes': None, 'raw_digest': input_['raw_digest'],
                    'raw_bytes': 1, 'state': 'admitted', 'error_code': None,
                    'stage_digest': input_['stage_digest'], 'fence': 1,
                    'raw_deadline': None}))
                statements.append(insert('stages', {
                    **scope, 'set_id': plan['set_id'], 'member_id': input_['member_id'],
                    'digest': input_['stage_digest'], 'codec': 'minimal-evidence-v1',
                    'minimal_bytes': encode(minimal), 'created_at': created_at,
                    'purge_at': expires}))
            inserted = set()
            for mapping in plan['mappings']:
                target = mapping['target']
                if target['mode'] != 'existing':
                    continue
                kind = mapping['entity_kind']
                key = (kind, mapping['local_id'], target['id'])
                marker = (kind, target['id'], target['version'])
                if marker in inserted:
                    continue
                inserted.add(marker)
                body, version = entities[key]
                assert version == target['version']
                if kind == 'account':
                    statements.append(insert('accounts', {
                        **scope, 'id': target['id'], 'version': version,
                        'body': encode(body).decode(), 'category': body['category'],
                        'role': body['role'], 'label': body['label']}))
                elif kind == 'issuer':
                    statements.append(insert('issuers', {
                        **scope, 'id': target['id'], 'version': version,
                        'body': encode(body).decode(), 'label': body['label']}))
                else:
                    issuer = body['issuer']
                    statements.append(insert('instruments', {
                        **scope, 'id': target['id'], 'version': version,
                        'body': encode(body).decode(), 'kind': body['kind'],
                        'currency': body['currency'], 'ticker': body['ticker'],
                        'mic': body['mic'], 'symbol': body['symbol'],
                        'network': body['network'],
                        'settlement_identity': body['settlement_identity'],
                        'issuer_id': None if issuer is None else issuer['value'],
                        'issuer_version': None if issuer is None else next(
                            m['target']['version'] for m in plan['mappings']
                            if m['entity_kind'] == 'issuer'
                            and m['target']['id'] == issuer['value']),
                        'identifiers': encode(body['identifiers']).decode()}))
            statements.append(insert('previews', {
                **scope, 'id': plan['preview_id'], 'set_id': plan['set_id'],
                'set_revision': int(plan['expected_set_revision']),
                'decision_revision': int(plan['expected_set_revision']) - 1,
                'plan_bytes': encode(plan), 'plan_digest': digest(plan),
                'expected_accepted_generation': int(plan['expected_accepted_generation']),
                'expected_mapping_generation': int(plan['expected_mapping_generation']),
                'expected_control_generation': int(plan['expected_control_generation']),
                'incarnation': plan['incarnation'],
                'restore_epoch': int(plan['restore_epoch']),
                'realm_digest': plan['realm_digest'], 'expires_at': expires,
                'created_at': created_at, 'purge_at': expires,
                'review_bytes': encode({}), 'review_digest': digest({})}))
            return statements

        # Build and seed the persistent accepted rows.
        self.provision('parser2')
        admin_conn = psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False)
        self.addCleanup(admin_conn.close)
        cursor = admin_conn.cursor()
        cursor.execute('BEGIN')
        cursor.execute('SET LOCAL session_replication_role=replica')
        for stmt in (accepted_a_rows + accepted_b_rows + accepted_b1_rows
                     + accepted_c_rows + accepted_d_rows + accepted_e_old_rows
                     + accepted_e_new_rows):
            cursor.execute(stmt)
        # Fixed-seed case definitions.
        rng = random.Random(20261228)
        times = ['overlap-interval', 'overlap-point', 'disjoint-exclusive',
                 'disjoint-after', 'overlap-interval-inclusive']
        scopes = ['all', 'instrument-base', 'instrument-alt']
        cases = []
        for index in range(500):
            if index < 40:
                # Duplicate-only or duplicate beside a new activity on C1.
                seed_minimal = deepcopy(ORACLE['branch-fresh_duplicate_only-minimal.json'])
                if index % 2 == 1:
                    extra = deepcopy(seed_minimal['records'][0])
                    extra['local_id'] = '1'
                    extra['identity'].update(source_id='b-extra', revision='r1')
                    seed_minimal['records'].append(extra)
                case = {'index': index, 'type': 'duplicate', 'dimension': 'duplicate',
                        'minimal': seed_minimal, 'accepted': 'A',
                        'connection': conn1, 'account_target': account_t,
                        'instrument_targets': 'base', 'duplicate_beside_new':
                            index % 2 == 1}
            elif index < 75:
                # Link cases: duplicate B1 plus new b2 on C2; stored link present or absent.
                case = {'index': index, 'type': 'link', 'dimension': 'link',
                        'minimal': make_incoming_minimal(link_duplicate=True),
                        'accepted': 'A', 'connection': conn2,
                        'account_target': account_t, 'instrument_targets': 'base',
                        'link': bool((index - 40) % 2 == 0)}
            elif index < 115:
                # Economic claim cases.
                time_choice = rng.choice(times)
                case = {'index': index, 'type': 'claim', 'dimension': 'claim',
                        'minimal': make_incoming_minimal(
                            source_id=f'cb{index}', time_choice=time_choice,
                            scope='all', claim=claim_a),
                        'accepted': 'A',
                        'connection': rng.choice([conn1, conn2]),
                        'account_target': rng.choice([account_t, account_alt]),
                        'instrument_targets': 'base'}
            elif index < 145:
                # Voided accepted head.
                time_choice = rng.choice(times)
                scope = rng.choice(scopes)
                accepted = 'B' if scope == 'instrument-alt' else 'A'
                case = {'index': index, 'type': 'void', 'dimension': 'void',
                        'minimal': make_incoming_minimal(
                            source_id=f'vb{index}', time_choice=time_choice,
                            scope='all' if scope == 'instrument-base' else 'instruments'),
                        'accepted': 'void', 'connection': rng.choice([conn1, conn2]),
                        'account_target': account_t,
                        'instrument_targets': 'base'}
            elif index < 200:
                # Satisfying decision cases (independent or authority).
                case = {'index': index, 'type': 'decision', 'dimension': 'decision',
                        'minimal': make_incoming_minimal(
                            source_id=f'db{index}', time_choice='overlap-interval',
                            scope='all'),
                        'accepted': 'A', 'connection': conn2,
                        'account_target': account_t, 'instrument_targets': 'base',
                        'decision': ['independent', 'authority'][index % 2]}
            else:
                # Geometry, scope, boundary and time type varied.
                time_choice = rng.choice(times)
                scope = rng.choice(scopes)
                accepted = 'B' if scope == 'instrument-alt' else 'A'
                connection = rng.choice([conn1, conn2])
                account_target = rng.choice([account_t, account_alt])
                kind = rng.choice(['BUY', 'BUY', 'SELL'])
                instrument_targets = 'alt' if scope == 'instrument-alt' else 'base'
                incoming_scope = 'all' if scope in ('all', 'instrument-base') else 'instruments'
                case = {'index': index, 'type': 'new',
                        'dimension': 'geometry-scope-time',
                        'minimal': make_incoming_minimal(
                            source_id=f'nb{index}', time_choice=time_choice,
                            kind=kind, scope=incoming_scope),
                        'accepted': accepted, 'connection': connection,
                        'account_target': account_target,
                        'instrument_targets': instrument_targets}
            cases.append(case)
        # Dimension-focused fixed-seed cases: category scope, date-only and unknown
        # time, real overlapping instrument scopes, two local accounts on one target,
        # and counting rules (b), (c) and (d) isolated.
        for offset in range(16):
            conflict = offset % 2 == 0
            cases.append({
                'index': len(cases), 'type': 'category', 'dimension': 'category-scope',
                'minimal': category_transfer_minimal(
                    'CRYPTO' if conflict else 'CASH', f'cat{offset}'),
                'accepted': 'C', 'connection': conn2,
                'account_target': account_t, 'instrument_targets': 'base'})
        for offset in range(12):
            conflict = offset % 2 == 0
            time_choice = 'date-only' if offset % 4 < 2 else 'legacy-unknown'
            if conflict:
                cases.append({
                    'index': len(cases), 'type': 'time', 'dimension': 'date-only-unknown',
                    'minimal': make_incoming_minimal(
                        source_id=f'ti{offset}', time_choice=time_choice, scope='all'),
                    'accepted': 'A', 'connection': conn2,
                    'account_target': account_t, 'instrument_targets': 'base'})
            else:
                cases.append({
                    'index': len(cases), 'type': 'time', 'dimension': 'date-only-unknown',
                    'minimal': make_incoming_minimal(
                        source_id=f'ti{offset}', time_choice=time_choice,
                        scope='instruments'),
                    'accepted': 'B', 'connection': conn2,
                    'account_target': account_t, 'instrument_targets': 'alt'})
        for offset in range(16):
            conflict = offset % 2 == 0
            cases.append({
                'index': len(cases), 'type': 'instruments',
                'dimension': 'instrument-scope-overlap',
                'minimal': make_incoming_minimal(
                    source_id=f'ins{offset}', time_choice='overlap-interval',
                    scope='instruments'),
                'accepted': 'B', 'connection': conn2,
                'account_target': account_t,
                'instrument_targets': 'base' if conflict else 'alt'})
        for offset in range(12):
            conflict = offset % 2 == 0
            cases.append({
                'index': len(cases), 'type': 'two-accounts',
                'dimension': 'two-local-accounts-one-target',
                'minimal': two_account_minimal(overlap_second=conflict),
                'accepted': 'A', 'connection': conn2,
                'account_target': account_t, 'instrument_targets': 'base',
                'two_accounts': True})
        for offset in range(6):
            trigger = offset % 2 == 0
            cases.append({
                'index': len(cases), 'type': 'rule_b', 'dimension': 'rule-b',
                'minimal': duplicate_like('trade-d'), 'accepted': 'A',
                'extra_active': ['D'],
                'revision_variants': ['B', 'D'] if trigger else ['D'],
                'connection': conn4, 'account_target': account_t,
                'instrument_targets': 'base', 'trigger': trigger})
        for offset in range(6):
            trigger = offset % 2 == 0
            cases.append({
                'index': len(cases), 'type': 'rule_c', 'dimension': 'rule-c',
                'minimal': rule_c_minimal(claim=trigger), 'accepted': 'A',
                'extra_active': ['D'], 'revision_variants': ['D'],
                'connection': conn4, 'account_target': account_t,
                'instrument_targets': 'base', 'trigger': trigger})
        for offset in range(6):
            cases.append({
                'index': len(cases), 'type': 'rule_d', 'dimension': 'rule-d',
                'minimal': duplicate_like('trade-e'), 'accepted': 'void',
                'extra_active': ['E_new'],
                'revision_variants': ['E_old', 'E_new'],
                'connection': conn6, 'account_target': account_t,
                'instrument_targets': 'base', 'trigger': True})
        # READY control for rule (d): the incoming duplicate matches revision D
        # (group_d), while the active E_new head is in unrelated group_e. The
        # merged check must not count E_new through rule (d).
        cases.append({
            'index': len(cases), 'type': 'rule_d', 'dimension': 'rule-d',
            'minimal': duplicate_like('trade-d'), 'accepted': 'void',
            'extra_active': ['D', 'E_new'],
            'revision_variants': ['D', 'E_old', 'E_new'],
            'connection': conn4, 'account_target': account_t,
            'instrument_targets': 'base', 'trigger': False,
            'expected': 'READY', 'label': 'rule-d-ready-control'})
        builder_outcomes = {'READY': 0, 'CONFLICT': 0}
        db_outcomes = {'READY': 0, 'CONFLICT': 0}
        dimension_counts = {}
        mismatches = []
        synthetic_results = {}
        group_for = {'A': group_a, 'B': group_b, 'C': group_c, 'D': group_d,
                     'E_new': group_e}
        controls = []
        for case in cases:
            state, plan, decisions, incoming_minimal, pages = build_case(case)
            if case.get('expected') is not None and state != case['expected']:
                raise AssertionError(('builder expected outcome mismatch', case['index'],
                                      case.get('label'), case['expected'], state))
            builder_outcomes[state] += 1
            dimension = case.get('dimension', case['type'])
            dimension_counts.setdefault(dimension, {'READY': 0, 'CONFLICT': 0})
            dimension_counts[dimension][state] += 1
            synthetic_results[case['index']] = (state, dimension)
            accepted_variant = case['accepted']
            active_names = ([] if accepted_variant == 'void' else [accepted_variant])
            active_names.extend(case.get('extra_active', ()))
            groups = [group_for[name] for name in active_names]
            if case['type'] == 'link':
                groups.append(group_b1)
            cursor.execute('SAVEPOINT diff_case')
            try:
                cursor.execute('UPDATE wl_ingestion.activity_heads SET active=false')
                for group in groups:
                    cursor.execute(
                        'UPDATE wl_ingestion.activity_heads SET active=true WHERE economic_group_id=%s',
                        (group,))
                if case['type'] == 'claim' or (
                        case['type'] == 'rule_c' and case.get('trigger')):
                    for revision_id, alternative, source_connection in (
                            (rev_b[0], 'other-b', conn3),
                            (rev_b1[0], 'other-b1', conn2),
                            (rev_c[0], 'other-c', conn5)):
                        key = source_revision_key(
                            minimal_a, 'records', '0', tenant_id=tenant,
                            portfolio_id=portfolio,
                            connection_id=source_connection)
                        key['source']['source_id'] = alternative
                        cursor.execute(
                            'UPDATE wl_ingestion.lineage SET source_claim_bytes=' +
                            literal(encode(key)) +
                            ' WHERE source_revision_id=' + literal(revision_id))
                if case['type'] == 'link' and case['link']:
                    cursor.execute(insert('authority_links', {
                        'tenant_id': tenant, 'portfolio_id': portfolio,
                        'id': '91000000-0000-4000-8000-000000000001',
                        'revision': 1,
                        'left_revision_id': rev_a[0],
                        'right_revision_id': rev_b1[0],
                        'decision_kind': 'independent',
                        'evidence_reference': 'synthetic stored link',
                        'evidence_digest': '1' * 64, 'plan_id': plan_a_id}))
                for stmt in seed_incoming(plan, decisions, incoming_minimal):
                    cursor.execute(stmt)
                try:
                    cursor.execute(
                        "SELECT wl_ingestion._references_v1(%s,%s,%s)",
                        (plan['tenant_id'], plan['portfolio_id'], plan['preview_id']))
                    code = None
                except Exception as error:
                    code = getattr(error, 'sqlstate', None)
                    primary = None
                    diag = getattr(error, 'diag', None)
                    if diag is not None:
                        primary = getattr(diag, 'message_primary', None)
                    if code != '22023' or primary != 'import_conflict':
                        actual_label = f'ERROR:{code}:{primary}'
                    else:
                        actual_label = 'CONFLICT'
                else:
                    actual_label = 'READY'
                if actual_label == 'READY':
                    db_outcomes['READY'] += 1
                else:
                    db_outcomes['CONFLICT'] += 1
                if case.get('expected') is not None and actual_label != case['expected']:
                    raise AssertionError(('database expected outcome mismatch', case['index'],
                                          case.get('label'), case['expected'], actual_label))
                synthetic_results[case['index']] = (state, dimension, actual_label)
                if state != actual_label:
                    mismatches.append((case['index'], state, actual_label,
                                       case.get('type')))
                if case.get('label'):
                    controls.append({
                        'label': case['label'], 'index': case['index'],
                        'order': case['index'] + 1, 'of': len(cases),
                        'expected': case['expected'], 'builder': state,
                        'db': actual_label})
            finally:
                cursor.execute('ROLLBACK TO SAVEPOINT diff_case')
                cursor.execute('RELEASE SAVEPOINT diff_case')
        admin_conn.rollback()
        self.assertEqual(mismatches, [], mismatches[:20])
        self.assertGreater(builder_outcomes['READY'], 0)
        self.assertGreater(builder_outcomes['CONFLICT'], 0)
        self.assertGreaterEqual(len(cases), 500)
        self.assertEqual(sum(builder_outcomes.values()), len(cases))
        for dimension_name, counts in dimension_counts.items():
            self.assertGreater(counts['READY'] + counts['CONFLICT'], 0, dimension_name)
        print(f'IMP-007X DIFFERENTIAL cases={len(cases)} '
              f'builder={builder_outcomes} db={db_outcomes} mismatches=0 '
              f'dimensions={json.dumps(dimension_counts, sort_keys=True)}', flush=True)
        print(f"IMP-007X DIFFERENTIAL rule-d CONFLICT={dimension_counts['rule-d']['CONFLICT']} "
              f"READY={dimension_counts['rule-d']['READY']}", flush=True)
        for control in controls:
            print(f"IMP-007X DIFFERENTIAL {control['label']} index={control['index']} "
                  f"printed_order={control['order']}of{control['of']} "
                  f"expected={control['expected']} builder={control['builder']} "
                  f"db={control['db']}", flush=True)
        # Representative subset through the real read_plan_basis_v1 path.
        raw = ORACLE['trade.csv'].encode()
        discovery = ORACLE['parser2.json']

        def real_accept(minimal):
            _, review, plan, response, decisions = self.accept_set(
                minimal=minimal, raw=raw, discovery=discovery)
            self.assertEqual('READY', review['state'], review)
            self.assertEqual(200, response.status_code, response.text)
            return self.existing_targets(decisions)

        # Date-only unknown time and two local accounts on one target.
        self.provision('parser2')
        existing_real = real_accept(deepcopy(ORACLE['minimal-parser2.json']))
        c2 = self.new_connection('Synthetic real basis c2')
        incoming_date = make_incoming_minimal(source_id='real-date',
                                              time_choice='date-only')
        _, review_date, plan_date, _, _, pages_date = self.run_set_capture(
            minimal=incoming_date, raw=raw, discovery=discovery,
            connection=c2, existing=existing_real)
        self.assertEqual('CONFLICT', review_date['state'], review_date)
        self.assertIsNone(plan_date)
        supplied_date = [row for _, page in pages_date for row in page['rows']
                         if row['kind'] in ('accepted_stream', 'accepted_window')]
        self.assertEqual(len([r for r in supplied_date
                              if r['kind'] == 'accepted_stream']), 1)
        self.assertEqual(len([r for r in supplied_date
                              if r['kind'] == 'accepted_window']), 1)
        c3 = self.new_connection('Synthetic real basis c3')
        two_existing = dict(existing_real)
        two_existing[('account', '1')] = deepcopy(existing_real[('account', '0')])
        _, review_two, plan_two, _, _, pages_two = self.run_set_capture(
            minimal=two_account_minimal(overlap_second=True), raw=raw,
            discovery=discovery, connection=c3, existing=two_existing)
        self.assertEqual('CONFLICT', review_two['state'], review_two)
        self.assertIsNone(plan_two)
        streams_two = [r for _, page in pages_two for r in page['rows']
                       if r['kind'] == 'accepted_stream']
        windows_two = [r for _, page in pages_two for r in page['rows']
                       if r['kind'] == 'accepted_window']
        self.assertEqual((len(streams_two), len(windows_two)), (1, 1))
        # Category scope match and mismatch through the real basis.
        self.provision('parser2')
        existing_cat = real_accept(category_transfer_minimal('CRYPTO', 'real-cat-a'))
        c2 = self.new_connection('Synthetic real category c2')
        _, review_cat_hit, plan_cat_hit, _, _, pages_cat_hit = self.run_set_capture(
            minimal=category_transfer_minimal('CRYPTO', 'real-cat-b'),
            raw=raw, discovery=discovery, connection=c2, existing=existing_cat)
        self.assertEqual('CONFLICT', review_cat_hit['state'], review_cat_hit)
        self.assertIsNone(plan_cat_hit)
        cat_windows = [r for _, page in pages_cat_hit for r in page['rows']
                       if r['kind'] == 'accepted_window']
        self.assertEqual(len(cat_windows), 1)
        self.assertEqual(cat_windows[0]['instrument_scope']['tag'], 'category')
        self.assertEqual(cat_windows[0]['instrument_scope']['category'], 'CRYPTO')
        c3 = self.new_connection('Synthetic real category c3')
        _, review_cat_miss, plan_cat_miss, _, _, _ = self.run_set_capture(
            minimal=category_transfer_minimal('CASH', 'real-cat-c'),
            raw=raw, discovery=discovery, connection=c3, existing=existing_cat)
        self.assertEqual('READY', review_cat_miss['state'], review_cat_miss)
        self.assertIsNotNone(plan_cat_miss)
        # Real instrument-scope windows through the real basis.
        self.provision('parser2')
        instruments_accepted = deepcopy(ORACLE['minimal-parser2.json'])
        instruments_accepted['coverage'][0]['instrument_scope'] = {
            'tag': 'instruments', 'category': None, 'asset_local_ids': ['0', '1']}
        existing_inst = real_accept(instruments_accepted)
        c2 = self.new_connection('Synthetic real instruments c2')
        _, review_inst, plan_inst, _, _, pages_inst = self.run_set_capture(
            minimal=make_incoming_minimal(source_id='real-inst',
                                          time_choice='overlap-interval',
                                          scope='instruments'),
            raw=raw, discovery=discovery, connection=c2, existing=existing_inst)
        self.assertEqual('CONFLICT', review_inst['state'], review_inst)
        self.assertIsNone(plan_inst)
        inst_windows = [r for _, page in pages_inst for r in page['rows']
                        if r['kind'] == 'accepted_window']
        self.assertEqual(len(inst_windows), 1)
        self.assertEqual(inst_windows[0]['instrument_scope']['tag'], 'instruments')
        self.assertEqual(len(inst_windows[0]['instrument_scope']['instrument_ids']), 2)
        # Real read_plan_basis_v1 verification for every duplicate synthetic case.
        duplicate_real = {}
        for parity in (False, True):
            self.provision('parser2')
            base_row = self.trade_row('trade-x', '2026-01-20T12:00:00+00:00')
            _, _, base_decisions, _ = self._accept_repeated([base_row], time_window=window())
            existing_real = self.existing_targets(base_decisions)
            dup_rows = [base_row] + ([self.trade_row('b-extra', '2026-01-21T12:00:00+00:00')]
                                     if parity else [])
            min_dup, raw_dup, disc_dup = self._trade_fixture(dup_rows)
            min_dup = self.minimal_window(
                min_dup, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
                [row['completed_at'] for row in dup_rows])
            min_dup['coverage'][0]['scope_id'] = 'orders-real-duplicate'
            set_r, _, review_r, plan_r, resp_r, captured_r = self._capture_import(
                [(self.connection['id'], min_dup, raw_dup, disc_dup)],
                existing=existing_real, accept=True)
            self.assertEqual('READY', review_r['state'], review_r)
            self.assertIsNotNone(plan_r)
            self.assertIsNotNone(resp_r)
            self.assertFalse([row for row in self._page_rows(captured_r)
                              if row.get('kind') in ('accepted_stream', 'accepted_window')])
            duplicate_real[parity] = (review_r['state'], 'READY')
        for index in range(40):
            case = cases[index]
            parity = bool(case['duplicate_beside_new'])
            self.assertEqual(synthetic_results[index][0], duplicate_real[parity][0], index)
            self.assertEqual(synthetic_results[index][2], duplicate_real[parity][1], index)
            print(f'IMP-007X DIFFERENTIAL real-basis duplicate index={index} parity={parity} '
                  f'builder={duplicate_real[parity][0]} db={duplicate_real[parity][1]}', flush=True)
        rule_cases = sorted(index for index, value in synthetic_results.items()
                            if len(value) > 1 and value[1] in ('rule-b', 'rule-c', 'rule-d'))
        print('IMP-007X DIFFERENTIAL synthetic rule-b/c/d cases not directly constructible: '
              f'{rule_cases}; each rule is covered through real read_plan_basis_v1 by the '
              'literal AC-IMP-007X-12 tests', flush=True)
        print('IMP-007X REAL BASIS SUBSET date-only, two-accounts, category, '
              'instruments=passed', flush=True)

    def _accept_repeated(self, rows, *, connection=None, existing=None, time_window,
                         scope_id='orders', parents=(), authorities=()):
        minimal, raw, discovery = self._trade_fixture(rows)
        minimal = self.minimal_window(minimal, time_window,
                                      [row['completed_at'] for row in rows])
        minimal['coverage'][0]['scope_id'] = scope_id
        _, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery, connection=connection,
            existing=existing, authorities=authorities, parents=parents)
        self.assertEqual('READY', review['state'], review)
        self.assertEqual(200, response.status_code, response.text)
        revision = next(f['accepted_revision_id'] for f in plan['facts']
                        if f['collection'] == 'records')
        return review, plan, decisions, revision

    def _account(self, existing):
        return existing[('account', '0')]['id']

    def test_ac_imp_007x_12_repeated_imports_b1_b2(self):
        """AC-IMP-007X-12 rows 1-2: authority names a1 for repeated b1 and b2."""
        # Row 1/2: b1 and b2 accepted in February; repeated wider with one or two choices.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
        _, _, a_decisions, a1_rev = self._accept_repeated(
            [a1], time_window=window())
        existing = self.existing_targets(a_decisions)
        c2 = self.new_connection('Synthetic repeated b1 b2')
        b1 = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        b2 = self.trade_row('trade-b2', '2026-02-11T12:00:00+00:00')
        feb = window('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00')
        _, _, b_decisions, _ = self._accept_repeated(
            [b1, b2], connection=c2, existing=existing, time_window=feb)
        existing2 = self.existing_targets(b_decisions)
        wide = window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00')
        b_min, b_raw, b_disc = self._trade_fixture([b1, b2])
        b_min = self.minimal_window(b_min, wide, [b1['completed_at'], b2['completed_at']])
        b_min['coverage'][0]['scope_id'] = 'orders-wide'
        set1, _, review1, plan1, resp1, captured1 = self._capture_import(
            [(c2, b_min, b_raw, b_disc)], existing=existing2,
            authorities=[(0, 'independent', 'records', '0', a1_rev)], forged_ready=True)
        self.assertEqual('CONFLICT', review1['state'], review1)
        self.assertIsNone(plan1)
        self.assertIsNone(resp1)
        heads1 = self._page_rows(captured1)
        self.assertEqual(
            [r['revision_id'] for r in heads1 if r.get('kind') == 'accepted_stream'],
            [a1_rev])
        facts1 = self._review_rows(review1, 'fact')
        self.assertEqual(
            [(r['local_id'], r['action'], r['required_decision'])
             for r in facts1 if r['collection'] == 'records'],
            [('0', 'duplicate', None), ('1', 'conflict', 'authority')])
        competing1, = self._review_rows(review1, 'competing_streams')
        self.assertEqual(competing1['pair_count'], '1')
        pair1, = competing1['pairs']
        self.assertEqual(
            (pair1['local_id'], pair1['accepted_revision_id'], pair1['connection_id'],
             pair1['account_id']),
            ('1', a1_rev, self.connection['id'], self._account(existing2)))
        # Row 2: choices for both duplicates give READY and confirm.
        _, _, review2, plan2, resp2, captured2 = self._capture_import(
            [(c2, b_min, b_raw, b_disc)], existing=existing2,
            authorities=[(0, 'independent', 'records', '0', a1_rev),
                         (0, 'independent', 'records', '1', a1_rev)],
            accept=True)
        self.assertEqual('READY', review2['state'], review2)
        self.assertIsNotNone(plan2)
        self.assertIsNotNone(resp2)
        self.assertFalse(self._review_rows(review2, 'competing_streams'))
        heads2 = self._page_rows(captured2)
        self.assertEqual(
            [r['revision_id'] for r in heads2 if r.get('kind') == 'accepted_stream'],
            [a1_rev])


    def test_ac_imp_007x_12_repeated_imports_claim(self):
        """AC-IMP-007X-12 row 3: economic reference names a1."""
        # Row 3: repeated b1 whose stored row has an economic reference to a1.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
        _, _, a_decisions, a1_rev = self._accept_repeated(
            [a1], time_window=window())
        existing = self.existing_targets(a_decisions)
        c2 = self.new_connection('Synthetic repeated claim')
        b1 = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        feb = window('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00')
        wide = window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00')
        claim_a1 = self._claim('crypto_transactions', 'trade-a1', '', 'r1', account='crypto')
        min_claim, raw_claim, disc_claim = self._trade_fixture([b1])
        min_claim = self.minimal_window(min_claim, feb, [b1['completed_at']])
        min_claim['records'][0]['economic_references'] = [deepcopy(claim_a1)]
        _, review_c, plan_c, resp_c, decisions_c = self.accept_set(
            minimal=min_claim, raw=raw_claim, discovery=disc_claim,
            connection=c2, existing=existing)
        self.assertEqual('READY', review_c['state'], review_c)
        self.assertEqual(200, resp_c.status_code, resp_c.text)
        existing2 = self.existing_targets(decisions_c)
        min_wide, raw_wide, disc_wide = self._trade_fixture([b1])
        min_wide = self.minimal_window(min_wide, wide, [b1['completed_at']])
        min_wide['coverage'][0]['scope_id'] = 'orders-wide'
        min_wide['records'][0]['economic_references'] = [deepcopy(claim_a1)]
        set3, _, review3, plan3, resp3, captured3 = self._capture_import(
            [(c2, min_wide, raw_wide, disc_wide)], existing=existing2,
            forged_ready=True)
        self.assertEqual('CONFLICT', review3['state'], review3)
        self.assertIsNone(plan3)
        self.assertIsNone(resp3)
        heads3 = self._page_rows(captured3)
        self.assertEqual(
            [r['revision_id'] for r in heads3 if r.get('kind') == 'accepted_stream'],
            [a1_rev])
        competing3, = self._review_rows(review3, 'competing_streams')
        self.assertEqual(competing3['pair_count'], '1')
        self.assertEqual(competing3['pairs'][0]['accepted_revision_id'], a1_rev)


    def test_ac_imp_007x_12_repeated_imports_two_members(self):
        """AC-IMP-007X-12 row 4: two members name both heads by economic group."""
        # Row 4: two members, d1 accepted Jan-Feb and d2 March; repeated windows do not overlap.
        self.provision('parser2')
        d1 = self.trade_row('trade-d1', '2026-01-10T12:00:00+00:00')
        d2 = self.trade_row('trade-d2', '2026-03-10T12:00:00+00:00')
        _, _, d1_decisions, d1_rev = self._accept_repeated(
            [d1], time_window=window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'))
        existing = self.existing_targets(d1_decisions)
        c2 = self.new_connection('Synthetic repeated two members')
        _, _, d2_decisions, d2_rev = self._accept_repeated(
            [d2], connection=c2, existing=existing,
            time_window=window('2026-03-01T00:00:00+00:00', '2026-04-01T00:00:00+00:00'))
        existing = self.existing_targets(d2_decisions)
        d1_min, d1_raw, d1_disc = self._trade_fixture([d1])
        d1_min = self.minimal_window(
            d1_min, window(), [d1['completed_at']])
        d1_min['coverage'][0]['scope_id'] = 'orders-d1'
        d2_min, d2_raw, d2_disc = self._trade_fixture([d2])
        d2_min = self.minimal_window(
            d2_min, window('2026-02-01T00:00:00+00:00', '2026-04-01T00:00:00+00:00'),
            [d2['completed_at']])
        d2_min['coverage'][0]['scope_id'] = 'orders-d2'
        set4, _, review4, plan4, resp4, captured4 = self._capture_import(
            [(self.connection['id'], d1_min, d1_raw, d1_disc),
             (c2, d2_min, d2_raw, d2_disc)], existing=existing, forged_ready=True)
        self.assertEqual('CONFLICT', review4['state'], review4)
        self.assertIsNone(plan4)
        self.assertIsNone(resp4)
        heads4 = self._page_rows(captured4)
        self.assertEqual(
            {r['revision_id'] for r in heads4 if r.get('kind') == 'accepted_stream'},
            {d1_rev, d2_rev})
        competing4, = self._review_rows(review4, 'competing_streams')
        self.assertEqual(competing4['pair_count'], '1')
        pair4, = competing4['pairs']
        self.assertEqual(
            (pair4['member_id'], pair4['local_id'], pair4['accepted_revision_id']),
            (set4['members'][1]['id'], '0', d1_rev))
        facts4 = self._review_rows(review4, 'fact')
        self.assertEqual(
            {(r['member_id'], r['local_id']): r['required_decision']
             for r in facts4 if r['collection'] == 'records'},
            {(set4['members'][0]['id'], '0'): None,
             (set4['members'][1]['id'], '0'): 'authority'})


    def test_ac_imp_007x_12_repeated_imports_corrected(self):
        """AC-IMP-007X-12 row 5: corrected r2 and b1 heads; no r1 stream."""
        # Row 5: a1 corrected to r2; repeat r1 on C1 and b1 with a wider window on C2.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
        min_r1, raw_r1, disc_r1 = self._trade_fixture([a1])
        min_r1 = self.minimal_window(min_r1, window(), [a1['completed_at']])
        min_r1['coverage'][0]['scope_id'] = 'orders'
        _, review_a, plan_a, resp_a, decisions_a = self.accept_set(
            minimal=min_r1, raw=raw_r1, discovery=disc_r1)
        self.assertEqual('READY', review_a['state'], review_a)
        self.assertEqual(200, resp_a.status_code, resp_a.text)
        r1_rev = next(f['accepted_revision_id'] for f in plan_a['facts']
                      if f['collection'] == 'records')
        existing = self.existing_targets(decisions_a)
        r2 = dict(a1, revision='r2', change='correction', reason='synthetic correction',
                  payout_btc='0.01100000',
                  parent=self._claim('crypto_transactions', 'trade-a1', '', 'r1', account='crypto'))
        min_r2, raw_r2, disc_r2 = self._trade_fixture([r2])
        min_r2 = self.minimal_window(
            min_r2, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [r2['completed_at']])
        min_r2['coverage'][0]['scope_id'] = 'orders-corr'
        _, review_a2, plan_a2, resp_a2, _ = self.accept_set(
            minimal=min_r2, raw=raw_r2, discovery=disc_r2, existing=existing,
            parents=[('records', '0', r1_rev, 'explicit correction')])
        self.assertEqual('READY', review_a2['state'], review_a2)
        self.assertEqual(200, resp_a2.status_code, resp_a2.text)
        r2_rev = next(f['accepted_revision_id'] for f in plan_a2['facts']
                      if f['collection'] == 'records')
        c2 = self.new_connection('Synthetic corrected stream')
        b1 = self.trade_row('trade-b1', '2026-03-10T12:00:00+00:00')
        _, _, b_decisions, b1_rev = self._accept_repeated(
            [b1], connection=c2, existing=existing,
            time_window=window('2026-03-01T00:00:00+00:00', '2026-04-01T00:00:00+00:00'))
        existing = self.existing_targets(b_decisions)
        a1_min, a1_raw, a1_disc = self._trade_fixture([a1])
        a1_min = self.minimal_window(a1_min, window(), [a1['completed_at']])
        a1_min['coverage'][0]['scope_id'] = 'orders-repeat-r1'
        b1_min, b1_raw, b1_disc = self._trade_fixture([b1])
        b1_min = self.minimal_window(
            b1_min, window('2026-02-01T00:00:00+00:00', '2026-04-01T00:00:00+00:00'),
            [b1['completed_at']])
        b1_min['coverage'][0]['scope_id'] = 'orders-wide-b1'
        set5, _, review5, plan5, resp5, captured5 = self._capture_import(
            [(self.connection['id'], a1_min, a1_raw, a1_disc),
             (c2, b1_min, b1_raw, b1_disc)], existing=existing, forged_ready=True)
        self.assertEqual('CONFLICT', review5['state'], review5)
        self.assertIsNone(plan5)
        self.assertIsNone(resp5)
        heads5 = self._page_rows(captured5)
        self.assertEqual(
            {r['revision_id'] for r in heads5 if r.get('kind') == 'accepted_stream'},
            {r2_rev, b1_rev})
        self.assertNotIn(r1_rev, {r['revision_id'] for r in heads5
                                  if r.get('kind') == 'accepted_stream'})
        competing5, = self._review_rows(review5, 'competing_streams')
        self.assertEqual(competing5['pair_count'], '1')
        pair5, = competing5['pairs']
        self.assertEqual((pair5['member_id'], pair5['local_id'],
                          pair5['accepted_revision_id']),
                         (set5['members'][1]['id'], '0', r2_rev))

    def test_ac_imp_007x_12_repeated_imports_rules(self):
        """AC-IMP-007X-12: historical, mixed new, other account and different material."""
        # Row 6: repeated activity whose stored accepted_change is historical; no named head.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
        _, _, a_decisions, a1_rev = self._accept_repeated([a1], time_window=window())
        existing = self.existing_targets(a_decisions)
        c2 = self.new_connection('Synthetic repeated historical')
        b1 = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        feb = window('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00')
        _, _, b_decisions, b1_rev = self._accept_repeated(
            [b1], connection=c2, existing=existing, time_window=feb)
        existing = self.existing_targets(b_decisions)
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute('SET LOCAL session_replication_role=replica')
            conn.execute("UPDATE wl_ingestion.source_revisions SET accepted_change='historical' "
                         "WHERE id=%s", (b1_rev,))
            conn.execute("UPDATE wl_ingestion.activity_heads SET active=false WHERE revision_id=%s",
                         (b1_rev,))
            conn.execute('COMMIT')
        min_hist, raw_hist, disc_hist = self._trade_fixture([b1])
        min_hist = self.minimal_window(
            min_hist, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [b1['completed_at']])
        min_hist['coverage'][0]['scope_id'] = 'orders-wide'
        _, _, review6, plan6, resp6, captured6 = self._capture_import(
            [(c2, min_hist, raw_hist, disc_hist)], existing=existing, accept=True)
        self.assertEqual('READY', review6['state'], review6)
        self.assertIsNotNone(plan6)
        self.assertIsNotNone(resp6)
        self.assertEqual(
            [r for r in self._page_rows(captured6)
             if r.get('kind') in ('accepted_stream', 'accepted_window')], [])

        # Row 7: repeated b1 and a new b2 of the same account and kind.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
        _, _, a_decisions, a1_rev = self._accept_repeated([a1], time_window=window())
        existing = self.existing_targets(a_decisions)
        c2 = self.new_connection('Synthetic repeated plus new')
        b1 = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        _, _, b_decisions, _ = self._accept_repeated(
            [b1], connection=c2, existing=existing, time_window=feb)
        existing = self.existing_targets(b_decisions)
        b2 = self.trade_row('trade-b2', '2026-01-15T12:00:00+00:00')
        min7, raw7, disc7 = self._trade_fixture([b1, b2])
        min7 = self.minimal_window(
            min7, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [b1['completed_at'], b2['completed_at']])
        min7['coverage'][0]['scope_id'] = 'orders-wide'
        _, _, review7, plan7, resp7, captured7 = self._capture_import(
            [(c2, min7, raw7, disc7)], existing=existing, forged_ready=True)
        self.assertEqual('CONFLICT', review7['state'], review7)
        self.assertIsNone(plan7)
        self.assertIsNone(resp7)
        heads7 = self._page_rows(captured7)
        self.assertEqual(
            [r['revision_id'] for r in heads7 if r.get('kind') == 'accepted_stream'],
            [a1_rev])
        facts7 = self._review_rows(review7, 'fact')
        self.assertEqual(
            [(r['local_id'], r['required_decision'])
             for r in facts7 if r['collection'] == 'records'],
            [('0', 'authority'), ('1', 'authority')])
        competing7, = self._review_rows(review7, 'competing_streams')
        self.assertEqual(competing7['pair_count'], '2')
        self.assertEqual([p['local_id'] for p in competing7['pairs']], ['0', '1'])

        # Row 8: repeated b1 and a new activity of another account.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
        _, _, a_decisions, _ = self._accept_repeated([a1], time_window=window())
        existing = self.existing_targets(a_decisions)
        c2 = self.new_connection('Synthetic repeated other account')
        b1 = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        _, _, b_decisions, _ = self._accept_repeated(
            [b1], connection=c2, existing=existing, time_window=feb)
        existing = self.existing_targets(b_decisions)
        b2 = self.trade_row('trade-b2', '2026-01-15T12:00:00+00:00')
        min8, raw8, disc8 = self._trade_fixture([b1, b2])
        min8 = self.minimal_window(
            min8, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [b1['completed_at'], b2['completed_at']])
        min8['coverage'][0]['scope_id'] = 'orders-wide'
        min8['records'][1]['source_account_local_id'] = '1'
        second_cov = deepcopy(min8['coverage'][0])
        second_cov.update(local_id='1', account_local_id='1', scope_id='orders-wide-other')
        min8['coverage'].append(second_cov)
        _, _, review8, plan8, resp8, captured8 = self._capture_import(
            [(c2, min8, raw8, disc8)], existing=existing, accept=True)
        self.assertEqual('READY', review8['state'], review8)
        self.assertIsNotNone(plan8)
        self.assertIsNotNone(resp8)
        account_t = self._account(existing)
        self.assertFalse([r for r in self._page_rows(captured8)
                          if r.get('kind') == 'accepted_stream' and r['account_id'] == account_t])

        # Row 9: known source key and revision with different material beside repeated b1.
        self.provision('parser2')
        a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
        _, _, a_decisions, _ = self._accept_repeated([a1], time_window=window())
        existing = self.existing_targets(a_decisions)
        c2 = self.new_connection('Synthetic known different material')
        b1 = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
        b2 = self.trade_row('trade-b2', '2026-02-11T12:00:00+00:00')
        _, _, b_decisions, _ = self._accept_repeated(
            [b1, b2], connection=c2, existing=existing, time_window=feb)
        existing = self.existing_targets(b_decisions)
        b2_changed = dict(b2, payin_cad='701.00', payout_btc='0.01000000')
        min9, raw9, disc9 = self._trade_fixture([b1, b2_changed])
        min9 = self.minimal_window(
            min9, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
            [b1['completed_at'], b2_changed['completed_at']])
        min9['coverage'][0]['scope_id'] = 'orders-known-diff'
        _, _, review9, plan9, resp9, captured9 = self._capture_import(
            [(c2, min9, raw9, disc9)], existing=existing)
        self.assertEqual('CONFLICT', review9['state'], review9)
        self.assertIsNone(plan9)
        self.assertIsNone(resp9)
        facts9 = self._review_rows(review9, 'fact')
        self.assertEqual(
            [(r['local_id'], r['action'], r['required_decision'])
             for r in facts9 if r['collection'] == 'records'],
            [('0', 'duplicate', None), ('1', 'conflict', 'identity')])
        self.assertEqual(
            [r for r in self._page_rows(captured9)
             if r.get('kind') in ('accepted_stream', 'accepted_window')], [])

    def test_ac_imp_007x_07_named_head_guard(self):
        """AC-IMP-007X-07: broken named heads raise internal_error in known-activity sets."""
        import psycopg
        for label in ('booking', 'account_target', 'lineage'):
            with self.subTest(missing=label):
                self.provision('parser2')
                a1 = self.trade_row('trade-a1', '2026-01-10T12:00:00+00:00')
                _, _, a_decisions, a1_rev = self._accept_repeated([a1], time_window=window())
                existing = self.existing_targets(a_decisions)
                c2 = self.new_connection('Synthetic named guard')
                b1 = self.trade_row('trade-b1', '2026-02-10T12:00:00+00:00')
                feb = window('2026-02-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00')
                _, _, b_decisions, _ = self._accept_repeated(
                    [b1], connection=c2, existing=existing, time_window=feb)
                existing = self.existing_targets(b_decisions)
                min10, raw10, disc10 = self._trade_fixture([b1])
                min10 = self.minimal_window(
                    min10, window('2026-01-01T00:00:00+00:00', '2026-03-01T00:00:00+00:00'),
                    [b1['completed_at']])
                min10['coverage'][0]['scope_id'] = 'orders-repeat'
                set_result = self.create_set(members=self.new_set_body(c2))
                self.stage_member(set_result, set_result['members'][0], min10, raw10, disc10)
                worker = self.worker()
                with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                    self.assertEqual('prepared', worker._prepare_once())
                _, initial, _ = self.preview(set_result['id'])
                self.assertEqual('NEEDS_MAPPING', initial['state'], initial)
                self.decide_modes(
                    set_result['id'], initial, existing=existing,
                    authorities=[self.authority('independent', set_result['members'][0]['id'],
                                                '0', a1_rev)])
                with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
                    conn.execute('BEGIN')
                    conn.execute('SET LOCAL session_replication_role=replica')
                    if label == 'booking':
                        conn.execute('DELETE FROM wl_ingestion.revision_bookings '
                                     'WHERE revision_id=%s', (a1_rev,))
                    elif label == 'account_target':
                        conn.execute('UPDATE wl_ingestion.revision_bookings '
                                     "SET account_target_bytes=NULL WHERE revision_id=%s",
                                     (a1_rev,))
                    else:
                        conn.execute("DELETE FROM wl_ingestion.lineage "
                                     "WHERE source_revision_id=%s AND collection='records'",
                                     (a1_rev,))
                    conn.execute('COMMIT')
                with self.owner_db.engine.begin() as conn:
                    before = execute(conn, 'SELECT count(*) FROM wl_ingestion.previews '
                                           'WHERE set_id=:id', id=set_result['id']).scalar_one()
                with self.assertLogs('kurafolio.ingestion.worker', level='WARNING') as logs:
                    self.assertEqual('refused', self.worker()._prepare_once())
                self.assertTrue(any('code=internal_error' in line and
                                    'function=read_plan_basis_v1' in line for line in logs.output),
                                logs.output)
                with self.owner_db.engine.begin() as conn:
                    after = execute(conn, 'SELECT count(*) FROM wl_ingestion.previews '
                                          'WHERE set_id=:id', id=set_result['id']).scalar_one()
                    plans = execute(conn, 'SELECT count(*) FROM wl_ingestion.previews '
                                          'WHERE set_id=:id AND plan_bytes IS NOT NULL',
                                    id=set_result['id']).scalar_one()
                self.assertEqual((after, plans), (before, 0))

    def test_ac_imp_007x_09_upgrade_faults_and_second_run(self):
        """AC-IMP-007X-09: 0010->0011 rollback faults, unchanged tables, idempotent second run."""
        import psycopg
        from psycopg import sql
        from psycopg.conninfo import make_conninfo
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence import ingestion_migration, scale_migration, streams_migration, streams_schema
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database
        from kurafolio.persistence.source_migration import migrate_sources
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.invite_status_migration import migrate_invite_status
        from kurafolio.persistence.preferences_migration import migrate_preferences
        from kurafolio.persistence.closure_migration import migrate_account_closures
        from kurafolio.persistence.validator_migration import migrate_bounded_validators
        from kurafolio.persistence.market_migration import migrate_market

        dbname = 'wl_stream_upgrade_' + uuid.uuid4().hex[:10]
        with psycopg.connect(**self.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE DATABASE {} OWNER {}').format(
                sql.Identifier(dbname), sql.Identifier(self.roles['migration'])))
        def drop():
            with psycopg.connect(**self.admin, autocommit=True) as conn:
                conn.execute(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(dbname)))
        self.addCleanup(drop)
        config = PostgresConfig(make_conninfo(
            host=self.admin['host'], port=self.admin['port'], dbname=dbname,
            user=self.roles['migration'], password=self.passwords['migration'], sslmode='disable'), pool_size=1)
        owner = Database(config, schema_mode='sources')
        self.addCleanup(owner.close)
        catalog = CatalogSnapshot(1, '0', (), (), ())
        roles = (self.roles['runtime'], self.roles['gateway'], self.roles['worker'], self.roles['market'])
        migrate_sources(owner, roles[0], roles[1], self.key_digest, catalog)
        tenant, portfolio = str(uuid.uuid4()), str(uuid.uuid4())
        from pwdlib import PasswordHash
        encoded_password = PasswordHash.recommended().hash('Synthetic import password 123')
        with owner.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=tenant, p=portfolio)
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)', t=tenant, p=portfolio)
            execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                credential_incarnation,credential_epoch,created_at)
                SELECT :t,:p,'SyntheticAdmin','syntheticadmin',:h,incarnation,restore_epoch,clock_timestamp()
                FROM wl_pg.instance_state WHERE id=1""", t=tenant, p=portfolio, h=encoded_password)
            execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,admin_user_id=:t WHERE id=1',
                    t=tenant)
        migrate_ingestion(owner, roles[0], roles[1], roles[2], self.key_digest, catalog)
        migrate_invite_status(owner, roles[0], roles[1], roles[2], self.key_digest, catalog)
        migrate_preferences(owner, roles[0], roles[1], roles[2], self.key_digest, catalog)
        migrate_account_closures(owner, roles[0], roles[1], roles[2], self.key_digest, catalog)
        migrate_bounded_validators(owner, roles[0], roles[1], roles[2], self.key_digest, catalog)
        migrate_market(owner, roles[0], roles[1], roles[2], roles[3], self.key_digest, catalog)
        scale_migration.migrate_import_scale(owner, roles[0], roles[1], roles[2], roles[3], self.key_digest, catalog)
        arguments = (owner, roles[0], roles[1], roles[2], roles[3], self.key_digest, catalog)
        def snapshot():
            with owner.engine.begin() as conn:
                return {name: tuple(execute(conn, f"""
                    SELECT count(*), pg_catalog.md5(pg_catalog.string_agg(t::text, ',' ORDER BY t::text))
                    FROM {name} t
                """).one()) for name in (
                    'wl_ingestion.source_revisions', 'wl_ingestion.activity_heads',
                    'wl_ingestion.snapshot_heads', 'wl_ingestion.accepted_plans',
                    'wl_ingestion.mappings', 'wl_ingestion.authority_links',
                    'wl_ingestion.revision_bookings', 'wl_ingestion.head_effects')}
        before = snapshot()
        points = [name for name, _ in streams_schema.phases(roles[0], roles[3], self.roles['migration'])]
        points.append('before_commit')
        for point in points:
            with self.subTest(fault=point):
                def fault(name, expected=point):
                    if name == expected:
                        raise RuntimeError('synthetic streams fault')
                with self.assertRaisesRegex(RuntimeError, 'synthetic streams fault'):
                    streams_migration.migrate_competing_streams(*arguments, fault=fault)
                with owner.engine.begin() as conn:
                    self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one(),
                                     '0010_import_scale')
                    scale_migration.verify_inventory(conn, runtime_role=roles[0], gateway_role=roles[1],
                                                     worker_role=roles[2], market_role=roles[3])
                self.assertEqual(snapshot(), before)
        result = streams_migration.migrate_competing_streams(*arguments)
        self.assertEqual(result, {
            'schema_revision': '0011_competing_streams', 'functions': 71,
            'refused_stages': 0, 'refused_accepted_inputs': 0, 'stale_plans': 0,
            'expired_plans': 0, 'validated_plans': 0, 'ready': False,
        })
        self.assertEqual(snapshot(), before)
        with owner.engine.begin() as conn:
            self.assertEqual(ingestion_migration._structure_digest(conn, roles[0]),
                             scale_migration.EXPECTED_STRUCTURE_SHA256_0010)
            streams_migration.verify_inventory(conn, runtime_role=roles[0], gateway_role=roles[1],
                                               worker_role=roles[2], market_role=roles[3])
        self.assertEqual(streams_migration.migrate_competing_streams(*arguments), result)
        self.assertEqual(snapshot(), before)

    def _large_pair_setup(self, accepted_count, incoming_count):
        self.provision('parser2')
        accepted_rows = [self.trade_row(f'trade-a{i}',
                          f'2026-01-{i % 28 + 1:02d}T12:00:00+00:00') for i in range(accepted_count)]
        minimal1, raw1, discovery1 = self._trade_fixture(accepted_rows)
        events = [r['completed_at'] for r in accepted_rows]
        minimal1 = self.minimal_window(minimal1, window('2025-01-01T00:00:00+00:00',
                                                       '2027-01-01T00:00:00+00:00'), events)
        set1, review1, plan1, response1, decisions1 = self.accept_set(
            minimal=minimal1, raw=raw1, discovery=discovery1)
        self.assertEqual(200, response1.status_code, response1.text)
        existing = self.existing_targets(decisions1)
        accepted = [f['accepted_revision_id'] for f in plan1['facts'] if f['collection'] == 'records']
        outgoing_rows = [self.trade_row(f'trade-b{i}',
                          f'2026-02-{i % 28 + 1:02d}T12:00:00+00:00') for i in range(incoming_count)]
        raw = ('id,created_at,completed_at,payin_cad,payout_btc,unused\n' + ''.join(
            f"{r['id']},{r['created_at']},{r['completed_at']},{r['payin_cad']},{r['payout_btc']},synthetic\n"
            for r in outgoing_rows)).encode()
        from test_imp007g_pg import _instant_dict as instant
        minimal2, _, discovery2 = self._trade_fixture(outgoing_rows)
        minimal2 = self.minimal_window(minimal2, window('2025-01-01T00:00:00+00:00',
                                                       '2027-01-01T00:00:00+00:00'),
                                       [r['completed_at'] for r in outgoing_rows])
        discovery = self._trade_parser2(outgoing_rows, raw)
        connection2 = self.new_connection('Synthetic many c2')
        set2, review2, plan2, response2, decisions2 = self.accept_set(
            minimal=minimal2, raw=raw, discovery=discovery, connection=connection2,
            existing=existing)
        self.assertEqual('CONFLICT', review2['state'], review2)
        return set2, review2, existing, accepted, outgoing_rows

    def _authority_decisions(self, review, existing, pairs, member_id):
        decisions = self.proposed_decisions(review, existing=existing)
        decisions['authorities'] = [{
            'kind': 'independent', 'evidence_reference': 'Synthetic explicit competing stream choice',
            'left': {'form': 'incoming', 'member_id': pair['member_id'],
                     'collection': 'records', 'local_id': pair['local_id']},
            'right': {'form': 'accepted', 'accepted_revision_id': pair['accepted_revision_id']}}
            for pair in pairs]
        return decisions

    def test_ac_imp_007x_11_128_pairs_request_and_confirm(self):
        """AC-IMP-007X-11: 8 accepted x 16 incoming pairs confirm in one decisions request."""
        set2, review, existing, accepted, rows = self._large_pair_setup(8, 16)
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '128')
        self.assertEqual(len(competing['pairs']), 128)
        decisions = self._authority_decisions(review, existing, competing['pairs'],
                                              set2['members'][0]['id'])
        self.assertGreater(len(encode(decisions)), 16384)
        response = self.client.put(f"/api/v2/import-sets/{set2['id']}/decisions",
                                   json={'set_id': set2['id'], 'decisions': decisions},
                                   headers=self.headers)
        self.assertEqual(202, response.status_code, response.text)
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, ready, ready_plan = self.preview(set2['id'])
        self.assertEqual('READY', ready['state'], ready)
        self.assertFalse(any(r['type'] == 'competing_streams' for r in ready['content']['rows']))
        response = self.accept(ready, ready_plan)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, """SELECT count(*) FROM wl_ingestion.activity_heads
                WHERE active""").scalar_one(), 24)
            self.assertEqual(execute(conn, """SELECT count(*) FROM wl_ingestion.authority_links
                WHERE decision_kind='independent'""").scalar_one(), 128)

    def test_ac_imp_007x_11_129_pairs_partial(self):
        """AC-IMP-007X-11: 129 pairs show the remaining pair and never accept 129 entries."""
        set2, review, existing, accepted, rows = self._large_pair_setup(3, 43)
        competing, = [r for r in review['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(competing['pair_count'], '129')
        self.assertEqual(len(competing['pairs']), 128)
        all_pairs = sorted([
            {'member_id': review['content']['rows'][0]['member_id'], 'local_id': str(i),
             'accepted_revision_id': rev, 'connection_id': None, 'account_id': None}
            for i in range(43) for rev in accepted],
            key=lambda p: (p['member_id'], int(p['local_id']), p['accepted_revision_id']))
        omitted = all_pairs[128]
        listed = [{k: p[k] for k in ('member_id', 'local_id', 'accepted_revision_id')}
                  for p in competing['pairs']]
        self.assertEqual(listed, [{k: p[k] for k in ('member_id', 'local_id', 'accepted_revision_id')}
                                  for p in all_pairs[:128]])
        # 129 entries exceed the closed decisions limit: refused, no decision stored.
        too_many = self._authority_decisions(review, existing, all_pairs, set2['members'][0]['id'])
        with self.owner_db.engine.begin() as conn:
            before_rev = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                                 id=set2['id']).scalar_one()
        response = self.client.put(f"/api/v2/import-sets/{set2['id']}/decisions",
                                   json={'set_id': set2['id'], 'decisions': too_many},
                                   headers=self.headers)
        self.assertEqual(422, response.status_code, response.text)
        self.assertEqual(response.json()['error']['code'], 'import_invalid')
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                                     id=set2['id']).scalar_one(), before_rev)
        response = self.client.put(f"/api/v2/import-sets/{set2['id']}/decisions",
                                   json={'set_id': set2['id'], 'decisions': self._authority_decisions(
                                       review, existing, competing['pairs'], set2['members'][0]['id'])},
                                   headers=self.headers)
        self.assertEqual(202, response.status_code, response.text)
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', self.worker()._prepare_once())
        _, remaining, remaining_plan = self.preview(set2['id'])
        self.assertEqual('CONFLICT', remaining['state'], remaining)
        self.assertIsNone(remaining_plan)
        row, = [r for r in remaining['content']['rows'] if r['type'] == 'competing_streams']
        self.assertEqual(row['pair_count'], '1')
        self.assertEqual(len(row['pairs']), 1)
        self.assertEqual((row['pairs'][0]['member_id'], row['pairs'][0]['local_id'],
                          row['pairs'][0]['accepted_revision_id']),
                         (omitted['member_id'], omitted['local_id'], omitted['accepted_revision_id']))
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(execute(conn, """SELECT count(*) FROM wl_ingestion.activity_heads
                WHERE active""").scalar_one(), 3)
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_ingestion.authority_links').scalar_one(), 0)


# Hide inherited IMP-007G tests; this module runs only the IMP-007X cases.
for _name in dir(impg.Imp007gBookingPostgresTests):
    if _name.startswith('test_') and _name not in OWN_TESTS:
        setattr(CompetingStreamsPostgresTests, _name, None)


if __name__ == '__main__':
    unittest.main()
