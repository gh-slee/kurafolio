"""Database-free APP-011I contracts: the 0005 renderer, restore profiles, store and CLI wiring."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
PG_EXTRAS = all(importlib.util.find_spec(name) is not None for name in ('psycopg', 'sqlalchemy'))
OLD, NEW = "'0004_ingestion'", "'0005_invite_status'"

RENDER = """
import hashlib, json, sys
sys.path.insert(0, 'src')
def digests():
    from kurafolio.persistence import identity_schema, ingestion_migration, source_schema
    texts = (identity_schema.ddl(), source_schema.ddl(), ingestion_migration.function_ddl(),
             ingestion_migration.inherited_guard_replacements())
    return [hashlib.sha256(text.encode()).hexdigest() for text in texts]
before = digests()
assert 'kurafolio.persistence.invite_status_schema' not in sys.modules
from kurafolio.persistence import invite_status_schema
invite_status_schema.ddl()
print(json.dumps([before, digests()]))
"""


class InviteStatusSchemaTests(unittest.TestCase):
    def test_ac_02_frozen_providers_are_byte_identical(self):
        """AC-APP-011I-02: the new module never changes an earlier revision's text."""
        result = subprocess.run([sys.executable, '-c', RENDER], cwd=ROOT, capture_output=True, text=True,
                                env={'PYTHONPATH': str(ROOT / 'src')}, check=True)
        before, after = json.loads(result.stdout)
        self.assertEqual(before, after)

    def test_ac_04_guard_replacements_change_only_the_literal(self):
        """AC-APP-011I-04: 28 functions advance from 0004_ingestion to 0005_invite_status."""
        from kurafolio.persistence import ingestion_migration, ingestion_schema, invite_status_schema as schema
        text = schema.guard_replacements()
        self.assertEqual((text.count(NEW), text.count(OLD)), (28, 0))
        self.assertEqual(len(schema.predecessor_definitions()), 28)
        predecessor = "\n".join((
            ingestion_migration.inherited_guard_replacements(),
            ingestion_schema.user_guard_ddl().replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1),
            ingestion_schema.worker_guard_ddl().replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)))
        self.assertEqual(predecessor.count(OLD), 28)
        self.assertEqual(text, predecessor.replace(OLD, NEW))
        names = re.findall(r"CREATE OR REPLACE FUNCTION (wl_[a-z]+\.[a-z_0-9]+)\(", text)
        self.assertEqual((len(names), len(set(names))), (28, 28))
        self.assertEqual(schema.ddl(), text + "\n" + schema.invite_status_ddl())

    def test_ac_04_a_changed_predecessor_provider_is_refused(self):
        """AC-APP-011I-04: a definition without exactly one old literal raises ValueError."""
        from kurafolio.persistence import ingestion_migration, invite_status_schema as schema
        original = ingestion_migration.inherited_guard_replacements()
        for patched in (original.replace(OLD, "'0004_other'", 1), original.replace(OLD, OLD + " AND " + OLD, 1)):
            with patch.object(ingestion_migration, 'inherited_guard_replacements', return_value=patched):
                with self.assertRaisesRegex(ValueError, 'Inherited guard provider changed'):
                    schema.guard_replacements()

    def test_ac_04_status_function_returns_only_the_state(self):
        """AC-APP-011I-04: the gateway function reveals no ID, date, username or reason."""
        from kurafolio.persistence import invite_status_schema as schema
        text = schema.invite_status_ddl()
        self.assertEqual((text.count(NEW), text.count(OLD)), (1, 0))
        body = text.split('$identity$')[1]
        returns = re.findall(r"RETURN [^;]*;", body)
        success = [item for item in returns if "'ok',true" in item]
        self.assertEqual(success, [
            "RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object("
            "'status',CASE WHEN inv.status='issued' THEN CASE WHEN n>=inv.expires_at THEN 'expired' "
            "ELSE 'usable' END ELSE inv.status END));"])
        for item in returns:
            if item not in success:
                self.assertRegex(item, r"^RETURN pg_catalog\.jsonb_build_object\('ok',false,'code','"
                                       r"(instance_not_ready|setup_required|registration_rejected)'\);$")
        for forbidden in ('inv.id', 'inv.created_at', 'username', 'revocation_reason', 'consumed_user_id',
                          'token_digest,', 'INSERT', 'DELETE'):
            self.assertNotIn(forbidden, "".join(returns))
        self.assertIn('FOR SHARE', body)
        self.assertNotRegex(body, r"invites[^;]*FOR (UPDATE|SHARE)")
        self.assertIn("REVOKE ALL ON FUNCTION wl_identity.invite_status_v1(text) FROM PUBLIC;", text)
        self.assertEqual(schema.SIGNATURES, {"invite_status_v1": ("text",)})
        self.assertEqual(schema.FUNCTIONS, 69)

    def test_ac_04_expected_catalog_row_comes_from_the_rendered_text(self):
        """AC-APP-011I-04: the catalog check never trusts the live definition."""
        from kurafolio.persistence import invite_status_migration as migration
        expected = migration._expected_extra()
        self.assertEqual(list(expected), [("wl_identity", "invite_status_v1")])
        names, arguments, returns, body, definer, config, language, strict, volatility, parallel = (
            expected[("wl_identity", "invite_status_v1")])
        self.assertEqual((names, arguments, returns, definer, config, language, strict, volatility, parallel),
                         (("p_digest",), "text", "jsonb", True, ("search_path=pg_catalog,pg_temp",),
                          "plpgsql", False, "v", "u"))
        self.assertTrue(body.startswith("\nDECLARE\n") and body.endswith("END\n"))

    def test_ac_02_earlier_revisions_are_untouched(self):
        """AC-APP-011I-02: 0004 stays as shipped and the new file follows it."""
        from kurafolio.persistence import ingestion_schema, invite_status_schema as schema
        self.assertEqual((schema.PREDECESSOR, schema.REVISION), (ingestion_schema.REVISION, "0005_invite_status"))
        versions = ROOT / 'src/kurafolio/persistence/migrations/versions'
        self.assertEqual(sorted(path.stem for path in versions.glob('0*.py')),
                         ['0001_foundation', '0002_identity', '0003_source_lifecycle', '0004_ingestion',
                          '0005_invite_status', '0006_user_preferences', '0007_account_closures',
                          '0008_bounded_validators', '0009_market_prices', '0010_import_scale',
                          '0011_competing_streams', '0012_market_fx'])
        source = (versions / '0005_invite_status.py').read_text()
        self.assertIn('down_revision = "0004_ingestion"', source)
        self.assertIn("Explicit invite status operator transaction required", source)
        self.assertIn("Destructive invite status downgrade is not supported", source)
        # The 0004 helpers keep their default behaviour for every earlier call site.
        import inspect
        from kurafolio.persistence import ingestion_migration, migration
        self.assertEqual(str(inspect.signature(ingestion_migration.verify_functions)),
                         "(conn, *, revision='0004_ingestion', extra=None, replaced=None)")
        self.assertIn('extra_functions=()', str(inspect.signature(migration._identity_target_inventory)))


class InviteStatusRestoreProfileTests(unittest.TestCase):
    def manifest(self, **changes):
        from kurafolio.persistence import ingestion_restore as restore
        value = dict(restore.PROFILE, dump_sha256='a' * 64, incarnation='10000000-0000-4000-8000-000000000001',
                     restore_epoch='0', relations={name: {'rows': '0', 'sha256': 'b' * 64}
                                                   for name in restore.RELATIONS})
        value.update(changes)
        raw = restore._canonical_manifest(value)
        return raw, hashlib.sha256(raw).hexdigest()

    def test_ac_04_a_0004_manifest_still_verifies(self):
        """AC-APP-011I-04: existing backups keep their profile."""
        from kurafolio.persistence import ingestion_restore as restore
        self.assertEqual(restore.PROFILE['revision'], '0004_ingestion')
        self.assertEqual(restore.PROFILE['functions'], '68')
        raw, receipt = self.manifest()
        self.assertEqual(restore._manifest(raw, receipt)['revision'], '0004_ingestion')

    def test_ac_04_a_0005_manifest_carries_its_own_revision_and_function_count(self):
        """AC-APP-011I-04: 69 functions at 0005, with the structure digests of 0004."""
        from kurafolio.persistence import ingestion_restore as restore
        self.assertEqual(restore.PROFILE_0005, dict(restore.PROFILE, revision='0005_invite_status', functions='69'))
        raw, receipt = self.manifest(revision='0005_invite_status', functions='69')
        self.assertEqual(restore._manifest(raw, receipt)['functions'], '69')

    def test_ac_04_a_0004_manifest_edited_to_say_0005_is_refused(self):
        """AC-APP-011I-04: a revision edit alone, or any unknown revision, is restore_required."""
        from kurafolio.persistence import ingestion_restore as restore
        from kurafolio.persistence.errors import PersistenceError
        for changes in ({'revision': '0005_invite_status'}, {'functions': '69'}, {'revision': '0006_other'},
                        {'revision': 5}, {'revision': ['0004_ingestion']}):
            raw, receipt = self.manifest(**changes)
            with self.assertRaisesRegex(PersistenceError, 'restore_required'):
                restore._manifest(raw, receipt)

    def test_ac_04_each_revision_selects_its_own_inventory(self):
        """AC-APP-011I-04: restore and backup call the inventory of the manifest's revision."""
        from kurafolio.persistence import ingestion_migration, invite_status_migration, ingestion_restore as restore
        from kurafolio.persistence.errors import PersistenceError
        self.assertIs(restore._inventory('0004_ingestion'), ingestion_migration.verify_inventory)
        self.assertIs(restore._inventory('0005_invite_status'), invite_status_migration.verify_inventory)
        with self.assertRaisesRegex(PersistenceError, 'restore_required'):
            restore._inventory('0003_source_lifecycle')


@unittest.skipUnless(PG_EXTRAS, 'Optional PostgreSQL libraries required')
class InviteStatusStoreTests(unittest.TestCase):
    CONFIG = 'host=localhost port=5432 dbname=synthetic user=synthetic password=synthetic sslmode=disable'

    def store(self, mode):
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.identity import IdentityStore
        store = IdentityStore(PostgresConfig(self.CONFIG), schema_mode=mode)
        self.addCleanup(store.close)
        return store

    def test_ac_02_only_the_ingestion_profile_knows_the_function(self):
        """AC-APP-011I-02: identity and sources stores refuse the call before any connection."""
        from kurafolio.persistence.identity import IdentityError
        digest = hashlib.sha256(b'x').hexdigest()
        for mode in ('identity', 'sources'):
            with self.assertRaises(IdentityError):
                self.store(mode).call('invite_status_v1', digest)
            self.assertNotIn('invite_status_v1', self.store(mode).signatures)
        self.assertEqual(self.store('ingestion').signatures['invite_status_v1'], ('text',))
        from kurafolio.persistence import fx_schema
        self.assertEqual(self.store('ingestion').database.revision, fx_schema.REVISION)
        self.assertEqual(self.store('sources').database.revision, '0003_source_lifecycle')

    def test_ac_04_only_the_four_states_are_accepted(self):
        """AC-APP-011I-04: any other value from the database is an internal error."""
        from kurafolio.persistence.identity import IdentityError
        store = self.store('ingestion')
        for state in ('usable', 'expired', 'revoked', 'consumed'):
            with patch.object(store, 'call', return_value={'status': state}):
                self.assertEqual(store.invite_status('a' * 64), state)
        for value in ({}, {'status': 'issued'}, {'status': 1}, {'status': 'usable', 'id': 'x'}, {'id': 'x'}):
            with patch.object(store, 'call', return_value=value), self.assertRaises(IdentityError):
                store.invite_status('a' * 64)

    def test_ac_04_rejections_keep_their_existing_codes(self):
        """AC-APP-011I-04: unknown token and unfinished setup use the registration codes."""
        from kurafolio.persistence.identity import IdentityError
        store = self.store('ingestion')
        for code, status in (('registration_rejected', 400), ('setup_required', 409), ('instance_not_ready', 503)):
            with patch.object(store, 'call', side_effect=IdentityError(code)):
                with self.assertRaises(IdentityError) as caught:
                    store.invite_status('a' * 64)
            self.assertEqual((caught.exception.code, caught.exception.status), (code, status))


class InviteStatusOperatorTests(unittest.TestCase):
    def test_ac_02_the_command_takes_the_ingestion_arguments(self):
        """AC-APP-011I-02: migrate-invite-status mirrors migrate-ingestion."""
        from kurafolio.web_v2.__main__ import parser
        base = ['operator', 'migrate-invite-status', '--secret-file', 's', '--runtime-role', 'r',
                '--identity-role', 'i', '--key-file', 'k', '--worker-role', 'w', '--source-catalog-file', 'c']
        args = parser().parse_args(base)
        self.assertEqual((args.action, args.operation, args.worker_role), ('operator', 'migrate-invite-status', 'w'))
        with self.assertRaises(SystemExit):
            parser().parse_args(base + ['--source-proof-file', 'p'])
        previous = parser().parse_args(['operator', 'migrate-ingestion', '--secret-file', 's', '--runtime-role', 'r',
                                        '--identity-role', 'i', '--key-file', 'k', '--worker-role', 'w',
                                        '--source-catalog-file', 'c'])
        self.assertEqual(previous.operation, 'migrate-ingestion')


if __name__ == '__main__':
    unittest.main()
