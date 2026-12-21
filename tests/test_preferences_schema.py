"""Database-free APP-011E contracts: DTO validation, supported lists and the 0006 renderer."""
import hashlib
import importlib.util
import json
from pathlib import Path
import re
import subprocess
import sys
import unittest

ROOT = Path(__file__).resolve().parents[1]
OLD, NEW = "'0005_invite_status'", "'0006_user_preferences'"
GOOD = {'locale': 'en-CA', 'time_zone': 'America/Toronto', 'reporting_currency': 'CAD', 'expected_revision': 0}

RENDER = """
import hashlib, json, sys
sys.path.insert(0, 'src')
def digests():
    from kurafolio.persistence import identity_schema, ingestion_migration, invite_status_schema, source_schema
    texts = (identity_schema.ddl(), source_schema.ddl(), ingestion_migration.function_ddl(),
             ingestion_migration.inherited_guard_replacements(), invite_status_schema.ddl())
    return [hashlib.sha256(text.encode()).hexdigest() for text in texts]
before = digests()
assert 'kurafolio.persistence.preferences_schema' not in sys.modules
from kurafolio.persistence import preferences_schema
preferences_schema.ddl()
print(json.dumps([before, digests()]))
"""


def pydantic():
    try:
        import pydantic
    except ImportError:
        return None
    return pydantic


@unittest.skipUnless(pydantic(), 'Web dependencies are optional')
class PreferencesDtoTests(unittest.TestCase):
    def update(self, **changes):
        from kurafolio.web_v2 import schemas
        return schemas.PreferencesUpdate(**{**GOOD, **changes})

    def refused(self, **changes):
        with self.assertRaises(Exception) as caught:
            self.update(**changes)
        self.assertEqual(type(caught.exception).__name__, 'ValidationError')

    def test_ac_03_locales(self):
        """AC-APP-011E-03: only the three catalogs are accepted."""
        for value in ('en-CA', 'zh-TW', 'zh-CN'):
            self.assertEqual(self.update(locale=value).locale, value)
        for value in ('en', 'en-US', 'EN-CA', 'fr-CA'):
            self.refused(locale=value)

    def test_ac_03_time_zones(self):
        """AC-APP-011E-03: only names of the pinned IANA list are accepted."""
        for value in ('America/Toronto', 'Asia/Taipei', 'UTC', 'US/Eastern', 'Etc/GMT+5'):
            self.assertEqual(self.update(time_zone=value).time_zone, value)
        for value in ('america/toronto', 'UTC ', ' UTC', 'Mars/Olympus', 'Factory', 'localtime', 'posixrules',
                      '', 'A' * 65, '../etc/passwd'):
            self.refused(time_zone=value)

    def test_ac_03_currencies(self):
        """AC-APP-011E-03: only the twelve display currencies are accepted."""
        for value in ('CAD', 'KRW'):
            self.assertEqual(self.update(reporting_currency=value).reporting_currency, value)
        for value in ('cad', 'BTC', 'XAU', 'CAD '):
            self.refused(reporting_currency=value)

    def test_ac_03_expected_revision_and_extra_fields(self):
        """AC-APP-011E-03: strict integers in range, and no extra field."""
        self.assertEqual(self.update(expected_revision=9007199254740991).expected_revision, 9007199254740991)
        for value in (True, 1.0, '1', -1, 9007199254740992):
            self.refused(expected_revision=value)
        from kurafolio.web_v2 import schemas
        with self.assertRaises(Exception):
            schemas.PreferencesUpdate(**GOOD, user_id='x')

    def test_ac_06_the_response_model_is_closed(self):
        """AC-APP-011E-06: Preferences has exactly the four documented fields."""
        from kurafolio.web_v2 import schemas
        self.assertEqual(list(schemas.Preferences.model_fields), ['locale', 'time_zone', 'reporting_currency', 'revision'])
        self.assertEqual(list(schemas.PreferencesUpdate.model_fields),
                         ['locale', 'time_zone', 'reporting_currency', 'expected_revision'])
        self.assertIn('revision_conflict', schemas.ERROR_CODES)


class PreferencesConstantTests(unittest.TestCase):
    def test_ac_03_the_zone_allow_list(self):
        """AC-APP-011E-03: tzdata 2026.5 lists 598 names; Factory is excluded."""
        from kurafolio.web_v2 import preferences
        zones = preferences.time_zones()
        self.assertEqual((len(zones), 'Factory' in zones), (597, False))

    def test_ac_06_display_currencies(self):
        """AC-APP-011E-06: the owner's twelve codes in the owner's order."""
        from kurafolio.market.currencies import DISPLAY_CURRENCIES
        self.assertEqual(DISPLAY_CURRENCIES, ('CAD', 'USD', 'TWD', 'EUR', 'GBP', 'JPY', 'AUD', 'CHF', 'HKD', 'SGD',
                                              'CNY', 'KRW'))

    def test_ac_06_locales_match_the_catalogs(self):
        """AC-APP-011E-06: the supported locales are the catalog files."""
        from kurafolio import i18n
        from kurafolio.web_v2 import preferences
        names = sorted(path.stem for path in (ROOT / 'src/kurafolio/locales').glob('*.json')
                       if path.stem not in {'legacy', 'registry'})
        self.assertEqual(sorted(preferences.LOCALES), names)
        self.assertEqual(preferences.LOCALES[0], i18n.DEFAULT_LOCALE)
        self.assertEqual(preferences.DEFAULTS, {'locale': 'en-CA', 'time_zone': 'UTC', 'reporting_currency': 'CAD'})


class PreferencesSchemaTests(unittest.TestCase):
    def test_ac_04_functions_take_no_user_and_the_table_has_no_grant(self):
        """AC-APP-011E-04: the user comes from the session digest; nothing grants the table."""
        from kurafolio.persistence import preferences_schema as schema
        text = schema.ddl()
        for name, types in schema.SIGNATURES.items():
            self.assertNotIn('uuid', types)
            self.assertEqual(text.count('FUNCTION wl_identity.' + name + '('), 2)  # CREATE and REVOKE
        self.assertEqual(text.count(NEW), 31)
        self.assertNotRegex(text, r'GRANT\s')
        self.assertIn('REVOKE ALL ON TABLE wl_identity.user_preferences FROM PUBLIC;', text)
        self.assertEqual((schema.REVISION, schema.PREDECESSOR), ('0006_user_preferences', '0005_invite_status'))
        self.assertEqual(schema.FUNCTIONS, 71)

    def test_ac_04_guard_replacements_change_only_the_literal(self):
        """AC-APP-011E-04: 29 functions advance from 0005 to 0006."""
        from kurafolio.persistence import invite_status_schema as previous, preferences_schema as schema
        text = schema.guard_replacements()
        self.assertEqual((text.count(NEW), text.count(OLD)), (29, 0))
        names = re.findall(r"CREATE OR REPLACE FUNCTION (wl_[a-z]+\.[a-z_0-9]+)\(", text)
        self.assertEqual((len(names), len(set(names))), (29, 29))
        expected = (previous.guard_replacements() + "\n"
                    + previous.invite_status_ddl().replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1))
        self.assertEqual(expected.count(OLD), 29)
        self.assertEqual(text, expected.replace(OLD, NEW))

    def test_ac_04_a_changed_predecessor_provider_is_refused(self):
        """AC-APP-011E-04: a definition without exactly one old literal raises ValueError."""
        from unittest.mock import patch
        from kurafolio.persistence import invite_status_schema as previous, preferences_schema as schema
        original = previous.guard_replacements()
        for patched in (original.replace(OLD, "'0005_other'", 1), original.replace(OLD, OLD + " AND " + OLD, 1)):
            with patch.object(previous, 'guard_replacements', return_value=patched):
                with self.assertRaisesRegex(ValueError, 'Inherited guard provider changed'):
                    schema.guard_replacements()

    def test_ac_04_frozen_providers_are_byte_identical(self):
        """AC-APP-011E-04: importing the new module never changes an earlier revision's text."""
        result = subprocess.run([sys.executable, '-c', RENDER], cwd=ROOT, capture_output=True, text=True,
                                env={'PYTHONPATH': str(ROOT / 'src')}, check=True)
        before, after = json.loads(result.stdout)
        self.assertEqual(before, after)

    def test_ac_06_the_migration_file_follows_0005(self):
        """AC-APP-011E-06: one new file, explicit operator, no downgrade."""
        source = (ROOT / 'src/kurafolio/persistence/migrations/versions/0006_user_preferences.py').read_text()
        self.assertIn('down_revision = "0005_invite_status"', source)
        self.assertIn('Explicit preferences operator transaction required', source)
        self.assertIn('Destructive preferences downgrade is not supported', source)

    def test_ac_04_expected_catalog_rows_come_from_the_rendered_text(self):
        """AC-APP-011E-04: the catalog check never trusts the live definition."""
        from kurafolio.persistence import preferences_migration as migration
        expected = migration._expected_extra()
        self.assertEqual(list(expected), [('wl_identity', 'invite_status_v1'), ('wl_identity', 'read_preferences_v1'),
                                          ('wl_identity', 'write_preferences_v1')])
        self.assertEqual(expected[('wl_identity', 'invite_status_v1')][3].count(NEW), 1)
        self.assertEqual(expected[('wl_identity', 'read_preferences_v1')][:3],
                         (('p_digest', 'p_version'), 'text, bigint', 'jsonb'))
        self.assertEqual(expected[('wl_identity', 'write_preferences_v1')][:3],
                         (('p_digest', 'p_version', 'p_expected', 'p_locale', 'p_zone', 'p_currency'),
                          'text, bigint, bigint, text, text, text', 'jsonb'))
        for value in expected.values():
            self.assertEqual(value[4:], (True, ('search_path=pg_catalog,pg_temp',), 'plpgsql', False, 'v', 'u'))

    def test_ac_04_restore_and_store_wiring(self):
        """AC-APP-011E-02: the 0006 restore profile and the ingestion store know the new calls."""
        from kurafolio.persistence import ingestion_restore as restore, preferences_migration
        self.assertEqual(restore.PROFILE_0006['functions'], '71')
        self.assertEqual(restore.PROFILE_0006['structure_sha256'], preferences_migration.EXPECTED_STRUCTURE_SHA256_0006)
        self.assertIs(restore._inventory('0006_user_preferences'), preferences_migration.verify_inventory)
        self.assertEqual(restore.PROFILE['functions'], '68')
        self.assertEqual(restore.PROFILE_0005['functions'], '69')
        from kurafolio.persistence.identity import STATUS
        self.assertEqual(STATUS['revision_conflict'], 409)
        if any(importlib.util.find_spec(name) is None for name in ('psycopg', 'sqlalchemy')):
            return  # core install: the store wiring below needs the optional PostgreSQL extras
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.identity import IdentityStore
        config = PostgresConfig('host=localhost port=5432 dbname=x user=x password=x sslmode=disable')
        for mode, present in (('identity', False), ('sources', False), ('ingestion', True)):
            store = IdentityStore(config, schema_mode=mode)
            self.addCleanup(store.close)
            self.assertEqual('read_preferences_v1' in store.signatures, present)
        self.assertEqual(store.database.revision, '0008_bounded_validators')


if __name__ == '__main__':
    unittest.main()
