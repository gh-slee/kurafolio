"""Opt-in APP-011E acceptance on disposable synthetic PostgreSQL (KURAFOLIO_INGESTION_TEST=1).

Covers the 0006 revision itself: the two gateway functions, isolation, the inventory, the operator
command, and backup and restore. The HTTP routes are tested by
test_web_v2_api.PreferencesIngestionHttpTests. A skipped test is not acceptance.
"""
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import threading
import unittest
import uuid

import test_invite_status_postgres as base

ROOT = Path(__file__).resolve().parents[1]
OPT_IN = base.OPT_IN
HASH, new_token, digest = base.HASH, base.new_token, base.digest
DEFAULTS = {'locale': 'en-CA', 'time_zone': 'UTC', 'reporting_currency': 'CAD', 'revision': 0}
ROW = 'SELECT user_id::text,locale,time_zone,reporting_currency,revision,updated_at FROM wl_identity.user_preferences ORDER BY user_id'


class Rollback(Exception):
    pass


@unittest.skipUnless(OPT_IN, 'Opt-in isolated ingestion PostgreSQL acceptance')
class PreferencesPostgresTests(base.InviteStatusPostgresTests):
    """Reuse the 0005 fixture builders; the inherited 0005 cases run in their own module."""

    @classmethod
    def setUpClass(cls):
        super().setUpClass()
        cls.public = 'synthetic_prefs_public'
        import psycopg
        from psycopg import sql
        with psycopg.connect(**cls.admin, autocommit=True) as conn:
            conn.execute(sql.SQL('CREATE ROLE {} NOLOGIN').format(sql.Identifier(cls.public)))

    def target(self, *, upto='0006', seed=True):
        if upto != '0006':
            return super().target(upto=upto, seed=seed)
        from kurafolio.persistence.preferences_migration import migrate_preferences
        name, database, catalog = super().target(upto='0005', seed=seed)
        migrate_preferences(database, *self.roles, self.key, catalog)
        return name, database, catalog

    def login(self, database, gateway, username):
        """Open an authenticated session for an existing user; return its digest and version."""
        from kurafolio.persistence.context import execute
        with database.engine.begin() as conn:
            user = execute(conn, 'SELECT id::text,credential_version FROM wl_identity.users WHERE username_key=:u',
                           u=username.lower()).one()
        nonce, session = new_token(), new_token()
        gateway.call('issue_anonymous_v1', digest(nonce))
        gateway.call('login_commit_v1', user[0], user[1], digest(nonce), digest(session))
        return digest(session), user[1], user[0]

    def register(self, operator, gateway, username):
        token, nonce = new_token(), new_token()
        operator.call('issue_invite_v1', digest(token))
        gateway.call('issue_anonymous_v1', digest(nonce))
        gateway.call('register_commit_v1', digest(token), username, HASH, digest(nonce))

    def world(self):
        """A 0006 target with users A (the seeded operator) and B, each signed in."""
        name, database, catalog = self.target()
        operator, gateway = self.store(name, self.operator), self.store(name, self.gateway_options)
        self.register(operator, gateway, 'Second.User')
        a = self.login(database, gateway, 'SyntheticOperator')
        b = self.login(database, gateway, 'Second.User')
        return name, database, catalog, operator, gateway, a, b

    def rows(self, database):
        from kurafolio.persistence.context import execute
        with database.engine.begin() as conn:
            return [tuple(row) for row in execute(conn, ROW).all()]

    def code(self, gateway, *arguments, name='write_preferences_v1'):
        from kurafolio.persistence.identity import IdentityError
        with self.assertRaises(IdentityError) as caught:
            gateway.call(name, *arguments)
        return caught.exception.code

    def save(self, gateway, session, expected, locale='zh-TW', zone='Asia/Taipei', currency='TWD'):
        digest_, version, _ = session
        return gateway.write_preferences(digest_, version, expected, locale, zone, currency)

    def test_ac_01_a_new_user_reads_the_defaults_and_nothing_is_written(self):
        """AC-APP-011E-01: defaults, revision 0, and the table stays empty."""
        _, database, _, _, gateway, a, _ = self.world()
        self.assertEqual(gateway.read_preferences(a[0], a[1]), DEFAULTS)
        self.assertEqual(self.rows(database), [])

    def test_ac_02_each_write_raises_the_revision_by_one(self):
        """AC-APP-011E-02: revisions 1, 2 and 3, also for unchanged values; the read shows the last."""
        _, database, _, _, gateway, a, _ = self.world()
        self.assertEqual(self.save(gateway, a, 0), {'locale': 'zh-TW', 'time_zone': 'Asia/Taipei',
                                                    'reporting_currency': 'TWD', 'revision': 1})
        values = ('zh-CN', 'America/Toronto', 'USD')
        self.assertEqual(self.save(gateway, a, 1, *values)['revision'], 2)
        self.assertEqual(self.save(gateway, a, 2, *values)['revision'], 3)
        self.assertEqual(gateway.read_preferences(a[0], a[1]), {'locale': 'zh-CN', 'time_zone': 'America/Toronto',
                                                                'reporting_currency': 'USD', 'revision': 3})
        self.assertEqual(len(self.rows(database)), 1)

    def test_ac_03_a_stale_revision_changes_nothing(self):
        """AC-APP-011E-03: revision_conflict for a low expected value and for 0 once a row exists."""
        _, database, _, _, gateway, a, _ = self.world()
        for expected in range(3):
            self.save(gateway, a, expected)
        before = self.rows(database)
        self.assertEqual(self.code(gateway, a[0], a[1], 2, 'en-CA', 'UTC', 'CAD'), 'revision_conflict')
        self.assertEqual(self.code(gateway, a[0], a[1], 0, 'en-CA', 'UTC', 'CAD'), 'revision_conflict')
        self.assertEqual(self.code(gateway, a[0], a[1], 4, 'en-CA', 'UTC', 'CAD'), 'revision_conflict')
        self.assertEqual(self.rows(database), before)

    def test_ac_03_bad_values_are_refused_in_sql_and_nothing_changes(self):
        """AC-APP-011E-03: format checks in SQL answer instance_not_ready."""
        _, database, _, _, gateway, a, _ = self.world()
        self.save(gateway, a, 0)
        before = self.rows(database)
        good = ['en-CA', 'UTC', 'CAD']
        cases = [(1, 'en_CA', 'UTC', 'CAD'), (1, 'en-CA', 'a b', 'CAD'), (1, 'en-CA', 'UTC', 'cad'),
                 (-1, *good), (1, None, 'UTC', 'CAD'), (1, 'en-CA', None, 'CAD'), (1, 'en-CA', 'UTC', None),
                 (None, *good), (1, 'en-CA', 'A' * 65, 'CAD'), (1, 'en-CA', '../x', 'CAD')]
        for expected, locale, zone, currency in cases:
            self.assertEqual(self.code(gateway, a[0], a[1], expected, locale, zone, currency), 'instance_not_ready',
                             (expected, locale, zone, currency))
        self.assertEqual(self.rows(database), before)

    def test_ac_03_the_largest_revision_cannot_advance(self):
        """AC-APP-011E-03: the revision stays within the integer a browser reads exactly."""
        from kurafolio.persistence.context import execute
        _, database, _, _, gateway, a, _ = self.world()
        self.save(gateway, a, 0)
        with database.engine.begin() as conn:
            execute(conn, 'UPDATE wl_identity.user_preferences SET revision=9007199254740991')
        before = self.rows(database)
        self.assertEqual(self.code(gateway, a[0], a[1], 9007199254740991, 'en-CA', 'UTC', 'CAD'), 'instance_not_ready')
        self.assertEqual(self.rows(database), before)

    def test_ac_03_two_first_writes_give_one_row_and_one_conflict(self):
        """AC-APP-011E-03: no key violation, no driver error."""
        from kurafolio.persistence.identity import IdentityError
        name, database, _, _, _, a, _ = self.world()
        stores = [self.store(name, self.gateway_options) for _ in range(2)]
        results = []
        barrier = threading.Barrier(2)

        def write(store, zone):
            barrier.wait()
            try:
                results.append(('ok', store.write_preferences(a[0], a[1], 0, 'en-CA', zone, 'CAD')['revision']))
            except IdentityError as error:
                results.append(('error', error.code))
        threads = [threading.Thread(target=write, args=(stores[i], ('UTC', 'Asia/Taipei')[i])) for i in range(2)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(results), [('error', 'revision_conflict'), ('ok', 1)])
        self.assertEqual(len(self.rows(database)), 1)

    def test_ac_04_users_never_see_or_change_each_other(self):
        """AC-APP-011E-04: B's saved row is byte-identical after A reads and writes."""
        _, database, _, _, gateway, a, b = self.world()
        self.save(gateway, b, 0)
        row_b = [row for row in self.rows(database) if row[0] == b[2]]
        self.assertEqual(gateway.read_preferences(a[0], a[1]), DEFAULTS)
        self.assertEqual(self.save(gateway, a, 0, 'zh-CN', 'UTC', 'JPY')['revision'], 1)
        self.assertEqual(gateway.read_preferences(a[0], a[1])['reporting_currency'], 'JPY')
        self.assertEqual(gateway.read_preferences(b[0], b[1])['reporting_currency'], 'TWD')
        self.assertEqual([row for row in self.rows(database) if row[0] == b[2]], row_b)
        self.assertEqual(len(self.rows(database)), 2)

    def test_ac_04_a_mismatched_or_ended_session_is_refused(self):
        """AC-APP-011E-04: A's digest with B's version, a logged-out digest and an anonymous digest."""
        _, database, _, _, gateway, a, b = self.world()
        self.save(gateway, b, 0)
        before = self.rows(database)
        self.assertEqual(self.code(gateway, a[0], a[1] + 1, name='read_preferences_v1'), 'credentials_changed')
        self.assertEqual(self.code(gateway, a[0], a[1] + 1, 1, 'en-CA', 'UTC', 'CAD'), 'credentials_changed')
        gateway.call('logout_session_v1', a[0])
        self.assertIn(self.code(gateway, a[0], a[1], name='read_preferences_v1'),
                      {'session_changed', 'authentication_required'})
        self.assertIn(self.code(gateway, a[0], a[1], 0, 'en-CA', 'UTC', 'CAD'),
                      {'session_changed', 'authentication_required'})
        anonymous = new_token()
        gateway.call('issue_anonymous_v1', digest(anonymous))
        for name, arguments in (('read_preferences_v1', ()), ('write_preferences_v1', (0, 'en-CA', 'UTC', 'CAD'))):
            self.assertIn(self.code(gateway, digest(anonymous), b[1], *arguments, name=name),
                          {'session_changed', 'authentication_required'})
            self.assertIn(self.code(gateway, digest(new_token()), b[1], *arguments, name=name),
                          {'session_changed', 'authentication_required'})
        self.assertEqual(self.rows(database), before)

    def test_ac_04_no_role_can_touch_the_table_and_only_the_gateway_executes(self):
        """AC-APP-011E-04: SQLSTATE 42501 for every raw statement; EXECUTE for the gateway alone."""
        import psycopg
        from psycopg import errors, sql
        name, database, _, _, gateway, a, _ = self.world()
        self.save(gateway, a, 0)
        table = 'wl_identity.user_preferences'
        statements = ('SELECT * FROM ' + table, 'INSERT INTO ' + table + ' SELECT * FROM ' + table,
                      'UPDATE ' + table + ' SET revision=revision', 'DELETE FROM ' + table)
        admin = dict(self.admin, dbname=name)
        for role in (self.gateway, self.runtime, self.worker, self.public):
            with psycopg.connect(**admin, autocommit=True) as conn:
                conn.execute(sql.SQL('SET ROLE {}').format(sql.Identifier(role)))
                for statement in statements:
                    with self.assertRaises(errors.InsufficientPrivilege, msg=(role, statement)) as caught:
                        conn.execute(statement)
                    self.assertEqual(caught.exception.sqlstate, '42501')
        with psycopg.connect(**admin, autocommit=True) as conn:
            for role, expected in ((self.gateway, True), (self.runtime, False), (self.worker, False), (self.public, False)):
                for name in ('read_preferences_v1(text,bigint)', 'write_preferences_v1(text,bigint,bigint,text,text,text)'):
                    got = conn.execute('SELECT has_function_privilege(%s,%s,%s)',
                                       (role, 'wl_identity.' + name, 'EXECUTE')).fetchone()[0]
                    self.assertEqual(got, expected, (role, name))
        with database.engine.begin() as owner:
            from kurafolio.persistence.context import execute
            types = dict(execute(owner, """SELECT proname,pg_catalog.oidvectortypes(proargtypes) FROM pg_proc
                WHERE proname IN ('read_preferences_v1','write_preferences_v1')""").all())
        self.assertEqual(types, {'read_preferences_v1': 'text, bigint',
                                 'write_preferences_v1': 'text, bigint, bigint, text, text, text'})

    def test_ac_04_a_database_at_the_old_revision_answers_instance_not_ready(self):
        """AC-APP-011E-04: the new functions and a re-guarded one check 0006."""
        from kurafolio.persistence.context import execute
        _, database, _, _, _, a, _ = self.world()
        queries = ("SELECT wl_identity.read_preferences_v1('%s',%d)" % (a[0], a[1]),
                   "SELECT wl_identity.write_preferences_v1('%s',%d,0,'en-CA','UTC','CAD')" % (a[0], a[1]),
                   "SELECT wl_identity.login_target_v1('synthetic')", "SELECT wl_identity.invite_status_v1('%s')" % ('0' * 64))
        with self.assertRaises(Rollback):
            with database.engine.begin() as conn:
                execute(conn, "UPDATE wl_pg.alembic_version SET version_num='0005_invite_status'")
                for query in queries:
                    self.assertEqual(execute(conn, query).scalar_one(), {'ok': False, 'code': 'instance_not_ready'}, query)
                raise Rollback()
        self.assertEqual(self.rows(database), [])

    def test_ac_04_a_password_change_ends_old_sessions_and_keeps_the_values(self):
        """AC-APP-011E-04: the saved values survive; the old session is refused."""
        _, database, _, _, gateway, a, _ = self.world()
        self.save(gateway, a, 0)
        gateway.call('change_password_v1', a[2], a[1], a[0], HASH)
        self.assertIn(self.code(gateway, a[0], a[1], name='read_preferences_v1'),
                      {'session_changed', 'authentication_required', 'credentials_changed'})
        fresh = self.login(database, gateway, 'SyntheticOperator')
        self.assertEqual(gateway.read_preferences(fresh[0], fresh[1])['reporting_currency'], 'TWD')

    def test_ac_06_the_revision_adds_exactly_one_table(self):
        """AC-APP-011E-06: the structure snapshot differs only by user_preferences."""
        from kurafolio.persistence import ingestion_migration
        from kurafolio.persistence.preferences_migration import migrate_preferences
        name, database, catalog = super().target(upto='0005')
        with database.engine.begin() as conn:
            before = ingestion_migration._structure_snapshot(conn, self.runtime)
        migrate_preferences(database, *self.roles, self.key, catalog)
        with database.engine.begin() as conn:
            after = ingestion_migration._structure_snapshot(conn, self.runtime)
        added = {}
        for key in before:
            old, new = {json.dumps(row) for row in before[key]}, {json.dumps(row) for row in after[key]}
            self.assertEqual(old - new, set(), key)
            added[key] = sorted(json.loads(row) for row in new - old)
        self.assertEqual([row[1] for row in added['relations']], ['user_preferences', 'user_preferences_pkey'])
        self.assertEqual([row[3] for row in added['columns']],
                         ['user_id', 'locale', 'time_zone', 'reporting_currency', 'revision', 'updated_at'])
        named = [row[2] for row in added['constraints'] if row[3] != 'n']
        self.assertEqual(sorted(named), sorted(['user_preferences_pkey', 'user_preferences_user_fkey',
                         'user_preferences_locale_format', 'user_preferences_zone_format',
                         'user_preferences_currency_format', 'user_preferences_revision_range',
                         'user_preferences_updated_finite']))
        self.assertEqual(len([row for row in added['constraints'] if row[3] == 'n']), 6)
        self.assertEqual(len(added['indexes']), 1)
        self.assertEqual([row[1] for row in added['types']], ['_user_preferences', 'user_preferences'])
        self.assertEqual((added['policies'], added['triggers']), ([], []))

    def broken(self, database, statement, **roles):
        """The operator inventory refuses the catalog after one deliberate change."""
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.preferences_migration import verify_inventory
        with self.assertRaises(Rollback):
            with database.engine.begin() as conn:
                execute(conn, statement)
                with self.assertRaises(PersistenceError) as caught:
                    verify_inventory(conn, runtime_role=self.runtime, gateway_role=self.gateway, worker_role=self.worker)
                self.assertEqual(caught.exception.code, 'migration_target_invalid', statement)
                raise Rollback()

    def test_ac_06_the_inventory_accepts_a_fresh_target_and_refuses_changes(self):
        """AC-APP-011E-06: 71 functions; a table grant, a PUBLIC grant or another body is refused."""
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.preferences_migration import verify_inventory
        _, database, _ = self.target()
        with database.engine.begin() as conn:
            self.assertEqual(verify_inventory(conn, runtime_role=self.runtime, gateway_role=self.gateway,
                                              worker_role=self.worker),
                             {'schema_revision': '0006_user_preferences', 'functions': 71})
            body = execute(conn, "SELECT prosrc FROM pg_proc WHERE proname='write_preferences_v1'").scalar_one()
        self.broken(database, 'GRANT SELECT ON wl_identity.user_preferences TO ' + self.gateway)
        self.broken(database, 'GRANT EXECUTE ON FUNCTION wl_identity.read_preferences_v1(text,bigint) TO PUBLIC')
        self.broken(database, 'GRANT EXECUTE ON FUNCTION wl_identity.write_preferences_v1(text,bigint,bigint,text,text,text) TO '
                    + self.runtime)
        replaced = body.replace('revision_conflict', 'revision_conflikt')
        self.broken(database, "CREATE OR REPLACE FUNCTION wl_identity.write_preferences_v1(p_digest pg_catalog.text, "
                    "p_version pg_catalog.int8, p_expected pg_catalog.int8, p_locale pg_catalog.text, p_zone pg_catalog.text, "
                    "p_currency pg_catalog.text) RETURNS pg_catalog.jsonb LANGUAGE plpgsql SECURITY DEFINER "
                    "SET search_path=pg_catalog,pg_temp AS $x$" + replaced + "$x$")
        self.broken(database, 'ALTER TABLE wl_identity.user_preferences ADD COLUMN extra integer')

    def test_ac_06_the_runtime_login_gets_the_same_inventory(self):
        """AC-APP-011E-06: verify_runtime_inventory matches the operator's; operators' check needs CREATE."""
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.preferences_migration import verify_inventory, verify_runtime_inventory
        name, database, _ = self.target()
        roles = dict(runtime_role=self.runtime, gateway_role=self.gateway, worker_role=self.worker)
        with database.engine.begin() as conn:
            expected = verify_inventory(conn, **roles)
        runtime = Database(self.config(name, self.runtime_options), schema_mode='ingestion')
        self.addCleanup(runtime.close)
        with runtime.engine.begin() as conn:
            self.assertEqual(verify_runtime_inventory(conn, **roles), expected)
        with runtime.engine.connect() as conn:
            with self.assertRaises(PersistenceError) as caught:
                verify_inventory(conn, **roles)
            self.assertEqual(caught.exception.code, 'migration_role_required')
        with database.engine.begin() as conn:
            execute(conn, 'GRANT SELECT ON wl_identity.user_preferences TO ' + self.gateway)
        try:
            with runtime.engine.connect() as conn:
                with self.assertRaises(PersistenceError) as caught:
                    verify_runtime_inventory(conn, **roles)
                self.assertEqual(caught.exception.code, 'migration_target_invalid')
        finally:
            with database.engine.begin() as conn:
                execute(conn, 'REVOKE SELECT ON wl_identity.user_preferences FROM ' + self.gateway)
        with runtime.engine.connect() as conn:
            self.assertEqual(verify_runtime_inventory(conn, **roles), expected)

    def test_ac_06_earlier_revisions_are_refused_and_a_second_run_only_verifies(self):
        """AC-APP-011E-06: 0002 to 0004 answer schema_unsupported; a fault leaves 0005; the 0005 migrator stops."""
        from kurafolio.data_sources.contract_v1 import CatalogSnapshot
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.invite_status_migration import migrate_invite_status, verify_inventory
        from kurafolio.persistence.preferences_migration import migrate_preferences
        catalog = CatalogSnapshot(1, '0', (), (), ())
        legacy = Database(self.config(self.fixture['database']), schema_mode='identity')
        self.addCleanup(legacy.close)
        _, sources, _ = super().target(upto='0003')
        _, ingestion, _ = super().target(upto='0004')
        for database, revision in ((legacy, '0002_identity'), (sources, '0003_source_lifecycle'),
                                   (ingestion, '0004_ingestion')):
            with self.assertRaisesRegex(PersistenceError, 'schema_unsupported'):
                migrate_preferences(database, *self.roles, self.key, catalog)
            with database.engine.begin() as conn:
                self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalars().all(), [revision])
        _, database, _ = super().target(upto='0005')

        def fault(phase):
            if phase == 'after_grants':
                raise RuntimeError('synthetic rollback')
        with self.assertRaisesRegex(RuntimeError, 'synthetic rollback'):
            migrate_preferences(database, *self.roles, self.key, catalog, fault=fault)
        with database.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalars().all(),
                             ['0005_invite_status'])
            self.assertIsNone(execute(conn, "SELECT to_regclass('wl_identity.user_preferences')").scalar_one())
            verify_inventory(conn, runtime_role=self.runtime, gateway_role=self.gateway, worker_role=self.worker)
        expected = {'schema_revision': '0006_user_preferences', 'functions': 71, 'ready': False}
        self.assertEqual(migrate_preferences(database, *self.roles, self.key, catalog), expected)
        self.assertEqual(migrate_preferences(database, *self.roles, self.key, catalog), expected)
        with self.assertRaisesRegex(PersistenceError, 'schema_unsupported'):
            migrate_invite_status(database, *self.roles, self.key, catalog)

    def test_ac_06_the_operator_command_prints_the_result(self):
        """AC-APP-011E-06: python -m kurafolio.web_v2 operator migrate-preferences."""
        from kurafolio.data_sources.contract_v1 import canonical, primitive
        name, _, catalog = super().target(upto='0005')
        files = self.path / ('cli-' + name)
        files.mkdir(mode=0o700)
        secret = files / 'operator.conninfo'
        secret.write_text(self.config(name).conninfo)
        secret.chmod(0o600)
        catalog_file = files / 'catalog.json'
        catalog_file.write_bytes(canonical(primitive(catalog)))
        catalog_file.chmod(0o600)
        result = subprocess.run(
            [sys.executable, '-m', 'kurafolio.web_v2', 'operator', 'migrate-preferences', '--secret-file', str(secret),
             '--key-file', str(self.path / 'identity.key'), '--source-catalog-file', str(catalog_file),
             '--runtime-role', self.runtime, '--identity-role', self.gateway, '--worker-role', self.worker],
            cwd=ROOT, env={**os.environ, 'PYTHONPATH': str(ROOT / 'src')}, check=True, capture_output=True, timeout=60)
        self.assertEqual(json.loads(result.stdout),
                         {'schema_revision': '0006_user_preferences', 'functions': 71, 'ready': False})

    def test_ac_02_a_0006_backup_keeps_preferences_and_revokes_sessions(self):
        """AC-APP-011E-02: manifest revision 0006 with 71 functions; rows and revisions are restored as they were."""
        from kurafolio.persistence.context import execute
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        from unittest.mock import patch
        # The backup fixture seeds history for one user, so only the seeded operator exists.
        name, source, _ = self.target()
        gateway = self.store(name, self.gateway_options)
        a = self.login(source, gateway, 'SyntheticOperator')
        self.save(gateway, a, 0)
        self.save(gateway, a, 1, 'zh-CN', 'UTC', 'JPY')
        saved = self.rows(source)
        self.seed_for_backup(source)
        backup = self.path / ('backup-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        backup = backup.resolve()
        roles = dict(runtime_role=self.runtime, gateway_role=self.gateway, worker_role=self.worker)
        with patch.dict(os.environ, {'PATH': str(self.pg_tools()) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.config(name), backup, roles)['manifest_sha256']
            manifest = json.loads((backup / 'manifest.json').read_text())
            self.assertEqual((manifest['revision'], manifest['functions']), ('0006_user_preferences', '71'))
            target = self.database(restore=True)
            result = restore_ingestion(self.config(target), backup, receipt, roles)
        self.assertEqual(result, {'schema_revision': '0006_user_preferences', 'ready': False, 'quarantined': True})
        restored = self.owner(target)
        self.assertEqual(self.rows(restored), saved)
        with restored.engine.begin() as conn:
            self.assertEqual(execute(conn, 'SELECT count(*) FROM wl_identity.sessions WHERE NOT revoked').scalar_one(), 0)

    def test_ac_06_a_0004_and_a_0005_backup_still_restore(self):
        """AC-APP-011E-06: earlier manifests keep their revision and function count."""
        self.round_trip('0004', '0004_ingestion', 68)
        self.round_trip('0005', '0005_invite_status', 69)


# The inherited 0005 cases belong to test_invite_status_postgres; do not run them twice.
for _name in [n for n in dir(PreferencesPostgresTests) if n.startswith('test_')
              and n not in PreferencesPostgresTests.__dict__]:
    setattr(PreferencesPostgresTests, _name, None)


if __name__ == '__main__':
    unittest.main()
