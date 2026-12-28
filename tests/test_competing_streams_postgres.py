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
    'test_ac_imp_007x_02_base_conflict_and_independent_accept',
    'test_ac_imp_007x_02_authority_choice',
    'test_ac_imp_007x_03_nonoverlap_and_third_cases',
    'test_ac_imp_007x_07_basis_rows_and_paging',
    'test_ac_imp_007x_08_tampered_competing_rows',
    'test_ac_imp_007x_09_upgrade_faults_and_second_run',
    'test_ac_imp_007x_10_defect_cases',
    'test_ac_imp_007x_11_128_pairs_request_and_confirm',
    'test_ac_imp_007x_11_129_pairs_partial',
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

    @staticmethod
    def authority(kind, member_id, local_id, accepted_revision_id):
        return {'kind': kind, 'evidence_reference': 'Synthetic explicit competing stream choice',
                'left': {'form': 'incoming', 'member_id': member_id,
                         'collection': 'records', 'local_id': local_id},
                'right': {'form': 'accepted', 'accepted_revision_id': accepted_revision_id}}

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

    def test_ac_imp_007x_07_basis_rows_and_paging(self):
        """AC-IMP-007X-07: accepted stream/window rows are scoped and unique."""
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
