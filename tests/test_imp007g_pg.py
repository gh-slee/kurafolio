"""Independent IMP-007G PostgreSQL acceptance (opt-in, disposable synthetic instance)."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from decimal import Decimal
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import uuid

if not all(importlib.util.find_spec(name) for name in ('sqlalchemy', 'psycopg', 'fastapi', 'pwdlib')):
    raise unittest.SkipTest('Optional PostgreSQL and Web dependencies required')

from kurafolio.data_sources.contract_v1 import (
    Availability, CatalogSnapshot, Definition, Descriptor, canonical, decode as decode_contract,
    installation_id, primitive,
)
from kurafolio.ingestion import codec
import kurafolio.persistence.ingestion_schema as schema
from kurafolio.persistence.closure_migration import migrate_account_closures
from kurafolio.persistence.context import Database, execute
from kurafolio.persistence.ingestion_migration import migrate_ingestion
from kurafolio.persistence.invite_status_migration import migrate_invite_status
from kurafolio.persistence.market_migration import migrate_market
from kurafolio.persistence.scale_migration import migrate_import_scale
from kurafolio.persistence.streams_migration import migrate_competing_streams
from kurafolio.persistence.fx_migration import migrate_market_fx
from kurafolio.persistence.preferences_migration import migrate_preferences
from kurafolio.persistence.source_migration import migrate_sources
from kurafolio.persistence.validator_migration import migrate_bounded_validators
from kurafolio.web_v2.config import HandoffSettings, Settings
from kurafolio.web_v2.auth import digest as auth_digest

import test_postgres_migration as pg

try:
    from kurafolio.persistence.ingestion_activation import activate_ingestion
    from kurafolio.web_v2.api import create_app
except ModuleNotFoundError:
    activate_ingestion = create_app = None
OPTIONAL_IMPORTS_AVAILABLE = activate_ingestion is not None and create_app is not None
from test_ingestion_activation import (
    CATALOG_DIGEST, INSTALLATION, INSTANCE, PEER, RUNTIME_DIGEST, WORKER, private_file,
    profile as activation_profile, receipt,
)
from test_imp007g_support import (
    DELTA_ZERO, ROOT, a07_11_chain, canonical as cjson, combined_snapshot_vectors, digest,
    expected, load_vectors, materialize,
)

UTC = timezone.utc
ORACLE = load_vectors()
PG_IMAGE = 'postgres@sha256:edb0c08dc33befd0262ab3b5cf1c4f3f8cfd8b09e88c05b45adee29d6761ddb6'
HASHED = ('accepted_inputs', 'accepted_plans', 'source_revisions', 'lineage', 'activity_heads',
          'snapshot_heads', 'mappings', 'authority_links', 'receipts', 'audit', 'outbox')
FINANCIAL_TABLES = ('accepted_inputs', 'accepted_plans', 'source_revisions', 'lineage',
                    'activity_heads', 'snapshot_heads', 'mappings', 'authority_links', 'receipts',
                    'audit', 'outbox')


def sha(data):
    return hashlib.sha256(data).hexdigest()


def _instant_dict(token, fractional_digits=0):
    return {'tag': 'instant', 'token': token, 'zone': None, 'fractional_digits': fractional_digits}


@unittest.skipUnless(OPTIONAL_IMPORTS_AVAILABLE,
                     'Optional PostgreSQL/web dependencies are not installed')
class Imp007gBase(pg.IngestionAppendOnlyPostgresTests):
    """One disposable PostgreSQL container per class, one fresh synthetic instance per test."""
    OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
    isolation = os.environ.get('KURAFOLIO_TEST_ISOLATION')
    port_base = os.environ.get('KURAFOLIO_TEST_PORT') or os.environ.get('KURAFOLIO_PORT_BASE')

    @classmethod
    def setUpClass(cls):
        from psycopg import sql
        if not cls.isolation or not cls.port_base:
            raise AssertionError('KURAFOLIO_TEST_ISOLATION and KURAFOLIO_TEST_PORT/PORT_BASE are required')
        cls.port_base = int(cls.port_base)

        import psycopg
        from psycopg.conninfo import make_conninfo

        cls.failure_seen = True
        cls.directory = tempfile.TemporaryDirectory(prefix=cls.isolation + '-pg-')
        cls.addClassCleanup(cls.directory.cleanup)
        cls.path = Path(cls.directory.name)
        cls.owner = uuid.uuid4().hex
        cls.container = cls.isolation + '-pg-' + cls.owner[:12]
        cls.addClassCleanup(cls.remove_owned_container)
        cls.addClassCleanup(cls.report_memory_diagnostics)
        secret = cls.path / 'bootstrap.txt'
        descriptor = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w') as stream:
            stream.write(secrets.token_urlsafe(32) + '\n')
        cls.secret = secret.read_text().strip()
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            try:
                probe.bind(('127.0.0.1', cls.port_base))
            except OSError:
                raise AssertionError('Claim port base is not available for the synthetic PostgreSQL') from None
        port = cls.port_base
        cls.port = port
        result = cls.command(['docker', 'run', '-d', '--pull', 'never', '--name', cls.container,
            '--label', 'kurafolio.test=imp-007g', '--label', 'kurafolio.test-owner=' + cls.owner,
            '--publish', '127.0.0.1:' + str(port) + ':5432', '--memory', cls.MEMORY,
            '--cpus', '1', '--pids-limit', '128',
            '--tmpfs', '/var/lib/postgresql:rw,nosuid,nodev,size=512m',
            '--mount', 'type=bind,source=' + str(secret) + ',target=/run/secrets/bootstrap,readonly',
            '-e', 'POSTGRES_PASSWORD_FILE=/run/secrets/bootstrap', PG_IMAGE])
        if result.returncode:
            raise AssertionError('Exact cached PostgreSQL test image and Docker daemon required')
        deadline = time.monotonic() + 45
        while True:
            process = cls.command(['docker', 'exec', cls.container, 'cat', '/proc/1/comm'], timeout=5)
            ready = cls.command(['docker', 'exec', cls.container, 'pg_isready', '-U', 'postgres'], timeout=5)
            if process.stdout.strip() == b'postgres' and ready.returncode == 0:
                break
            if time.monotonic() >= deadline:
                raise AssertionError('Synthetic PostgreSQL startup deadline')
            time.sleep(.2)
        cls.admin = dict(host='127.0.0.1', port=port, dbname='postgres', user='postgres', password=cls.secret, connect_timeout=5, sslmode='disable')
        cls.key = secrets.token_bytes(32)
        cls.key_path = private_file(cls.path / 'identity.key', cls.key)
        cls.key_digest = sha(cls.key)
        role_prefix = cls.isolation.replace('-', '_')
        cls.roles = {
            'migration': role_prefix + '_operator',
            'runtime': role_prefix + '_runtime',
            'gateway': role_prefix + '_identity',
            'worker': role_prefix + '_worker',
            'market': role_prefix + '_market',
        }
        cls.passwords = {kind: secrets.token_urlsafe(24) for kind in cls.roles}
        with psycopg.connect(**cls.admin, autocommit=True) as conn:
            for kind, role in cls.roles.items():
                conn.execute(sql.SQL('CREATE ROLE {} LOGIN PASSWORD {} NOSUPERUSER NOBYPASSRLS NOCREATEDB NOCREATEROLE').format(
                    sql.Identifier(role), sql.Literal(cls.passwords[kind])))
        cls.failure_seen = False

    def admin_sql(self, statement, *, params=None, database='postgres'):
        import psycopg
        from psycopg import sql

        with psycopg.connect(**dict(self.admin, dbname=database), autocommit=True) as conn:
            cursor = conn.execute(statement) if params is None else conn.execute(statement, params)
            return cursor.fetchall() if cursor.description is not None else None

    def conninfo(self, kind, dbname):
        from psycopg.conninfo import make_conninfo

        role_kind = {'identity': 'gateway'}.get(kind, kind)
        return make_conninfo(host='127.0.0.1', port=self.port, dbname=dbname,
                             user=self.roles[role_kind], password=self.passwords[role_kind],
                             connect_timeout=5, sslmode='disable')

    def make_config(self, kind, dbname):
        from kurafolio.persistence.config import PostgresConfig

        return PostgresConfig(self.conninfo(kind, dbname), pool_size=1)

    def database(self, kind, dbname, schema_mode):
        database = Database(self.make_config(kind, dbname), schema_mode=schema_mode)
        self.addCleanup(database.close)
        return database

    def fresh_database(self, *, owner='migration', revoke=False):
        from psycopg import sql

        name = (self.isolation + '_db_' + uuid.uuid4().hex[:10]).replace('-', '_')
        self.admin_sql(sql.SQL('CREATE DATABASE {} OWNER {}').format(
            sql.Identifier(name), sql.Identifier(self.roles[owner])))
        if revoke:
            self.admin_sql(sql.SQL('REVOKE CONNECT,TEMP ON DATABASE {} FROM PUBLIC').format(
                sql.Identifier(name)))
        self.addCleanup(self._drop_database, name)
        return name

    def _drop_database(self, name):
        from psycopg import sql

        try:
            self.admin_sql(sql.SQL('DROP DATABASE IF EXISTS {} WITH (FORCE)').format(sql.Identifier(name)))
        except Exception:
            pass

    def family_setup(self, family):
        """Install descriptor and wrapper profile; return descriptor, profile, catalog, installation."""
        from kurafolio.data_sources.contract_v1 import decode as decode_contract

        if family in ('parser2', 'native', 'snapshot'):
            descriptor = decode_contract(Descriptor, ORACLE[f'descriptor-{family}.json'])
            wrapper = deepcopy(ORACLE[f'wrapper-{family}.json'])
        elif family in ('wealthsimple', 'bullbitcoin'):
            from kurafolio.data_sources.compatibility_v1 import builtin_descriptors, import_descriptors
            make = builtin_descriptors if family == 'wealthsimple' else import_descriptors
            descriptors = make(package_distribution='kurafolio', package_version='0.1.0',
                               artifact_sha256='1' * 64, execution_image_digest='b' * 64,
                               entry_point_target='kurafolio.ingestion.runner_child:main')
            descriptor = next(item for item in descriptors if item.provider_id == family)
            format_version = descriptor.format_versions[0]
            body = {
                'version': 1, 'installation_id': installation_id(descriptor),
                'image_digest': 'b' * 64, 'wrapper_sha256': '3' * 64,
                'distribution': 'kurafolio',
                'entry_point': 'kurafolio.ingestion.runner_child:main',
                'projection': 'parser2-minimal-v1', 'format_versions': [format_version],
                'identity_policy': 'snapshot_semantic' if family == 'wealthsimple'
                else 'provider_scoped_stable',
            }
            body['profile_digest'] = digest(cjson(body))
            wrapper = body
        else:
            raise KeyError(family)
        install = installation_id(descriptor)
        body = deepcopy(wrapper)
        published = body.pop('profile_digest')
        if digest(cjson(body)) != published:
            raise AssertionError('Wrapper profile fixture digest mismatch')
        if wrapper['installation_id'] != install:
            raise AssertionError('Descriptor and wrapper installation mismatch')
        definition = Definition(descriptor.plugin_id, descriptor.provider_id,
                                'Synthetic', 'Synthetic test', None)
        catalog = CatalogSnapshot(1, '1', (definition,), (descriptor,),
                                  (Availability(install, 'ACTIVE', '1'),))
        self.plugin_id = descriptor.plugin_id
        return descriptor, wrapper, catalog, install

    def provision(self, family='parser2', *, activate=True, seed=True, app=True):
        """Create one fresh migrated instance, optionally activated and served by the real app."""
        from kurafolio.data_sources.contract_v1 import canonical as wire_canonical

        if getattr(self, '_provisioned', False):
            self.doCleanups()
        self._provisioned = True
        name = self.fresh_database()
        self.dbname = name
        self._worker_sql = None
        self._worker_db = None
        self.configs = {kind: self.make_config(kind, name)
                        for kind in ('migration', 'runtime', 'identity')}
        self.configs['worker'] = self.make_config('worker', name)
        source_db = self.database('migration', name, 'sources')
        self.family = family
        self.descriptor, self.profile, self.catalog, self.installation = self.family_setup(family)
        from kurafolio.data_sources.catalog_v1 import ContentProof, _PROOF_SEAL
        proof = ContentProof(self.installation, self.descriptor.artifact_sha256,
                             self.descriptor.execution_image_digest, '0' * 64, 0, _PROOF_SEAL)
        migrate_sources(source_db, self.roles['runtime'], self.roles['gateway'],
                        self.key_digest, self.catalog, proofs=(proof,))
        self.owner_db = self.database('migration', name, 'ingestion')
        catalog = self.catalog
        plan = ORACLE['plan-first-use.json']
        self.tenant, self.portfolio = plan['tenant_id'], plan['portfolio_id']
        from pwdlib import PasswordHash
        passphrase = 'Synthetic import password 123'
        encoded = PasswordHash.recommended().hash(passphrase)
        with self.owner_db.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=self.tenant, p=self.portfolio)
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                    t=self.tenant, p=self.portfolio)
            execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                credential_incarnation,credential_epoch,created_at) SELECT :t,:p,'SyntheticAdmin','syntheticadmin',
                :h,incarnation,restore_epoch,clock_timestamp() FROM wl_pg.instance_state WHERE id=1""",
                    t=self.tenant, p=self.portfolio, h=encoded)
            execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,admin_user_id=:t WHERE id=1',
                    t=self.tenant)
        for migration in (migrate_ingestion, migrate_invite_status, migrate_preferences,
                          migrate_account_closures, migrate_bounded_validators):
            migration(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                      self.roles['worker'], self.key_digest, catalog)
        migrate_market(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                       self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        migrate_import_scale(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                             self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        migrate_competing_streams(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                                  self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        migrate_market_fx(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                          self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        self.format_version = self.profile['format_versions'][0]
        self.catalog_digest = sha(wire_canonical(primitive(catalog)))
        if activate:
            from kurafolio.ingestion import activation_inputs
            catalog_bytes, wrapper_digest = activation_inputs.wrapper_catalog([self.profile])
            now = datetime.now(UTC)
            ready = receipt(now, image_digests=sorted({self.profile['image_digest']}))
            activate_ingestion(
                self.database('migration', name, 'ingestion'),
                runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                worker_role=self.roles['worker'], market_role=self.roles['market'],
                key_digest=self.key_digest,
                catalog_bytes=catalog_bytes, catalog_digest=wrapper_digest,
                runtime_digest=RUNTIME_DIGEST,
                installation_ids={self.installation}, worker_id=WORKER, peer_identity=PEER,
                credential_epoch=1, readiness=ready)
        if app:
            self.open_client(passphrase)
        self.journal = tempfile.mkdtemp(prefix=self.isolation + '-journal-')
        os.chmod(self.journal, 0o700)
        self.addCleanup(shutil.rmtree, self.journal, True)
        return self

    def _wrapper_profile(self, descriptor, identity_policy):
        format_version = descriptor.format_versions[0]
        body = {
            'version': 1, 'installation_id': installation_id(descriptor),
            'image_digest': 'b' * 64, 'wrapper_sha256': '3' * 64,
            'distribution': 'kurafolio',
            'entry_point': 'kurafolio.ingestion.runner_child:main',
            'projection': 'parser2-minimal-v1', 'format_versions': [format_version],
            'identity_policy': identity_policy,
        }
        body['profile_digest'] = digest(cjson(body))
        return body

    def _active_catalog(self, descriptors):
        """One catalog with every given descriptor ACTIVE, in canonical order."""
        descriptors = tuple(sorted(descriptors, key=installation_id))
        definition_rows = {}
        for descriptor in descriptors:
            definition_rows.setdefault(descriptor.plugin_id,
                                       Definition(descriptor.plugin_id, descriptor.provider_id,
                                                  'Synthetic', 'Synthetic test', None))
        definitions = tuple(definition_rows[name] for name in sorted(definition_rows))
        availability = tuple(Availability(installation_id(item), 'ACTIVE', '1') for item in descriptors)
        return CatalogSnapshot(1, '1', definitions, descriptors, availability)

    def combined_exact_members(self):
        """Return the exact A07-01 combined catalog and its four members.

        The snapshot importer uses the IMP-133 supplement identity approved under
        Gate A; every other member keeps its sealed or built-in vectors.
        """
        from kurafolio.data_sources.compatibility_v1 import builtin_descriptors, import_descriptors
        parser_descriptor = decode_contract(Descriptor, ORACLE['descriptor-parser2.json'])
        parser_profile = deepcopy(ORACLE['wrapper-parser2.json'])
        snapshot_descriptor_body, snapshot_profile = combined_snapshot_vectors()
        snapshot_descriptor = decode_contract(Descriptor, snapshot_descriptor_body)
        ws_descriptor = next(item for item in builtin_descriptors(
            package_distribution='kurafolio', package_version='0.1.0',
            artifact_sha256='1' * 64, execution_image_digest='b' * 64,
            entry_point_target='kurafolio.ingestion.runner_child:main')
            if item.provider_id == 'wealthsimple')
        bull_descriptor = next(item for item in import_descriptors(
            package_distribution='kurafolio', package_version='0.1.0',
            artifact_sha256='1' * 64, execution_image_digest='b' * 64,
            entry_point_target='kurafolio.ingestion.runner_child:main')
            if item.provider_id == 'bullbitcoin')
        ws_profile = self._wrapper_profile(ws_descriptor, 'snapshot_semantic')
        bull_profile = self._wrapper_profile(bull_descriptor, 'provider_scoped_stable')
        members = [('parser2', parser_descriptor, parser_profile),
                   ('snapshot', snapshot_descriptor, snapshot_profile),
                   ('wealthsimple', ws_descriptor, ws_profile),
                   ('bullbitcoin', bull_descriptor, bull_profile)]
        members.sort(key=lambda item: installation_id(item[1]))
        catalog = self._active_catalog(tuple(item[1] for item in members))
        return catalog, members

    def provision_combined(self):
        """Provision one fresh activated product instance with the exact combined catalog."""
        from kurafolio.data_sources.contract_v1 import canonical as wire_canonical
        from kurafolio.data_sources.contract_v1 import primitive
        from fastapi.testclient import TestClient
        from kurafolio.ingestion import activation_inputs
        from test_ingestion_activation import PEER, RUNTIME_DIGEST, WORKER, receipt

        if getattr(self, '_provisioned', False):
            self.doCleanups()
        self._provisioned = True
        name = self.fresh_database()
        self.dbname = name
        self._worker_sql = None
        self._worker_db = None
        self.configs = {kind: self.make_config(kind, name)
                        for kind in ('migration', 'runtime', 'identity')}
        self.configs['worker'] = self.make_config('worker', name)
        catalog, members = self.combined_exact_members()
        source_db = self.database('migration', name, 'sources')
        from kurafolio.data_sources.catalog_v1 import ContentProof, _PROOF_SEAL
        proofs = tuple(
            ContentProof(installation_id(descriptor), descriptor.artifact_sha256,
                         descriptor.execution_image_digest, '0' * 64, 0, _PROOF_SEAL)
            for _, descriptor, _ in members)
        migrate_sources(source_db, self.roles['runtime'], self.roles['gateway'],
                        self.key_digest, catalog, proofs=proofs)
        self.owner_db = self.database('migration', name, 'ingestion')
        plan = ORACLE['plan-first-use.json']
        self.tenant, self.portfolio = plan['tenant_id'], plan['portfolio_id']
        from pwdlib import PasswordHash
        passphrase = 'Synthetic import password 123'
        encoded = PasswordHash.recommended().hash(passphrase)
        with self.owner_db.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=self.tenant, p=self.portfolio)
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                    t=self.tenant, p=self.portfolio)
            execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                credential_incarnation,credential_epoch,created_at) SELECT :t,:p,'SyntheticAdmin','syntheticadmin',
                :h,incarnation,restore_epoch,clock_timestamp() FROM wl_pg.instance_state WHERE id=1""",
                    t=self.tenant, p=self.portfolio, h=encoded)
            execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,admin_user_id=:t WHERE id=1',
                    t=self.tenant)
        for migration in (migrate_ingestion, migrate_invite_status, migrate_preferences,
                          migrate_account_closures, migrate_bounded_validators):
            migration(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                      self.roles['worker'], self.key_digest, catalog)
        migrate_market(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                       self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        migrate_import_scale(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                             self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        migrate_competing_streams(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                                  self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        migrate_market_fx(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                          self.roles['worker'], self.roles['market'], self.key_digest, catalog)
        self.catalog = catalog
        self.catalog_digest = sha(wire_canonical(primitive(catalog)))
        profiles = [profile for _, _, profile in members]
        catalog_bytes, wrapper_digest = activation_inputs.wrapper_catalog(profiles)
        ready = receipt(datetime.now(UTC), image_digests=sorted({profile['image_digest'] for profile in profiles}))
        activate_ingestion(
            self.database('migration', name, 'ingestion'),
            runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
            worker_role=self.roles['worker'], market_role=self.roles['market'],
            key_digest=self.key_digest,
            catalog_bytes=catalog_bytes, catalog_digest=wrapper_digest,
            runtime_digest=RUNTIME_DIGEST,
            installation_ids={installation_id(descriptor) for _, descriptor, _ in members},
            worker_id=WORKER, peer_identity=PEER, credential_epoch=1, readiness=ready)
        self.settings = Settings(
            self.configs['identity'], self.configs['runtime'], self.key, 'http://localhost',
            schema_profile='ingestion', source_catalog=self.catalog,
            worker_role=self.roles['worker'], market_role=self.roles['market'])
        self.app = create_app(self.settings)
        self.client = self.enterContext(TestClient(self.app, base_url='http://localhost'))
        self.login('syntheticadmin', passphrase)
        self.realm = self.client.get('/api/v2/sources').json()['realm']
        self.combined_info = {}
        for family, descriptor, profile in members:
            install = installation_id(descriptor)
            plugin_id = descriptor.plugin_id
            listing = self.client.get('/api/v2/sources', headers=self.headers).json()
            expected_revision = '0'
            for item in listing['items']:
                if item['plugin_id'] != plugin_id:
                    continue
                for capability in item.get('capabilities', []):
                    if capability.get('capability') == 'FILE_IMPORT':
                        expected_revision = capability['enablement']['revision']
            enabled = self.client.put(
                f'/api/v2/sources/{plugin_id}/capabilities/FILE_IMPORT', headers=self.headers,
                json={'operation_id': str(uuid.uuid4()), 'expected_revision': expected_revision,
                      'expected_realm': self.realm, 'enabled': True,
                      'installation_id': install})
            self.assertEqual(200, enabled.status_code, (family, enabled.text))
            alias = 'synthetic-bull' if getattr(descriptor, 'alias_policy', '') == 'required' else None
            created = self.client.post(
                '/api/v2/source-connections', headers=self.headers,
                json={'operation_id': str(uuid.uuid4()), 'expected_revision': '0',
                      'expected_realm': self.realm, 'plugin_id': plugin_id,
                      'capability': 'FILE_IMPORT', 'installation_id': install,
                      'display_label': 'Synthetic ' + family, 'parser_source_alias': alias})
            self.assertEqual(201, created.status_code, (family, created.text))
            self.combined_info[family] = {
                'descriptor': descriptor, 'profile': profile, 'installation': install,
                'format_version': profile['format_versions'][0],
                'connection': created.json()['resource']}
        self.create_body = {}  # create_set supplies operation_id and members
        self.profile = self.combined_info['parser2']['profile']
        auth = self.app.state.auth
        self.principal = auth.resolve(self.client.cookies.get(self.settings.cookie_name))
        self.gateway = auth.imports
        self.journal = tempfile.mkdtemp(prefix=self.isolation + '-journal-')
        os.chmod(self.journal, 0o700)
        self.addCleanup(shutil.rmtree, self.journal, True)
        return self

    def _assert_combined_active(self):
        """AC-IMP-133-02: every combined descriptor is ACTIVE, enabled and connected."""
        self.assertEqual(4, len(self.catalog.availability))
        self.assertEqual({'ACTIVE'}, {entry.status for entry in self.catalog.availability})
        synthetic = {family: self.combined_info[family] for family in ('parser2', 'snapshot')}
        self.assertEqual(
            {'parser2': 'synthetic.qa', 'snapshot': 'synthetic.qa.snapshot'},
            {family: info['descriptor'].plugin_id for family, info in synthetic.items()})
        self.assertEqual(
            {'parser2': 'synthetic.qa', 'snapshot': 'synthetic.qa'},
            {family: info['descriptor'].provider_id for family, info in synthetic.items()})
        self.assertNotEqual(synthetic['parser2']['installation'],
                            synthetic['snapshot']['installation'])
        listing = self.client.get('/api/v2/sources', headers=self.headers).json()
        items = {item['plugin_id']: item for item in listing['items']}
        for family, info in self.combined_info.items():
            plugin_id = info['descriptor'].plugin_id
            item = items[plugin_id]
            self.assertEqual(info['descriptor'].provider_id, item['provider_id'], family)
            capability, = [entry for entry in item['capabilities']
                           if entry['capability'] == 'FILE_IMPORT']
            self.assertEqual('ENABLED', capability['status'], family)
            self.assertEqual(1, capability['connection_count'], family)
            self.assertEqual(info['installation'],
                             capability['active_installation_id'], family)
            self.assertEqual('ENABLED', info['connection']['status'], family)
            self.assertEqual(info['installation'],
                             info['connection']['installation_id'], family)

    def _combined_member_fixture(self, family):
        if family == 'parser2':
            return ('stage', ORACLE['minimal-parser2.json'], ORACLE['trade.csv'].encode(),
                    ORACLE['parser2.json'])
        if family == 'snapshot':
            return ('stage', ORACLE['snapshot-t2-complete-minimal.json'],
                    ORACLE['snapshot-t2-complete.csv'].encode(),
                    ORACLE['snapshot-t2-complete-discovery.json'])
        if family == 'wealthsimple':
            return ('parse', (ROOT / 'examples/data/wealthsimple-holdings.csv').read_bytes())
        if family == 'bullbitcoin':
            return ('parse', (ROOT / 'examples/data/bull-orders.csv').read_bytes())
        raise KeyError(family)

    def _combined_book_part(self, part):
        families = ('parser2', 'snapshot') if part == 'mixed' else (
            'parser2', 'snapshot', 'wealthsimple', 'bullbitcoin')
        members_body = []
        for family in families:
            info = self.combined_info[family]
            members_body.append({
                'connection_id': info['connection']['id'], 'installation_id': info['installation'],
                'format_version': info['format_version'], 'declared_bytes': None})
        before = self.counts()
        result = self.create_set(members=members_body)
        for family, member in zip(families, result['members']):
            info = self.combined_info[family]
            spec = self._combined_member_fixture(family)
            if spec[0] == 'stage':
                self.stage_member(result, member, spec[1], spec[2], spec[3])
            else:
                self.ingest_raw_parsed(result, member, spec[1], profile=info['profile'],
                                       installation=info['installation'], descriptor=info['descriptor'])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(result['id'])
        self.assertEqual('READY', review['state'], review)
        response = self.accept(review, plan)
        self.assertEqual(200, response.status_code, response.text)
        return self.deltas(before, self.counts())

    def _assert_combined_inserted_rows(self, expected_rows, delta):
        self.assertEqual(expected_rows['accepted_inputs'], delta['accepted_inputs_delta'])
        self.assertEqual(expected_rows['accepted_plans'], delta['accepted_plans_delta'])
        self.assertEqual(expected_rows['activity_heads'], delta['activity_heads_delta'])
        self.assertEqual(expected_rows['snapshot_heads'], delta['snapshot_heads_delta'])
        self.assertEqual(expected_rows['source_revisions'], delta['source_revisions_delta'])
        self.assertEqual(expected_rows['lineage'], delta['lineage_delta'])
        self.assertEqual(expected_rows['mappings'], delta['mappings_delta'])
        self.assertEqual(expected_rows['authority_links'], delta['authority_links_delta'])
        self.assertEqual(expected_rows['foundation_accounts'], delta['foundation_accounts'])
        self.assertEqual(expected_rows['foundation_instruments'], delta['foundation_instruments'])
        self.assertEqual(expected_rows['foundation_issuers'], delta['foundation_issuers'])
        self.assertEqual(expected_rows['receipts'], delta['ACCEPT_receipts'])
        self.assertEqual(expected_rows['audit'], delta['ACCEPT_audit'])
        self.assertEqual(expected_rows['outbox'], delta['outbox'])

    def product_member(self, index):
        """Create a separate user/portfolio and connection through product routes."""
        from fastapi.testclient import TestClient
        from kurafolio.persistence.identity import IdentityStore
        from kurafolio.web_v2.auth import digest as auth_digest
        invite = secrets.token_urlsafe(32)
        operator = IdentityStore(self.configs['migration'], schema_mode='ingestion')
        try:
            operator.call('issue_invite_v1', auth_digest(invite))
        finally:
            operator.close()
        username = f'SyntheticMember{index}'
        passphrase = 'Synthetic import password 123'
        with TestClient(self.app, base_url='http://localhost',
                        client=(f'127.0.1.{index + 1}', 1234)) as member:
            status = member.get('/api/v2/auth/csrf')
            self.assertEqual(200, status.status_code, status.text)
            csrf = status.json()['csrf_token']
            registered = member.post(
                '/api/v2/auth/register',
                headers={'Origin': 'http://localhost', 'X-CSRF-Token': csrf},
                json={'invite_token': invite, 'username': username, 'password': passphrase})
            self.assertEqual(201, registered.status_code, registered.text)
            csrf = member.get('/api/v2/auth/csrf').json()['csrf_token']
            login = member.post(
                '/api/v2/auth/login',
                headers={'Origin': 'http://localhost', 'X-CSRF-Token': csrf},
                json={'username': username, 'password': passphrase})
            self.assertEqual(200, login.status_code, login.text)
            cookie = login.headers.get('set-cookie', '').split(';', 1)[0]
            self.assertTrue(cookie.startswith(self.settings.cookie_name + '='), cookie)
            csrf_token = login.json()['csrf_token']
            headers = {'Origin': 'http://localhost', 'X-CSRF-Token': csrf_token}
            realm = member.get('/api/v2/sources', headers=headers).json()['realm']
            common = dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm)
            enabled = member.put(
                f'/api/v2/sources/{self.plugin_id}/capabilities/FILE_IMPORT',
                headers=headers,
                json=common | dict(enabled=True, installation_id=self.installation))
            self.assertEqual(200, enabled.status_code, enabled.text)
            created = member.post(
                '/api/v2/source-connections', headers=headers,
                json=common | dict(operation_id=str(uuid.uuid4()), plugin_id=self.plugin_id,
                                   capability='FILE_IMPORT', installation_id=self.installation,
                                   display_label=f'Synthetic member {index}',
                                   parser_source_alias=None))
            self.assertEqual(201, created.status_code, created.text)
            return {'username': username, 'cookie': cookie, 'csrf': csrf_token,
                    'token': cookie.split('=', 1)[1],
                    'connection': created.json()['resource']['id']}

    def member_client(self, member):
        from fastapi.testclient import TestClient

        client = self.enterContext(TestClient(
            self.app, base_url='http://localhost', client=('127.0.1.2', 1234)))
        client.cookies.set(self.settings.cookie_name, member['token'])
        headers = {'Origin': self.settings.origin, 'X-CSRF-Token': member['csrf']}
        return client, headers

    def accept_member_fixture(self, member, client, headers, minimal, raw, discovery):
        created = client.post(
            '/api/v2/import-sets', headers=headers,
            json={'operation_id': str(uuid.uuid4()),
                  'members': self.new_set_body(member['connection'])})
        self.assertEqual(201, created.status_code, created.text)
        set_result = created.json()
        principal = self.app.state.auth.resolve(member['token'])
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery,
                          principal=principal)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        decisions = None
        if review['state'] == 'NEEDS_MAPPING':
            decisions = self.proposed_decisions(review)
            decided = client.put(
                f"/api/v2/import-sets/{set_result['id']}/decisions", headers=headers,
                json={'set_id': set_result['id'], 'decisions': decisions})
            self.assertEqual(202, decided.status_code, decided.text)
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'], review)
        self.assertIsNotNone(plan)
        confirmed = client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, confirmed.status_code, confirmed.text)
        return set_result, review, plan, confirmed, decisions, principal

    def open_client(self, password):
        from fastapi.testclient import TestClient

        self.settings = Settings(
            self.configs['identity'], self.configs['runtime'], self.key, 'http://localhost',
            schema_profile='ingestion', source_catalog=self.catalog,
            worker_role=self.roles['worker'], market_role=self.roles['market'])
        self.app = create_app(self.settings)
        self.client = self.enterContext(TestClient(self.app, base_url='http://localhost'))
        self.login('syntheticadmin', password)
        realm = self.client.get('/api/v2/sources').json()['realm']
        self.realm = realm
        common = dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm)
        response = self.client.put(
            f'/api/v2/sources/{self.plugin_id}/capabilities/FILE_IMPORT', headers=self.headers,
            json=common | dict(enabled=True, installation_id=self.installation))
        self.assertEqual(response.status_code, 200, response.text)
        alias = 'synthetic-bull' if getattr(self.descriptor, 'alias_policy', '') == 'required' else None
        response = self.client.post(
            '/api/v2/source-connections', headers=self.headers,
            json=common | dict(operation_id=str(uuid.uuid4()), plugin_id=self.plugin_id,
                               capability='FILE_IMPORT', installation_id=self.installation,
                               display_label='Synthetic', parser_source_alias=alias))
        self.assertEqual(response.status_code, 201, response.text)
        self.connection = response.json()['resource']
        self.connection_revision = self.connection['revision']
        self.create_body = dict(operation_id=str(uuid.uuid4()), members=[dict(
            connection_id=self.connection['id'], installation_id=self.installation,
            format_version=self.format_version, declared_bytes=None)])
        auth = self.app.state.auth
        self.principal = auth.resolve(self.client.cookies.get(self.settings.cookie_name))
        self.gateway = auth.imports

    def login(self, username, password):
        from kurafolio.web_v2.auth import digest

        auth = self.app.state.auth
        anonymous, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
        if username == 'syntheticadmin':
            auth.store.call('issue_anonymous_v1', digest(anonymous))
            target = auth.store.call('login_target_v1', username)
            auth.store.call('login_commit_v1', target['user_id'], target['credential_version'],
                            digest(anonymous), digest(token))
        self.client.cookies.set(self.settings.cookie_name, token)
        self.headers = {'Origin': self.settings.origin, 'X-CSRF-Token': auth.csrf(token)}

    def worker_sql(self):
        from kurafolio.ingestion.worker_sql import WorkerSQL

        if getattr(self, '_worker_sql', None) is None:
            database = self.database('worker', self.dbname, 'ingestion')
            self._worker_db = database
            self._worker_sql = WorkerSQL(database, WORKER)
        return self._worker_sql

    def set_connection_enabled(self, enabled):
        response = self.client.put(
            f"/api/v2/source-connections/{self.connection['id']}", headers=self.headers,
            json=dict(operation_id=str(uuid.uuid4()),
                      expected_revision=self.connection_revision, expected_realm=self.realm,
                      enabled=enabled, installation_id=self.installation,
                      display_label=self.connection['display_label']))
        self.assertEqual(response.status_code, 200, response.text)
        self.connection = response.json()['resource']
        self.connection_revision = self.connection['revision']

    def new_connection(self, label='Synthetic second'):
        realm = self.client.get('/api/v2/sources').json()['realm']
        response = self.client.post(
            '/api/v2/source-connections', headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
                  'plugin_id': 'synthetic.qa', 'capability': 'FILE_IMPORT',
                  'installation_id': self.installation, 'display_label': label,
                  'parser_source_alias': None})
        self.assertEqual(response.status_code, 201, response.text)
        return response.json()['resource']['id']

    def new_set_body(self, connection_id):
        return [dict(connection_id=connection_id, installation_id=self.installation,
                     format_version=self.format_version, declared_bytes=None)]

    def _trade_minimal(self, rows):
        base = deepcopy(ORACLE['minimal-parser2.json'])
        template = base['records'][0]
        records = []
        for index, row in enumerate(rows):
            record = deepcopy(template)
            record['local_id'] = str(index)
            record['identity'].update(
                source_id=row['id'], revision=row.get('revision', 'r1'),
                change=row.get('change', 'original'), revision_reason=row.get('reason'),
                parent=row.get('parent'))
            token = row['completed_at']
            record['event_time'] = _instant_dict(token, _fractional(token))
            lifecycle = record['lifecycle']
            lifecycle['created_at'] = _instant_dict(row['created_at'], _fractional(row['created_at']))
            lifecycle['completed_at'] = _instant_dict(token, _fractional(token))
            lifecycle['payin']['quantity'] = row['payin_cad'] or '0.00'
            lifecycle['payout']['quantity'] = row['payout_btc'] or '0.00000000'
            if 'lifecycle' in row:
                lifecycle.update(row['lifecycle'])
            if row.get('payin_cad') is None:
                record['acquisition_cost'] = None
                record['acquisition_cost_cad'] = None
            else:
                money = {'amount': row['payin_cad'], 'currency': row.get('currency', 'CAD')}
                record['acquisition_cost'] = deepcopy(money)
                record['acquisition_cost_cad'] = deepcopy(money)
            legs = record['legs']
            legs[0]['quantity'] = ('-' + row['payin_cad']) if row.get('payin_cad') is not None else (
                row.get('payment_leg', '0.00'))
            legs[1]['quantity'] = row['payout_btc'] or '0.00000000'
            if 'legs' in row:
                record['legs'] = deepcopy(row['legs'])
            if 'record' in row:
                record.update(row['record'])
            records.append(record)
        base['records'] = records
        base['coverage'][0]['time']['start'] = _instant_dict('2025-01-01T00:00:00+00:00')
        base['coverage'][0]['time']['end'] = _instant_dict('2027-01-01T00:00:00+00:00')
        if rows and rows[0].get('coverage_status'):
            base['coverage'][0]['status'] = rows[0]['coverage_status']
        if any(row.get('id_policy') for row in rows):
            base['provenance']['id_policy'] = rows[0]['id_policy']
        return base

    def _trade_parser2(self, rows, raw):
        base = deepcopy(ORACLE['parser2.json'])
        template = base['records'][0]
        base['evidence']['raw_sha256'] = sha(raw)
        records = []
        for row in rows:
            record = deepcopy(template)
            record['key']['source_id'] = row['id']
            record['key']['revision'] = row.get('revision', 'r1')
            token = row['completed_at']
            record['occurred_at'] = token
            lifecycle = record['lifecycle']
            lifecycle['created_at'] = row['created_at']
            lifecycle['completed_at'] = token
            lifecycle['payin']['quantity'] = row['payin_cad'] or '0.00'
            lifecycle['payout']['quantity'] = row['payout_btc'] or '0.00000000'
            if row.get('payin_cad') is not None:
                record['acquisition_cost']['amount'] = row['payin_cad']
                record['acquisition_cost_cad']['amount'] = row['payin_cad']
            record['legs'][0]['quantity'] = ('-' + row['payin_cad']) if row.get('payin_cad') is not None else (
                row.get('payment_leg', '0.00'))
            record['legs'][1]['quantity'] = row['payout_btc'] or '0.00000000'
            record['status'] = row.get('status', 'completed')
            if 'raw_record' in row:
                record.update(row['raw_record'])
            records.append(record)
        base['records'] = records
        base['coverage'][0]['start'] = '2025-01-01T00:00:00+00:00'
        base['coverage'][0]['end'] = '2027-01-01T00:00:00+00:00'
        if any(row.get('id_policy') for row in rows):
            base['evidence']['id_policy'] = rows[0]['id_policy']
        return base

    def _snapshot_minimal(self, source_id, as_of, items, *, revision=None,
                          coverage_revision=None, status='complete', change='original',
                          parent_snapshot=None, parent_coverage=None):
        base = deepcopy(ORACLE['snapshot-t2-complete-minimal.json'])
        template = base['records'][0]
        assets = {asset['ticker']: asset['local_id'] for asset in base['assets']}
        records = []
        position_ids = []
        for index, (ticker, quantity) in enumerate(items.items()):
            record = deepcopy(template)
            record['local_id'] = str(index)
            record['asset_local_id'] = assets[ticker]
            record['identity'].update(
                source_id=ticker, revision=revision or source_id,
                observation_id=source_id, change=change, parent=None,
                revision_reason='synthetic correction' if change == 'correction' else None)
            record['as_of'] = _instant_dict(as_of, _fractional(as_of))
            record['quantity'] = str(quantity)
            record['market_value'] = {'amount': str(quantity), 'currency': 'CAD'}
            record['unit_price'] = {'amount': '1.00', 'currency': 'CAD'}
            record['name'] = 'Synthetic ' + ticker
            records.append(record)
            position_ids.append(str(index))
        base['records'] = records
        base['coverage'][0].update(
            revision=coverage_revision or ('coverage-' + source_id),
            observation_id=source_id, status=status,
            time={'tag': 'point', 'at': _instant_dict(as_of, _fractional(as_of))})
        base['snapshots'][0].update(
            source_id=source_id, revision=revision or source_id,
            as_of=_instant_dict(as_of, _fractional(as_of)),
            position_local_ids=position_ids, coverage_local_ids=['0'],
            account_local_ids=['0'], parent=None)
        if parent_snapshot or parent_coverage:
            base['snapshots'][0]['parent'] = parent_snapshot
            base['coverage'][0]['parent'] = parent_coverage
        return base

    @staticmethod
    def _claim(kind, source_id, observation_id, revision, *, account='investment', record_kind='holdings'):
        if kind == 'coverage':
            return {'provider': 'synthetic.qa', 'source_account_key': account, 'kind': kind,
                    'source_id': source_id, 'observation_id': observation_id,
                    'revision': revision, 'record_kind': record_kind}
        if kind == 'snapshot':
            return {'provider': 'synthetic.qa', 'source_account_key': None, 'kind': kind,
                    'source_id': source_id, 'observation_id': '',
                    'revision': revision, 'record_kind': None}
        return {'provider': 'synthetic.qa', 'source_account_key': account, 'kind': kind,
                'source_id': source_id, 'observation_id': observation_id,
                'revision': revision, 'record_kind': None}

    def _trade_fixture(self, rows):
        raw = ('id,created_at,completed_at,payin_cad,payout_btc,unused\n' + ''.join(
            f"{row['id']},{row['created_at']},{row['completed_at']},"
            f"{row['payin_cad'] or ''},{row['payout_btc'] or ''},synthetic\n" for row in rows)).encode()
        return self._trade_minimal(rows), raw, self._trade_parser2(rows, raw)

    def premap_set(self):
        """Accept an empty-record set with the fixture accounts/assets to establish mappings."""
        minimal = deepcopy(ORACLE['minimal-parser2.json'])
        minimal['records'] = []
        minimal['coverage'] = []
        minimal['snapshots'] = []
        minimal['membership'] = None
        _, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'])
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual('READY', review['state'], review)
        return self.existing_targets(decisions)

    def accept_set(self, *, minimal, raw, discovery, connection=None, existing=None,
                   decide=True, expect_state=None, authorities=(), parents=(), accept=True,
                   prestate=None):
        def snapshot():
            if prestate is not None:
                prestate['rows'] = self.financial_rows()
                prestate['counts'] = self.counts()
        members = self.new_set_body(connection or self.connection['id'])
        set_result = self.create_set(members=members)
        snapshot()
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)
        snapshot()
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        if outcome != 'prepared':
            with self.owner_db.engine.begin() as conn:
                row = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                              id=set_result['id']).one()
            return set_result, {'state': row[0], 'refused': logs.output}, None, None, None
        preview_id, review, plan = self.preview(set_result['id'])
        decisions = None
        if review['state'] == 'NEEDS_MAPPING' and decide:
            authority_rows = []
            for item in authorities:
                kind, collection, local_id = item[:3]
                right_accepted = item[3] if len(item) > 3 else None
                right = (None if right_accepted is None else
                         {'form': 'accepted', 'accepted_revision_id': right_accepted})
                authority_rows.append({
                    'kind': kind, 'evidence_reference': 'synthetic-authority',
                    'left': {'form': 'incoming', 'member_id': set_result['members'][0]['id'],
                             'collection': collection, 'local_id': local_id},
                    'right': right})
            parent_rows = [{
                'member_id': set_result['members'][0]['id'], 'collection': collection,
                'local_id': local_id, 'parent_revision_id': parent_revision_id,
                'reason': reason} for collection, local_id, parent_revision_id, reason in parents]
            decisions = self.decide_proposed(set_result['id'], review, existing=existing,
                                            authorities=authority_rows, parents=parent_rows)
            snapshot()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                outcome = worker._prepare_once()
            if outcome != 'prepared':
                with self.owner_db.engine.begin() as conn:
                    row = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                  id=set_result['id']).one()
                return set_result, {'state': row[0], 'refused': logs.output}, None, None, decisions
            preview_id, review, plan = self.preview(set_result['id'])
        response = None
        if accept and review['state'] == 'READY' and plan is not None:
            response = self.accept(review, plan)
        return set_result, review, plan, response, decisions

    def accept_variant(self, variant_row, *, connection=None, existing=None):
        return self.accept_set(minimal=variant_row['minimal'], raw=variant_row['raw'],
                               discovery=variant_row['discovery'], connection=connection,
                               existing=existing)

    @staticmethod
    def existing_targets(decisions):
        return {(m['entity_kind'], m['local_id']): {
            'id': m['target']['id'], 'mode': 'existing', 'version': m['target']['version']}
            for m in decisions['mappings']}

    def create_set(self, *, members=None, expect=201):
        body = deepcopy(self.create_body)
        body['operation_id'] = str(uuid.uuid4())
        if members is not None:
            body['members'] = members
        response = self.client.post('/api/v2/import-sets', json=body, headers=self.headers)
        self.assertEqual(response.status_code, expect, response.text)
        return response.json() if response.status_code == 201 else response

    def stage_member(self, result, member, minimal, raw, discovery, *, principal=None):
        """Admit one already-normalized Minimal through the real gateway and worker functions."""
        from kurafolio.ingestion.codec import encode, validate

        ids = {'set_id': result['id'], 'member_id': member['id']}
        gateway = self.gateway
        principal = self.principal if principal is None else principal

        def gate(body):
            return gateway.call('reserve_member_v1', principal, ids | body,
                                deadline=time.monotonic() + 30)

        current = gate({'action': 'reserve', 'expected_set_revision': result['revision']})
        token = secrets.token_hex(32)
        raw = bytes(raw)
        raw_digest = sha(raw)
        discovery_bytes = cjson(discovery)
        discovery_digest = sha(discovery_bytes)
        metadata = gate({'action': 'bind', 'fence': current['fence'], 'raw_sha256': raw_digest,
                         'raw_bytes': len(raw),
                         'handoff_token_digest': sha(bytes.fromhex(token))})
        context = base64.b64decode(metadata['context_unpadded_base64'] + '===')
        child = json.loads(context)
        if 'parser_context' in child:
            pins = child['parser_context']
            evidence_reference = pins['source_reference']
            evidence_at = _instant_dict(pins['evidence_at'], _fractional(pins['evidence_at']))
        else:
            evidence_reference = child['evidence_reference']
            evidence_at = deepcopy(child['evidence_at'])
        stage = deepcopy(minimal)
        stage['provenance'].update(
            evidence_reference=evidence_reference, evidence_at=evidence_at,
            installation_id=child['installation_id'], image_digest=child['image_digest'],
            raw_sha256=raw_digest, discovery_sha256=discovery_digest,
            wrapper_profile_digest=child['wrapper_profile_digest'],
            format_selection=child['format_version'],
            export_version=child['format_version'])
        stage_bytes = encode(validate(stage, 'Minimal'))
        request = {**ids, 'version': 1, 'realm_digest': metadata['realm_digest'],
                   'credential_epoch': '1', 'job_id': metadata['job_id'],
                   'fence': metadata['fence'], 'work_kind': 'normalize'}
        sql = self.worker_sql()
        sql.call('claim_member_v1', dict(
            request, request_id=str(uuid.uuid4()), raw_digest=raw_digest,
            context_digest=sha(context)), token=token)
        sql.call('admit_stage_v1', dict(
            request, request_id=str(uuid.uuid4()), raw_digest=raw_digest,
            stage_digest=sha(stage_bytes), discovery_digest=discovery_digest,
            payload_bytes=len(stage_bytes)), stage_bytes, token=token)
        now = datetime.now(UTC).replace(microsecond=0)
        proof = {'job_id': metadata['job_id'], 'fence': metadata['fence'], 'state': 'not_created',
                 'launcher_instance_id': str(uuid.uuid4()), 'proof_digest': '1' * 64,
                 'checked_at': _instant_dict(now.isoformat())}
        sql.call('finish_member_v1', dict(
            request, request_id=str(uuid.uuid4()), outcome='stage_admitted',
            cleanup_proofs=[proof], error_code=None), token=token)
        self._worker_context = metadata['realm_digest']
        return metadata, stage

    def stage_fixture(self, result, member, minimal_name, raw_name, discovery_name,
                      *, raw_bytes=None, discovery_override=None, minimal_override=None):
        minimal = deepcopy(ORACLE[minimal_name]) if minimal_override is None else deepcopy(minimal_override)
        raw = ORACLE[raw_name].encode() if raw_bytes is None else raw_bytes
        discovery = (ORACLE[discovery_name] if discovery_override is None
                     else discovery_override)
        return self.stage_member(result, member, minimal, raw, discovery)

    def ingest_raw_parsed(self, result, member, raw, *, profile=None, installation=None,
                          descriptor=None):
        """Drive the real worker normalize path with the in-process child adapter."""
        from types import SimpleNamespace
        from test_postgres_worker import _InProcessLauncher, _Inline, _metadata
        from kurafolio.ingestion.worker import ImportWorker

        profile = self.profile if profile is None else profile
        installation = self.installation if installation is None else installation
        descriptor = self.descriptor if descriptor is None else descriptor

        ids = {'set_id': result['id'], 'member_id': member['id']}

        def gate(body):
            return self.gateway.call('reserve_member_v1', self.principal, ids | body,
                                     deadline=time.monotonic() + 30)

        current = gate({'action': 'reserve', 'expected_set_revision': result['revision']})
        token = secrets.token_hex(32)
        raw = bytes(raw)
        bound = gate({'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
                      'raw_bytes': len(raw),
                      'handoff_token_digest': sha(bytes.fromhex(token))})
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        meta = _metadata(context, raw, token, bound['realm_digest'], result['id'], member['id'],
                         fence=bound['fence'])
        launcher = _InProcessLauncher(meta)
        instance = ImportWorker(
            SimpleNamespace(realm_digest=bound['realm_digest'], journal_directory=self.journal,
                            credential_epoch='1', instance_id=INSTANCE),
            sql=self.worker_sql(), launcher=launcher, profiles=[profile],
            descriptors=[(installation, primitive(descriptor))])
        instance._executor = _Inline()
        ack = instance.handoff(meta, context, raw)
        instance._executor.run()
        self._worker_context = bound['realm_digest']
        return ack, bound

    def book_parsed(self, raw):
        set_result = self.create_set()
        ack, bound = self.ingest_raw_parsed(set_result, set_result['members'][0], raw)
        self.last_raw_ack = ack
        self.last_raw_bound = bound
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        self.assertEqual(outcome, 'prepared', logs.output)
        preview_id, review, plan = self.preview(set_result['id'])
        states = [review['state']]
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                self.assertEqual('prepared', worker._prepare_once(), logs.output)
            preview_id, review, plan = self.preview(set_result['id'])
            states.append(review['state'])
        self.last_book_states = states
        response = None
        if review['state'] == 'READY' and plan is not None:
            response = self.accept(review, plan)
        return set_result, review, plan, response

    def worker(self):
        from types import SimpleNamespace
        from kurafolio.ingestion.worker import ImportWorker

        instance = ImportWorker(
            SimpleNamespace(realm_digest=self._worker_context, journal_directory=self.journal,
                            credential_epoch='1'),
            sql=self.worker_sql(), profiles=[self.profile], descriptors=[])
        return instance

    def preview(self, set_id):
        with self.owner_db.engine.begin() as conn:
            row = execute(conn, """SELECT v.id::text, v.review_bytes, v.plan_bytes
                FROM wl_ingestion.previews v JOIN wl_ingestion.sets s
                ON s.id=v.set_id AND s.revision=v.set_revision
                WHERE s.id=:id ORDER BY v.created_at DESC LIMIT 1""", id=set_id).one()
        review = json.loads(bytes(row[1]))
        return row[0], review, (None if row[2] is None else json.loads(bytes(row[2])))

    def proposed_decisions(self, review, *, operation=None, omit=(), existing=None,
                           prefer='existing', authorities=(), parents=()):
        chosen = {}
        for row in review['content']['rows']:
            if row['type'] != 'target_candidate':
                continue
            candidate = row['candidate']
            if existing:
                target = existing.get((candidate['entity_kind'], candidate['local_id']))
                if target is not None:
                    candidate = dict(candidate, target=target)
            key = (candidate['member_id'], candidate['entity_kind'], candidate['local_id'])
            if key in omit or (candidate['entity_kind'], candidate['local_id']) in omit:
                continue
            current = chosen.get(key)
            if current is None:
                chosen[key] = candidate
            elif prefer == 'existing' and candidate['target']['mode'] == 'existing':
                chosen[key] = candidate
            elif prefer == 'proposed' and current['target']['mode'] != 'proposed' \
                    and candidate['target']['mode'] == 'proposed':
                chosen[key] = candidate
        candidates = list(chosen.values())
        return {
            'version': 1, 'operation_id': operation or str(uuid.uuid4()),
            'expected_set_revision': review['set_revision'],
            'mappings': [{k: c[k] for k in ('member_id', 'entity_kind', 'local_id', 'target')}
                         for c in candidates],
            'new_entities': [{'member_id': c['member_id'], 'kind': c['entity_kind'],
                              'local_id': c['local_id'], 'id': c['target']['id'],
                              'version': c['target']['version']}
                             for c in candidates if c['target']['mode'] == 'proposed'],
            'authorities': list(authorities), 'parents': list(parents),
        }

    def decide_proposed(self, set_id, review, *, operation=None, omit=(), existing=None,
                        prefer='existing', authorities=(), parents=(), principal=None):
        decisions = self.proposed_decisions(
            review, operation=operation, omit=omit, existing=existing, prefer=prefer,
            authorities=authorities, parents=parents)
        self.gateway.call('decide_set_v1', self.principal if principal is None else principal,
                          {'set_id': set_id, 'decisions': decisions},
                          deadline=time.monotonic() + 30)
        return decisions

    def accept(self, review, plan, operation=None):
        return self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm",
            json={'operation_id': operation or str(uuid.uuid4()),
                  'preview_digest': codec.digest(plan)},
            headers=self.headers)

    def accept_direct(self, review, plan, operation=None, deadline_seconds=20):
        return self.gateway.call('accept_preview_v1', self.principal, {
            'operation_id': operation or str(uuid.uuid4()),
            'preview_digest': codec.digest(plan), 'preview_id': review['id']},
            deadline=time.monotonic() + deadline_seconds)

    def cancel_direct(self, set_result, operation=None):
        return self.gateway.call('cancel_set_v1', self.principal, {
            'operation_id': operation or str(uuid.uuid4()),
            'expected_set_revision': set_result['revision'],
            'set_id': set_result['id']}, deadline=time.monotonic() + 20)

    def admin_target_sql(self, statement, params=None):
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            cursor = conn.execute(statement, params)
            return cursor.fetchall() if cursor.description is not None else None

    def financial_rows(self):
        with self.owner_db.engine.begin() as conn:
            result = {}
            for table in ('accepted_inputs', 'accepted_plans', 'source_revisions', 'lineage',
                          'activity_heads', 'snapshot_heads', 'mappings', 'authority_links',
                          'receipts', 'audit', 'outbox'):
                result[table] = execute(conn, f'SELECT to_jsonb(t)::text FROM wl_ingestion.{table} t ORDER BY 1').scalars().all()
            result['roots'] = execute(conn, 'SELECT pg_catalog.jsonb_build_array(accepted_generation,mapping_generation,control_generation)::text FROM wl_ingestion.roots ORDER BY 1').scalars().all()
            for table in ('accounts', 'instruments', 'issuers'):
                result[table] = execute(conn, f'SELECT to_jsonb(t)::text FROM wl_pg.{table} t ORDER BY 1').scalars().all()
            return result

    def ensure_fault_objects(self):
        """A07-22 test-only fault objects live in public, outside every inventoried schema.

        Deviation documented in results: statement-level AFTER INSERT OR UPDATE triggers
        cover both inserted and updated statement targets; a control table selects one
        relation and a sequence records trigger firing even when the transaction aborts.
        """
        self.admin_target_sql("""
            CREATE TABLE IF NOT EXISTS public._imp007g_fault_target(
              relation text PRIMARY KEY, remaining integer NOT NULL DEFAULT 0,
              sqlstate text NOT NULL DEFAULT '22023', fail_count integer NOT NULL DEFAULT 0,
              use_seq boolean NOT NULL DEFAULT false);
            CREATE SEQUENCE IF NOT EXISTS public._imp007g_fault_seq;
            CREATE OR REPLACE FUNCTION public._imp007g_fault_v1() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
            DECLARE r record; n bigint; relation_name text;
            BEGIN
              relation_name:=TG_TABLE_SCHEMA||'.'||TG_TABLE_NAME;
              SELECT * INTO r FROM public._imp007g_fault_target WHERE relation=relation_name;
              IF NOT FOUND THEN RETURN NULL; END IF;
              IF r.use_seq THEN
                n:=nextval('public._imp007g_fault_seq');
                IF n<=r.fail_count THEN
                  IF r.sqlstate='40001' THEN RAISE EXCEPTION 'import_invalid' USING ERRCODE='40001';
                  ELSIF r.sqlstate='40P01' THEN RAISE EXCEPTION 'import_invalid' USING ERRCODE='40P01';
                  ELSE RAISE EXCEPTION 'import_invalid' USING ERRCODE='22023'; END IF;
                END IF;
              ELSIF r.remaining<>0 THEN
                PERFORM nextval('public._imp007g_fault_seq');
                RAISE EXCEPTION 'imp007g_injected_fault' USING ERRCODE='22023';
              END IF;
              RETURN NULL;
            END $$;
        """)

    @staticmethod
    def _relation(text):
        return text if '.' in text else 'wl_ingestion.' + text

    def install_fault_trigger(self, relation, *, attempt_code=None, fail_count=0, remaining=-1):
        """Install an AFTER INSERT OR UPDATE statement trigger used only in this test database."""
        self.ensure_fault_objects()
        relation = self._relation(relation)
        table = relation.split('.', 1)[1]
        self.admin_target_sql(
            f'DROP TRIGGER IF EXISTS imp007g_fault ON {relation};'
            f'CREATE TRIGGER imp007g_fault AFTER INSERT OR UPDATE ON {relation} '
            'FOR EACH STATEMENT EXECUTE FUNCTION public._imp007g_fault_v1();')
        self.admin_target_sql(
            'INSERT INTO public._imp007g_fault_target(relation,remaining,sqlstate,fail_count,use_seq) '
            'VALUES(%s,%s,%s,%s,%s) ON CONFLICT (relation) DO UPDATE SET remaining=EXCLUDED.remaining,'
            'sqlstate=EXCLUDED.sqlstate,fail_count=EXCLUDED.fail_count,use_seq=EXCLUDED.use_seq',
            (relation, remaining, '22023' if attempt_code is None else attempt_code,
             fail_count, attempt_code is not None))

    def remove_fault_triggers(self, relations):
        for relation in relations:
            relation = self._relation(relation)
            self.admin_target_sql(f'DROP TRIGGER IF EXISTS imp007g_fault ON {relation};')
        self.admin_target_sql('DROP FUNCTION IF EXISTS public._imp007g_fault_v1();'
                              'DROP TABLE IF EXISTS public._imp007g_fault_target;'
                              'DROP SEQUENCE IF EXISTS public._imp007g_fault_seq;')

    def fault_sequence(self):
        rows = self.admin_target_sql("SELECT last_value,is_called FROM public._imp007g_fault_seq")
        return (0 if not rows or not rows[0][1] else int(rows[0][0]))

    def gateway_call_direct(self, function, payload, *, deadline=20):
        """Call one gateway function in a gateway-role transaction and surface SQLSTATE."""
        import psycopg
        from kurafolio.persistence.identity import REALM_KEYS
        realm = dict(zip(REALM_KEYS, self.principal.realm))
        catalog = self.app.state.auth.imports.catalog_digest
        with psycopg.connect(self.conninfo('gateway', self.dbname), autocommit=False) as conn:
            with conn.transaction():
                return conn.execute(
                    "SELECT wl_ingestion." + function + "(%s::text,%s::uuid,%s::bigint,%s::jsonb,%s::text,%s::jsonb)",
                    (self.principal.session_digest, self.principal.user_id,
                     self.principal.credential_version, json.dumps(realm), catalog,
                     json.dumps(payload, sort_keys=True, separators=(',', ':')))).fetchone()[0]

    def snapshot_structure_digest(self):
        from kurafolio.persistence.ingestion_migration import _structure_digest
        with self.owner_db.engine.begin() as conn:
            return _structure_digest(conn, self.roles['runtime'])

    def _admit_unvalidated(self, minimal_stage, *, raw, discovery, set_result=None):
        """Drive a canonical Minimal through product admit_stage_v1 without client validation."""
        if set_result is None:
            set_result = self.create_set()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw),
            'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        child = json.loads(context)
        pins = child.get('parser_context', child)
        evidence_reference = pins.get('source_reference', child.get('evidence_reference'))
        raw_at = pins.get('evidence_at', child.get('evidence_at'))
        evidence_at = (_instant_dict(raw_at, _fractional(raw_at))
                       if isinstance(raw_at, str) else deepcopy(raw_at))
        stage = deepcopy(minimal_stage)
        discovery_bytes = cjson(discovery)
        stage['provenance'].update(
            evidence_reference=evidence_reference, evidence_at=evidence_at,
            installation_id=child['installation_id'], image_digest=child['image_digest'],
            raw_sha256=sha(raw), discovery_sha256=sha(discovery_bytes),
            wrapper_profile_digest=child['wrapper_profile_digest'],
            format_selection=child['format_version'],
            export_version=child['format_version'])
        stage_bytes = codec.encode(stage)
        request = {**ids, 'version': 1, 'realm_digest': bound['realm_digest'],
                   'credential_epoch': '1', 'job_id': bound['job_id'],
                   'fence': bound['fence'], 'work_kind': 'normalize'}
        sql = self.worker_sql()
        sql.call('claim_member_v1', dict(
            request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
            context_digest=sha(context)), token=token)
        return set_result, sql.call('admit_stage_v1', dict(
            request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
            stage_digest=sha(stage_bytes), discovery_digest=sha(discovery_bytes),
            payload_bytes=len(stage_bytes)), stage_bytes, token=token)

    def book(self, minimal_name=None, raw_name=None, discovery_name=None, *, family=None,
             minimal=None, raw=None, discovery=None, members=None, decide=True):
        """Upload-free admission of one or more fixtures; returns (set result, review, plan, response)."""
        set_result = self.create_set(members=members)
        for member in set_result['members']:
            if minimal_name is not None:
                self.stage_fixture(set_result, member, minimal_name, raw_name, discovery_name)
            else:
                self.stage_member(
                    set_result, member, minimal,
                    raw if raw is not None else ORACLE['trade.csv'].encode(),
                    discovery if discovery is not None else ORACLE['parser2.json'])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        self.assertEqual(outcome, 'prepared', logs.output)
        preview_id, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING' and decide:
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                outcome = worker._prepare_once()
            self.assertEqual(outcome, 'prepared', logs.output)
            preview_id, review, plan = self.preview(set_result['id'])
        response = None
        if review['state'] == 'READY' and plan is not None:
            response = self.accept(review, plan)
        return set_result, review, plan, response

    def counts(self):
        with self.owner_db.engine.begin() as conn:
            result = {}
            for table in FINANCIAL_TABLES:
                result[table] = execute(conn, f'SELECT count(*) FROM wl_ingestion.{table}').scalar_one()
            result['all_receipts'] = result['receipts']
            result['all_audit'] = result['audit']
            result['receipts'] = execute(conn, "SELECT count(*) FROM wl_ingestion.receipts WHERE operation_kind='ACCEPT'").scalar_one()
            result['audit'] = execute(conn, "SELECT count(*) FROM wl_ingestion.audit WHERE action IN ('ACCEPTED','NO_CHANGE')").scalar_one()
            roots = execute(conn, """SELECT accepted_generation,mapping_generation,control_generation
                FROM wl_ingestion.roots WHERE tenant_id=:t AND portfolio_id=:p""",
                            t=self.tenant, p=self.portfolio).one_or_none()
            result['accepted_generation'] = roots[0] if roots else 0
            result['mapping_generation'] = roots[1] if roots else 0
            result['control_generation'] = roots[2] if roots else 0
            result['accounts'] = execute(conn, 'SELECT count(*) FROM wl_pg.accounts').scalar_one()
            result['instruments'] = execute(conn, 'SELECT count(*) FROM wl_pg.instruments').scalar_one()
            result['issuers'] = execute(conn, 'SELECT count(*) FROM wl_pg.issuers').scalar_one()
            return result

    def deltas(self, before, after):
        delta = {key + '_delta': after[key] - before[key] for key in (
            'accepted_inputs', 'accepted_plans', 'source_revisions', 'lineage', 'activity_heads',
            'snapshot_heads', 'mappings', 'authority_links', 'receipts', 'audit', 'outbox',
            'accepted_generation', 'mapping_generation', 'control_generation')}
        delta.update({
            'ACCEPT_receipts': after['receipts'] - before['receipts'],
            'ACCEPT_audit': after['audit'] - before['audit'],
            'outbox': after['outbox'] - before['outbox'],
            'accepted_financial_rows': sum(after[key] - before[key] for key in
                                           ('source_revisions', 'activity_heads',
                                            'snapshot_heads', 'mappings', 'authority_links')),
            'foundation_accounts': after['accounts'] - before['accounts'],
            'foundation_instruments': after['instruments'] - before['instruments'],
            'foundation_issuers': after['issuers'] - before['issuers'],
        })
        return delta

    def assert_delta_zero(self, before, after):
        zero = self.deltas(before, after)
        for key in ('accepted_inputs_delta', 'accepted_plans_delta', 'source_revisions_delta',
                    'lineage_delta', 'activity_heads_delta', 'snapshot_heads_delta', 'mappings_delta',
                    'authority_links_delta', 'receipts_delta', 'audit_delta', 'outbox_delta',
                    'accepted_generation_delta', 'mapping_generation_delta',
                    'ACCEPT_receipts', 'ACCEPT_audit', 'outbox', 'accepted_financial_rows',
                    'foundation_accounts', 'foundation_instruments', 'foundation_issuers'):
            self.assertEqual(0, zero[key], key)

    def assert_financial_prestate(self, before_rows, before_counts=None):
        self.assertEqual(before_rows, self.financial_rows())
        if before_counts is not None:
            self.assert_delta_zero(before_counts, self.counts())

    def plan_items(self, plan):
        """Map source position IDs to quantity tokens from a plan's accepted record revisions."""
        ids = [f['accepted_revision_id'] for f in plan['facts'] if f['collection'] == 'records']
        if not ids:
            return {}
        with self.owner_db.engine.begin() as conn:
            rows = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                FROM wl_ingestion.source_revisions WHERE id = ANY(CAST(:ids AS uuid[]))""", ids=ids).scalars().all()
        return {json.loads(row)['identity']['source_id']: json.loads(row)['quantity'] for row in rows}

    def snapshot_heads(self):
        with self.owner_db.engine.begin() as conn:
            rows = execute(conn, """SELECT
                pg_catalog.convert_from(latest.typed_bytes,'UTF8'),
                CASE WHEN h.complete_base_revision_id IS NULL THEN NULL ELSE
                  pg_catalog.convert_from(base.typed_bytes,'UTF8') END
                FROM wl_ingestion.snapshot_heads h
                JOIN wl_ingestion.source_revisions latest
                  ON (latest.tenant_id,latest.portfolio_id,latest.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)
                LEFT JOIN wl_ingestion.source_revisions base
                  ON (base.tenant_id,base.portfolio_id,base.id)=(h.tenant_id,h.portfolio_id,h.complete_base_revision_id)
                ORDER BY 1""").all()
        return [(json.loads(latest)['source_id'],
                 None if base is None else json.loads(base)['source_id']) for latest, base in rows]

    @contextmanager
    def clock_at(self, token):
        """Pin the product's SQL clock function to one instant in this disposable DB."""
        import psycopg
        value = token.isoformat() if hasattr(token, 'isoformat') else str(token)
        before_digest = self.snapshot_structure_digest()
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            original = conn.execute(
                "SELECT pg_get_functiondef('wl_identity._clock_timestamp_v1()'::regprocedure)").fetchone()[0]
        self.admin_target_sql(
            "CREATE OR REPLACE FUNCTION wl_identity._clock_timestamp_v1() RETURNS pg_catalog.timestamptz "
            "LANGUAGE sql VOLATILE SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS "
            "$$ SELECT TIMESTAMPTZ '" + value + "' $$")
        try:
            yield
        finally:
            self.admin_target_sql(original)
            self.assertEqual(before_digest, self.snapshot_structure_digest())

    def finalize_restored_target(self, target_db):
        """Attempt the IMP-109 operator finalize-ingestion-restore command."""
        secret = self.path / ('finalize-' + uuid.uuid4().hex[:8] + '.conninfo')
        descriptor = os.open(secret, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(self.conninfo('migration', target_db).encode())
        result = subprocess.run(
            [sys.executable, '-m', 'kurafolio.web_v2', 'operator',
             'finalize-ingestion-restore', '--secret-file', str(secret),
             '--key-file', str(self.key_path), '--runtime-role', self.roles['runtime'],
             '--identity-role', self.roles['gateway'], '--worker-role', self.roles['worker']],
            cwd=str(ROOT), env={**os.environ, 'PYTHONPATH': 'src'},
            capture_output=True, text=True, timeout=60)
        self.finalize_stderr = result.stderr
        if result.returncode:
            raise AssertionError('IMP-109 missing: operator finalize-ingestion-restore is unavailable: '
                                 + result.stderr.strip()[:240])
        return json.loads(result.stdout)

    def activate_restored_target(self, target_db):
        """Drive product activate-ingestion after IMP-109 finalization succeeds."""
        from kurafolio.ingestion import activation_inputs
        from kurafolio.persistence.ingestion_activation import activate_ingestion
        from test_ingestion_activation import PEER, RUNTIME_DIGEST, WORKER, receipt
        catalog_bytes, wrapper_digest = activation_inputs.wrapper_catalog([self.profile])
        ready = receipt(datetime.now(UTC), image_digests=sorted({self.profile['image_digest']}))
        return activate_ingestion(
            self.database('migration', target_db, 'ingestion'),
            runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
            worker_role=self.roles['worker'], market_role=self.roles['market'],
            key_digest=self.key_digest,
            catalog_bytes=catalog_bytes, catalog_digest=wrapper_digest,
            runtime_digest=RUNTIME_DIGEST, installation_ids={self.installation},
            worker_id=WORKER, peer_identity=PEER, credential_epoch=1, readiness=ready)

    @contextmanager
    def restored_app(self, target_db):
        """Yield a real API client and auth/CSRF headers for a finalized restored target."""
        from fastapi.testclient import TestClient
        settings = Settings(
            self.make_config('identity', target_db), self.make_config('runtime', target_db),
            self.key, 'http://localhost', schema_profile='ingestion',
            source_catalog=self.catalog, worker_role=self.roles['worker'],
            market_role=self.roles['market'])
        app = create_app(settings)
        client = TestClient(app, base_url='http://localhost', raise_server_exceptions=False)
        try:
            auth = app.state.auth
            anonymous, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            auth.store.call('issue_anonymous_v1', auth_digest(anonymous))
            target = auth.store.call('login_target_v1', 'syntheticadmin')
            auth.store.call('login_commit_v1', target['user_id'], target['credential_version'],
                            auth_digest(anonymous), auth_digest(token))
            client.cookies.set(settings.cookie_name, token)
            headers = {'Origin': 'http://localhost', 'X-CSRF-Token': auth.csrf(token)}
            yield client, settings, auth, headers
        finally:
            client.close()
            try:
                app.state.auth.close()
            except Exception:
                pass

    def restored_target_response(self, target_db, cookie=None, *, method='GET',
                                 path='/api/v2/import-sets', json_body=None, headers=None):
        """Drive the real API against a restored target and return status/body."""
        from fastapi.testclient import TestClient
        settings = Settings(
            self.make_config('identity', target_db), self.make_config('runtime', target_db),
            self.key, 'http://localhost', schema_profile='ingestion',
            source_catalog=self.catalog, worker_role=self.roles['worker'],
            market_role=self.roles['market'])
        try:
            app = create_app(settings)
        except Exception as error:
            if getattr(error, 'code', None) == 'instance_not_ready':
                return None, {'error': {'code': 'instance_not_ready'}, 'stage': 'create_app'}
            raise
        try:
            with TestClient(app, base_url='http://localhost', raise_server_exceptions=False) as client:
                request_headers = {'Origin': 'http://localhost'}
                if headers:
                    request_headers.update(headers)
                if cookie:
                    request_headers['Cookie'] = self.settings.cookie_name + '=' + cookie
                if method == 'POST':
                    response = client.post(path, headers=request_headers, json=json_body)
                else:
                    response = client.get(path, headers=request_headers)
                try:
                    body = response.json()
                except Exception:
                    body = {}
                return response.status_code, body
        finally:
            try:
                app.state.auth.close()
            except Exception:
                pass


def _fractional(token):
    if '.' not in token:
        return 0
    fraction = token.split('.', 1)[1]
    for suffix in ('Z', '+', '-'):
        if suffix in fraction:
            fraction = fraction.split(suffix, 1)[0]
    return len(fraction)


@unittest.skipUnless(OPTIONAL_IMPORTS_AVAILABLE and os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL acceptance with optional dependencies')
class Imp007gBookingPostgresTests(Imp007gBase):
    def test_a07_01_parser2_first_use_books_expected_counts(self):
        """A07-01; AC-IMP-007G-01, AC-IMP-007G-06: parser2 first use reaches READY and books once."""
        self.provision('parser2')
        before = self.counts()
        set_result, review, plan, response = self.book(
            'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(response.status_code, 200, response.text)
        after = self.counts()
        delta = self.deltas(before, after)
        derived = expected('A07-01', 'first_use')
        self.assertEqual(derived['foundation_accounts'], delta['foundation_accounts'])
        self.assertEqual(derived['foundation_instruments'], delta['foundation_instruments'])
        self.assertEqual(derived['mappings'], delta['mappings_delta'])
        self.assertEqual(derived['source_revisions'], delta['source_revisions_delta'])
        self.assertEqual(derived['activity_heads'], delta['activity_heads_delta'])
        self.assertEqual(derived['snapshot_heads'], delta['snapshot_heads_delta'])
        self.assertEqual(derived['lineage'], delta['lineage_delta'])
        self.assertEqual(1, delta['ACCEPT_receipts'])
        self.assertEqual(1, delta['outbox'])
        self.assertEqual(1, delta['accepted_generation_delta'])
        self.assertEqual(1, delta['mapping_generation_delta'])

    def test_a07_01_public_examples_book_expected_counts(self):
        """A07-01; AC-IMP-007G-01, AC-IMP-007G-06: public Wealthsimple and Bull examples book."""
        for family, name in (('wealthsimple', 'WS'), ('bullbitcoin', 'Bull')):
            with self.subTest(family=family):
                self.provision(family)
                raw = (ROOT / 'examples/data' /
                       ('wealthsimple-holdings.csv' if family == 'wealthsimple'
                        else 'bull-orders.csv')).read_bytes()
                set_result, review, plan, response = self.book_parsed(raw)
                self.assertEqual(['NEEDS_MAPPING', 'READY'], self.last_book_states)
                self.assertEqual('READY', review['state'], review)
                self.assertEqual(200, response.status_code, response.text)
                delta = self.deltas({key: 0 for key in (
                    'accepted_inputs', 'accepted_plans', 'source_revisions', 'lineage',
                    'activity_heads', 'snapshot_heads', 'mappings', 'authority_links',
                    'receipts', 'audit', 'outbox', 'accepted_generation', 'mapping_generation',
                    'control_generation', 'accounts', 'instruments', 'issuers')}, self.counts())
                derived = expected('A07-01', name)
                self.assertEqual(derived['accounts'], delta['foundation_accounts'])
                self.assertEqual(derived['instruments'], delta['foundation_instruments'])
                self.assertEqual(derived['new_mapping_rows'], delta['mappings_delta'])
                self.assertEqual(derived['source_revisions'], delta['source_revisions_delta'])
                self.assertEqual(derived['ACCEPT_receipts'], delta['ACCEPT_receipts'])
                self.assertEqual(derived['outbox'], delta['outbox'])
                with self.owner_db.engine.begin() as conn:
                    records = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                        FROM wl_ingestion.source_revisions WHERE collection='records'""").scalars().all()
                    active = execute(conn, """SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8')
                        FROM wl_ingestion.activity_heads h JOIN wl_ingestion.source_revisions sr
                          ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                        WHERE h.active""").scalars().all()
                    heads = execute(conn, """SELECT latest_revision_id IS NOT NULL,
                        complete_base_revision_id IS NOT NULL FROM wl_ingestion.snapshot_heads""").all()
                    snapshots = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                        WHERE collection='snapshots'""").scalar_one()
                    crypto_instruments = execute(conn, """SELECT count(*) FROM wl_pg.instruments
                        WHERE kind='CRYPTO'""").scalar_one()
                if name == 'WS':
                    self.assertEqual(derived['positions'], len(records))
                    self.assertEqual(derived['snapshot_heads'], delta['snapshot_heads_delta'])
                    self.assertEqual(derived['snapshot_heads'], len(heads))
                    self.assertEqual(derived['complete_base_heads'],
                                     sum(1 for _, complete in heads if complete))
                    self.assertEqual(derived['activity_heads'], delta['activity_heads_delta'])
                    self.assertEqual(0, len(active))
                    self.assertEqual(0, int(crypto_instruments))
                else:
                    self.assertEqual(derived['activity_heads'], delta['activity_heads_delta'])
                    self.assertEqual(derived['activity_heads'], len(active))
                    self.assertEqual(derived['eligible_BUYs'],
                                     sum(1 for row in active if json.loads(row)['kind'] == 'BUY'))
                    self.assertEqual(0, delta['snapshot_heads_delta'])
                    self.assertEqual(0, int(snapshots))
                    self.assertEqual([], heads)
                    self.assertEqual(derived['activity_heads'], len(records))

    def test_a07_01_native_first_use_sql_admission_books_expected_counts(self):
        """A07-01; AC-IMP-007G-01, AC-IMP-007G-06: native first-use SQL admission counts."""
        self.provision('native')
        set_result = self.create_set()
        member = set_result['members'][0]
        self.stage_fixture(set_result, member, 'minimal-native.json', 'trade.csv',
                           'native-discovery.json')
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            outcome = worker._prepare_once()
        self.assertEqual('prepared', outcome)
        preview_id, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            preview_id, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'])
        response = self.accept(review, plan)
        self.assertEqual(200, response.status_code, response.text)
        after = self.counts()
        derived = expected('A07-01', 'native_first_use')
        self.assertEqual(derived['source_revisions'], after['source_revisions'])
        self.assertEqual(derived['lineage'], after['lineage'])

    def test_a07_01_combined_mixed_and_four_member_sets_imp_133(self):
        """A07-01; AC-IMP-007G-01; AC-IMP-133-02, AC-IMP-133-03, AC-IMP-133-04, AC-IMP-133-07: exact mixed/four-member booking."""
        mixed_expected = expected('A07-01', 'mixed')
        self.provision_combined()
        self._assert_combined_active()
        mixed_delta = self._combined_book_part('mixed')
        self._assert_combined_inserted_rows(mixed_expected['inserted_rows'], mixed_delta)
        self.assertEqual(mixed_expected['accepted_generation_delta'],
                         mixed_delta['accepted_generation_delta'])
        self.assertEqual(mixed_expected['mapping_generation_delta'],
                         mixed_delta['mapping_generation_delta'])
        four_expected = expected('A07-01', 'four')
        self.provision_combined()
        self._assert_combined_active()
        four_delta = self._combined_book_part('four')
        self._assert_combined_inserted_rows(four_expected['inserted_rows'], four_delta)
        self.assertEqual(four_expected['accepted_generation_delta'],
                         four_delta['accepted_generation_delta'])
        self.assertEqual(four_expected['mapping_generation_delta'],
                         four_delta['mapping_generation_delta'])

    def test_a07_01_two_active_installations_of_one_plugin_refused(self):
        """AC-IMP-133-06: the sealed descriptors cannot both be ACTIVE; nothing is written."""
        from kurafolio.data_sources.catalog_v1 import ContentProof, _PROOF_SEAL
        from kurafolio.data_sources.contract_v1 import ContractError
        from kurafolio.persistence.source_migration import migrate_sources
        parser_descriptor = decode_contract(Descriptor, ORACLE['descriptor-parser2.json'])
        snapshot_descriptor = decode_contract(Descriptor, ORACLE['descriptor-snapshot.json'])
        descriptors = (parser_descriptor, snapshot_descriptor)
        conflicting = self._active_catalog(descriptors)
        proofs = tuple(
            ContentProof(installation_id(descriptor), descriptor.artifact_sha256,
                         descriptor.execution_image_digest, '0' * 64, 0, _PROOF_SEAL)
            for descriptor in descriptors)

        # Case A: an empty database keeps no source, identity or foundation schema.
        empty_name = self.fresh_database()
        empty = self.database('migration', empty_name, 'sources')
        with self.assertRaises(ContractError) as caught:
            migrate_sources(empty, self.roles['runtime'], self.roles['gateway'],
                            self.key_digest, conflicting, proofs=proofs)
        self.assertEqual('source_context_invalid', caught.exception.code)
        namespaces = {row[0] for row in self.admin_sql(
            'SELECT nspname FROM pg_catalog.pg_namespace', database=empty_name)}
        for schema in ('wl_pg', 'wl_identity', 'wl_sources'):
            self.assertNotIn(schema, namespaces)

        # Case B: an already migrated parser-only catalog keeps every source row.
        migrated_name = self.fresh_database()
        migrated = self.database('migration', migrated_name, 'sources')
        migrate_sources(migrated, self.roles['runtime'], self.roles['gateway'],
                        self.key_digest, self._active_catalog((parser_descriptor,)),
                        proofs=proofs[:1])

        def source_rows():
            with migrated.engine.begin() as conn:
                return {
                    'installations': execute(
                        conn, 'SELECT to_jsonb(t)::text FROM wl_sources.installations t ORDER BY 1'
                    ).scalars().all(),
                    'catalog_state': execute(
                        conn, 'SELECT to_jsonb(t)::text FROM wl_sources.catalog_state t ORDER BY 1'
                    ).scalars().all(),
                }

        before = source_rows()
        self.assertEqual(1, len(before['installations']))
        self.assertEqual(1, len(before['catalog_state']))
        with self.assertRaises(ContractError) as caught:
            migrate_sources(migrated, self.roles['runtime'], self.roles['gateway'],
                            self.key_digest, conflicting, proofs=proofs)
        self.assertEqual('source_context_invalid', caught.exception.code)
        self.assertEqual(before, source_rows())

    def test_a07_01_fifth_member_refused_with_delta_zero(self):
        """A07-01; AC-IMP-007G-01, AC-IMP-007G-06, AC-IMP-133-05: a fifth member is refused."""
        self.provision('parser2')
        member = dict(self.create_body['members'][0])
        before = self.counts()
        before_rows = self.financial_rows()
        refused = self.client.post('/api/v2/import-sets', headers=self.headers,
                                   json={'operation_id': str(uuid.uuid4()), 'members': [member] * 5})
        self.assertEqual(422, refused.status_code, refused.text)
        self.assertEqual('import_invalid', refused.json()['error']['code'])
        self.assert_financial_prestate(before_rows, before)

    def test_a07_01_catalog_file_worker_admits_public_example(self):
        """A07-01; AC-IMP-007G-01, AC-IMP-007G-06: worker loads descriptors from a catalog file."""
        from types import SimpleNamespace
        from kurafolio.data_sources.contract_v1 import canonical, primitive
        from kurafolio.ingestion.worker import ImportWorker
        self.provision('wealthsimple')
        catalog_file = self.path / 'worker-catalog.json'
        descriptor = os.open(catalog_file, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(canonical(primitive(self.catalog)))
        result = self.create_set()
        raw = (ROOT / 'examples/data/wealthsimple-holdings.csv').read_bytes()
        self.ingest_raw_parsed(result, result['members'][0], raw)
        instance = ImportWorker(
            SimpleNamespace(realm_digest=self._worker_context, journal_directory=self.journal,
                            credential_epoch='1', instance_id=INSTANCE,
                            catalog_file=str(catalog_file)),
            sql=self.worker_sql(), profiles=[self.profile], descriptors=None)
        self.assertEqual(self.installation, worker_installation :=
                         str(next(iter(instance._descriptors))[0]))
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            self.assertEqual('prepared', instance._prepare_once(), logs.output)
        _, review, plan = self.preview(result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                self.assertEqual('prepared', instance._prepare_once(), logs.output)
            _, review, plan = self.preview(result['id'])
        self.assertEqual('READY', review['state'])
        response = self.accept(review, plan)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(expected('A07-01', 'WS')['accounts'], self.counts()['accounts'])

    def test_a07_02_exact_replay_books_nothing(self):
        """A07-02; AC-IMP-007G-01, AC-IMP-007G-06: exact same-operation replay leaves all deltas 0."""
        self.provision('parser2')
        before = self.counts()
        set_result, review, plan, response = self.book(
            'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, response.status_code, response.text)
        accepted = self.counts()
        self.assertEqual(1, accepted['receipts'])
        # Same operation replay using the stored receipt operation id.
        with self.owner_db.engine.begin() as conn:
            receipt_row = execute(conn, """SELECT operation_id::text, request_digest FROM wl_ingestion.receipts
                WHERE operation_kind='ACCEPT' ORDER BY created_at LIMIT 1""").one()
        accepted_rows = self.financial_rows()
        from unittest.mock import patch
        parser_reruns = []
        def rerun_guard(name):
            def guarded(*args, **kwargs):
                parser_reruns.append(name)
                raise AssertionError('parser rerun during exact replay: ' + name)
            return guarded
        # Confirm reaches only the SQL accept function; patch every parser/worker
        # entry that could reparse stored bytes if the replay path regressed.
        with patch('kurafolio.ingestion.discovery.admit_parser2', rerun_guard('discovery')), \
             patch('kurafolio.source_v2.decode_batch', rerun_guard('source_v2')), \
             patch('kurafolio.ingestion.worker.ImportWorker.handoff', rerun_guard('handoff')), \
             patch('kurafolio.ingestion.worker.ImportWorker._run_child', rerun_guard('child')):
            replay = self.client.post(
                f"/api/v2/import-previews/{review['id']}/confirm",
                json={'operation_id': receipt_row[0], 'preview_digest': codec.digest(plan)},
                headers=self.headers)
        self.assertEqual(200, replay.status_code, replay.text)
        self.assertEqual(response.content, replay.content)
        self.assertEqual(0, len(parser_reruns), parser_reruns)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('COMMITTED', execute(
                conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                id=set_result['id']).scalar_one())
        self.assert_financial_prestate(accepted_rows, accepted)

    def test_a07_06_complete_scope_t1_then_t2_and_empty(self):
        """A07-06; AC-IMP-007G-01, AC-IMP-007G-06: complete snapshots and empty complete scope."""
        self.provision('snapshot')
        t1_result, _, t1_plan, t1_response = self.book(
            'snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        self.assertEqual(200, t1_response.status_code, t1_response.text)
        self.assertEqual({'A': '10', 'B': '5'}, self.plan_items(t1_plan))
        after_t1 = self.counts()
        t2_result, _, t2_plan, t2_response = self.book(
            'snapshot-t2-complete-minimal.json', 'snapshot-t2-complete.csv',
            'snapshot-t2-complete-discovery.json')
        self.assertEqual(200, t2_response.status_code, t2_response.text)
        self.assertEqual({'A': '7'}, self.plan_items(t2_plan))
        after_t2 = self.counts()
        self.assertEqual(after_t1['snapshot_heads'], after_t2['snapshot_heads'])
        with self.owner_db.engine.begin() as conn:
            latest, base, retained = execute(conn, """SELECT
                pg_catalog.convert_from(latest.typed_bytes,'UTF8'),
                pg_catalog.convert_from(base.typed_bytes,'UTF8'),
                (SELECT count(*) FROM wl_ingestion.source_revisions WHERE collection='snapshots')
                FROM wl_ingestion.snapshot_heads h
                JOIN wl_ingestion.source_revisions latest
                  ON (latest.tenant_id,latest.portfolio_id,latest.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)
                JOIN wl_ingestion.source_revisions base
                  ON (base.tenant_id,base.portfolio_id,base.id)=(h.tenant_id,h.portfolio_id,h.complete_base_revision_id)""").one()
        self.assertEqual(('s2', 's2', 2), (json.loads(latest)['source_id'],
                                           json.loads(base)['source_id'], int(retained)))
        self.assertEqual([('s2', 's2')], self.snapshot_heads())
        with self.owner_db.engine.begin() as conn:
            zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                WHERE collection='records' AND (pg_catalog.convert_from(typed_bytes,'UTF8')::jsonb->>'quantity') ~ '^0(\\.0+)?$'""").scalar_one()
        self.assertEqual(0, int(zero_rows))
        # Empty complete is its own fresh branch after T1; it is valid and stores no zero row.
        self.provision('snapshot')
        _, _, t1b_plan, t1b_response = self.book(
            'snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        self.assertEqual(200, t1b_response.status_code, t1b_response.text)
        self.assertEqual({'A': '10', 'B': '5'}, self.plan_items(t1b_plan))
        empty_result, empty_review, empty_plan, empty_response = self.book(
            'snapshot-t2-empty-complete-minimal.json', 'snapshot-t2-empty-complete.csv',
            'snapshot-t2-empty-complete-discovery.json')
        self.assertEqual('READY', empty_review['state'], empty_review)
        self.assertEqual(200, empty_response.status_code, empty_response.text)
        self.assertEqual({}, self.plan_items(empty_plan))
        self.assertEqual([('s2', 's2')], self.snapshot_heads())
        with self.owner_db.engine.begin() as conn:
            zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                WHERE collection='records' AND (pg_catalog.convert_from(typed_bytes,'UTF8')::jsonb->>'quantity') ~ '^0(\\.0+)?$'""").scalar_one()
        self.assertEqual(0, int(zero_rows))

    def test_a07_07_partial_snapshot_keeps_base_and_no_zero(self):
        """A07-07; AC-IMP-007G-01, AC-IMP-007G-06: partial and empty partial snapshots."""
        self.provision('snapshot')
        _, _, t1_plan, t1_response = self.book(
            'snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        self.assertEqual(200, t1_response.status_code, t1_response.text)
        self.assertEqual({'A': '10', 'B': '5'}, self.plan_items(t1_plan))
        _, _, partial_plan, partial_response = self.book(
            'snapshot-t2-partial-minimal.json', 'snapshot-t2-partial.csv',
            'snapshot-t2-partial-discovery.json')
        self.assertEqual(200, partial_response.status_code, partial_response.text)
        self.assertEqual({'A': '7'}, self.plan_items(partial_plan))
        self.assertEqual([('s2', 's1')], self.snapshot_heads())
        # B is absent from the partial snapshot (current null) while base retains last seen 5.
        base_items = self.plan_items(t1_plan)
        partial_items = self.plan_items(partial_plan)
        self.assertEqual((None, '5'), (partial_items.get('B'), base_items['B']))
        # Empty partial is its own fresh branch after T1 and is not a zero row.
        self.provision('snapshot')
        _, _, t1b_plan, t1b_response = self.book(
            'snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        self.assertEqual(200, t1b_response.status_code, t1b_response.text)
        self.assertEqual({'A': '10', 'B': '5'}, self.plan_items(t1b_plan))
        empty_result, empty_review, empty_plan, empty_response = self.book(
            'snapshot-t2-empty-partial-minimal.json', 'snapshot-t2-empty-partial.csv',
            'snapshot-t2-empty-partial-discovery.json')
        self.assertEqual('READY', empty_review['state'], empty_review)
        self.assertEqual(200, empty_response.status_code, empty_response.text)
        self.assertEqual({}, self.plan_items(empty_plan))
        self.assertEqual([('s2', 's1')], self.snapshot_heads())
        with self.owner_db.engine.begin() as conn:
            heads = execute(conn, 'SELECT count(*) FROM wl_ingestion.snapshot_heads').scalar_one()
            zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                WHERE collection='records' AND (pg_catalog.convert_from(typed_bytes,'UTF8')::jsonb->>'quantity') ~ '^0(\\.0+)?$'""").scalar_one()
        self.assertEqual(1, heads)
        self.assertEqual(0, int(zero_rows))

    def test_a07_02_new_duplicate_only_books_one_receipt_no_facts(self):
        """A07-02; AC-IMP-007G-01, AC-IMP-007G-06: duplicate-only operation has one receipt and no facts."""
        self.provision('parser2')
        self.book('minimal-parser2.json', 'trade.csv', 'parser2.json')
        before = self.counts()
        # A second upload of the same trade fixture creates a new set/operation.
        set_result, review, plan, response = self.book(
            'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, response.status_code, response.text)
        delta = self.deltas(before, self.counts())
        self.assertEqual(1, delta['ACCEPT_receipts'])
        self.assertEqual(1, delta['ACCEPT_audit'])
        self.assertEqual(0, delta['accepted_generation_delta'])
        self.assertEqual(0, delta['mapping_generation_delta'])
        self.assertEqual(0, delta['outbox'])
        self.assertEqual(0, delta['accepted_financial_rows'])
        self.assertEqual((1, 1, 1, 3),
                         (delta['accepted_inputs_delta'], delta['accepted_plans_delta'],
                          delta['ACCEPT_receipts'], delta['lineage_delta']))
        body = response.json()
        self.assertEqual(('ACCEPT', True, '0', '0'),
                         (body['kind'], body['no_change'], body['new_facts'], body['historical_facts']))
        self.assertEqual('3', body['duplicates'])
        with self.owner_db.engine.begin() as conn:
            head_identity = json.loads(bytes(execute(conn, """SELECT sr.typed_bytes
                FROM wl_ingestion.activity_heads h JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalar_one()))['identity']
        self.assertEqual('trade-x-r1', head_identity['source_id'] + '-' + head_identity['revision'])
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('COMMITTED', execute(
                conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                id=set_result['id']).scalar_one())

    def test_a07_03_overlap_books_x_y_z_once(self):
        """A07-03; AC-IMP-007G-01, AC-IMP-007G-06: [x,y] then [y,z] has three heads, y once."""
        self.provision('parser2')
        existing = self.premap_set()
        x = dict(id='x', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        y = dict(id='y', created_at='2026-01-02T11:00:00+00:00',
                 completed_at='2026-01-02T12:00:00+00:00', payin_cad='1400.00', payout_btc='0.02000000')
        z = dict(id='z', created_at='2026-01-03T11:00:00+00:00',
                 completed_at='2026-01-03T12:00:00+00:00', payin_cad='350.00', payout_btc='0.00500000')
        first = self._trade_fixture([x, y])
        second = self._trade_fixture([y, z])
        before1 = self.counts()
        result1, review1, plan1, response1, decisions1 = self.accept_set(
            minimal=first[0], raw=first[1], discovery=first[2], existing=existing)
        self.assertEqual(200, response1.status_code, response1.text)
        delta1 = self.deltas(before1, self.counts())
        self.assertEqual((1, 1, 1, 1, 0),
                         (delta1['ACCEPT_receipts'], delta1['ACCEPT_audit'],
                          delta1['accepted_generation_delta'], delta1['outbox'],
                          delta1['mapping_generation_delta']), delta1)
        before2 = self.counts()
        result2, review2, plan2, response2, _ = self.accept_set(
            minimal=second[0], raw=second[1], discovery=second[2],
            existing=self.existing_targets(decisions1))
        self.assertIsNotNone(response2, review2)
        self.assertEqual(200, response2.status_code, response2.text)
        delta2 = self.deltas(before2, self.counts())
        self.assertEqual((1, 1, 1, 1, 0),
                         (delta2['ACCEPT_receipts'], delta2['ACCEPT_audit'],
                          delta2['accepted_generation_delta'], delta2['outbox'],
                          delta2['mapping_generation_delta']), delta2)
        with self.owner_db.engine.begin() as conn:
            heads = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)""").scalars().all()
            head_records = [json.loads(bytes(row))['identity'] for row in heads]
            source_ids = sorted(item['source_id'] for item in head_records)
            head_targets = sorted(item['source_id'] + '-' + item['revision'] for item in head_records)
            active = execute(conn, 'SELECT count(*) FROM wl_ingestion.activity_heads WHERE active').scalar_one()
            buys = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                WHERE collection='records' AND accepted_change='original'""").scalar_one()
        self.assertEqual(['x', 'y', 'z'], source_ids)
        self.assertEqual(['x-r1', 'y-r1', 'z-r1'], head_targets)
        self.assertEqual(3, active)
        self.assertEqual(3, buys)
        self.assertEqual(source_ids.count('y'), 1)
        self.assertEqual((False, '4', '0'), (response1.json()['no_change'],
                         response1.json()['new_facts'], response1.json()['duplicates']))
        self.assertEqual((False, '1', '3'), (response2.json()['no_change'],
                         response2.json()['new_facts'], response2.json()['duplicates']))
        with self.owner_db.engine.begin() as conn:
            head_rows = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalars().all()
        future = sum((Decimal(json.loads(bytes(row))['legs'][1]['quantity']) for row in head_rows), Decimal(0))
        self.assertEqual(Decimal('0.03500000'), future)

        # O07-01 single two-member overlap with mappings pre-established on the same
        # connection. The non-overlap [x],[z] control uses identical setup so any
        # difference would not be attributed to y.
        self.provision('parser2')
        existing = self.premap_set()
        set_result = self.create_set(members=[dict(self.create_body['members'][0]),
                                              dict(self.create_body['members'][0])])
        self.stage_member(set_result, set_result['members'][0], first[0], first[1], first[2])
        self.stage_member(set_result, set_result['members'][1], second[0], second[1], second[2])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review, existing=existing)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'], review)
        self.assertIsNotNone(plan)
        before_counts = self.counts()
        before_rows = self.financial_rows()
        response = self.accept(review, plan)
        self.assertEqual(200, response.status_code, response.text)
        delta = self.deltas(before_counts, self.counts())
        self.assertEqual((1, 1, 1, 1, 0),
                         (delta['ACCEPT_receipts'], delta['ACCEPT_audit'],
                          delta['accepted_generation_delta'], delta['outbox'],
                          delta['mapping_generation_delta']), delta)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('COMMITTED', execute(
                conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                id=set_result['id']).scalar_one())
            heads = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalars().all()
        targets = sorted(json.loads(bytes(row))['identity']['source_id'] + '-' +
                         json.loads(bytes(row))['identity']['revision'] for row in heads)
        self.assertEqual(['x-r1', 'y-r1', 'z-r1'], targets)
        future_overlap = sum((Decimal(json.loads(bytes(row))['legs'][1]['quantity'])
                              for row in heads), Decimal(0))
        self.assertEqual(Decimal('0.03500000'), future_overlap)
        self.assertGreater(len(self.financial_rows()['activity_heads']), 0)
        self.assertNotEqual(before_rows, self.financial_rows())

        # Same-connection non-overlap control [x],[z] with the same pre-mapped setup.
        self.provision('parser2')
        existing = self.premap_set()
        control = self.create_set(members=[dict(self.create_body['members'][0]),
                                           dict(self.create_body['members'][0])])
        fx = self._trade_fixture([x])
        fz = self._trade_fixture([z])
        self.stage_member(control, control['members'][0], fx[0], fx[1], fx[2])
        self.stage_member(control, control['members'][1], fz[0], fz[1], fz[2])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review_c, plan_c = self.preview(control['id'])
        if review_c['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(control['id'], review_c, existing=existing)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review_c, plan_c = self.preview(control['id'])
        self.assertEqual('READY', review_c['state'], review_c)
        self.assertIsNotNone(plan_c)
        before_c = self.counts()
        response_c = self.accept(review_c, plan_c)
        self.assertEqual(200, response_c.status_code, response_c.text)
        delta_c = self.deltas(before_c, self.counts())
        self.assertEqual((1, 1, 1, 1, 0),
                         (delta_c['ACCEPT_receipts'], delta_c['ACCEPT_audit'],
                          delta_c['accepted_generation_delta'], delta_c['outbox'],
                          delta_c['mapping_generation_delta']), delta_c)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('COMMITTED', execute(
                conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                id=control['id']).scalar_one())
            heads_c = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalars().all()
        targets_c = sorted(json.loads(bytes(row))['identity']['source_id'] + '-' +
                           json.loads(bytes(row))['identity']['revision'] for row in heads_c)
        self.assertEqual(['x-r1', 'z-r1'], targets_c)

    def test_a07_04_equal_time_quantity_distinct_ids_books_two(self):
        """A07-04; AC-IMP-007G-01, AC-IMP-007G-06: same time and quantity with distinct IDs books twice."""
        self.provision('parser2')
        existing = self.premap_set()
        x = dict(id='x', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        y = dict(id='y', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        fixture = self._trade_fixture([x, y])
        result, review, plan, response, decisions = self.accept_set(
            minimal=fixture[0], raw=fixture[1], discovery=fixture[2], existing=existing, accept=False)
        self.assertIsNone(response, review)
        self.assertEqual('READY', review['state'], review)
        self.assertIsNotNone(plan)
        before_first = self.counts()
        response = self.accept(review, plan)
        self.assertEqual(200, response.status_code, response.text)
        first_delta = self.deltas(before_first, self.counts())
        self.assertEqual((1, 1, 1, 1, 0),
                         (first_delta['ACCEPT_receipts'], first_delta['ACCEPT_audit'],
                          first_delta['accepted_generation_delta'], first_delta['outbox'],
                          first_delta['mapping_generation_delta']), first_delta)
        self.assertEqual(2, self.counts()['activity_heads'])
        with self.owner_db.engine.begin() as conn:
            rows = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalars().all()
            record_rows = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                FROM wl_ingestion.source_revisions WHERE collection='records'""").scalars().all()
        head_identities = [json.loads(bytes(row))['identity'] for row in rows]
        self.assertEqual(['x-r1', 'y-r1'],
                         sorted(item['source_id'] + '-' + item['revision'] for item in head_identities))
        self.assertEqual(2, len(record_rows))
        self.assertEqual(['x-r1', 'y-r1'], sorted(
            json.loads(row)['identity']['source_id'] + '-' +
            json.loads(row)['identity']['revision'] for row in record_rows))
        total = sum((Decimal(json.loads(bytes(row))['legs'][1]['quantity']) for row in rows), Decimal(0))
        self.assertEqual(Decimal('0.02000000'), total)
        before = self.counts()
        before_rows = self.financial_rows()
        repeated = self._trade_fixture([x])
        result2, review2, plan2, response2, _ = self.accept_set(
            minimal=repeated[0], raw=repeated[1], discovery=repeated[2],
            existing=self.existing_targets(decisions))
        self.assertIsNotNone(response2, review2)
        self.assertEqual(200, response2.status_code, response2.text)
        after = self.counts()
        delta = self.deltas(before, after)
        for key in ('source_revisions_delta', 'activity_heads_delta', 'snapshot_heads_delta',
                    'mappings_delta', 'authority_links_delta', 'accepted_generation_delta',
                    'mapping_generation_delta', 'outbox', 'accepted_financial_rows',
                    'foundation_accounts', 'foundation_instruments', 'foundation_issuers'):
            self.assertEqual(0, delta[key], key)
        # A duplicate-only new operation retains its permanent input/plan/lineage/receipt evidence.
        self.assertEqual((1, 1, 1, 1, 3), (delta['accepted_inputs_delta'], delta['accepted_plans_delta'],
                                           delta['ACCEPT_receipts'], delta['ACCEPT_audit'],
                                           delta['lineage_delta']))
        self.assertEqual(2, after['activity_heads'])

    def test_a07_06_category_and_explicit_complete_scopes_c1_to_c4(self):
        """A07-06; AC-IMP-007G-01, AC-IMP-007G-06: C1 to C4 complete scopes coexist with T1 all."""
        for branch in ('C1', 'C2', 'C3', 'C4'):
            with self.subTest(branch=branch):
                self.provision('snapshot')
                _, _, t1_plan, t1_response = self.book(
                    'snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
                self.assertEqual(200, t1_response.status_code, t1_response.text)
                self.assertEqual({'A': '10', 'B': '5'}, self.plan_items(t1_plan))
                variant, = materialize('A07-06', branch)
                set_result, review, plan, response, decisions = self.accept_variant(variant)
                self.assertEqual('READY', review['state'], review)
                self.assertEqual(200, response.status_code, response.text)
                expected_latest = {'C1': 's2-security', 'C2': 's2-cash',
                                   'C3': 's2-a', 'C4': 's2-b'}[branch]
                expected_items = {'C1': {'A': '7'}, 'C2': {}, 'C3': {'A': '7'}, 'C4': {}}[branch]
                self.assertEqual(expected_latest, variant['minimal']['snapshots'][0]['source_id'])
                self.assertEqual(expected_items, self.plan_items(plan))
                heads = self.snapshot_heads()
                self.assertIn(('s1', 's1'), heads)
                self.assertIn((expected_latest, expected_latest), heads)
                with self.owner_db.engine.begin() as conn:
                    zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                        WHERE collection='records' AND (pg_catalog.convert_from(typed_bytes,'UTF8')::jsonb->>'quantity') ~ '^0(\\.0+)?$'""").scalar_one()
                self.assertEqual(0, int(zero_rows))

    def _run_scope_variant(self, variant, *, observed=False):
        self.provision('snapshot')
        _, _, t1_plan, t1_response = self.book(
            'snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        self.assertEqual(200, t1_response.status_code, t1_response.text)
        first, second = materialize('A07-07', variant)
        before1 = self.counts()
        result1, review1, plan1, response1, decisions1 = self.accept_variant(first)
        self.assertEqual(200, response1.status_code, response1.text)
        delta1 = self.deltas(before1, self.counts())
        existing = self.existing_targets(decisions1)
        connection = self.new_connection() if variant in ('V3', 'V4') else None
        before2 = self.counts()
        result2, review2, plan2, response2, decisions2 = self.accept_variant(
            second, connection=connection, existing=existing)
        derived = expected('A07-07', variant)
        if derived['set_2'] == 'CONFLICT':
            if observed:
                self.assertEqual(200, response2.status_code, review2)
                self.assertEqual('READY', review2['state'], review2)
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual('COMMITTED', execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                                          id=result2['id']).scalar_one())
                return
            self.assertIsNone(response2, review2)
            self.assertEqual('CONFLICT', review2['state'])
            self.assertIsNone(plan2)
            delta2 = self.deltas(before2, self.counts())
            for key in ('ACCEPT_receipts', 'ACCEPT_audit', 'accepted_financial_rows',
                        'accepted_generation_delta', 'mapping_generation_delta', 'outbox'):
                self.assertEqual(0, delta2[key], key)
        else:
            self.assertEqual(200, response2.status_code, response2.text)
            delta2 = self.deltas(before2, self.counts())
            self.assertEqual(derived['set_1'], 'COMMITTED')
            self.assertEqual(derived['set_2'], 'COMMITTED')
            self.assertEqual(derived['receipts_per_set'],
                             (delta1['ACCEPT_receipts'], delta2['ACCEPT_receipts']))
            head_pairs = self.snapshot_heads()
            heads = dict(head_pairs)
            self.assertLessEqual(set(derived['partial_heads']), set(heads))
            self.assertEqual(derived['complete_base'], heads.get(derived['complete_base']))
            self.assertIn((derived['complete_base'], derived['complete_base']), head_pairs)
            items1 = self.plan_items(plan1)
            items2 = self.plan_items(plan2)
            self.assertEqual(derived['A_latest'], Decimal(items1['A']))
            self.assertEqual(derived['empty_items'], items2)
            for partial_head in derived['partial_heads']:
                self.assertIsNone(heads[partial_head])
            with self.owner_db.engine.begin() as conn:
                base_rows = execute(conn, """SELECT pg_catalog.convert_from(base.typed_bytes,'UTF8')
                    FROM wl_ingestion.snapshot_heads h
                    JOIN wl_ingestion.source_revisions base
                      ON (base.tenant_id,base.portfolio_id,base.id)=(h.tenant_id,h.portfolio_id,h.complete_base_revision_id)
                    WHERE pg_catalog.convert_from(h.scope_bytes,'UTF8')::jsonb->>'tag'='all'""").scalars().all()
                base_observations = {json.loads(row)['source_id'] for row in base_rows}
                self.assertIn(derived['complete_base'], base_observations)
                last_seen_rows = execute(conn, """SELECT pg_catalog.convert_from(r.typed_bytes,'UTF8')
                    FROM wl_ingestion.source_revisions r
                    WHERE r.collection='records' AND
                      pg_catalog.convert_from(r.typed_bytes,'UTF8')::jsonb->'identity'->>'observation_id' = ANY(CAST(:obs AS text[]))""",
                    obs=list(base_observations)).scalars().all()
                last_seen = {json.loads(row)['identity']['source_id']: json.loads(row)['quantity']
                             for row in last_seen_rows}
                self.assertEqual(derived['B_last_seen'], Decimal(last_seen['B']))
                partial_latest = execute(conn, """SELECT pg_catalog.convert_from(latest.typed_bytes,'UTF8')
                    FROM wl_ingestion.snapshot_heads h
                    JOIN wl_ingestion.source_revisions latest
                      ON (latest.tenant_id,latest.portfolio_id,latest.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)""").scalars().all()
                current_observations = {json.loads(row)['source_id'] for row in partial_latest
                                        if json.loads(row)['source_id'] in derived['partial_heads']}
                self.assertEqual(set(derived['partial_heads']), current_observations)
                current_rows = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                    FROM wl_ingestion.source_revisions WHERE collection='records'""").scalars().all()
                observed_b_current = next(
                    (json.loads(row)['quantity'] for row in current_rows
                     if json.loads(row)['identity']['observation_id'] in current_observations
                     and json.loads(row)['identity']['source_id'] == 'B'), None)
                self.assertEqual(derived['B_current'], observed_b_current)
                zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                    WHERE collection='records' AND
                      (pg_catalog.convert_from(typed_bytes,'UTF8')::jsonb->>'quantity') ~ '^0(\\.0+)?$'""").scalar_one()
            self.assertEqual(derived['stored_synthetic_zero_rows'], int(zero_rows))

    def test_a07_07_scope_variants_disjoint_v1_v2(self):
        """A07-07; AC-IMP-007G-01, AC-IMP-007G-06: V1 and V2 disjoint scopes commit."""
        for variant in ('V1', 'V2'):
            with self.subTest(variant=variant):
                self._run_scope_variant(variant)

    def test_defect_a07_07_overlap_v3_v5_observed_imp_131(self):
        """IMP-131 defect signature (delete when overlap scopes reject)."""
        for variant in ('V3', 'V4', 'V5'):
            with self.subTest(variant=variant):
                self._run_scope_variant(variant, observed=True)

    @unittest.expectedFailure
    def test_a07_07_scope_variants_overlap_v3_to_v5_imp_131(self):
        """A07-07; AC-IMP-007G-01; IMP-131 (IMP-007X): V3 to V5 must CONFLICT."""
        for variant in ('V3', 'V4', 'V5'):
            with self.subTest(variant=variant):
                self._run_scope_variant(variant)

    def test_a07_05_missing_id_twins_conflict_with_zero_effect(self):
        """A07-05; AC-IMP-007G-01, AC-IMP-007G-06: indistinguishable missing-ID twins conflict."""
        self.provision('parser2')
        rows = [
            dict(id='', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000'),
            dict(id='', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000'),
        ]
        minimal = self._trade_minimal(rows)
        minimal['provenance']['id_policy'] = 'ambiguous'
        raw = b'synthetic-ambiguous\n'
        set_result = self.create_set()
        self.stage_member(set_result, set_result['members'][0], minimal, raw,
                          ORACLE['parser2.json'])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, initial_review, initial_plan = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', initial_review['state'])
        self.decide_proposed(set_result['id'], initial_review)
        before = self.counts()
        before_rows = self.financial_rows()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        self.assertIsNone(plan)
        self.assertEqual('CONFLICT', review['state'], review)
        conflicts = [row for row in review['content']['rows']
                     if row['type'] == 'fact' and row['collection'] == 'records'
                     and row['action'] == 'conflict']
        self.assertEqual(2, len(conflicts))
        self.assertTrue(all(row['required_decision'] == 'identity' for row in conflicts))
        self.assert_financial_prestate(before_rows, before)

    def test_a07_08_ordering_older_equal_time_and_correction(self):
        """A07-08; AC-IMP-007G-01, AC-IMP-007G-06: older history, equal-time conflict and correction."""
        # Older T2 after T3 stays historical.
        self.provision('snapshot')
        t3 = self._snapshot_minimal('T3-r1', '2026-03-01T12:00:00+00:00', {'A': '8'})
        _, _, plan_t3, response, decisions = self.accept_set(
            minimal=t3, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'])
        self.assertEqual(200, response.status_code, response.text)
        existing = self.existing_targets(decisions)
        older = self._snapshot_minimal('s2-older', '2026-02-01T12:00:00+00:00', {'A': '7'})
        _, review_older, _, response2, _ = self.accept_set(
            minimal=older, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'], existing=existing,
            authorities=[('historical_only', 'snapshots', '0')])
        self.assertIsNotNone(response2, review_older)
        self.assertEqual(200, response2.status_code, response2.text)
        with self.owner_db.engine.begin() as conn:
            head = execute(conn, """SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8')
                FROM wl_ingestion.snapshot_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)""").scalar_one()
        self.assertEqual('T3-r1', json.loads(head)['source_id'])
        # Same instant unlinked changed content conflicts.
        unlinked = self._snapshot_minimal('T3-r2', '2026-03-01T12:00:00+00:00', {'A': '9'})
        _, review_conflict, plan_conflict, response3, _ = self.accept_set(
            minimal=unlinked, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'], existing=existing)
        self.assertIsNone(response3, review_conflict)
        self.assertEqual('CONFLICT', review_conflict['state'])
        # Equal UTC instant written with a different offset is the same instant and conflicts.
        offset = self._snapshot_minimal('T3-r2', '2026-03-01T07:00:00-05:00', {'A': '9'})
        _, review_offset, _, response_offset, _ = self.accept_set(
            minimal=offset, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'], existing=existing)
        self.assertIsNone(response_offset, review_offset)
        self.assertEqual('CONFLICT', review_offset['state'], review_offset)
        # Explicit correction to the current head appends and retains the prior revision.
        prior_position = self._claim('holdings', 'A', 'T3-r1', 'T3-r1')
        prior_coverage = self._claim('coverage', 'positions', 'T3-r1', 'coverage-T3-r1')
        prior_snapshot = self._claim('snapshot', 'T3-r1', 'T3-r1', 'T3-r1')
        corrected = self._snapshot_minimal(
            'T3-r1', '2026-03-01T12:00:00+00:00', {'A': '9'}, revision='T3-r2',
            coverage_revision='coverage-T3-r2', change='correction',
            parent_snapshot=prior_snapshot, parent_coverage=prior_coverage)
        corrected['records'][0]['identity']['parent'] = prior_position
        previous_facts = {(fact['collection'], fact['local_id']): fact['accepted_revision_id']
                          for fact in plan_t3['facts']}
        parent_decisions = [
            ('records', '0', previous_facts[('records', '0')], 'explicit correction'),
            ('coverage', '0', previous_facts[('coverage', '0')], 'explicit correction'),
            ('snapshots', '0', previous_facts[('snapshots', '0')], 'explicit correction'),
        ]
        _, review4, plan4, response4, _ = self.accept_set(
            minimal=corrected, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'], existing=existing,
            parents=parent_decisions)
        self.assertIsNotNone(response4, review4)
        self.assertEqual(200, response4.status_code, response4.text)
        with self.owner_db.engine.begin() as conn:
            head4, history = execute(conn, """SELECT
                (SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8') FROM wl_ingestion.snapshot_heads h
                 JOIN wl_ingestion.source_revisions sr
                   ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)),
                (SELECT count(*) FROM wl_ingestion.source_revisions WHERE collection='snapshots')""").one()
        self.assertEqual('T3-r2', json.loads(head4)['revision'])
        self.assertGreaterEqual(int(history), 3)
        # A fork (second child of the already-corrected parent T3-r1) is refused through import decisions.
        fork = self._snapshot_minimal(
            'T3-r1', '2026-03-01T12:00:00+00:00', {'A': '10'}, revision='T3-r3',
            coverage_revision='coverage-T3-r3', change='correction',
            parent_snapshot=prior_snapshot, parent_coverage=prior_coverage)
        fork['records'][0]['identity']['parent'] = prior_position
        fork_prestate = {}
        _, review_fork, plan_fork, response_fork, _ = self.accept_set(
            minimal=fork, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'], existing=existing,
            parents=parent_decisions, prestate=fork_prestate)
        self.assertIsNone(response_fork, review_fork)
        self.assertEqual('CONFLICT', review_fork.get('state'), review_fork)
        self.assertIsNone(plan_fork)
        self.assert_financial_prestate(fork_prestate['rows'], fork_prestate['counts'])
        # Source-claim cycles: mutual and self claims are refused; a non-cyclic
        # coverage parent-claim control with accepted basis corrections is accepted.
        from kurafolio.ingestion.contracts import IngestionError
        cycle_rows = [
            dict(id='T3-cycle', revision='T3-r2', change='correction',
                 reason='synthetic mutual parent claim',
                 created_at='2026-03-01T11:00:00+00:00',
                 completed_at='2026-03-01T12:00:00+00:00',
                 payin_cad='700.00', payout_btc='0.01000000',
                 parent=self._claim('crypto_transactions', 'T3-cycle', '', 'T3-r3', account='crypto')),
            dict(id='T3-cycle', revision='T3-r3', change='correction',
                 reason='synthetic mutual parent claim',
                 created_at='2026-03-01T11:00:00+00:00',
                 completed_at='2026-03-01T12:00:00+00:00',
                 payin_cad='700.00', payout_btc='0.01000000',
                 parent=self._claim('crypto_transactions', 'T3-cycle', '', 'T3-r2', account='crypto')),
        ]
        for label, rows in (
                ('mutual_claims', cycle_rows),
                ('self_claim', [dict(
                    id='T3-self', revision='T3-r2', change='correction',
                    reason='synthetic self parent claim',
                    created_at='2026-03-01T11:00:00+00:00',
                    completed_at='2026-03-01T12:00:00+00:00',
                    payin_cad='700.00', payout_btc='0.01000000',
                    parent=self._claim('crypto_transactions', 'T3-self', '', 'T3-r2', account='crypto'))])):
            with self.subTest(parent=label):
                self.provision('parser2')
                minimal_cycle = self._trade_fixture(rows)[0]
                cycle_prestate = {}
                _, review_cycle, plan_cycle, response_cycle, _ = self.accept_set(
                    minimal=minimal_cycle, raw=ORACLE['trade.csv'].encode(),
                    discovery=ORACLE['parser2.json'], prestate=cycle_prestate)
                self.assertIsNone(response_cycle, review_cycle)
                self.assertEqual('CONFLICT', review_cycle.get('state'), review_cycle)
                self.assertIsNone(plan_cycle)
                facts = [row for row in review_cycle['content']['rows']
                         if row['type'] == 'fact' and row['collection'] == 'records']
                self.assertTrue(facts)
                self.assertTrue(all(row['required_decision'] == 'parent' for row in facts),
                                [(row['collection'], row['required_decision']) for row in facts])
                self.assert_financial_prestate(cycle_prestate['rows'], cycle_prestate['counts'])

        # coverage-parent-cases.json literals: two distinct record_kind chains.
        def coverage_minimal(coverage):
            m = deepcopy(ORACLE['minimal-parser2.json'])
            m['records'] = []
            m['snapshots'] = []
            m['coverage'] = coverage
            return m
        fixture_cov = deepcopy(ORACLE['coverage-parent-cases.json']['coverage'])
        c1_cov = [dict(deepcopy(row), revision='c1', parent=None) for row in fixture_cov]
        self.provision('parser2')
        _, _, plan_c1, resp_c1, dec_c1 = self.accept_set(
            minimal=coverage_minimal(c1_cov), raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'])
        self.assertEqual(200, resp_c1.status_code, resp_c1.text)
        c1_existing = self.existing_targets(dec_c1)
        c1_facts = {(f['collection'], f['local_id']): f['accepted_revision_id']
                    for f in plan_c1['facts']}
        c2_parents = [
            ('coverage', '0', c1_facts[('coverage', '0')], 'explicit correction'),
            ('coverage', '1', c1_facts[('coverage', '1')], 'explicit correction'),
        ]
        _, ____, plan_c2, resp_c2, _ = self.accept_set(
            minimal=coverage_minimal(fixture_cov), raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'], existing=c1_existing, parents=c2_parents)
        self.assertEqual(200, resp_c2.status_code, resp_c2.text)
        self.assertEqual([('coverage', 'correction'), ('coverage', 'correction'),
                          ('membership', 'duplicate')],
                         [(f['collection'], f['action']) for f in plan_c2['facts']])
        with self.owner_db.engine.begin() as conn:
            keys = execute(conn, """SELECT DISTINCT source_key FROM wl_ingestion.source_revisions
                WHERE collection='coverage'""").scalars().all()
        self.assertEqual(2, len(set(keys)))
        self.assertEqual(2, ORACLE['coverage-parent-cases.json']['expected_distinct_chains'])

        # Missing record_kind parent is rejected at the Minimal boundary.
        self.provision('parser2')
        missing = deepcopy(fixture_cov)
        missing[0]['parent']['record_kind'] = None
        missing_prestate = {}
        with self.assertRaises(IngestionError) as caught_missing:
            self.accept_set(minimal=coverage_minimal(missing),
                            raw=ORACLE['trade.csv'].encode(),
                            discovery=ORACLE['parser2.json'], prestate=missing_prestate)
        self.assertEqual('import_invalid', caught_missing.exception.code)
        self.assert_financial_prestate(missing_prestate['rows'], missing_prestate['counts'])
        # Wrong record_kind parent against the accepted basis is refused CONFLICT.
        self.provision('parser2')
        _, _, plan_basis, resp_basis, dec_basis = self.accept_set(
            minimal=coverage_minimal(c1_cov), raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'])
        self.assertEqual(200, resp_basis.status_code, resp_basis.text)
        basis_existing = self.existing_targets(dec_basis)
        basis_facts = {(f['collection'], f['local_id']): f['accepted_revision_id']
                       for f in plan_basis['facts']}
        wrong = deepcopy(fixture_cov)
        wrong[0]['parent']['record_kind'] = 'cash_flows'
        wrong_prestate = {}
        _, review_wrong, plan_wrong, resp_wrong, _ = self.accept_set(
            minimal=coverage_minimal(wrong), raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'], existing=basis_existing,
            parents=[('coverage', '0', basis_facts[('coverage', '0')], 'explicit correction'),
                     ('coverage', '1', basis_facts[('coverage', '1')], 'explicit correction')],
            prestate=wrong_prestate)
        self.assertIsNone(resp_wrong, review_wrong)
        self.assertEqual('CONFLICT', review_wrong.get('state'), review_wrong)
        self.assertIsNone(plan_wrong)
        self.assert_financial_prestate(wrong_prestate['rows'], wrong_prestate['counts'])

        # snapshot-seed-t2-plan.json and snapshot-historical-t1-plan.json literals via
        # snapshot-history-effects.json sequence and frozen plan fact/head actions.
        history = ORACLE['snapshot-history-effects.json']
        self.provision('snapshot')
        seed_plan = ORACLE['snapshot-seed-t2-plan.json']
        before_seed = self.counts()
        _, _, plan_seed, resp_seed, dec_seed = self.accept_set(
            minimal=ORACLE['snapshot-t2-complete-minimal.json'],
            raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'])
        self.assertEqual(200, resp_seed.status_code, resp_seed.text)
        self.assertEqual([(f['collection'], f['action']) for f in seed_plan['facts']],
                         [(f['collection'], f['action']) for f in plan_seed['facts']])
        self.assertEqual(seed_plan['heads'][0]['kind'], plan_seed['heads'][0]['kind'])
        self.assertEqual(seed_plan['heads'][0]['active'], plan_seed['heads'][0]['active'])
        snapshot_fact = next(f for f in plan_seed['facts'] if f['collection'] == 'snapshots')
        self.assertEqual(snapshot_fact['accepted_revision_id'],
                         plan_seed['heads'][0]['complete_base_id'])

        def inserted_delta(before, after):
            delta = self.deltas(before, after)
            return {
                'accepted_inputs': delta['accepted_inputs_delta'],
                'accepted_plans': delta['accepted_plans_delta'],
                'activity_heads': delta['activity_heads_delta'],
                'audit': delta['ACCEPT_audit'],
                'authority_links': delta['authority_links_delta'],
                'foundation_accounts': delta['foundation_accounts'],
                'foundation_instruments': delta['foundation_instruments'],
                'foundation_issuers': delta['foundation_issuers'],
                'lineage': delta['lineage_delta'],
                'mappings': delta['mappings_delta'],
                'outbox': delta['outbox'],
                'receipts': delta['ACCEPT_receipts'],
                'snapshot_heads': delta['snapshot_heads_delta'],
                'source_revisions': delta['source_revisions_delta'],
            }
        self.assertEqual(history['sequence'][0]['inserted_rows'],
                         inserted_delta(before_seed, self.counts()))
        seed_existing = self.existing_targets(dec_seed)
        hist_plan = ORACLE['snapshot-historical-t1-plan.json']
        before_hist = self.counts()
        _, _, plan_hist, resp_hist, _ = self.accept_set(
            minimal=ORACLE['snapshot-t1-minimal.json'],
            raw=ORACLE['snapshot-t1.csv'].encode(),
            discovery=ORACLE['snapshot-t1-discovery.json'],
            existing=seed_existing,
            authorities=[('historical_only', 'snapshots', '0')])
        self.assertEqual(200, resp_hist.status_code, resp_hist.text)
        self.assertEqual([(f['collection'], f['collection'], f['action'])
                          for f in hist_plan['facts']],
                         [(f['collection'], f['collection'], f['action'])
                          for f in plan_hist['facts']])
        self.assertTrue(all(f['action'] == 'historical' for f in plan_hist['facts']))
        self.assertEqual([], plan_hist['heads'])
        self.assertEqual([], hist_plan['heads'])
        self.assertEqual(history['sequence'][1]['inserted_rows'],
                         inserted_delta(before_hist, self.counts()))

    def test_a07_08_corrupt_source_key_refused_and_unique_revision_guard(self):
        """A07-08; AC-IMP-007G-01, AC-IMP-007G-06: corrupt stored source_key and unique revision guard.

        Observed: a stored source_key that disagrees with its retained selector is
        refused by basis re-derivation, and source_revision_uq refuses a same-hash
        same-revision insert. This is not evidence for sql-appendix.md:17 collision
        semantics.
        """
        from sqlalchemy.exc import IntegrityError

        def prepare_pair():
            self.provision('parser2')
            first_row = dict(id='old-x', created_at='2026-01-01T11:00:00+00:00',
                             completed_at='2026-01-01T12:00:00+00:00',
                             payin_cad='700.00', payout_btc='0.01000000')
            first_min, first_raw, first_discovery = self._trade_fixture([first_row])
            _, first_review, _, first_response, _ = self.accept_set(
                minimal=first_min, raw=first_raw, discovery=first_discovery)
            self.assertEqual('READY', first_review['state'], first_review)
            self.assertEqual(200, first_response.status_code, first_response.text)
            second_row = dict(id='new-y', revision='r2',
                              created_at='2026-01-02T11:00:00+00:00',
                              completed_at='2026-01-02T12:00:00+00:00',
                              payin_cad='700.00', payout_btc='0.01000000')
            second_min, second_raw, second_discovery = self._trade_fixture([second_row])
            _, second_review, second_plan, _, _ = self.accept_set(
                minimal=second_min, raw=second_raw, discovery=second_discovery, accept=False)
            self.assertEqual('READY', second_review['state'], second_review)
            self.assertIsNotNone(second_plan)
            return second_review, second_plan

        # Control: the identical import without the corrupt row confirms 200.
        control_review, control_plan = prepare_pair()
        control_response = self.accept(control_review, control_plan)
        self.assertEqual(200, control_response.status_code, control_response.text)
        # Corrupt pre-state branch: absence of the control's success attributes the 409.
        second_review, second_plan = prepare_pair()
        incoming_selector = deepcopy(ORACLE['key-preimages.json']['vectors'][0]['preimage'])
        incoming_selector['connection_id'] = self.connection['id']
        incoming_selector['source_id'] = 'new-y'
        incoming_hash = sha(cjson(incoming_selector))
        new_revision, new_plan = str(uuid.uuid4()), str(uuid.uuid4())
        with self.owner_db.engine.begin() as conn:
            old_rev = execute(conn, """SELECT * FROM wl_ingestion.source_revisions
                WHERE collection='records' AND local_id='0' ORDER BY created_at LIMIT 1""").mappings().one()
            old_id = str(old_rev['id'])
            old_input = execute(conn, """SELECT id::text,raw_digest,discovery_digest,installation_id
                FROM wl_ingestion.accepted_inputs WHERE id=:id""", id=old_rev['input_id']).one()
            old_plan = execute(conn, """SELECT id::text,preview_id::text,codec,canonical_bytes,receipt_id::text
                FROM wl_ingestion.accepted_plans WHERE canonical_bytes IS NOT NULL
                ORDER BY created_at LIMIT 1""").one()
            old_lineage = execute(conn, """SELECT * FROM wl_ingestion.lineage
                WHERE source_revision_id=:id AND collection='records' AND local_id='0'""",
                id=old_rev['id']).mappings().one()
            self.assertNotEqual(incoming_hash, old_rev['source_key'])
            payload = json.loads(bytes(old_plan.canonical_bytes))
            for fact in payload['facts']:
                if fact['accepted_revision_id'] == old_id:
                    fact['accepted_revision_id'] = new_revision
                if fact.get('parent_revision_id') == old_id:
                    fact['parent_revision_id'] = new_revision
            for head in payload.get('heads', []):
                if head.get('next_revision_id') == old_id:
                    head['next_revision_id'] = new_revision
                if head.get('prior_revision_id') == old_id:
                    head['prior_revision_id'] = new_revision
            plan_bytes = cjson(payload)
            execute(conn, """INSERT INTO wl_ingestion.accepted_plans(tenant_id,portfolio_id,id,preview_id,
                codec,canonical_bytes,digest,receipt_id,created_at)
                VALUES(:t,:p,:id,:preview,:codec,:body,:digest,:receipt,clock_timestamp())""",
                t=self.tenant, p=self.portfolio, id=new_plan, preview=old_plan.preview_id,
                codec=old_plan.codec, body=plan_bytes, digest=sha(plan_bytes),
                receipt=old_plan.receipt_id)
            execute(conn, """INSERT INTO wl_ingestion.source_revisions(tenant_id,portfolio_id,id,source_key,
                source_revision,financial_digest,source_change,accepted_change,parent_id,input_id,collection,
                local_id,typed_bytes,typed_digest,created_at)
                VALUES(:t,:p,:id,:source_key,:revision,:financial,:change,:accepted,:parent,:input,
                :collection,:local_id,:typed,:typed_digest,clock_timestamp())""",
                t=self.tenant, p=self.portfolio, id=new_revision, source_key=incoming_hash,
                revision=old_rev['source_revision'], financial=old_rev['financial_digest'],
                change=old_rev['source_change'], accepted=old_rev['accepted_change'],
                parent=old_rev['parent_id'], input=old_input.id, collection='records', local_id='0',
                typed=bytes(old_rev['typed_bytes']), typed_digest=old_rev['typed_digest'])
            execute(conn, """INSERT INTO wl_ingestion.lineage(tenant_id,portfolio_id,source_revision_id,
                raw_digest,installation_id,evidence_digest,input_id,collection,local_id,source_claim_bytes)
                VALUES(:t,:p,:source_revision,:raw,:install,:evidence,:input,'records','0',:claim)""",
                t=self.tenant, p=self.portfolio, source_revision=new_revision,
                raw=old_lineage['raw_digest'], install=old_lineage['installation_id'],
                evidence=old_lineage['evidence_digest'], input=old_input.id,
                claim=bytes(old_lineage['source_claim_bytes']))
            stored_key, claim = execute(conn, """SELECT r.source_key,l.source_claim_bytes
                FROM wl_ingestion.source_revisions r JOIN wl_ingestion.lineage l
                  ON (l.tenant_id,l.portfolio_id,l.source_revision_id)=(r.tenant_id,r.portfolio_id,r.id)
                WHERE r.id=:id""", id=new_revision).one()
            claim_source = json.loads(bytes(claim))['source']
        self.assertEqual(incoming_hash, stored_key)
        self.assertNotEqual(incoming_selector, claim_source)
        self.assertNotEqual(stored_key, sha(cjson(claim_source)))
        duplicate_id = str(uuid.uuid4())
        with self.assertRaises(IntegrityError) as duplicate:
            with self.owner_db.engine.begin() as conn:
                execute(conn, """INSERT INTO wl_ingestion.source_revisions(tenant_id,portfolio_id,id,
                    source_key,source_revision,financial_digest,source_change,accepted_change,parent_id,
                    input_id,collection,local_id,typed_bytes,typed_digest,created_at)
                    SELECT tenant_id,portfolio_id,:id,source_key,source_revision,financial_digest,
                    source_change,accepted_change,parent_id,input_id,collection,local_id,typed_bytes,
                    typed_digest,created_at FROM wl_ingestion.source_revisions WHERE id=:source""",
                    id=duplicate_id, source=new_revision)
        self.assertIn('source_revision_uq', str(duplicate.exception.orig))
        before = self.counts()
        before_rows = self.financial_rows()
        response = self.accept(second_review, second_plan)
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual('import_conflict', response.json()['error']['code'], response.text)
        self.assert_financial_prestate(before_rows, before)

    def test_a07_10_distinct_instruments_by_market_currency_and_network(self):
        """A07-10; AC-IMP-007G-01, AC-IMP-007G-06: no ticker-only or network merge."""
        self.provision('snapshot')
        base = deepcopy(ORACLE['snapshot-t2-complete-minimal.json'])
        asset = base['assets'][0]
        base['assets'] = [
            dict(asset, local_id='0', ticker='ABC', mic='XNYS', currency='USD',
                 source_descriptor='Synthetic ABC USD XNYS'),
            dict(asset, local_id='1', ticker='ABC', mic='XTSE', currency='CAD',
                 source_descriptor='Synthetic ABC CAD XTSE'),
            dict(asset, local_id='2', kind='CRYPTO', ticker=None, mic=None, symbol='BTC',
                 network='bitcoin', currency='CAD', source_descriptor='Synthetic BTC bitcoin'),
            dict(asset, local_id='3', kind='CRYPTO', ticker=None, mic=None, symbol='LBTC',
                 network='liquid', currency='CAD', source_descriptor='Synthetic LBTC liquid'),
        ]
        template = base['records'][0]
        records = []
        for index, ticker in enumerate(('ABC1', 'ABC2', 'BTC', 'LBTC')):
            record = deepcopy(template)
            record['local_id'] = str(index)
            record['asset_local_id'] = str(index)
            record['identity'].update(source_id=ticker, revision='snapshot-t2-complete',
                                      observation_id='s2')
            record['exchange'] = 'XNYS' if index == 0 else 'XTSE'
            record['name'] = 'Synthetic ' + ticker
            record['quantity'] = '1'
            currency = 'USD' if index == 0 else 'CAD'
            record['market_value'] = {'amount': '1', 'currency': currency}
            record['unit_price'] = {'amount': '1.00', 'currency': currency}
            records.append(record)
        base['records'] = records
        base['snapshots'][0]['position_local_ids'] = [str(i) for i in range(4)]
        _, review, plan, response, decisions = self.accept_set(
            minimal=base, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'])
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            mappings = execute(conn, """SELECT count(DISTINCT instrument_id) FROM wl_ingestion.mappings
                WHERE entity_kind='instrument'""").scalar_one()
            mapping_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.mappings
                WHERE entity_kind='instrument'""").scalar_one()
            instruments = execute(conn, 'SELECT count(*) FROM wl_pg.instruments').scalar_one()
            recorded = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                WHERE collection='records'""").scalar_one()
        self.assertEqual(expected('A07-10')['distinct_instruments'], int(mappings))
        self.assertEqual(expected('A07-10')['distinct_instruments'], int(mapping_rows))
        self.assertEqual(expected('A07-10')['distinct_instruments'], int(instruments))
        self.assertEqual(4, int(recorded))

    def _tfsa_rrsp_minimal(self, rows):
        minimal = self._trade_minimal(rows)
        minimal['accounts'][0].update(source_account_key='tfsa', label='TFSA',
                                      role='investment', category='investment')
        minimal['accounts'][1].update(source_account_key='rrsp', label='RRSP',
                                      role='investment', category='investment')
        return minimal

    def _two_connection_first(self):
        row = dict(id='trade-x', created_at='2026-01-01T11:00:00+00:00',
                   completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                   payout_btc='0.01000000')
        self.provision('parser2')
        first = self._tfsa_rrsp_minimal([row])
        _, _, plan1, response1, decisions1 = self.accept_set(
            minimal=first, raw=ORACLE['trade.csv'].encode(), discovery=ORACLE['parser2.json'])
        self.assertEqual(200, response1.status_code, response1.text)
        existing = self.existing_targets(decisions1)
        accepted_record = next(f['accepted_revision_id'] for f in plan1['facts']
                               if f['collection'] == 'records')
        return row, existing, accepted_record

    def _unresolved_two_connections(self):
        row, existing, _ = self._two_connection_first()
        connection2 = self.new_connection('Synthetic c2')
        prestate = {}
        result, review_conflict, plan_conflict, response_conflict, _ = self.accept_set(
            minimal=self._tfsa_rrsp_minimal([row]), raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'], connection=connection2, existing=existing,
            prestate=prestate)
        return prestate, result, review_conflict, plan_conflict, response_conflict

    def test_a07_09_unresolved_two_connections_imp_129(self):
        """A07-09; AC-IMP-007G-01; IMP-129 (IMP-007X): unresolved streams CONFLICT review."""
        prestate, result, review_conflict, plan_conflict, response_conflict = self._unresolved_two_connections()
        self.assertIsNone(response_conflict, review_conflict)
        self.assertEqual('CONFLICT', review_conflict['state'], review_conflict)
        self.assert_financial_prestate(prestate['rows'], prestate['counts'])

    def test_a07_09_independent_two_connections(self):
        """A07-09; AC-IMP-007G-01, AC-IMP-007G-06: independent authority keeps two groups."""
        row, existing, accepted_record = self._two_connection_first()
        connection2 = self.new_connection('Synthetic c2')
        independent = self._tfsa_rrsp_minimal([row])
        _, review_ind, plan_ind, response_ind, _ = self.accept_set(
            minimal=independent, raw=ORACLE['trade.csv'].encode(), discovery=ORACLE['parser2.json'],
            connection=connection2, existing=existing,
            authorities=[('independent', 'records', '0', accepted_record)])
        self.assertIsNotNone(response_ind, review_ind)
        self.assertEqual(200, response_ind.status_code, response_ind.text)
        derived = expected('A07-09')['independent_economic_groups']
        with self.owner_db.engine.begin() as conn:
            groups = execute(conn, 'SELECT count(DISTINCT economic_group_id) FROM wl_ingestion.activity_heads').scalar_one()
            labels = execute(conn, """SELECT count(DISTINCT label) FROM wl_pg.accounts""").scalar_one()
        self.assertEqual(derived, int(groups))

    def _mirror_outcome(self):
        row = dict(id='trade-x', created_at='2026-01-01T11:00:00+00:00',
                   completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                   payout_btc='0.01000000')
        self.provision('parser2')
        first = self._tfsa_rrsp_minimal([row])
        _, _, plan1, response1, decisions1 = self.accept_set(
            minimal=first, raw=ORACLE['trade.csv'].encode(), discovery=ORACLE['parser2.json'])
        self.assertEqual(200, response1.status_code, response1.text)
        existing = self.existing_targets(decisions1)
        accepted_record = next(f['accepted_revision_id'] for f in plan1['facts']
                               if f['collection'] == 'records')
        connection2 = self.new_connection('Synthetic c2')
        _, review, plan, response, _ = self.accept_set(
            minimal=self._tfsa_rrsp_minimal([row]), raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'], connection=connection2, existing=existing,
            authorities=[('mirror', 'records', '0', accepted_record)])
        groups = None
        with self.owner_db.engine.begin() as conn:
            groups = int(execute(conn, 'SELECT count(DISTINCT economic_group_id) FROM wl_ingestion.activity_heads').scalar_one())
        return review, plan, response, groups

    def test_defect_a07_09_mirror_observed_imp_128(self):
        """IMP-128 defect signature (delete when mirror reaches READY)."""
        review, plan, response, groups = self._mirror_outcome()
        self.assertIsNone(response, review)
        self.assertEqual('CONFLICT', review['state'], review)
        conflict_rows = [row for row in review['content']['rows']
                         if row['type'] == 'fact' and row.get('action') == 'conflict']
        self.assertEqual(['records'], [row['collection'] for row in conflict_rows])
        self.assertEqual('unsupported', conflict_rows[0]['required_decision'])
        self.assertEqual(1, groups)

    @unittest.expectedFailure
    def test_a07_09_mirror_one_group_imp_007y(self):
        """A07-09; AC-IMP-007G-01; IMP-128 (IMP-007Y): mirror keeps one economic group."""
        review, plan, response, groups = self._mirror_outcome()
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(1, groups)

    def test_a07_11_eligibility_trades_transfer_funding_and_fees(self):
        """A07-11; AC-IMP-007G-01, AC-IMP-007G-06: only supported completed BUYs are eligible."""
        self.provision('parser2')
        x = dict(id='x', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        y = dict(id='y', created_at='2026-01-02T11:00:00+00:00',
                 completed_at='2026-01-02T12:00:00+00:00', payin_cad='1400.00', payout_btc='0.02000000')
        fixture = self._trade_fixture([x, y])
        _, _, _, response, decisions = self.accept_set(
            minimal=fixture[0], raw=fixture[1], discovery=fixture[2])
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            rows = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalars().all()
        eligible_ids = sorted(json.loads(bytes(row))['identity']['source_id'] for row in rows)
        self.assertEqual(sorted(expected('A07-11')['base_eligible']), eligible_ids)
        total = sum(Decimal(json.loads(bytes(row))['legs'][1]['quantity']) for row in rows)
        self.assertEqual(Decimal(expected('A07-11')['future_base_btc']), total)
        # Optional independent third BUY yields the extra 0.035 future oracle.
        self.provision('parser2')
        z = dict(id='z', created_at='2026-01-03T11:00:00+00:00',
                 completed_at='2026-01-03T12:00:00+00:00', payin_cad='350.00', payout_btc='0.00500000')
        fixture3 = self._trade_fixture([x, y, z])
        _, _, _, response3, _ = self.accept_set(
            minimal=fixture3[0], raw=fixture3[1], discovery=fixture3[2])
        self.assertEqual(200, response3.status_code, response3.text)
        with self.owner_db.engine.begin() as conn:
            rows = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalars().all()
        extra_ids = sorted(json.loads(bytes(row))['identity']['source_id'] for row in rows)
        self.assertEqual(sorted(expected('A07-11')['extra_independent_eligible']), extra_ids)
        total3 = sum(Decimal(json.loads(bytes(row))['legs'][1]['quantity']) for row in rows)
        self.assertEqual(Decimal(expected('A07-11')['future_extra_btc']), total3)

    def test_a07_12_precision_null_zero_one_sat_subsat_and_lifecycle(self):
        """A07-12; AC-IMP-007G-01, AC-IMP-007G-06: null, zero, sat and sub-sat boundaries."""
        self.provision('parser2')
        null_row = dict(id='nullcost', created_at='2026-01-01T11:00:00+00:00',
                        completed_at='2026-01-01T12:00:00+00:00', payin_cad=None,
                        payout_btc='0.01000000')
        minimal_null, raw_null, discovery_null = self._trade_fixture([null_row])
        minimal_null['records'][0]['legs'][0]['quantity'] = '-1.00'
        minimal_null['records'][0]['lifecycle']['payin']['quantity'] = '1.00'
        _, review, plan, response, _ = self.accept_set(
            minimal=minimal_null, raw=raw_null, discovery=discovery_null)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            typed = json.loads(bytes(execute(conn, """SELECT typed_bytes FROM wl_ingestion.source_revisions
                WHERE collection='records' LIMIT 1""").scalar_one()))
        self.assertIsNone(typed['acquisition_cost'])
        self.assertIsNone(typed['acquisition_cost_cad'])
        self.assertIsNone(typed['fees'])
        self.assertEqual(minimal_null['records'][0]['lifecycle'], typed['lifecycle'])
        # Explicit zero cost is preserved as a value, not null or inferred as empty fees.
        zero = dict(id='zerocost', created_at='2026-01-01T11:00:00+00:00',
                    completed_at='2026-01-01T12:00:00+00:00', payin_cad='0.01',
                    payout_btc='0.00000001')
        minimal_zero, raw_zero, discovery_zero = self._trade_fixture([zero])
        minimal_zero['records'][0]['acquisition_cost'] = {'amount': '0.00', 'currency': 'CAD'}
        minimal_zero['records'][0]['acquisition_cost_cad'] = {'amount': '0.00', 'currency': 'CAD'}
        _, review_zero, plan_zero, response_zero, _ = self.accept_set(
            minimal=minimal_zero, raw=raw_zero, discovery=discovery_zero)
        self.assertEqual(200, response_zero.status_code, response_zero.text)
        with self.owner_db.engine.begin() as conn:
            quantities = execute(conn, """SELECT typed_bytes FROM wl_ingestion.source_revisions
                WHERE collection='records'""").scalars().all()
        values = [json.loads(bytes(row)) for row in quantities]
        one = next(row for row in values if row['identity']['source_id'] == 'zerocost')
        self.assertEqual(expected('A07-12')['one_sat'], one['legs'][1]['quantity'])
        self.assertEqual('0.00', one['acquisition_cost']['amount'])
        # Sub-sat attribution: drive both one-sat and sub-sat through the identical
        # product admit_stage_v1 path with the same raw input and no client validate.
        # Both controls use the same payin_cad so only the payout quantity differs.
        from kurafolio.ingestion.worker_sql import WorkerCallError
        control_raw = b'synthetic identical raw for sat controls\n'
        control_discovery = ORACLE['parser2.json']

        # Positive control: the same path and raw input accept one sat (0.00000001).
        self.provision('parser2')
        one_sat = dict(id='onesat', created_at='2026-01-01T11:00:00+00:00',
                       completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                       payout_btc='0.00000001')
        minimal_one, _, _ = self._trade_fixture([one_sat])
        self._admit_unvalidated(minimal_one, raw=control_raw, discovery=control_discovery)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(1, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
            staged = json.loads(execute(conn, """SELECT pg_catalog.convert_from(minimal_bytes,'UTF8')
                FROM wl_ingestion.stages LIMIT 1""").scalar_one())
        self.assertEqual('0.00000001', staged['records'][0]['legs'][1]['quantity'])

        # Sub-sat: same raw input and identical unvalidated path reject product-side.
        self.provision('parser2')
        sub_set = self.create_set()
        before = self.counts()
        before_rows = self.financial_rows()
        sub = dict(id='subsat', created_at='2026-01-01T11:00:00+00:00',
                   completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                   payout_btc='0.000000001')
        minimal_sub, _, _ = self._trade_fixture([sub])
        with self.assertRaises(WorkerCallError) as caught:
            self._admit_unvalidated(minimal_sub, raw=control_raw, discovery=control_discovery,
                                    set_result=sub_set)
        self.assertEqual('import_invalid', caught.exception.code)
        self.assert_financial_prestate(before_rows, before)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))

    def test_a07_12_precision_and_tokens_survive_restore(self):
        """A07-12; AC-IMP-007G-01, AC-IMP-007G-03, AC-IMP-007G-06: restore preserves typed precision."""
        from unittest.mock import patch
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        self.provision('parser2')
        null_row = dict(id='nullcost', created_at='2026-01-01T11:00:00+00:00',
                        completed_at='2026-01-01T12:00:00+00:00', payin_cad=None,
                        payout_btc='0.01000000')
        zero_row = dict(id='zerocost', created_at='2026-01-01T11:01:00+00:00',
                        completed_at='2026-01-01T12:01:00+00:00', payin_cad='0.01',
                        payout_btc='0.00000001')
        minimal, raw, discovery = self._trade_fixture([null_row, zero_row])
        minimal['records'][0]['legs'][0]['quantity'] = '-1.00'
        minimal['records'][0]['lifecycle']['payin']['quantity'] = '1.00'
        minimal['records'][1]['acquisition_cost'] = {'amount': '0.00', 'currency': 'CAD'}
        minimal['records'][1]['acquisition_cost_cad'] = {'amount': '0.00', 'currency': 'CAD'}
        _, _, _, response, _ = self.accept_set(minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            before_records = {
                json.loads(row)['identity']['source_id']: bytes(row)
                for row in execute(conn, """SELECT typed_bytes FROM wl_ingestion.source_revisions
                    WHERE collection='records'""").scalars().all()}
            before_inputs = execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_inputs ORDER BY 1').all()
            before_plans = execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_plans ORDER BY 1').all()
        self.assertEqual({'nullcost', 'zerocost'}, set(before_records))
        backup = self.path / ('backup-a12-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        tools = self.path / ('tools-a12-' + uuid.uuid4().hex[:8])
        tools.mkdir(mode=0o700)
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\n'
                               f'exec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                               f'-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING '
                               f'{self.container} {name} "$@"\n')
            wrapper.chmod(0o700)
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        target = self.fresh_database(revoke=True)
        config = self.make_config('migration', target)
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            restored = restore_ingestion(config, backup.resolve(), receipt, roles)
        self.assertEqual({'schema_revision': '0012_market_fx', 'ready': False,
                          'quarantined': True}, restored)
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                restored_records = {
                    json.loads(row)['identity']['source_id']: bytes(row)
                    for row in execute(conn, """SELECT typed_bytes FROM wl_ingestion.source_revisions
                        WHERE collection='records'""").scalars().all()}
                self.assertEqual(before_inputs, execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_inputs ORDER BY 1').all())
                self.assertEqual(before_plans, execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_plans ORDER BY 1').all())
        finally:
            database.close()
        self.assertEqual(set(before_records), set(restored_records))
        for source_id, raw_bytes in before_records.items():
            self.assertEqual(raw_bytes, restored_records[source_id], source_id)
        null_restored = json.loads(restored_records['nullcost'])
        zero_restored = json.loads(restored_records['zerocost'])
        self.assertIsNone(null_restored['acquisition_cost'])
        self.assertIsNone(null_restored['acquisition_cost_cad'])
        self.assertEqual('0.00', zero_restored['acquisition_cost']['amount'])
        self.assertEqual('0.00000001', zero_restored['legs'][1]['quantity'])

    def test_a07_14_post_delete_remap_changes_plan_without_child(self):
        """A07-14; AC-IMP-007G-01, AC-IMP-007G-06: remap retained stage yields a new Plan; no raw archive."""
        from unittest.mock import patch
        from kurafolio.ingestion.worker import ImportWorker
        self.provision('parser2')
        baseline = deepcopy(ORACLE['minimal-parser2.json'])
        baseline['records'] = []
        baseline['coverage'] = []
        baseline['snapshots'] = []
        baseline['membership'] = None
        _, _, base_plan, base_response, base_decisions = self.accept_set(
            minimal=baseline, raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'])
        self.assertEqual(200, base_response.status_code, base_response.text)
        existing = self.existing_targets(base_decisions)
        remap_row = dict(id='remap-y', created_at='2026-01-02T10:00:00+00:00',
                         completed_at='2026-01-02T11:00:00+00:00',
                         payin_cad='1400.00', payout_btc='0.02000000')
        fremap = self._trade_fixture([remap_row])
        raw_canary = b'FORBIDDEN_RAW_CANARY_IMP007G_A0714\n'
        remap_raw = fremap[1] + raw_canary
        set_result = self.create_set()
        self.stage_member(set_result, set_result['members'][0], fremap[0], remap_raw, fremap[2])
        with self.owner_db.engine.begin() as conn:
            stage_rows = execute(conn, """SELECT count(*),min(digest) FROM wl_ingestion.stages
                WHERE set_id=:id""", id=set_result['id']).one()
            raw_columns = execute(conn, """SELECT raw_digest,raw_bytes FROM wl_ingestion.members
                WHERE set_id=:id""", id=set_result['id']).one()
            raw_lease = execute(conn, """SELECT raw_slot FROM wl_ingestion.leases
                WHERE set_id=:id AND work_kind='normalize'""", id=set_result['id']).scalar_one()
        self.assertEqual(1, int(stage_rows[0]))
        self.assertEqual(len(remap_raw), int(raw_columns[1]))
        self.assertEqual('released', raw_lease)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            self.assertEqual('prepared', worker._prepare_once())
        self.assertTrue(any('code=needs_mapping' in line for line in logs.output), logs.output)
        _, review_before, plan_before = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', review_before['state'], review_before)
        self.assertIsNone(plan_before)
        with self.owner_db.engine.begin() as conn:
            before_digest = execute(conn, """SELECT review_digest FROM wl_ingestion.previews
                WHERE id=:id""", id=review_before['id']).scalar_one()
        # Two mapping decisions on the same retained stage after raw release:
        # first proposed targets -> READY Plan P1, then existing baseline targets
        # -> READY Plan P2. Both use zero child/launcher/recover calls and do not
        # change the retained stage.
        class NoChild:
            def __init__(self):
                self.calls = 0
            def start(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError('launcher start called during remap')
            def control(self, *args, **kwargs):
                self.calls += 1
                raise AssertionError('launcher control called during remap')
        no_child = NoChild()
        worker = self.worker()
        worker.launcher = no_child
        # The frozen legacy bridge is intact and still used by transport_v1; new
        # ingestion input has no recover_legacy_v1 path and no archived raw.
        from kurafolio.domain import legacy_bridge_v1
        self.assertEqual(
            '4959be875aaac4787783463e16a0e907af3ba1f1923793c749147a32fb999fae',
            hashlib.sha256((ROOT / 'src/kurafolio/domain/legacy_bridge_v1.py').read_bytes()).hexdigest())
        self.assertIn('bridge.bridge_parser_v2',
                      (ROOT / 'src/kurafolio/data_sources/transport_v1.py').read_text(encoding='utf-8'))
        for path in list((ROOT / 'src/kurafolio/ingestion').glob('*.py')) + [
                ROOT / 'src/kurafolio/persistence/ingestion_store.py']:
            self.assertNotIn('recover_legacy_v1', path.read_text(encoding='utf-8'), path.name)
        with patch.object(legacy_bridge_v1, 'recover_legacy_v1',
                          side_effect=AssertionError('recover_legacy_v1 called for new input')), \
             patch.object(ImportWorker, 'handoff', side_effect=AssertionError('parser handoff called')), \
             patch.object(ImportWorker, '_run_child', side_effect=AssertionError('child called')):
            decisions1 = self.decide_proposed(
                set_result['id'], review_before, prefer='proposed')
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review1, plan1 = self.preview(set_result['id'])
            self.assertEqual('READY', review1['state'], review1)
            self.assertIsNotNone(plan1)
            self.assertNotEqual(review_before['id'], review1['id'])
            with self.owner_db.engine.begin() as conn:
                preview1 = execute(conn, """SELECT id::text,review_digest,plan_digest,plan_bytes
                    FROM wl_ingestion.previews WHERE id=:id""", id=review1['id']).one()
                stage1 = execute(conn, """SELECT count(*),min(digest) FROM wl_ingestion.stages
                    WHERE set_id=:id""", id=set_result['id']).one()
            self.assertTrue(any(mapping['target']['mode'] == 'proposed'
                                for mapping in plan1['mappings']), plan1['mappings'])
            self.assertEqual(stage_rows, stage1)
            self.assertIsNotNone(preview1[2])
            self.assertEqual(preview1[2], hashlib.sha256(bytes(preview1[3])).hexdigest())
            decisions2 = self.decide_proposed(
                set_result['id'], review1, existing=existing)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review2, plan2 = self.preview(set_result['id'])
            self.assertEqual('READY', review2['state'], review2)
            self.assertIsNotNone(plan2)
            self.assertNotEqual(review1['id'], review2['id'])
            with self.owner_db.engine.begin() as conn:
                preview2 = execute(conn, """SELECT id::text,review_digest,plan_digest,plan_bytes
                    FROM wl_ingestion.previews WHERE id=:id""", id=review2['id']).one()
                stage2 = execute(conn, """SELECT count(*),min(digest) FROM wl_ingestion.stages
                    WHERE set_id=:id""", id=set_result['id']).one()
            self.assertNotEqual(preview1[2], preview2[2])
            self.assertNotEqual(preview1[3], preview2[3])
            self.assertNotEqual(codec.digest(plan1), codec.digest(plan2))
            self.assertEqual((1, stage_rows[1]), (int(stage2[0]), stage2[1]))
            self.assertEqual(stage_rows, stage1)
            self.assertTrue(all(mapping['target']['mode'] == 'existing'
                                for mapping in plan2['mappings']), plan2['mappings'])
        self.assertEqual(0, no_child.calls)
        review_after, plan_after = review2, plan2
        review_before_id = review_before['id']
        with self.owner_db.engine.begin() as conn:
            after_digest = execute(conn, """SELECT review_digest,plan_digest,plan_bytes FROM wl_ingestion.previews
                WHERE id=:id""", id=review_after['id']).one()
            stage_rows_after = execute(conn, """SELECT count(*),min(digest) FROM wl_ingestion.stages
                WHERE set_id=:id""", id=set_result['id']).one()
        self.assertEqual('READY', review_after['state'], review_after)
        self.assertIsNotNone(plan_after)
        self.assertNotEqual(review_before_id, review_after['id'])
        self.assertNotEqual(before_digest, after_digest[0])
        self.assertIsNotNone(after_digest[1])
        self.assertEqual(after_digest[1], hashlib.sha256(bytes(after_digest[2])).hexdigest())
        self.assertNotEqual(codec.digest(base_plan), codec.digest(plan_after))
        self.assertEqual((1, stage_rows[1]), (int(stage_rows_after[0]), stage_rows_after[1]))
        self.assertTrue(plan_after['mappings'])
        self.assertTrue(all(mapping['target']['mode'] == 'existing'
                            for mapping in plan_after['mappings']), plan_after['mappings'])
        # Raw bytes/canary are absent from every durable text/jsonb/bytea column and pg_dump.
        with self.owner_db.engine.begin() as conn:
            columns = execute(conn, """SELECT table_schema,table_name,column_name,data_type
                FROM information_schema.columns WHERE table_schema IN
                ('wl_ingestion','wl_sources','wl_identity','wl_pg')
                AND data_type IN ('text','jsonb','bytea')""").all()
            for schema_name, table, column, data_type in columns:
                if data_type == 'bytea':
                    found = execute(conn, f"""SELECT EXISTS(SELECT 1 FROM {schema_name}.{table}
                        WHERE position(convert_to(:c,'UTF8') in {column})>0)""",
                                    c=raw_canary.decode()).scalar_one()
                else:
                    found = execute(conn, f"""SELECT EXISTS(SELECT 1 FROM {schema_name}.{table}
                        WHERE position(:c in {column}::text)>0)""",
                                    c=raw_canary.decode()).scalar_one()
                self.assertFalse(found, (schema_name, table, column))
        dumped = subprocess.run(
            ['docker', 'exec', self.container, 'pg_dump', '-U', 'postgres', '-d', self.dbname],
            capture_output=True, timeout=60, check=True).stdout
        self.assertNotIn(raw_canary.strip(), dumped)
        self.assertNotIn(remap_raw, dumped)

    def test_a07_14_reparse_needs_new_upload_and_old_preview_is_stale(self):
        """A07-14; AC-IMP-007G-01, AC-IMP-007G-06: context changes require new set/upload."""
        import psycopg
        from datetime import datetime
        from kurafolio.ingestion import activation_inputs
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.ingestion_activation import activate_ingestion
        from kurafolio.web_v2.auth import RequestError
        from test_ingestion_activation import PEER, RUNTIME_DIGEST, WORKER, receipt
        self.provision('parser2')
        set_result = self.create_set()
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'], review)
        with self.owner_db.engine.begin() as conn:
            preview_before = execute(conn, """SELECT id::text,review_digest,plan_digest
                FROM wl_ingestion.previews WHERE set_id=:id ORDER BY created_at DESC LIMIT 1""",
                id=set_result['id']).one()
        before = self.counts()
        before_rows = self.financial_rows()
        # Alias/parser fields are closed on connection update.
        alias = self.client.put(
            f"/api/v2/source-connections/{self.connection['id']}", headers=self.headers,
            json=dict(operation_id=str(uuid.uuid4()), expected_revision=self.connection_revision,
                      expected_realm=self.realm, enabled=True, installation_id=self.installation,
                      display_label='Synthetic', parser_source_alias='changed'))
        self.assertEqual(422, alias.status_code, alias.text)
        self.assert_financial_prestate(before_rows, before)
        # Same-set re-upload after stage admission is refused import_stale.
        member = set_result['members'][0]
        with self.assertRaises(RequestError) as reupload:
            self.gateway.call('reserve_member_v1', self.principal, {
                'set_id': set_result['id'], 'member_id': member['id'],
                'action': 'reserve', 'expected_set_revision': set_result['revision']},
                deadline=time.monotonic() + 30)
        self.assertEqual(('import_stale', 409), (reupload.exception.code, reupload.exception.status))
        self.assert_financial_prestate(before_rows, before)
        # A parser/version change through product activation is refused on a ready instance.
        changed_profile = deepcopy(self.profile)
        changed_profile['format_versions'] = ['synthetic-csv-v2']
        changed_profile['image_digest'] = 'a' * 64
        changed_profile['profile_digest'] = digest(cjson({
            key: value for key, value in changed_profile.items() if key != 'profile_digest'}))
        changed_catalog, changed_digest = activation_inputs.wrapper_catalog([changed_profile])
        with self.assertRaises(PersistenceError) as version_change:
            activate_ingestion(
                self.database('migration', self.dbname, 'ingestion'),
                runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                worker_role=self.roles['worker'], market_role=self.roles['market'],
                key_digest=self.key_digest,
                catalog_bytes=changed_catalog, catalog_digest=changed_digest,
                runtime_digest=RUNTIME_DIGEST, installation_ids={self.installation},
                worker_id=WORKER, peer_identity=PEER, credential_epoch=1,
                readiness=receipt(datetime.now(UTC), image_digests=['a' * 64]))
        self.assertEqual('invalid_config', version_change.exception.code)
        self.assert_financial_prestate(before_rows, before)
        # Creating a new set with an unknown/changed format version is refused.
        bad_body = [dict(self.create_body['members'][0], format_version='synthetic-csv-v2')]
        rejected = self.client.post('/api/v2/import-sets', headers=self.headers,
                                    json={'operation_id': str(uuid.uuid4()), 'members': bad_body})
        self.assertEqual((409, 'source_unavailable'),
                         (rejected.status_code, rejected.json()['error']['code']), rejected.text)
        self.assert_financial_prestate(before_rows, before)
        # A context-time substitution (one second different from the bound context)
        # is refused by product admit_stage_v1 with no stage and no accepted effect.
        from kurafolio.ingestion.worker_sql import WorkerCallError
        time_set = self.create_set()
        time_member = time_set['members'][0]
        time_ids = {'set_id': time_set['id'], 'member_id': time_member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, time_ids | {
            'action': 'reserve', 'expected_set_revision': time_set['revision']},
            deadline=time.monotonic() + 30)
        time_token = secrets.token_hex(32)
        time_bound = self.gateway.call('reserve_member_v1', self.principal, time_ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(ORACLE['trade.csv'].encode()),
            'raw_bytes': len(ORACLE['trade.csv'].encode()),
            'handoff_token_digest': sha(bytes.fromhex(time_token))},
            deadline=time.monotonic() + 30)
        time_context = base64.b64decode(time_bound['context_unpadded_base64'] + '===')
        child = json.loads(time_context)
        pins = child['parser_context']
        tampered = deepcopy(ORACLE['minimal-parser2.json'])
        wrong_time = _instant_dict(
            (datetime.fromisoformat(pins['evidence_at']) + timedelta(seconds=1)).isoformat())
        tampered['provenance'].update(
            evidence_reference=pins['source_reference'], evidence_at=wrong_time,
            installation_id=child['installation_id'], image_digest=child['image_digest'],
            raw_sha256=sha(ORACLE['trade.csv'].encode()),
            discovery_sha256=sha(cjson(ORACLE['parser2.json'])),
            wrapper_profile_digest=child['wrapper_profile_digest'],
            format_selection=child['format_version'],
            export_version=child['format_version'])
        tampered_bytes = codec.encode(codec.validate(tampered, 'Minimal'))
        time_request = {**time_ids, 'version': 1, 'realm_digest': time_bound['realm_digest'],
                        'credential_epoch': '1', 'job_id': time_bound['job_id'],
                        'fence': time_bound['fence'], 'work_kind': 'normalize'}
        time_before = self.counts()
        time_before_rows = self.financial_rows()
        self.worker_sql().call('claim_member_v1', dict(
            time_request, request_id=str(uuid.uuid4()),
            raw_digest=sha(ORACLE['trade.csv'].encode()),
            context_digest=sha(time_context)), token=time_token)
        with self.assertRaises(WorkerCallError) as time_refused:
            self.worker_sql().call('admit_stage_v1', dict(
                time_request, request_id=str(uuid.uuid4()),
                raw_digest=sha(ORACLE['trade.csv'].encode()),
                discovery_digest=sha(cjson(ORACLE['parser2.json'])),
                stage_digest=sha(tampered_bytes), payload_bytes=len(tampered_bytes)),
                tampered_bytes, token=time_token)
        self.assertEqual('import_invalid', time_refused.exception.code)
        self.assert_financial_prestate(time_before_rows, time_before)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(0, int(execute(conn, """SELECT count(*) FROM wl_ingestion.stages
                WHERE set_id=:id""", id=time_set['id']).scalar_one()))
        # The retained preview remains the immutable old-context preview; no raw archive exists.
        with self.owner_db.engine.begin() as conn:
            preview_after = execute(conn, """SELECT id::text,review_digest,plan_digest
                FROM wl_ingestion.previews WHERE set_id=:id ORDER BY created_at DESC LIMIT 1""",
                id=set_result['id']).one()
            member_raw = execute(conn, """SELECT raw_bytes FROM wl_ingestion.members
                WHERE set_id=:id""", id=set_result['id']).scalar_one()
            raw_slots = execute(conn, """SELECT work_kind,raw_slot FROM wl_ingestion.leases
                WHERE set_id=:id ORDER BY work_kind""", id=set_result['id']).all()
        self.assertEqual(tuple(preview_before), tuple(preview_after))
        self.assertEqual(len(ORACLE['trade.csv'].encode()), int(member_raw))
        self.assertIn(('normalize', 'released'), [tuple(row) for row in raw_slots])

    def _ready(self, fixture=None):
        if fixture is None:
            set_result = self.create_set()
            if self.family == 'snapshot':
                self.stage_fixture(set_result, set_result['members'][0],
                                   'snapshot-t2-complete-minimal.json', 'snapshot-t2-complete.csv',
                                   'snapshot-t2-complete-discovery.json')
            else:
                self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                                   'trade.csv', 'parser2.json')
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
            if review['state'] == 'NEEDS_MAPPING':
                self.decide_proposed(set_result['id'], review)
                with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                    self.assertEqual('prepared', worker._prepare_once())
                _, review, plan = self.preview(set_result['id'])
            self.assertEqual('READY', review['state'])
            return set_result, review, plan
        return fixture

    def test_a07_15_tampered_boundary_rejected_with_zero_effect(self):
        """A07-15; AC-IMP-007G-01, AC-IMP-007G-06: tampered context and plan are rejected."""
        from kurafolio.ingestion.worker_sql import WorkerCallError
        self.provision('parser2')
        set_result = self.create_set()
        before = self.counts()
        before_rows = self.financial_rows()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        raw = ORACLE['trade.csv'].encode()
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw),
            'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        request = {**ids, 'version': 1, 'realm_digest': bound['realm_digest'],
                   'credential_epoch': '1', 'job_id': bound['job_id'],
                   'fence': bound['fence'], 'work_kind': 'normalize',
                   'request_id': str(uuid.uuid4()), 'raw_digest': sha(raw),
                   'context_digest': sha(b'changed-context')}
        with self.assertRaises(WorkerCallError) as caught:
            self.worker_sql().call('claim_member_v1', request, token=token)
        self.assertEqual('import_stale', caught.exception.code)
        self.assert_financial_prestate(before_rows, before)
        self.provision('parser2')
        _, review, plan = self._ready()
        before = self.counts()
        before_rows = self.financial_rows()
        tampered = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': '0' * 64})
        self.assertEqual(409, tampered.status_code, tampered.text)
        self.assertEqual('import_stale', tampered.json()['error']['code'], tampered.text)
        self.assert_financial_prestate(before_rows, before)
        self.assertNotIn('customer', tampered.text.lower())
        bad_finance = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan),
                  'financial': {'amount': '700.00'}})
        self.assertEqual(422, bad_finance.status_code, bad_finance.text)
        self.assertEqual('import_invalid', bad_finance.json()['error']['code'], bad_finance.text)
        self.assertNotIn('700.00', bad_finance.text)
        self.assert_financial_prestate(before_rows, before)

    def _ready_after_tamper(self):
        self.provision('parser2')
        return self._ready()

    def _disabled_source_accept(self):
        self.provision('parser2')
        set_result, review, plan = self._ready()
        self.set_connection_enabled(False)
        before = self.counts()
        before_rows = self.financial_rows()
        response = self.accept(review, plan)
        return before, before_rows, response

    def test_defect_a07_16_disabled_source_observed_imp_130(self):
        """IMP-130 defect signature (delete when disabled source returns import_stale)."""
        before, before_rows, response = self._disabled_source_accept()
        self.assertEqual((409, 'source_unavailable'),
                         (response.status_code, response.json()['error']['code']), response.text)
        self.assert_financial_prestate(before_rows, before)

    @unittest.expectedFailure
    def test_a07_16_disabled_source_makes_preview_stale_imp_130(self):
        """A07-16; AC-IMP-007G-01; IMP-130: disabled source must report import_stale."""
        before, before_rows, response = self._disabled_source_accept()
        # r7 permits the closed 409/422 refusal union; pin single observed status.
        self.assertEqual(409, response.status_code, response.text)
        self.assertEqual('import_stale', response.json()['error']['code'])
        self.assert_financial_prestate(before_rows, before)

    def test_a07_16_re_enable_accept_and_historical_replay(self):
        """A07-16; AC-IMP-007G-01, AC-IMP-007G-06: old matching receipt replays after disable."""
        self.provision('parser2')
        set_result, review, plan = self._ready()
        accepted = self.accept(review, plan)
        self.assertEqual(200, accepted.status_code, accepted.text)
        with self.owner_db.engine.begin() as conn:
            operation = execute(conn, """SELECT operation_id::text FROM wl_ingestion.receipts
                WHERE operation_kind='ACCEPT' ORDER BY created_at LIMIT 1""").scalar_one()
        accepted_counts = self.counts()
        accepted_rows = self.financial_rows()
        self.set_connection_enabled(False)
        replay = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(accepted.content, replay.content)
        self.assert_financial_prestate(accepted_rows, accepted_counts)

    def test_a07_17_generation_change_between_preview_and_lock_is_stale(self):
        """A07-17; AC-IMP-007G-01, AC-IMP-007G-06: product generation and decision changes make preview stale."""
        for change in ('accepted_generation', 'mapping_generation', 'control_generation',
                       'decision_revision', 'authority'):
            with self.subTest(change=change):
                self.provision('parser2')
                base_row = dict(id='base', created_at='2026-01-01T11:00:00+00:00',
                                completed_at='2026-01-01T12:00:00+00:00',
                                payin_cad='700.00', payout_btc='0.01000000')
                base_minimal, base_raw, base_discovery = self._trade_fixture([base_row])
                _, _, base_plan, base_response, base_decisions = self.accept_set(
                    minimal=base_minimal, raw=base_raw, discovery=base_discovery)
                self.assertEqual(200, base_response.status_code, base_response.text)
                existing = self.existing_targets(base_decisions)
                accepted_record = next(f['accepted_revision_id'] for f in base_plan['facts']
                                       if f['collection'] == 'records')
                pending_row = dict(id='pending', created_at='2026-01-01T11:05:00+00:00',
                                   completed_at='2026-01-01T12:05:00+00:00',
                                   payin_cad='710.00', payout_btc='0.01010000')
                p_minimal, p_raw, p_discovery = self._trade_fixture([pending_row])
                pending_set, pending_review, pending_plan, pending_response, _ = self.accept_set(
                    minimal=p_minimal, raw=p_raw, discovery=p_discovery,
                    existing=existing, accept=False)
                self.assertIsNone(pending_response, pending_review)
                self.assertEqual('READY', pending_review['state'], pending_review)
                with self.owner_db.engine.begin() as conn:
                    accepted_before, mapping_before, control_before = execute(conn, """SELECT
                        accepted_generation,mapping_generation,control_generation
                        FROM wl_ingestion.roots""").one()
                    links_before = int(execute(conn, 'SELECT count(*) FROM wl_ingestion.authority_links').scalar_one())
                    decision_before = int(execute(conn, """SELECT coalesce(max(revision),0)
                        FROM wl_ingestion.decisions WHERE set_id=:id""",
                        id=pending_set['id']).scalar_one())
                if change == 'accepted_generation':
                    other_row = dict(id='other', created_at='2026-01-02T11:00:00+00:00',
                                     completed_at='2026-01-02T12:00:00+00:00',
                                     payin_cad='720.00', payout_btc='0.01020000')
                    o_minimal, o_raw, o_discovery = self._trade_fixture([other_row])
                    _, _, _, other_response, _ = self.accept_set(
                        minimal=o_minimal, raw=o_raw, discovery=o_discovery, existing=existing)
                    self.assertEqual(200, other_response.status_code, other_response.text)
                elif change == 'mapping_generation':
                    map_row = dict(id='mapped', created_at='2026-01-03T11:00:00+00:00',
                                   completed_at='2026-01-03T12:00:00+00:00',
                                   payin_cad='730.00', payout_btc='0.01030000')
                    m_minimal, m_raw, m_discovery = self._trade_fixture([map_row])
                    m_minimal['accounts'][0]['source_account_key'] = 'crypto-new'
                    m_minimal['accounts'][0]['label'] = 'Synthetic crypto new'
                    _, _, _, other_response, _ = self.accept_set(
                        minimal=m_minimal, raw=m_raw, discovery=m_discovery, existing=existing)
                    self.assertEqual(200, other_response.status_code, other_response.text)
                elif change == 'control_generation':
                    other_set = self.create_set()
                    cancelled = self.cancel_direct(other_set)
                    self.assertEqual('CANCELLED', cancelled.get('state'))
                elif change == 'decision_revision':
                    self.decide_proposed(pending_set['id'], pending_review, existing=existing)
                else:
                    connection2 = self.new_connection('Synthetic c2')
                    b_minimal, b_raw, b_discovery = self._trade_fixture([base_row])
                    _, _, _, other_response, _ = self.accept_set(
                        minimal=b_minimal, raw=b_raw, discovery=b_discovery,
                        connection=connection2, existing=existing,
                        authorities=[('independent', 'records', '0', accepted_record)])
                    self.assertEqual(200, other_response.status_code, other_response.text)
                with self.owner_db.engine.begin() as conn:
                    accepted_after, mapping_after, control_after = execute(conn, """SELECT
                        accepted_generation,mapping_generation,control_generation
                        FROM wl_ingestion.roots""").one()
                    links_after = int(execute(conn, 'SELECT count(*) FROM wl_ingestion.authority_links').scalar_one())
                    decision_after = int(execute(conn, """SELECT coalesce(max(revision),0)
                        FROM wl_ingestion.decisions WHERE set_id=:id""",
                        id=pending_set['id']).scalar_one())
                if change == 'accepted_generation':
                    self.assertGreater(accepted_after, accepted_before)
                    self.assertEqual(mapping_before, mapping_after)
                elif change == 'mapping_generation':
                    self.assertGreater(mapping_after, mapping_before)
                elif change == 'control_generation':
                    self.assertGreater(control_after, control_before)
                    self.assertEqual((accepted_before, mapping_before), (accepted_after, mapping_after))
                elif change == 'decision_revision':
                    self.assertGreater(decision_after, decision_before)
                    self.assertGreater(control_after, control_before)
                else:
                    self.assertGreater(links_after, links_before)
                with self.owner_db.engine.begin() as conn:
                    old_preview = execute(conn, """SELECT id::text,review_digest,plan_digest,plan_bytes
                        FROM wl_ingestion.previews WHERE id=:id""",
                        id=pending_review['id']).one()
                    preview_total = int(execute(conn,
                        'SELECT count(*) FROM wl_ingestion.previews').scalar_one())
                before_confirm = self.counts()
                before_confirm_rows = self.financial_rows()
                response = self.accept(pending_review, pending_plan)
                self.assertEqual(409, response.status_code, response.text)
                self.assertEqual('import_stale', response.json()['error']['code'])
                self.assertEqual({'error'}, set(response.json()))
                with self.owner_db.engine.begin() as conn:
                    old_preview_after = execute(conn, """SELECT id::text,review_digest,plan_digest,plan_bytes
                        FROM wl_ingestion.previews WHERE id=:id""",
                        id=pending_review['id']).one()
                    preview_total_after = int(execute(conn,
                        'SELECT count(*) FROM wl_ingestion.previews').scalar_one())
                self.assertEqual(old_preview, old_preview_after)
                self.assertEqual(preview_total, preview_total_after)
                self.assertEqual(codec.digest(pending_plan), old_preview[2])
                self.assert_financial_prestate(before_confirm_rows, before_confirm)

        # Held-lock branch: start confirm first, observe its lock wait, then run a
        # product acceptance bump in the blocker transaction, release, and prove
        # post-wait recheck refuses import_stale with no added financial row.
        import psycopg
        import threading
        from kurafolio.persistence.identity import REALM_KEYS
        self.provision('parser2')
        set_pending, review_pending, plan_pending = self._ready()
        set_bump, review_bump, plan_bump = self._ready()
        operation = str(uuid.uuid4())
        realm = dict(zip(REALM_KEYS, self.principal.realm))
        with self.owner_db.engine.begin() as conn:
            held_preview = execute(conn, """SELECT id::text,review_digest,plan_digest,plan_bytes
                FROM wl_ingestion.previews WHERE id=:id""", id=review_pending['id']).one()
            held_preview_total = int(execute(conn,
                'SELECT count(*) FROM wl_ingestion.previews').scalar_one())
        blocker = psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False)
        second = psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False)
        waiter_thread = None
        try:
            blocker.execute('SELECT 1 FROM wl_identity.instance_auth_state WHERE id=1 FOR UPDATE')
            outcome = {}
            def confirm_waiter():
                try:
                    with psycopg.connect(self.conninfo('gateway', self.dbname), autocommit=False) as conn:
                        with conn.transaction():
                            outcome['row'] = (conn.execute(
                                "SELECT wl_ingestion.accept_preview_v1(%s::text,%s::uuid,%s::bigint,"
                                "%s::jsonb,%s::text,%s::jsonb)",
                                (self.principal.session_digest, self.principal.user_id,
                                 self.principal.credential_version, json.dumps(realm),
                                 self.app.state.auth.imports.catalog_digest,
                                 json.dumps({'operation_id': operation,
                                             'preview_digest': codec.digest(plan_pending),
                                             'preview_id': review_pending['id']},
                                            sort_keys=True, separators=(',', ':')))).fetchone()[0],)
                except Exception as error:
                    outcome['error'] = error
            waiter_thread = threading.Thread(target=confirm_waiter, daemon=True)
            waiter_thread.start()
            deadline = time.monotonic() + 10
            while waiter_thread.is_alive():
                with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as admin:
                    waiting = admin.execute("""SELECT count(*) FROM pg_catalog.pg_stat_activity
                        WHERE datname=current_database() AND pid<>pg_backend_pid()
                          AND wait_event_type='Lock' AND query ILIKE '%accept_preview_v1%'""").fetchone()[0]
                if waiting >= 1:
                    break
                self.assertLess(time.monotonic(), deadline, 'confirm did not wait before bump')
                time.sleep(0.02)
            # Bump product acceptance executes after the waiter was observed waiting.
            bump_payload = json.dumps({'operation_id': str(uuid.uuid4()),
                                       'preview_digest': codec.digest(plan_bump),
                                       'preview_id': review_bump['id']},
                                      sort_keys=True, separators=(',', ':'))
            bump_result = blocker.execute(
                "SELECT wl_ingestion.accept_preview_v1(%s::text,%s::uuid,%s::bigint,"
                "%s::jsonb,%s::text,%s::jsonb)",
                (self.principal.session_digest, self.principal.user_id,
                 self.principal.credential_version, json.dumps(realm),
                 self.app.state.auth.imports.catalog_digest, bump_payload)).fetchone()[0]
            self.assertIs(True, bump_result.get('ok'), bump_result)
            # A second blocker holds the target set so the committed post-bump
            # financial baseline can be read while confirm is still waiting.
            second.execute('SELECT 1 FROM wl_ingestion.sets WHERE id=%s FOR UPDATE',
                           (set_pending['id'],))
            blocker.commit()
            blocker.close()
            deadline = time.monotonic() + 10
            while waiter_thread.is_alive():
                with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as admin:
                    waiting = admin.execute("""SELECT count(*) FROM pg_catalog.pg_stat_activity
                        WHERE datname=current_database() AND pid<>pg_backend_pid()
                          AND wait_event_type='Lock' AND query ILIKE '%accept_preview_v1%'""").fetchone()[0]
                if waiting >= 1:
                    break
                self.assertLess(time.monotonic(), deadline, 'confirm did not wait after bump')
                time.sleep(0.02)
            baseline_rows = self.financial_rows()
            baseline_counts = self.counts()
            second.rollback()
            second.close()
            waiter_thread.join(timeout=30)
            self.assertFalse(waiter_thread.is_alive())
            if 'error' in outcome:
                raise outcome['error']
            result = outcome['row'][0]
            self.assertIs(False, result['ok'], result)
            self.assertEqual('import_stale', result['code'], result)
            with self.owner_db.engine.begin() as conn:
                held_preview_after = execute(conn, """SELECT id::text,review_digest,plan_digest,plan_bytes
                    FROM wl_ingestion.previews WHERE id=:id""",
                    id=review_pending['id']).one()
                held_preview_total_after = int(execute(conn,
                    'SELECT count(*) FROM wl_ingestion.previews').scalar_one())
            self.assertEqual(held_preview, held_preview_after)
            self.assertEqual(held_preview_total, held_preview_total_after)
            self.assertEqual(codec.digest(plan_pending), held_preview[2])
            self.assert_financial_prestate(baseline_rows, baseline_counts)
        finally:
            for conn in (blocker, second):
                try:
                    conn.close()
                except Exception:
                    pass
            if waiter_thread is not None and waiter_thread.is_alive():
                waiter_thread.join(timeout=5)

    def _a07_19_prepare_users(self):
        from fastapi.testclient import TestClient

        self.provision('parser2')
        minimal = deepcopy(ORACLE['minimal-parser2.json'])
        raw = ORACLE['trade.csv'].encode()
        discovery = ORACLE['parser2.json']
        a_set, a_review, a_plan, a_response, a_decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery)
        self.assertIsNotNone(a_response, a_review)
        self.assertEqual(200, a_response.status_code, a_response.text)
        member = self.product_member(1)
        client = self.enterContext(TestClient(
            self.app, base_url='http://localhost', client=('127.0.1.2', 1234)))
        client.cookies.set(self.settings.cookie_name, member['token'])
        headers = {'Origin': self.settings.origin, 'X-CSRF-Token': member['csrf']}
        principal = self.app.state.auth.resolve(member['token'])
        created = client.post(
            '/api/v2/import-sets', headers=headers,
            json={'operation_id': str(uuid.uuid4()),
                  'members': self.new_set_body(member['connection'])})
        self.assertEqual(201, created.status_code, created.text)
        b_set = created.json()
        self.stage_member(b_set, b_set['members'][0], minimal, raw, discovery,
                          principal=principal)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        b_preview, b_review, b_plan = self.preview(b_set['id'])
        self.assertEqual('NEEDS_MAPPING', b_review['state'], b_review)
        self.assertIsNone(b_plan)
        return {
            'minimal': minimal, 'raw': raw, 'discovery': discovery,
            'a_set': a_set, 'a_review': a_review, 'a_plan': a_plan,
            'a_receipt': a_response, 'a_decisions': a_decisions,
            'member': member, 'client': client, 'headers': headers,
            'principal': principal, 'b_set': b_set, 'b_review': b_review,
            'b_preview': b_preview,
        }

    def _a07_19_mapping_attempt(self, kind, use_foreign):
        pair = self._a07_19_prepare_users()
        a_target = next(m for m in pair['a_decisions']['mappings']
                        if m['entity_kind'] == kind)
        target = {'mode': 'existing', 'id': a_target['target']['id'],
                  'version': a_target['target']['version']}
        if not use_foreign:
            target = dict(target, id=str(uuid.uuid4()))
        decisions = self.proposed_decisions(
            pair['b_review'], existing={(kind, a_target['local_id']): target})
        tenant, portfolio = pair['principal'].user_id, pair['principal'].portfolio_id
        a_tenant, a_portfolio = self.tenant, self.portfolio

        def operation_counts():
            with self.owner_db.engine.begin() as conn:
                receipts = int(execute(conn, """SELECT count(*) FROM wl_ingestion.receipts
                    WHERE tenant_id=:t AND portfolio_id=:p AND operation_kind='DECISIONS'""",
                    t=tenant, p=portfolio).scalar_one())
                audits = int(execute(conn, """SELECT count(*) FROM wl_ingestion.audit
                    WHERE tenant_id=:t AND portfolio_id=:p AND action='DECIDED'""",
                    t=tenant, p=portfolio).scalar_one())
                accepted, mapping, control = execute(conn, """SELECT accepted_generation,
                    mapping_generation,control_generation FROM wl_ingestion.roots
                    WHERE tenant_id=:t AND portfolio_id=:p""", t=tenant, p=portfolio).one()
                authority_links = int(execute(conn, """SELECT count(*) FROM wl_ingestion.authority_links
                    WHERE tenant_id=:t AND portfolio_id=:p""", t=tenant, p=portfolio).scalar_one())
            return receipts, audits, int(accepted), int(mapping), int(control), authority_links

        def accepted_rows_snapshot():
            rows = self.financial_rows()
            out = {}
            for table, items in rows.items():
                if table == 'receipts':
                    out[table] = [row for row in items
                                  if json.loads(row).get('operation_kind') != 'DECISIONS']
                elif table == 'audit':
                    out[table] = [row for row in items
                                  if json.loads(row).get('action') != 'DECIDED']
                elif table == 'roots':
                    continue
                else:
                    out[table] = items
            return out

        before_accepted = accepted_rows_snapshot()
        before_counts = self.counts()
        before_ops = operation_counts()
        response = pair['client'].put(
            f"/api/v2/import-sets/{pair['b_set']['id']}/decisions",
            headers=pair['headers'],
            json={'set_id': pair['b_set']['id'], 'decisions': decisions})
        status = response.status_code
        result = response.json()
        after_decision_accepted = accepted_rows_snapshot()
        after_decision_counts = self.counts()
        after_decision_ops = operation_counts()
        with self.owner_db.engine.begin() as conn:
            state_after_decision = tuple(execute(conn, """SELECT state,revision
                FROM wl_ingestion.sets WHERE id=:id""", id=pair['b_set']['id']).one())
        prep_outcome = None
        new_preview_state = None
        new_review = None
        state_after_prepare = None
        if 200 <= status < 300:
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                prep_outcome = worker._prepare_once()
            _, new_review, new_plan = self.preview(pair['b_set']['id'])
            new_preview_state = new_review['state']
            self.assertIsNone(new_plan)
            with self.owner_db.engine.begin() as conn:
                state_after_prepare = execute(conn, """SELECT state FROM wl_ingestion.sets
                    WHERE id=:id""", id=pair['b_set']['id']).scalar_one()
        after_prepare_accepted = accepted_rows_snapshot()
        after_prepare_counts = self.counts()
        after_prepare_ops = operation_counts()
        with self.owner_db.engine.begin() as conn:
            foreign_mapping_refs = int(execute(conn, """SELECT count(*) FROM wl_ingestion.mappings
                WHERE entity_id=CAST(:target AS uuid)
                  AND NOT (tenant_id=:at AND portfolio_id=:ap)""",
                target=target['id'], at=a_tenant, ap=a_portfolio).scalar_one())
        return {
            'status': status, 'result': result,
            'accepted_rows_unchanged_after_decision': before_accepted == after_decision_accepted,
            'accepted_rows_unchanged_after_prepare': before_accepted == after_prepare_accepted,
            'state_after_decision': state_after_decision,
            'state_after_prepare': state_after_prepare,
            'prep_outcome': prep_outcome, 'new_preview_state': new_preview_state,
            'new_review': new_review,
            'accepted_generation_delta': after_decision_ops[2] - before_ops[2],
            'mapping_generation_delta': after_decision_ops[3] - before_ops[3],
            'control_generation_delta': after_decision_ops[4] - before_ops[4],
            'decision_receipts_delta': after_decision_ops[0] - before_ops[0],
            'decided_audit_delta': after_decision_ops[1] - before_ops[1],
            'authority_links_delta': after_decision_ops[5] - before_ops[5],
            'prepare_extra_control_delta': after_prepare_ops[4] - after_decision_ops[4],
            'prepare_extra_receipts_delta': after_prepare_ops[0] - after_decision_ops[0],
            'prepare_extra_audit_delta': after_prepare_ops[1] - after_decision_ops[1],
            'foreign_mapping_refs': foreign_mapping_refs,
            'target_id': target['id'],
        }

    def _a07_19_runtime_view(self, tenant, portfolio):
        import psycopg
        with psycopg.connect(self.conninfo('runtime', self.dbname), autocommit=False) as conn:
            try:
                conn.execute("SELECT set_config('ledger.tenant_id',%s,true),"
                             "set_config('ledger.portfolio_id',%s,true)",
                             (tenant, portfolio))
                return {
                    'revisions': {row[0] for row in conn.execute(
                        'SELECT id::text FROM wl_ingestion.source_revisions').fetchall()},
                    'heads': {row[0] for row in conn.execute(
                        'SELECT revision_id::text FROM wl_ingestion.activity_heads').fetchall()},
                    'mappings': {tuple(row) for row in conn.execute("""SELECT entity_kind,
                        entity_id::text,entity_version FROM wl_ingestion.mappings""").fetchall()},
                    'receipts': {row[0] for row in conn.execute(
                        'SELECT id::text FROM wl_ingestion.receipts').fetchall()},
                }
            finally:
                conn.rollback()

    def test_a07_19_two_users_same_ids_isolated(self):
        """A07-19; AC-IMP-007G-01, AC-IMP-007G-06: two importing users never share scoped data."""
        from fastapi.testclient import TestClient
        from sqlalchemy import text
        from sqlalchemy.exc import DBAPIError
        self.provision('parser2')
        minimal = deepcopy(ORACLE['minimal-parser2.json'])
        raw = ORACLE['trade.csv'].encode()
        discovery = ORACLE['parser2.json']
        a_set, a_review, a_plan, a_response, a_decisions = self.accept_set(
            minimal=minimal, raw=raw, discovery=discovery)
        self.assertEqual(200, a_response.status_code, a_response.text)
        member = self.product_member(1)
        b_client, b_headers = self.member_client(member)
        b_set, b_review, b_plan, b_confirm, b_decisions, b_principal = \
            self.accept_member_fixture(member, b_client, b_headers, minimal, raw, discovery)
        self.assertIsNotNone(b_decisions)
        a_receipt = a_response.json()['id']
        b_receipt = b_confirm.json()['id']
        b_tenant, b_portfolio = b_principal.user_id, b_principal.portfolio_id
        with self.owner_db.engine.begin() as conn:
            def scoped(tenant, portfolio):
                rows = execute(conn, """SELECT id::text,pg_catalog.convert_from(typed_bytes,'UTF8')
                    FROM wl_ingestion.source_revisions
                    WHERE tenant_id=:t AND portfolio_id=:p AND collection='records'""",
                    t=tenant, p=portfolio).all()
                revisions = set(execute(conn, """SELECT id::text FROM wl_ingestion.source_revisions
                    WHERE tenant_id=:t AND portfolio_id=:p""", t=tenant, p=portfolio).scalars().all())
                heads = execute(conn, """SELECT h.economic_group_id::text,h.revision_id::text,
                    pg_catalog.convert_from(sr.typed_bytes,'UTF8')
                    FROM wl_ingestion.activity_heads h JOIN wl_ingestion.source_revisions sr
                      ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                    WHERE h.tenant_id=:t AND h.portfolio_id=:p""", t=tenant, p=portfolio).all()
                mappings = execute(conn, """SELECT entity_kind,entity_id::text,entity_version
                    FROM wl_ingestion.mappings WHERE tenant_id=:t AND portfolio_id=:p""",
                    t=tenant, p=portfolio).all()
                sets = set(execute(conn, 'SELECT id::text FROM wl_ingestion.sets WHERE tenant_id=:t AND portfolio_id=:p',
                                   t=tenant, p=portfolio).scalars().all())
                receipts = set(execute(conn, 'SELECT id::text FROM wl_ingestion.receipts WHERE tenant_id=:t AND portfolio_id=:p',
                                       t=tenant, p=portfolio).scalars().all())
                return {'records': rows, 'revisions': revisions, 'heads': heads,
                        'mappings': {tuple(row) for row in mappings},
                        'mapping_target_ids': {row[1] for row in mappings},
                        'sets': sets, 'receipts': receipts}
            a_rows = scoped(self.tenant, self.portfolio)
            b_rows = scoped(b_tenant, b_portfolio)
        for rows in (a_rows, b_rows):
            self.assertEqual(1, len(rows['records']))
            record = json.loads(rows['records'][0][1])
            self.assertEqual(('trade-x', 'r1'),
                             (record['identity']['source_id'], record['identity']['revision']))
            self.assertEqual(1, len(rows['heads']))
            head = json.loads(rows['heads'][0][2])
            self.assertEqual(('trade-x', 'r1'),
                             (head['identity']['source_id'], head['identity']['revision']))
            self.assertEqual(4, len(rows['mappings']))
            self.assertIn('account', {m[0] for m in rows['mappings']})
            self.assertIn('instrument', {m[0] for m in rows['mappings']})
        self.assertTrue(a_rows['mapping_target_ids'])
        self.assertTrue(b_rows['mapping_target_ids'])
        self.assertTrue(a_rows['mapping_target_ids'].isdisjoint(b_rows['mapping_target_ids']))
        self.assertTrue({row[0] for row in a_rows['records']}.isdisjoint(
            {row[0] for row in b_rows['records']}))
        self.assertTrue({row[1] for row in a_rows['heads']}.isdisjoint(
            {row[1] for row in b_rows['heads']}))
        self.assertTrue(a_rows['sets'].isdisjoint(b_rows['sets']))
        self.assertEqual(4, len(a_rows['mapping_target_ids']))
        self.assertEqual(4, len(b_rows['mapping_target_ids']))
        self.assertTrue({m[2] for m in a_rows['mappings']}.isdisjoint(
            {m[2] for m in b_rows['mappings']}))
        self.assertIn(a_receipt, a_rows['receipts'])
        self.assertIn(b_receipt, b_rows['receipts'])
        self.assertTrue(a_rows['receipts'].isdisjoint(b_rows['receipts']))
        a_view = self._a07_19_runtime_view(self.tenant, self.portfolio)
        b_view = self._a07_19_runtime_view(b_tenant, b_portfolio)
        # Exact scoped view: own IDs present, other tenant IDs absent.
        self.assertEqual({
            'revisions': a_rows['revisions'],
            'heads': {row[1] for row in a_rows['heads']},
            'mappings': a_rows['mappings'], 'receipts': a_rows['receipts'],
        }, a_view)
        self.assertEqual({
            'revisions': b_rows['revisions'],
            'heads': {row[1] for row in b_rows['heads']},
            'mappings': b_rows['mappings'], 'receipts': b_rows['receipts'],
        }, b_view)
        self.assertTrue(a_view['revisions'].isdisjoint(b_view['revisions']))
        self.assertTrue(a_view['heads'].isdisjoint(b_view['heads']))
        self.assertTrue(a_view['mappings'].isdisjoint(b_view['mappings']))
        self.assertTrue(a_view['receipts'].isdisjoint(b_view['receipts']))
        before = self.counts()
        before_rows = self.financial_rows()

        def check_foreign_handles():
            pairs = (
                (b_client, b_headers, (a_set['id'], a_review['id'], a_receipt)),
                (self.client, self.headers, (b_set['id'], b_review['id'], b_receipt)),
            )
            for client, headers, ids in pairs:
                paths = (f'/api/v2/import-sets/{ids[0]}',
                         f'/api/v2/import-previews/{ids[1]}',
                         f'/api/v2/import-receipts/{ids[2]}')
                random_paths = (f'/api/v2/import-sets/{uuid.uuid4()}',
                                f'/api/v2/import-previews/{uuid.uuid4()}',
                                f'/api/v2/import-receipts/{uuid.uuid4()}')
                for path, random_path in zip(paths, random_paths, strict=True):
                    real = client.get(path, headers=headers)
                    missing = client.get(random_path, headers=headers)
                    self.assertEqual((404, 'not_found'),
                                     (real.status_code, real.json()['error']['code']),
                                     real.text)
                    self.assertEqual((404, 'not_found'),
                                     (missing.status_code, missing.json()['error']['code']),
                                     missing.text)
                    for ident in ids:
                        self.assertNotIn(ident, real.text)
            self.assert_financial_prestate(before_rows, before)

        check_foreign_handles()
        pooled = Database(self.configs['runtime'], schema_mode='ingestion')
        try:
            # Savepoint rollback in a scoped transaction, then pooled no-scope refusal.
            with pooled.engine.connect() as conn:
                trans = conn.begin()
                execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                    set_config('ledger.portfolio_id',:p,true)""",
                    t=self.tenant, p=self.portfolio)
                savepoint = conn.begin_nested()
                with self.assertRaises(DBAPIError) as caught:
                    conn.execute(text('SELECT 1/0'))
                self.assertEqual('22012', caught.exception.orig.sqlstate)
                savepoint.rollback()
                trans.commit()
            check_foreign_handles()
            with pooled.engine.connect() as conn:
                with self.assertRaises(DBAPIError) as caught:
                    conn.execute(text('SELECT count(*) FROM wl_ingestion.sets')).scalar_one()
                self.assertEqual('42501', caught.exception.orig.sqlstate)
                conn.rollback()
            # Failed transaction rollback, then pooled no-scope refusal.
            with pooled.engine.connect() as conn:
                trans = conn.begin()
                execute(conn, """SELECT set_config('ledger.tenant_id',:t,true),
                    set_config('ledger.portfolio_id',:p,true)""",
                    t=b_tenant, p=b_portfolio)
                with self.assertRaises(DBAPIError) as caught:
                    conn.execute(text('SELECT 1/0'))
                self.assertEqual('22012', caught.exception.orig.sqlstate)
                trans.rollback()
            check_foreign_handles()
            with pooled.engine.connect() as conn:
                with self.assertRaises(DBAPIError) as caught:
                    conn.execute(text('SELECT count(*) FROM wl_ingestion.sets')).scalar_one()
                self.assertEqual('42501', caught.exception.orig.sqlstate)
                conn.rollback()
        finally:
            pooled.close()
        check_foreign_handles()

    @staticmethod
    def _normalize_review_ids(value):
        import re
        uuid_re = re.compile(r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}')
        hash_re = re.compile(r'[0-9a-f]{64}')
        instant_re = re.compile(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?\+00:00')
        if isinstance(value, dict):
            return {key: Imp007gBookingPostgresTests._normalize_review_ids(child)
                    for key, child in value.items()}
        if isinstance(value, list):
            return [Imp007gBookingPostgresTests._normalize_review_ids(child) for child in value]
        if isinstance(value, str):
            value = uuid_re.sub('<uuid>', value)
            value = hash_re.sub('<hash>', value)
            return instant_re.sub('<instant>', value)
        return value

    def test_a07_19_foreign_mapping_target_same_nondisclosing_async(self):
        """A07-19; AC-IMP-007G-01, AC-IMP-007G-06: foreign/missing mapping targets share async path."""
        def outcome_signature(o):
            return (
                o['status'], 'error' in o['result'], o['state_after_decision'],
                o['state_after_prepare'], o['prep_outcome'], o['new_preview_state'],
                o['accepted_generation_delta'], o['mapping_generation_delta'],
                o['control_generation_delta'], o['decision_receipts_delta'],
                o['decided_audit_delta'], o['authority_links_delta'],
                o['prepare_extra_control_delta'], o['prepare_extra_receipts_delta'],
                o['prepare_extra_audit_delta'],
                o['accepted_rows_unchanged_after_decision'],
                o['accepted_rows_unchanged_after_prepare'],
                o['foreign_mapping_refs'])
        for kind in ('account', 'instrument'):
            with self.subTest(kind=kind):
                foreign = self._a07_19_mapping_attempt(kind, True)
                missing = self._a07_19_mapping_attempt(kind, False)
                expected = (
                    202, False, ('RECONCILING', 2), 'NEEDS_MAPPING', 'prepared',
                    'NEEDS_MAPPING', 0, 0, 1, 1, 1, 0, 0, 0, 0, True, True, 0)
                self.assertEqual(expected, outcome_signature(foreign))
                self.assertEqual(outcome_signature(foreign), outcome_signature(missing))
                self.assertEqual(
                    self._normalize_review_ids(foreign['new_review']),
                    self._normalize_review_ids(missing['new_review']))
                for outcome in (foreign, missing):
                    self.assertNotIn(outcome['target_id'], json.dumps(outcome['result']))
                    self.assertIsNotNone(outcome['new_review'])

    def test_a07_21_lost_commit_ack_retry_returns_original_bytes(self):
        """A07-21; AC-IMP-007G-01, AC-IMP-007G-06: same-realm retry recovers receipt only once."""
        from fastapi.testclient import TestClient
        self.provision('parser2')
        set_result, review, plan = self._ready()
        operation = str(uuid.uuid4())
        # Commit through the gateway role, then drop the client without reading the result.
        import psycopg
        from kurafolio.persistence.identity import REALM_KEYS
        realm = dict(zip(REALM_KEYS, self.principal.realm))
        with psycopg.connect(self.conninfo('gateway', self.dbname), autocommit=False) as conn:
            with conn.transaction():
                conn.execute(
                    "SELECT wl_ingestion.accept_preview_v1(%s::text,%s::uuid,%s::bigint,%s::jsonb,%s::text,%s::jsonb)",
                    (self.principal.session_digest, self.principal.user_id,
                     self.principal.credential_version, json.dumps(realm),
                     self.app.state.auth.imports.catalog_digest,
                     json.dumps({'operation_id': operation, 'preview_digest': codec.digest(plan),
                                 'preview_id': review['id']}, sort_keys=True, separators=(',', ':'))))
        accepted = self.counts()
        accepted_rows = self.financial_rows()
        with self.owner_db.engine.begin() as conn:
            stored = execute(conn, """SELECT id::text,result_bytes FROM wl_ingestion.receipts
                WHERE operation_kind='ACCEPT' ORDER BY created_at LIMIT 1""").one()
        self.assertEqual(1, accepted['receipts'])
        # A new authenticated session retries the same operation and recovers the original bytes.
        with TestClient(self.app, base_url='http://localhost') as fresh_client:
            auth = self.app.state.auth
            anonymous, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            auth.store.call('issue_anonymous_v1', auth_digest(anonymous))
            target = auth.store.call('login_target_v1', 'syntheticadmin')
            auth.store.call('login_commit_v1', target['user_id'], target['credential_version'],
                            auth_digest(anonymous), auth_digest(token))
            fresh_client.cookies.set(self.settings.cookie_name, token)
            fresh_headers = {'Origin': self.settings.origin, 'X-CSRF-Token': auth.csrf(token)}
            retry = fresh_client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=fresh_headers,
                json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
            self.assertEqual(200, retry.status_code, retry.text)
            self.assertEqual(stored[0], retry.json()['id'])
            self.assertEqual(stored[1], retry.content)
            self.assert_financial_prestate(accepted_rows, accepted)
            changed = fresh_client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=fresh_headers,
                json={'operation_id': operation, 'preview_digest': '0' * 64})
            self.assertEqual(409, changed.status_code)
            self.assertEqual('import_operation_conflict', changed.json()['error']['code'])
            fresh_get = fresh_client.get('/api/v2/import-receipts/' + stored[0], headers=fresh_headers)
            self.assertEqual(200, fresh_get.status_code, fresh_get.text)
            # A real product mapping change and preview expiry do not change same-operation receipt recovery.
            with self.owner_db.engine.begin() as conn:
                mapping_before = int(execute(conn, 'SELECT mapping_generation FROM wl_ingestion.roots').scalar_one())
            existing = self.existing_targets(plan)
            accepted_record = next(f['accepted_revision_id'] for f in plan['facts']
                                   if f['collection'] == 'records')
            connection2 = self.new_connection('Synthetic mapping change')
            base_row = dict(id='trade-x', created_at='2026-01-01T11:00:00+00:00',
                            completed_at='2026-01-01T12:00:00+00:00',
                            payin_cad='700.00', payout_btc='0.01000000')
            minimal_map, raw_map, disc_map = self._trade_fixture([base_row])
            _, review_map, plan_map, response_map, _ = self.accept_set(
                minimal=minimal_map, raw=raw_map, discovery=disc_map,
                connection=connection2, existing=existing,
                authorities=[('independent', 'records', '0', accepted_record)])
            self.assertIsNotNone(response_map, review_map)
            self.assertEqual(200, response_map.status_code, response_map.text)
            with self.owner_db.engine.begin() as conn:
                mapping_after = int(execute(conn, 'SELECT mapping_generation FROM wl_ingestion.roots').scalar_one())
            self.assertGreater(mapping_after, mapping_before)
            before_retry = self.counts()
            before_retry_rows = self.financial_rows()
            retry_mapping = fresh_client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=fresh_headers,
                json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
            self.assertEqual(stored[1], retry_mapping.content)
            self.assert_financial_prestate(before_retry_rows, before_retry)
        self.set_connection_enabled(False)
        retry_disabled = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(stored[1], retry_disabled.content)
        self.assert_financial_prestate(before_retry_rows, before_retry)
        with self.owner_db.engine.begin() as conn:
            preview_expires = execute(conn, 'SELECT expires_at FROM wl_ingestion.previews WHERE id=:id',
                                      id=review['id']).scalar_one()
        self.set_connection_enabled(True)
        before_expired_retry = self.counts()
        before_expired_retry_rows = self.financial_rows()
        with self.clock_at(preview_expires):
            self.login('syntheticadmin', 'Synthetic import password 123')
            retry_expired = self.client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
                json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
            self.assertEqual(200, retry_expired.status_code, retry_expired.text)
            self.assertEqual(stored[1], retry_expired.content)
            self.assert_financial_prestate(before_expired_retry_rows, before_expired_retry)
        # The fresh-session GET above already proved historical receipt access after recovery.

    def test_defect_imp_126_quarantined_restore_observed(self):
        """IMP-126/IMP-109 defect signature (delete when finalize-ingestion-restore lands)."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore()
        with self.assertRaises(AssertionError) as caught:
            self.finalize_restored_target(target)
        self.assertIn('IMP-109 missing', str(caught.exception))
        self.assertIn("invalid choice: 'finalize-ingestion-restore'", self.finalize_stderr)
        status, body = self.restored_target_response(target, self._quarantined_cookie)
        self.assertIsNone(status, body)
        self.assertEqual('create_app', body.get('stage'), body)
        self.assertEqual('instance_not_ready', body['error']['code'], body)
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                ready = execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()
                workers = execute(conn, 'SELECT enabled FROM wl_ingestion.workers').scalar_one()
                accepted = execute(conn, 'SELECT count(*) FROM wl_ingestion.accepted_inputs').scalar_one()
                receipts = execute(conn, """SELECT count(*) FROM wl_ingestion.receipts
                    WHERE operation_kind='ACCEPT'""").scalar_one()
                all_receipts = execute(conn, 'SELECT count(*) FROM wl_ingestion.receipts').scalar_one()
        finally:
            database.close()
        self.assertEqual((False, False, 1, 1, 3),
                         (ready, workers, accepted, receipts, all_receipts))

    @unittest.expectedFailure
    def test_a07_21_restore_old_realm_post_no_effect_imp_126(self):
        """A07-21; AC-IMP-007G-01; IMP-126 (IMP-109): old-realm POST on restored target has no effect."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore()
        self.finalize_restored_target(target)
        self.activate_restored_target(target)
        before_counts = {'inputs': 1, 'receipts': 1}
        status, body = self.restored_target_response(
            target, self._quarantined_cookie, method='POST',
            path=f"/api/v2/import-previews/{self._quarantined_review['id']}/confirm",
            json_body={'operation_id': self._quarantined_operation,
                       'preview_digest': codec.digest(self._quarantined_plan)},
            headers=self._quarantined_headers)
        self.assertEqual(401, status, body)
        self.assertEqual({'error'}, set(body), body)
        self.assertEqual('authentication_required', body['error']['code'], body)
        self.assertNotIn('700.00', json.dumps(body))
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                self.assertEqual(before_counts['inputs'], int(execute(
                    conn, 'SELECT count(*) FROM wl_ingestion.accepted_inputs').scalar_one()))
                self.assertEqual(before_counts['receipts'], int(execute(
                    conn, """SELECT count(*) FROM wl_ingestion.receipts
                        WHERE operation_kind='ACCEPT'""").scalar_one()))
        finally:
            database.close()
        with self.restored_app(target) as (client, settings, auth, headers):
            response = client.get('/api/v2/import-sets', headers=headers)
            self.assertEqual(200, response.status_code, response.text)
            fresh_realm = client.get('/api/v2/sources', headers=headers).json()['realm']
            self.assertNotEqual(self._quarantined_realm, fresh_realm)

    def test_a07_24_atomic_set_last_member_failure_books_nothing(self):
        """A07-24; AC-IMP-007G-01, AC-IMP-007G-06: failed/changed last member blocks the whole set."""
        from kurafolio.web_v2.auth import RequestError
        from kurafolio.ingestion.worker_sql import WorkerCallError
        from kurafolio.persistence.identity import REALM_KEYS
        import psycopg
        import threading
        good = ORACLE['minimal-parser2.json']
        raw = ORACLE['trade.csv'].encode()
        discovery = ORACLE['parser2.json']
        # O07-16 prestate: accepted_generation 4 and active head x-r1. An unresolved
        # last member reaches NEEDS_MAPPING then CONFLICT and leaves that prestate exact.
        self.provision('parser2')
        seed_row = dict(id='x', created_at='2026-01-01T10:00:00+00:00',
                        completed_at='2026-01-01T11:00:00+00:00',
                        payin_cad='700.00', payout_btc='0.01000000')
        fseed = self._trade_fixture([seed_row])
        _, _, _, seed_response, _ = self.accept_set(
            minimal=fseed[0], raw=fseed[1], discovery=fseed[2])
        self.assertEqual(200, seed_response.status_code, seed_response.text)
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False) as conn:
            with conn.transaction():
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute('UPDATE wl_ingestion.roots SET accepted_generation=4')
        conn_two = self.new_connection('Synthetic member two')
        body = [dict(self.create_body['members'][0]),
                dict(self.create_body['members'][0], connection_id=conn_two)]
        set_result = self.create_set(members=body)
        self.assertEqual(2, len(set_result['members']))
        bad = deepcopy(good)
        bad['records'][0]['identity']['source_id'] = ''
        bad['records'].append(deepcopy(bad['records'][0]))
        bad['records'][1]['local_id'] = '1'
        bad['provenance']['id_policy'] = 'ambiguous'
        self.stage_member(set_result, set_result['members'][0], good, raw, discovery)
        self.stage_member(set_result, set_result['members'][1], bad, raw, discovery)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            self.assertEqual('prepared', worker._prepare_once())
        self.assertTrue(any('code=needs_mapping' in line for line in logs.output), logs.output)
        _, review_needs, plan_needs = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', review_needs['state'])
        self.assertIsNone(plan_needs)
        self.decide_proposed(set_result['id'], review_needs)
        before = self.counts()
        before_rows = self.financial_rows()
        self.assertEqual(4, before['accepted_generation'])
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            self.assertEqual('prepared', worker._prepare_once())
        self.assertTrue(any('code=conflict' in line for line in logs.output), logs.output)
        _, review, plan = self.preview(set_result['id'])
        self.assertEqual('CONFLICT', review['state'], review)
        self.assertIsNone(plan)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('CONFLICT', execute(
                conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                id=set_result['id']).scalar_one())
            self.assertEqual(4, int(execute(
                conn, 'SELECT accepted_generation FROM wl_ingestion.roots').scalar_one()))
            head = execute(conn, """SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8')
                FROM wl_ingestion.activity_heads h JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalar_one()
        identity = json.loads(head)['identity']
        self.assertEqual('x-r1', identity['source_id'] + '-' + identity['revision'])
        self.assert_financial_prestate(before_rows, before)

        # A rejected last member rejects the whole selected unit; no preview or
        # ACCEPT effect exists and a new set is required.
        self.provision('parser2')
        conn_two = self.new_connection('Synthetic member two')
        set_result = self.create_set(members=[
            dict(self.create_body['members'][0]),
            dict(self.create_body['members'][0], connection_id=conn_two)])
        self.stage_member(set_result, set_result['members'][0], good, raw, discovery)
        before = self.counts()
        before_rows = self.financial_rows()
        member = set_result['members'][1]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw), 'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        request = {**ids, 'version': 1, 'realm_digest': bound['realm_digest'],
                   'credential_epoch': '1', 'job_id': bound['job_id'],
                   'fence': bound['fence'], 'work_kind': 'normalize'}
        self.worker_sql().call('claim_member_v1', dict(
            request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
            context_digest=sha(context)), token=token)
        proof = {'job_id': bound['job_id'], 'fence': bound['fence'], 'state': 'not_created',
                 'launcher_instance_id': str(uuid.uuid4()), 'proof_digest': '1' * 64,
                 'checked_at': _instant_dict(datetime.now(UTC).replace(microsecond=0).isoformat())}
        ack = self.worker_sql().call('finish_member_v1', dict(
            request, request_id=str(uuid.uuid4()), outcome='rejected',
            cleanup_proofs=[proof], error_code='import_invalid'), token=token)
        self.assertEqual('rejected', ack['state'])
        with self.owner_db.engine.begin() as conn:
            self.assertEqual('REJECTED', execute(
                conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                id=set_result['id']).scalar_one())
            states = [row[0] for row in execute(conn, """SELECT state FROM wl_ingestion.members
                WHERE set_id=:id ORDER BY ordinal""", id=set_result['id']).all()]
            self.assertEqual(['rejected', 'rejected'], states)
            self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.previews').scalar_one()))
        self.assertEqual('no_work', self.worker()._prepare_once())
        self.assert_financial_prestate(before_rows, before)

        # Stale last member before prepare: changing the connection context between
        # members refuses the last member import_stale and leaves the set RECEIVING.
        self.provision('parser2')
        body = [dict(self.create_body['members'][0]), dict(self.create_body['members'][0])]
        set_stale = self.create_set(members=body)
        self.stage_member(set_stale, set_stale['members'][0], good, raw, discovery)
        self.set_connection_enabled(False)
        self.set_connection_enabled(True)
        before_stale = self.counts()
        before_stale_rows = self.financial_rows()
        with self.assertRaises(RequestError) as stale_stage:
            self.stage_member(set_stale, set_stale['members'][1], good, raw, discovery)
        self.assertEqual(('import_stale', 409),
                         (stale_stage.exception.code, stale_stage.exception.status))
        with self.owner_db.engine.begin() as conn:
            member_states = [row[0] for row in execute(conn, """SELECT state FROM wl_ingestion.members
                WHERE set_id=:id ORDER BY ordinal""", id=set_stale['id']).all()]
            set_state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                id=set_stale['id']).scalar_one()
            previews = int(execute(conn, 'SELECT count(*) FROM wl_ingestion.previews WHERE set_id=:id',
                                   id=set_stale['id']).scalar_one())
        self.assertEqual(['admitted', 'waiting'], member_states)
        self.assertEqual('RECEIVING', set_state)
        self.assertEqual(0, previews)
        self.assert_financial_prestate(before_stale_rows, before_stale)

        # Stale last member at confirm with waiter-first ordering: start confirm,
        # observe its lock wait, change the last member's own source context through
        # the product source function (disable then enable increments generation),
        # release, and prove post-wait refusal import_stale with exact prestate.
        self.provision('parser2')
        conn_two = self.new_connection('Synthetic member two')
        body = [dict(self.create_body['members'][0]),
                dict(self.create_body['members'][0], connection_id=conn_two)]
        set_ready = self.create_set(members=body)
        x_row = dict(id='wait-x', created_at='2026-01-01T11:00:00+00:00',
                     completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                     payout_btc='0.01000000')
        y_row = dict(id='wait-y', created_at='2026-01-02T11:00:00+00:00',
                     completed_at='2026-01-02T12:00:00+00:00', payin_cad='1400.00',
                     payout_btc='0.02000000')
        fx = self._trade_fixture([x_row])
        fy = self._trade_fixture([y_row])
        self.stage_member(set_ready, set_ready['members'][0], fx[0], fx[1], fx[2])
        self.stage_member(set_ready, set_ready['members'][1], fy[0], fy[1], fy[2])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review_ready, plan_ready = self.preview(set_ready['id'])
        self.assertEqual('NEEDS_MAPPING', review_ready['state'])
        self.decide_proposed(set_ready['id'], review_ready)
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review_ready, plan_ready = self.preview(set_ready['id'])
        self.assertEqual('READY', review_ready['state'], review_ready)
        self.assertIsNotNone(plan_ready)
        before_confirm = self.counts()
        before_confirm_rows = self.financial_rows()
        last_conn = self.client.get(
            f'/api/v2/source-connections/{conn_two}', headers=self.headers).json()['resource']
        source_realm = self.client.get('/api/v2/sources').json()['realm']
        source_catalog = self.app.state.auth.sources.catalog_digest
        realm = dict(zip(REALM_KEYS, self.principal.realm))
        operation = str(uuid.uuid4())
        blocker = psycopg.connect(self.conninfo('migration', self.dbname), autocommit=False)
        waiter_thread = None
        try:
            blocker.execute('SELECT 1 FROM wl_identity.instance_auth_state WHERE id=1 FOR UPDATE')
            outcome = {}
            def confirm_waiter():
                try:
                    with psycopg.connect(self.conninfo('gateway', self.dbname), autocommit=False) as conn:
                        with conn.transaction():
                            outcome['row'] = (conn.execute(
                                "SELECT wl_ingestion.accept_preview_v1(%s::text,%s::uuid,%s::bigint,"
                                "%s::jsonb,%s::text,%s::jsonb)",
                                (self.principal.session_digest, self.principal.user_id,
                                 self.principal.credential_version, json.dumps(realm),
                                 self.app.state.auth.imports.catalog_digest,
                                 json.dumps({'operation_id': operation,
                                             'preview_digest': codec.digest(plan_ready),
                                             'preview_id': review_ready['id']},
                                            sort_keys=True, separators=(',', ':')))).fetchone()[0],)
                except Exception as error:
                    outcome['error'] = error
            waiter_thread = threading.Thread(target=confirm_waiter, daemon=True)
            waiter_thread.start()
            deadline = time.monotonic() + 10
            while waiter_thread.is_alive():
                with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as admin:
                    waiting = admin.execute("""SELECT count(*) FROM pg_catalog.pg_stat_activity
                        WHERE datname=current_database() AND pid<>pg_backend_pid()
                          AND wait_event_type='Lock' AND query ILIKE '%accept_preview_v1%'""").fetchone()[0]
                if waiting >= 1:
                    break
                self.assertLess(time.monotonic(), deadline, 'confirm did not wait on guard')
                time.sleep(0.02)
            revision = last_conn['revision']
            for enabled in (False, True):
                payload = {'operation_id': str(uuid.uuid4()), 'expected_revision': revision,
                           'expected_realm': source_realm, 'enabled': enabled,
                           'installation_id': self.installation,
                           'display_label': last_conn['display_label'],
                           'connection_id': conn_two}
                changed = blocker.execute(
                    "SELECT wl_sources.update_source_connection_v1(%s::text,%s::uuid,%s::bigint,"
                    "%s::jsonb,%s::text,%s::jsonb)",
                    (self.principal.session_digest, self.principal.user_id,
                     self.principal.credential_version, json.dumps(realm), source_catalog,
                     json.dumps(payload, sort_keys=True, separators=(',', ':')))).fetchone()[0]
                self.assertIs(True, changed.get('ok'), changed)
                revision = changed['value']['resource']['revision']
            blocker.commit()
            blocker.close()
            waiter_thread.join(timeout=30)
            self.assertFalse(waiter_thread.is_alive())
            if 'error' in outcome:
                raise outcome['error']
            result = outcome['row'][0]
            self.assertIs(False, result['ok'], result)
            self.assertEqual('import_stale', result['code'], result)
            self.assert_financial_prestate(before_confirm_rows, before_confirm)
        finally:
            try:
                blocker.close()
            except Exception:
                pass
            if waiter_thread is not None and waiter_thread.is_alive():
                waiter_thread.join(timeout=5)

        # A smaller new mixed duplicate+new set books one ACCEPT receipt/event and +1 generation.
        self.provision('parser2')
        base_row = dict(id='mixed-x', created_at='2026-01-01T11:00:00+00:00',
                        completed_at='2026-01-01T12:00:00+00:00',
                        payin_cad='700.00', payout_btc='0.01000000')
        new_row = dict(id='mixed-y', created_at='2026-01-02T11:00:00+00:00',
                       completed_at='2026-01-02T12:00:00+00:00',
                       payin_cad='1400.00', payout_btc='0.02000000')
        fbase = self._trade_fixture([base_row])
        fmixed = self._trade_fixture([base_row, new_row])
        _, _, _, base_response, base_decisions = self.accept_set(
            minimal=fbase[0], raw=fbase[1], discovery=fbase[2])
        self.assertEqual(200, base_response.status_code, base_response.text)
        base_existing = self.existing_targets(base_decisions)
        before_mixed = self.counts()
        mixed_set = self.create_set()
        self.stage_member(mixed_set, mixed_set['members'][0], fmixed[0], fmixed[1], fmixed[2])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, mixed_review, mixed_plan = self.preview(mixed_set['id'])
        if mixed_review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(mixed_set['id'], mixed_review, existing=base_existing)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
        _, mixed_review, mixed_plan = self.preview(mixed_set['id'])
        self.assertEqual('READY', mixed_review['state'], mixed_review)
        mixed_response = self.accept(mixed_review, mixed_plan)
        self.assertEqual(200, mixed_response.status_code, mixed_response.text)
        mixed_delta = self.deltas(before_mixed, self.counts())
        self.assertEqual(1, mixed_delta['ACCEPT_receipts'])
        self.assertEqual(1, mixed_delta['ACCEPT_audit'])
        self.assertEqual(1, mixed_delta['accepted_generation_delta'])
        self.assertEqual(1, mixed_delta['source_revisions_delta'])
        self.assertEqual(1, mixed_delta['outbox'])

    def test_a07_33_role_grants_no_direct_financial_write(self):
        """A07-33; AC-IMP-007G-01, AC-IMP-007G-06: real SQL role checks and drift refusal."""
        import psycopg
        from kurafolio.ingestion import activation_inputs
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.fx_migration import (
            verify_inventory, verify_runtime_inventory)
        from kurafolio.persistence.ingestion_activation import activate_ingestion
        from kurafolio.persistence.identity import IdentityError
        from test_ingestion_activation import PEER, RUNTIME_DIGEST, WORKER, receipt
        self.provision('parser2')
        self.create_set()
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        foreign_tenant = str(uuid.uuid4())
        # Real DML, column, DDL and EXECUTE probes as each role are refused 42501;
        # the separate catalog test checks every sql-inventory table/column/function.
        statements = (
            ('insert_receipt', """INSERT INTO wl_ingestion.receipts(tenant_id,portfolio_id,id,
                incarnation,restore_epoch,operation_id,operation_kind,request_digest,preview_id,
                accepted_plan_id,plan_digest,result_bytes,created_at) VALUES
                (gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),gen_random_uuid(),0,
                 gen_random_uuid(),'ACCEPT','x',NULL,NULL,NULL,'\\x7b7d',now())"""),
            ('update_receipt', 'UPDATE wl_ingestion.receipts SET operation_kind=operation_kind'),
            ('delete_receipt', 'DELETE FROM wl_ingestion.receipts'),
            ('update_column', "UPDATE wl_ingestion.sets SET state='CANCELLED'"),
            ('ddl_table', 'CREATE TABLE wl_ingestion.role_bypass(id int)'),
            ('ddl_function', "CREATE FUNCTION public.role_bypass() RETURNS int LANGUAGE sql AS 'SELECT 1'"),
            ('ddl_schema', 'CREATE SCHEMA role_bypass'),
        )
        execute_attempts = {
            'runtime': ("SELECT wl_ingestion.accept_preview_v1('a'::text,gen_random_uuid(),"
                        "0::bigint,'{}'::jsonb,'a'::text,'{}'::jsonb)", 42501),
            'gateway': ("SELECT wl_ingestion._canonical_v1('{}'::jsonb)", 42501),
            'worker': ("SELECT wl_ingestion.accept_preview_v1('a'::text,gen_random_uuid(),"
                       "0::bigint,'{}'::jsonb,'a'::text,'{}'::jsonb)", 42501),
            'market': ("SELECT wl_ingestion.accept_preview_v1('a'::text,gen_random_uuid(),"
                       "0::bigint,'{}'::jsonb,'a'::text,'{}'::jsonb)", 42501),
        }
        for kind in ('runtime', 'gateway', 'worker', 'market'):
            with psycopg.connect(self.conninfo(kind, self.dbname), autocommit=False) as conn:
                for label, statement in statements:
                    try:
                        conn.execute("SELECT set_config('ledger.tenant_id',%s,true),"
                                     "set_config('ledger.portfolio_id',%s,true)",
                                     (self.tenant, self.portfolio))
                        conn.execute(statement)
                        self.fail((kind, label, 'statement unexpectedly succeeded'))
                    except psycopg.Error as caught:
                        self.assertEqual('42501', caught.sqlstate, (kind, label, str(caught)))
                    finally:
                        conn.rollback()
                sql_text, sqlstate = execute_attempts[kind]
                try:
                    conn.execute(sql_text)
                    self.fail((kind, 'execute unexpectedly succeeded'))
                except psycopg.Error as caught:
                    self.assertEqual(str(sqlstate), caught.sqlstate, (kind, str(caught)))
                finally:
                    conn.rollback()
                # A foreign tenant context reads nothing for the reader and is
                # refused on direct table access for gateway/worker.
                try:
                    conn.execute("SELECT set_config('ledger.tenant_id',%s,true),"
                                 "set_config('ledger.portfolio_id',%s,true)",
                                 (foreign_tenant, foreign_tenant))
                    if kind == 'runtime':
                        count = conn.execute(
                            'SELECT count(*) FROM wl_ingestion.receipts').fetchone()[0]
                        self.assertEqual(0, int(count))
                    else:
                        conn.execute('SELECT count(*) FROM wl_ingestion.receipts').fetchone()
                        self.fail((kind, 'foreign select unexpectedly succeeded'))
                except psycopg.Error as caught:
                    self.assertEqual('42501', caught.sqlstate, (kind, str(caught)))
                finally:
                    conn.rollback()
        # The reader's own scope is visible through the real role connection.
        with psycopg.connect(self.conninfo('runtime', self.dbname), autocommit=False) as conn:
            try:
                conn.execute("SELECT set_config('ledger.tenant_id',%s,true),"
                             "set_config('ledger.portfolio_id',%s,true)",
                             (self.tenant, self.portfolio))
                self.assertGreaterEqual(int(conn.execute(
                    'SELECT count(*) FROM wl_ingestion.receipts').fetchone()[0]), 1)
            finally:
                conn.rollback()

        # Alter one owner, search_path, FK, policy, function volatility, function
        # provider body and role attribute; each drift is refused by operator/runtime
        # inventory and activation, with no repair, ready stamp or drift removal,
        # and passes again after reversal.
        catalog_bytes, wrapper_digest = activation_inputs.wrapper_catalog([self.profile])
        with self.owner_db.engine.begin() as conn:
            fk_definition = execute(conn, """SELECT pg_catalog.pg_get_constraintdef(oid)
                FROM pg_catalog.pg_constraint WHERE conname='roots_portfolio_fk'""").scalar_one()
            quota_definition = execute(conn, """SELECT pg_catalog.pg_get_functiondef(p.oid)
                FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                WHERE n.nspname='wl_ingestion' AND p.proname='_quota_v1'""").scalar_one()
        operator = self.roles['migration']
        runtime_ident = '"' + self.roles['runtime'].replace('"', '""') + '"'
        provider_drift = quota_definition.replace(
            '-- Call only', '-- synthetic provider drift\n -- Call only', 1)
        self.assertNotEqual(quota_definition, provider_drift)
        drift_cases = (
            ('grant', f'GRANT INSERT ON wl_ingestion.receipts TO "{self.roles["worker"]}"',
             f'REVOKE INSERT ON wl_ingestion.receipts FROM "{self.roles["worker"]}"', {}),
            ('owner', f'ALTER FUNCTION wl_ingestion._canonical_v1(jsonb) OWNER TO "{self.roles["runtime"]}"',
             f'ALTER FUNCTION wl_ingestion._canonical_v1(jsonb) OWNER TO "{operator}"', {}),
            ('search_path',
             'ALTER FUNCTION wl_ingestion.read_plan_basis_v1(uuid,text,jsonb,bytea) RESET search_path',
             'ALTER FUNCTION wl_ingestion.read_plan_basis_v1(uuid,text,jsonb,bytea) SET search_path=pg_catalog,pg_temp', {}),
            ('fk', 'ALTER TABLE wl_ingestion.roots DROP CONSTRAINT roots_portfolio_fk',
             f'ALTER TABLE wl_ingestion.roots ADD CONSTRAINT roots_portfolio_fk {fk_definition}', {}),
            ('policy', 'ALTER POLICY runtime_scope ON wl_ingestion.receipts RENAME TO runtime_scope_drift',
             'ALTER POLICY runtime_scope_drift ON wl_ingestion.receipts RENAME TO runtime_scope', {}),
            ('function_volatility', 'ALTER FUNCTION wl_ingestion._canonical_v1(jsonb) STABLE',
             'ALTER FUNCTION wl_ingestion._canonical_v1(jsonb) VOLATILE', {}),
            ('provider_body', provider_drift, quota_definition, {}),
            ('role_attribute', f'ALTER ROLE {runtime_ident} BYPASSRLS',
             f'ALTER ROLE {runtime_ident} NOBYPASSRLS',
             {'operator': 'migration_role_required', 'runtime': 'migration_role_required',
              'activation': 'migration_role_required'}),
        )
        for name, change, revert, overrides in drift_cases:
            with self.subTest(drift=name):
                created = False
                expected = {'operator': 'migration_target_invalid',
                            'runtime': 'migration_target_invalid',
                            'activation': 'migration_role_required' if name == 'owner'
                            else 'migration_target_invalid'} | overrides
                try:
                    self.admin_target_sql(change)
                    created = True
                    with self.owner_db.engine.begin() as conn:
                        with self.assertRaises(PersistenceError) as operator_refusal:
                            verify_inventory(conn, **roles)
                    self.assertEqual(expected['operator'], str(operator_refusal.exception))
                    runtime_db = self.database('runtime', self.dbname, 'ingestion')
                    try:
                        with runtime_db.engine.begin() as conn:
                            with self.assertRaises(PersistenceError) as runtime_refusal:
                                verify_runtime_inventory(conn, **roles)
                        self.assertEqual(expected['runtime'], str(runtime_refusal.exception))
                    finally:
                        runtime_db.close()
                    migration_db = self.database('migration', self.dbname, 'ingestion')
                    try:
                        with self.assertRaises(PersistenceError) as activation_refusal:
                            activate_ingestion(
                                migration_db, runtime_role=self.roles['runtime'],
                                gateway_role=self.roles['gateway'], worker_role=self.roles['worker'],
                                market_role=self.roles['market'],
                                key_digest=self.key_digest, catalog_bytes=catalog_bytes,
                                catalog_digest=wrapper_digest, runtime_digest=RUNTIME_DIGEST,
                                installation_ids={self.installation}, worker_id=WORKER,
                                peer_identity=PEER, credential_epoch=1,
                                readiness=receipt(datetime.now(UTC),
                                                  image_digests=[self.profile['image_digest']]))
                    finally:
                        migration_db.close()
                    self.assertEqual(expected['activation'], str(activation_refusal.exception))
                    # No repair or stamp: the drift is still present and readiness fails.
                    with self.owner_db.engine.begin() as conn:
                        with self.assertRaises(PersistenceError):
                            verify_inventory(conn, **roles)
                    with self.assertRaises(IdentityError):
                        self.app.state.auth.ready()
                finally:
                    if created:
                        self.admin_target_sql(revert)
                with self.owner_db.engine.begin() as conn:
                    verify_inventory(conn, **roles)
                self.assertTrue(self.app.state.auth.ready())

    def test_a07_33_catalog_grants_rls_and_policies_match_inventory(self):
        """A07-33; AC-IMP-007G-01, AC-IMP-007G-06: exact r7 inventory plus declared deltas."""
        self.provision('parser2')
        inventory = json.loads((ROOT / 'docs/specs/imp-007-r7/sql-inventory.json').read_text())
        reader_tables = {
            'roots', 'accepted_inputs', 'accepted_plans', 'source_revisions',
            'activity_heads', 'snapshot_heads', 'mappings', 'authority_links',
            'lineage', 'receipts', 'audit', 'outbox', 'account_closures'}
        declared_extra_columns = {
            'sets': ('prepare_session_digest', 'prepare_credential_version'),
            'leases': ('raw_slot', 'cleanup_proof_bytes', 'prepare_set_revision',
                       'prepare_accepted_generation', 'prepare_mapping_generation',
                       'prepare_control_generation'),
        }
        declared_extra_functions = {
            'admit_rate_v1': ('text', 'uuid', 'bigint', 'jsonb', 'text', 'text'),
        }
        account_closures_columns = (
            'tenant_id', 'portfolio_id', 'id', 'plan_id', 'connection_id', 'account_id',
            'account_version', 'heads_bytes', 'heads_digest', 'closing_time_bytes',
            'closed_at', 'created_at')
        scale_tables = {
            'revision_bookings': (
                'tenant_id', 'portfolio_id', 'revision_id', 'plan_id', 'plan_created_at',
                'member_id', 'fact_bytes', 'fact_digest', 'account_target_bytes',
                'instrument_target_bytes', 'created_at'),
            'head_effects': (
                'tenant_id', 'portfolio_id', 'kind', 'key_digest', 'plan_id', 'plan_created_at',
                'next_revision_id', 'complete_base_id', 'active', 'connection_id',
                'position_count', 'effect_bytes', 'effect_digest', 'created_at'),
        }
        roles = {'runtime': self.roles['runtime'], 'gateway': self.roles['gateway'],
                 'worker': self.roles['worker'], 'market': self.roles['market']}
        with self.owner_db.engine.begin() as conn:
            actual_tables = set(execute(conn, """SELECT c.relname FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='wl_ingestion' AND c.relkind='r'""").scalars().all())
            inventory_tables = {t['name']: t for t in inventory['tables']}
            self.assertEqual(set(inventory_tables) | {'account_closures'} | set(scale_tables),
                             actual_tables)
            extra_relations = execute(conn, """SELECT c.relname,c.relkind FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='wl_ingestion' AND c.relkind IN ('v','m','S','p','f')
                ORDER BY 1""").all()
            self.assertEqual([], extra_relations)
            types = execute(conn, """SELECT t.oid,t.typrelid,t.typelem,t.typcategory
                FROM pg_catalog.pg_type t JOIN pg_catalog.pg_namespace n ON n.oid=t.typnamespace
                WHERE n.nspname='wl_ingestion'""").all()
            relation_oids = set(execute(conn, """SELECT c.oid FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                WHERE n.nspname='wl_ingestion' AND c.relkind='r'""").scalars().all())
            allowed_types = {oid for oid, relation, element, category in types
                             if relation in relation_oids}
            allowed_types.update(oid for oid, relation, element, category in types
                                 if element in allowed_types and category == 'A')
            self.assertEqual(set(), {oid for oid, _, _, _ in types} - allowed_types)
            seen_columns = {}
            for name in sorted(actual_tables):
                oid, rls, forced = execute(conn, """SELECT c.oid,c.relrowsecurity,c.relforcerowsecurity
                    FROM pg_catalog.pg_class c JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='wl_ingestion' AND c.relname=:name""", name=name).one()
                if name in inventory_tables:
                    table = inventory_tables[name]
                    expected_rls = table['rls'] == 'ENABLED_AND_FORCED'
                    expected_policies = set(table['policies'])
                    expected_columns = ([c['name'] for c in table['columns']]
                                        + list(declared_extra_columns.get(name, ())))
                else:
                    expected_rls = True
                    expected_policies = {'runtime_scope', 'operator_scope'}
                    expected_columns = (list(scale_tables[name]) if name in scale_tables
                                        else list(account_closures_columns))
                self.assertEqual((expected_rls, expected_rls),
                                 (bool(rls), bool(forced)), name)
                policies = set(execute(conn, """SELECT p.polname FROM pg_catalog.pg_policy p
                    WHERE p.polrelid=:oid""", oid=oid).scalars().all())
                self.assertEqual(expected_policies, policies, name)
                columns = list(execute(conn, """SELECT a.attname FROM pg_catalog.pg_attribute a
                    JOIN pg_catalog.pg_class c ON c.oid=a.attrelid
                    JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                    WHERE n.nspname='wl_ingestion' AND c.relname=:name
                      AND a.attnum>0 AND NOT a.attisdropped
                    ORDER BY a.attnum""", name=name).scalars().all())
                self.assertEqual(expected_columns, columns, name)
                seen_columns[name] = columns
                for role_key, role in roles.items():
                    for privilege in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE',
                                      'REFERENCES', 'TRIGGER'):
                        expected = (role_key == 'runtime' and privilege == 'SELECT'
                                    and name in reader_tables)
                        actual = bool(execute(conn,
                            'SELECT pg_catalog.has_table_privilege(:role,:table,:privilege)',
                            role=role, table='wl_ingestion.' + name,
                            privilege=privilege).scalar_one())
                        self.assertEqual(expected, actual, (name, role_key, privilege))
                    for column_name in columns:
                        for privilege in ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES'):
                            expected = (role_key == 'runtime' and privilege == 'SELECT'
                                        and name in reader_tables)
                            actual = bool(execute(conn,
                                'SELECT pg_catalog.has_column_privilege(:role,:table,:column,:privilege)',
                                role=role, table='wl_ingestion.' + name,
                                column=column_name, privilege=privilege).scalar_one())
                            self.assertEqual(expected, actual,
                                             (name, column_name, role_key, privilege))
            for table_name, extra_columns in declared_extra_columns.items():
                for column_name in extra_columns:
                    self.assertIn(column_name, seen_columns[table_name], table_name)
                    for role_key, role in roles.items():
                        for privilege in ('SELECT', 'INSERT', 'UPDATE', 'REFERENCES'):
                            actual = bool(execute(conn,
                                'SELECT pg_catalog.has_column_privilege(:role,:table,:column,:privilege)',
                                role=role, table='wl_ingestion.' + table_name,
                                column=column_name, privilege=privilege).scalar_one())
                            self.assertFalse(actual, (table_name, column_name, role_key, privilege))
                        for privilege in ('SELECT', 'INSERT', 'UPDATE', 'DELETE', 'TRUNCATE',
                                          'REFERENCES', 'TRIGGER'):
                            actual = bool(execute(conn,
                                'SELECT pg_catalog.has_table_privilege(:role,:table,:privilege)',
                                role=role, table='wl_ingestion.' + table_name,
                                privilege=privilege).scalar_one())
                            self.assertFalse(actual, (table_name, column_name, role_key, privilege))
            public_table_acl = int(execute(conn, """SELECT count(*) FROM pg_catalog.pg_class c
                JOIN pg_catalog.pg_namespace n ON n.oid=c.relnamespace
                CROSS JOIN LATERAL pg_catalog.aclexplode(
                  coalesce(c.relacl,pg_catalog.acldefault('r',c.relowner))) a
                WHERE n.nspname='wl_ingestion' AND c.relkind='r' AND a.grantee=0""").scalar_one())
            self.assertEqual(0, public_table_acl)
            inventory_functions = {f['name']: f for f in inventory['functions']}
            actual_functions = {row[0]: row[1] for row in execute(conn, """SELECT p.proname,
                pg_catalog.oidvectortypes(p.proargtypes) FROM pg_catalog.pg_proc p
                JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                WHERE n.nspname='wl_ingestion'""").all()}
            self.assertEqual(set(inventory_functions) | set(declared_extra_functions),
                             set(actual_functions))
            for name, function in inventory_functions.items():
                self.assertEqual(', '.join(function['arguments']),
                                 actual_functions[name], name)
            for name, arguments in declared_extra_functions.items():
                self.assertEqual(', '.join(arguments), actual_functions[name], name)
            for name in sorted(actual_functions):
                execute_kind = (inventory_functions[name]['execute']
                                if name in inventory_functions else 'identity_source_gateway')
                function_oid = execute(conn, """SELECT p.oid FROM pg_catalog.pg_proc p
                    JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                    WHERE n.nspname='wl_ingestion' AND p.proname=:name""", name=name).scalar_one()
                for role_key, role in roles.items():
                    expected = (
                        (role_key == 'gateway' and execute_kind == 'identity_source_gateway')
                        or (role_key == 'worker' and execute_kind == 'ingestion_worker_only'))
                    actual = bool(execute(conn,
                        "SELECT pg_catalog.has_function_privilege(:role,CAST(:oid AS oid),'EXECUTE')",
                        role=role, oid=function_oid).scalar_one())
                    self.assertEqual(expected, actual, (name, role_key))
            public_function_acl = int(execute(conn, """SELECT count(*) FROM pg_catalog.pg_proc p
                JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
                CROSS JOIN LATERAL pg_catalog.aclexplode(
                  coalesce(p.proacl,pg_catalog.acldefault('f',p.proowner))) a
                WHERE n.nspname='wl_ingestion' AND a.grantee=0
                  AND a.privilege_type='EXECUTE'""").scalar_one())
            self.assertEqual(0, public_function_acl)

    def test_a07_33_migration_faults_roll_back_cleanly(self):
        """A07-33; AC-IMP-007G-01, AC-IMP-007G-06: injected migration faults leave predecessor."""
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.source_migration import migrate_sources
        from kurafolio.persistence.errors import PersistenceError
        from pwdlib import PasswordHash
        self.provision('parser2')
        encoded = PasswordHash.recommended().hash('Synthetic import password 123')
        empty = CatalogSnapshot(1, '0', (), (), ())

        def predecessor():
            name = self.fresh_database()
            owner = self.database('migration', name, 'sources')
            migrate_sources(owner, self.roles['runtime'], self.roles['gateway'],
                            self.key_digest, empty)
            with owner.engine.begin() as conn:
                execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)',
                        t=self.tenant, p=self.portfolio)
                execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                        t=self.tenant, p=self.portfolio)
                execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,
                    argon_hash,credential_incarnation,credential_epoch,created_at)
                    SELECT :t,:p,'SyntheticAdmin','syntheticadmin',:h,incarnation,restore_epoch,
                    clock_timestamp() FROM wl_pg.instance_state WHERE id=1""",
                        t=self.tenant, p=self.portfolio, h=encoded)
                execute(conn, 'UPDATE wl_identity.instance_auth_state SET bootstrap_closed=true,admin_user_id=:t WHERE id=1',
                        t=self.tenant)
            return owner

        for phase in ('after_grants', 'before_commit'):
            with self.subTest(phase=phase):
                owner = predecessor()

                class Fault(RuntimeError):
                    pass

                def fault(reached):
                    if reached == phase:
                        raise Fault(phase)
                with self.assertRaises(Fault):
                    migrate_ingestion(owner, self.roles['runtime'], self.roles['gateway'],
                                      self.roles['worker'], self.key_digest, empty, fault=fault)
                with owner.engine.begin() as conn:
                    revision = execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one()
                    schema = execute(conn, "SELECT pg_catalog.to_regnamespace('wl_ingestion')").scalar_one()
                self.assertEqual('0003_source_lifecycle', revision)
                self.assertIsNone(schema)
                # No auto-repair/stamp: the same target still refuses an impossible fault and
                # a clean rerun installs 0004 once.
                result = migrate_ingestion(owner, self.roles['runtime'], self.roles['gateway'],
                                           self.roles['worker'], self.key_digest, empty)
                self.assertEqual('0004_ingestion', result['schema_revision'])

        # The operator migration branch refuses a drifted 0003 predecessor without
        # installing 0004; reverting the drift lets the clean migration proceed.
        with self.subTest(phase='drifted_predecessor'):
            owner = predecessor()
            with owner.engine.begin() as conn:
                execute(conn, """ALTER FUNCTION
                    wl_sources.create_source_connection_v1(text,uuid,bigint,jsonb,text,jsonb)
                    STABLE""")
            with self.assertRaises(PersistenceError) as drifted:
                migrate_ingestion(owner, self.roles['runtime'], self.roles['gateway'],
                                  self.roles['worker'], self.key_digest, empty)
            self.assertEqual('migration_target_invalid', str(drifted.exception))
            with owner.engine.begin() as conn:
                self.assertEqual('0003_source_lifecycle', execute(
                    conn, 'SELECT version_num FROM wl_pg.alembic_version').scalar_one())
                self.assertIsNone(execute(
                    conn, "SELECT pg_catalog.to_regnamespace('wl_ingestion')").scalar_one())
            with owner.engine.begin() as conn:
                execute(conn, """ALTER FUNCTION
                    wl_sources.create_source_connection_v1(text,uuid,bigint,jsonb,text,jsonb)
                    VOLATILE""")
            result = migrate_ingestion(owner, self.roles['runtime'], self.roles['gateway'],
                                       self.roles['worker'], self.key_digest, empty)
            self.assertEqual('0004_ingestion', result['schema_revision'])

    def test_a07_35_outbox_acceptance_preserved_and_no_redelivery_authority(self):
        """A07-35; AC-IMP-007G-01, AC-IMP-007G-06: one outbox event, undispatched, read-only."""
        import ast
        import psycopg
        from unittest.mock import patch
        self.provision('parser2')
        set_result, review, plan = self._ready()
        operation = str(uuid.uuid4())
        with patch('kurafolio.fx.resolve_rates', side_effect=AssertionError('FX called')), \
             patch('kurafolio.prices.resolve_btc_price', side_effect=AssertionError('quote called')), \
             patch('kurafolio.reporting.generate_reports', side_effect=AssertionError('renderer called')):
            accepted = self.client.post(
                f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
                json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, accepted.status_code, accepted.text)
        # B4: the ingestion accept modules statically import no quote, FX or render module.
        for path in list((ROOT / 'src/kurafolio/ingestion').glob('*.py')) + [
                ROOT / 'src/kurafolio/persistence/ingestion_store.py']:
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or '']
                for name in names:
                    self.assertFalse(any(part in name.split('.') for part in
                                         ('reporting', 'render', 'fx', 'prices')), (path.name, name))
        with self.owner_db.engine.begin() as conn:
            outbox = execute(conn, """SELECT id::text,payload_digest,payload_bytes,dispatched_at
                FROM wl_ingestion.outbox""").one()
        before = self.counts()
        before_rows = self.financial_rows()
        self.assertEqual(1, before['outbox'])
        self.assertIsNone(outbox[3])
        # Ordinary financial role reads the event twice; no write authority.
        runtime = self.conninfo('runtime', self.dbname)
        with psycopg.connect(runtime, autocommit=True) as conn:
            conn.execute('BEGIN')
            conn.execute("SELECT set_config('ledger.tenant_id', %s, true), set_config('ledger.portfolio_id', %s, true)",
                         (self.tenant, self.portfolio))
            first = conn.execute('SELECT payload_bytes FROM wl_ingestion.outbox').fetchone()[0]
            second = conn.execute('SELECT payload_bytes FROM wl_ingestion.outbox').fetchone()[0]
            self.assertEqual(bytes(first), bytes(second))
            conn.execute('ROLLBACK')
            attempts = (
                """INSERT INTO wl_ingestion.outbox(tenant_id,portfolio_id,id,receipt_id,version,type,
                    accepted_generation,plan_digest,payload_bytes,payload_digest,created_at,dispatched_at)
                    SELECT tenant_id,portfolio_id,gen_random_uuid(),receipt_id,version,type,
                    accepted_generation,plan_digest,payload_bytes,payload_digest,created_at,NULL
                    FROM wl_ingestion.outbox LIMIT 1""",
                'UPDATE wl_ingestion.outbox SET dispatched_at=clock_timestamp()',
                'DELETE FROM wl_ingestion.outbox')
            for statement in attempts:
                with self.assertRaises(psycopg.Error) as caught:
                    conn.execute(statement)
                self.assertIn(caught.exception.sqlstate, ('42501', '22023'), statement)
        # Gateway and worker roles also cannot mutate or redeliver the outbox row.
        for kind in ('gateway', 'worker'):
            with psycopg.connect(self.conninfo(kind, self.dbname), autocommit=True) as conn:
                for statement in attempts:
                    with self.assertRaises(psycopg.Error) as caught:
                        conn.execute(statement)
                    self.assertIn(caught.exception.sqlstate, ('42501', '22023'), statement)
        self.assert_financial_prestate(before_rows, before)
        replay = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(accepted.content, replay.content)
        self.assert_financial_prestate(before_rows, before)

    def _accepted_preview_new_operation(self):
        self.provision('parser2')
        set_result, review, plan = self._ready()
        operation = str(uuid.uuid4())
        accepted = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, accepted.status_code, accepted.text)
        before = self.counts()
        before_rows = self.financial_rows()
        new_op = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        return accepted, before, before_rows, new_op

    def test_defect_a07_35_b5_observed_imp_132(self):
        """IMP-132 defect signature (delete when new operation is refused)."""
        accepted, before, before_rows, new_op = self._accepted_preview_new_operation()
        self.assertEqual(200, new_op.status_code)
        self.assertEqual(accepted.content, new_op.content)
        self.assert_financial_prestate(before_rows, before)
        self.assertEqual(1, self.counts()['outbox'])

    @unittest.expectedFailure
    def test_a07_35_b5_new_operation_same_preview_imp_132(self):
        """A07-35; AC-IMP-007G-01; IMP-132: new operation on an accepted preview is refused."""
        accepted, before, before_rows, new_op = self._accepted_preview_new_operation()
        # r7 permits the closed 409/422 refusal union; pin single expected refusal status.
        self.assertEqual(409, new_op.status_code, 'new operation on accepted preview must be refused')
        self.assert_financial_prestate(before_rows, before)
        self.assertEqual(1, self.counts()['outbox'])

    POSTLOAD_REFUSAL_BRANCHES = (
        'foreign_manifest', 'dangling_relation', 'dangling_head_archive',
        'dangling_parent_archive', 'dangling_receipt_archive',
        'uninitialized_source_archive')

    def _a07_34_postload_refusal_ready(self):
        import hashlib
        import os
        from unittest.mock import patch
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.ingestion_restore import (
            _relation_evidence, backup_ingestion, restore_ingestion)
        self.provision('parser2')
        _, _, _, response = self.book('minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, response.status_code, response.text)
        backup = self.path / ('backup-postload-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        tools = self.path / ('tools-postload-' + uuid.uuid4().hex[:8])
        tools.mkdir(mode=0o700)
        call_log = tools / 'calls.log'
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\n'
                               f'printf "%s\\n" {name} >> "{call_log}"\n'
                               'export PGHOST=127.0.0.1 PGPORT=5432\n'
                               f'exec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                               f'-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING '
                               f'{self.container} {name} "$@"\n')
            wrapper.chmod(0o700)
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        observations = {}

        def call_count():
            return call_log.read_text().count('pg_restore') if call_log.exists() else 0

        def restore_variant(label, directory, digest):
            directory = directory.resolve()
            before = call_count()
            name = self.fresh_database(revoke=True)
            config = self.make_config('migration', name)
            code = None
            try:
                restore_ingestion(config, directory, digest, roles)
            except PersistenceError as error:
                code = error.code
            ready = connect = state_error = None
            database = Database(config)
            try:
                with database.engine.connect() as conn:
                    ready = (
                        bool(execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()),
                        bool(execute(conn, 'SELECT ready FROM wl_ingestion.instance_state').scalar_one()))
                    connect = {
                        role: bool(execute(conn, """SELECT pg_catalog.has_database_privilege(
                            :role,current_database(),'CONNECT')""", role=role).scalar_one())
                        for role in roles.values()}
            except Exception as error:
                state_error = f'{type(error).__name__}: {error}'
            finally:
                database.close()
            observations[label] = {
                'code': code, 'ready': ready, 'connect': connect,
                'state_error': state_error, 'pg_restore_calls': call_count() - before}

        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            original_manifest = (backup / 'manifest.json').read_bytes()
            original_archive = (backup / 'ingestion.dump').read_bytes()

            def manifest_variant(label, update):
                changed = json.loads(original_manifest)
                update(changed)
                raw = json.dumps(changed, sort_keys=True, separators=(',', ':')).encode('ascii')
                variant = self.path / (label + '-' + uuid.uuid4().hex[:8])
                variant.mkdir(mode=0o700)
                (variant / 'manifest.json').write_bytes(raw)
                (variant / 'manifest.json').chmod(0o600)
                (variant / 'ingestion.dump').write_bytes(original_archive)
                (variant / 'ingestion.dump').chmod(0o600)
                return variant, hashlib.sha256(raw).hexdigest()

            for label, update in (
                    ('foreign_manifest', lambda b: b.update(incarnation=str(uuid.uuid4()))),
                    ('dangling_relation',
                     lambda b: b['relations']['wl_ingestion.accepted_inputs'].update(sha256='0' * 64))):
                variant, digest = manifest_variant(label, update)
                restore_variant(label, variant, digest)

            from psycopg.conninfo import conninfo_to_dict

            def corrupt_archive(label, mutation_sql):
                work = self.fresh_database(revoke=True)
                work_config = self.make_config('migration', work)
                restore_ingestion(work_config, backup.resolve(), receipt, roles)
                import psycopg
                with psycopg.connect(**dict(self.admin, dbname=work), autocommit=False) as conn:
                    with conn.transaction():
                        conn.execute('SET LOCAL session_replication_role=replica')
                        conn.execute(mutation_sql)
                        conn.execute('UPDATE wl_pg.instance_state SET ready=true WHERE id=1')
                        conn.execute('UPDATE wl_ingestion.instance_state SET ready=true WHERE id=1')
                work_db = Database(work_config)
                try:
                    with work_db.engine.begin() as conn:
                        ready = (
                            bool(execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()),
                            bool(execute(conn, 'SELECT ready FROM wl_ingestion.instance_state').scalar_one()))
                        self.assertEqual((True, True), ready, label)
                        incarnation, epoch = execute(conn, """SELECT incarnation,restore_epoch
                            FROM wl_pg.instance_state WHERE id=1""").one()
                        relations = _relation_evidence(conn, '0012_market_fx')
                finally:
                    work_db.close()
                work_conn = conninfo_to_dict(self.conninfo('migration', work))
                dump_env = {'PATH': str(tools) + os.pathsep + os.environ['PATH'],
                            'PGHOST': '127.0.0.1', 'PGPORT': '5432', 'PGDATABASE': work,
                            'PGUSER': work_conn['user'], 'PGPASSWORD': work_conn['password'],
                            'PGSSLMODE': work_conn.get('sslmode', 'disable'),
                            'PGCLIENTENCODING': 'UTF8', 'LC_ALL': 'C'}
                dump = subprocess.run(
                    [str(tools / 'pg_dump'), '--format=custom', '--enable-row-security'],
                    env=dump_env, capture_output=True, timeout=180, check=True).stdout
                changed = json.loads(original_manifest)
                changed.update(incarnation=str(incarnation), restore_epoch=str(epoch),
                               dump_sha256=hashlib.sha256(dump).hexdigest(), relations=relations)
                raw = json.dumps(changed, sort_keys=True, separators=(',', ':')).encode('ascii')
                variant = self.path / ('archive-' + uuid.uuid4().hex[:8])
                variant.mkdir(mode=0o700)
                (variant / 'manifest.json').write_bytes(raw)
                (variant / 'manifest.json').chmod(0o600)
                (variant / 'ingestion.dump').write_bytes(dump)
                (variant / 'ingestion.dump').chmod(0o600)
                return variant, hashlib.sha256(raw).hexdigest()

            for label, mutation_sql in (
                    ('dangling_head_archive', """
                        UPDATE wl_ingestion.activity_heads
                        SET revision_id=(SELECT id FROM wl_ingestion.source_revisions
                                         WHERE collection='coverage' ORDER BY 1 LIMIT 1)
                        WHERE revision_id IS NOT NULL"""),
                    ('dangling_parent_archive', """
                        UPDATE wl_ingestion.source_revisions
                        SET accepted_change='correction', parent_id=id
                        WHERE id=(SELECT id FROM wl_ingestion.source_revisions
                                  WHERE collection='records' ORDER BY 1 LIMIT 1)"""),
                    ('dangling_receipt_archive', """
                        UPDATE wl_ingestion.receipts SET operation_kind='CANCEL',
                          accepted_plan_id=NULL, plan_digest=NULL
                        WHERE operation_kind='ACCEPT'"""),
                    ('uninitialized_source_archive', """
                        UPDATE wl_identity.instance_auth_state
                        SET bootstrap_closed=false, admin_user_id=NULL WHERE id=1""")):
                variant, digest = corrupt_archive(label, mutation_sql)
                restore_variant(label, variant, digest)
        return observations

    @unittest.expectedFailure
    def test_a07_34_postload_refusal_leaves_target_not_ready_imp_140(self):
        """A07-34; AC-IMP-007G-01, AC-IMP-007G-03; IMP-140: post-load refusal leaves target not ready."""
        observations = self._a07_34_postload_refusal_ready()
        for branch in self.POSTLOAD_REFUSAL_BRANCHES:
            with self.subTest(branch=branch):
                state = observations[branch]
                self.assertEqual('restore_required', state['code'], state)
                self.assertGreaterEqual(state['pg_restore_calls'], 1, state)
                self.assertEqual((False, False), state['ready'], state)
                self.assertFalse(any((state['connect'] or {}).values()), state)

    def test_defect_imp_140_postload_refusal_ready_flags_observed(self):
        """IMP-140 defect signature (delete when post-load refusal leaves ready flags false)."""
        observations = self._a07_34_postload_refusal_ready()
        self.assertEqual(set(self.POSTLOAD_REFUSAL_BRANCHES), set(observations))
        for branch in self.POSTLOAD_REFUSAL_BRANCHES:
            with self.subTest(branch=branch):
                state = observations[branch]
                self.assertEqual('restore_required', state['code'], state)
                self.assertGreaterEqual(state['pg_restore_calls'], 1, state)
                self.assertEqual((True, True), state['ready'], state)
                self.assertFalse(any((state['connect'] or {}).values()), state)

    def test_a07_34_restore_into_two_empty_targets_quarantined(self):
        """A07-34; AC-IMP-007G-01, AC-IMP-007G-03, AC-IMP-007G-06: two-target restore authority inactive."""
        import shutil
        from unittest.mock import patch
        from psycopg.conninfo import make_conninfo, conninfo_to_dict
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        self.provision('parser2')
        first_result, first_review, first_plan, first_response = self.book(
            'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, first_response.status_code, first_response.text)
        # Leave a READY preview, a stage-only member and the live session before backup.
        ready_set, ready_review, ready_plan = self._ready()
        self.assertEqual('READY', ready_review['state'])
        staged_set = self.create_set()
        self.stage_fixture(staged_set, staged_set['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        old_cookie = self.client.cookies.get(self.settings.cookie_name)
        source_realm = None
        with self.owner_db.engine.begin() as conn:
            source_realm = execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state').one()
            accepted = execute(conn, 'SELECT count(*) FROM wl_ingestion.accepted_inputs').scalar_one()
            self.assertEqual(1, accepted)
            source_inputs = execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_inputs ORDER BY 1').all()
            source_plans = execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_plans ORDER BY 1').all()
            source_roots = tuple(execute(conn, """SELECT accepted_generation,mapping_generation,
                control_generation FROM wl_ingestion.roots""").one())
            source_receipts = [tuple(row) for row in execute(conn, """SELECT id::text,operation_kind,
                result_bytes FROM wl_ingestion.receipts ORDER BY 1""").all()]
            source_activity_heads = [tuple(row) for row in execute(conn,
                'SELECT economic_group_id::text,revision_id::text,active FROM wl_ingestion.activity_heads ORDER BY 1').all()]
            source_snapshot_heads = [tuple(row) for row in execute(conn, """SELECT key_digest,
                latest_revision_id::text,complete_base_revision_id::text
                FROM wl_ingestion.snapshot_heads ORDER BY 1""").all()]
            source_lineage = [tuple(row) for row in execute(conn, """SELECT source_revision_id::text,
                input_id::text,collection,local_id,source_claim_bytes
                FROM wl_ingestion.lineage ORDER BY 1,2,3,4""").all()]
            self.assertGreaterEqual(
                int(execute(conn, "SELECT count(*) FROM wl_identity.sessions WHERE NOT revoked").scalar_one()), 1)
            self.assertGreaterEqual(
                int(execute(conn, 'SELECT count(*) FROM wl_ingestion.previews').scalar_one()), 2)
            self.assertGreaterEqual(
                int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()), 1)
        backup = self.path / ('backup-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        tools = self.path / ('tools-' + uuid.uuid4().hex[:8])
        tools.mkdir(mode=0o700)
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\n'
                               f'exec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                               f'-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING '
                               f'{self.container} {name} "$@"\n')
            wrapper.chmod(0o700)
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        targets = []
        for _ in range(2):
            name = self.fresh_database(revoke=True)
            targets.append(name)
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            restored = []
            for name in targets:
                config = self.make_config('migration', name)
                result = restore_ingestion(config, backup.resolve(), receipt, roles)
                self.assertEqual({'schema_revision': '0012_market_fx', 'ready': False,
                                  'quarantined': True}, result)
                database = Database(config)
                try:
                    with database.engine.connect() as conn:
                        realm = execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state').one()
                        restored.append(realm)
                        self.assertNotEqual(source_realm, realm)
                        self.assertFalse(execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one())
                        self.assertFalse(execute(conn, 'SELECT ready FROM wl_ingestion.instance_state').scalar_one())
                        self.assertFalse(execute(conn, 'SELECT enabled FROM wl_ingestion.workers').scalar_one())
                        self.assertEqual(source_inputs, execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_inputs ORDER BY 1').all())
                        self.assertEqual(source_plans, execute(conn, 'SELECT id::text,canonical_bytes FROM wl_ingestion.accepted_plans ORDER BY 1').all())
                        self.assertEqual(source_roots, tuple(execute(conn, """SELECT accepted_generation,
                            mapping_generation,control_generation FROM wl_ingestion.roots""").one()))
                        self.assertEqual(source_receipts, [tuple(row) for row in execute(conn, """SELECT id::text,
                            operation_kind,result_bytes FROM wl_ingestion.receipts ORDER BY 1""").all()])
                        self.assertEqual(source_activity_heads, [tuple(row) for row in execute(conn,
                            'SELECT economic_group_id::text,revision_id::text,active FROM wl_ingestion.activity_heads ORDER BY 1').all()])
                        self.assertEqual(source_snapshot_heads, [tuple(row) for row in execute(conn, """SELECT
                            key_digest,latest_revision_id::text,complete_base_revision_id::text
                            FROM wl_ingestion.snapshot_heads ORDER BY 1""").all()])
                        self.assertEqual(source_lineage, [tuple(row) for row in execute(conn, """SELECT
                            source_revision_id::text,input_id::text,collection,local_id,source_claim_bytes
                            FROM wl_ingestion.lineage ORDER BY 1,2,3,4""").all()])
                        self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
                        self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.previews').scalar_one()))
                        self.assertEqual(0, int(execute(conn, "SELECT count(*) FROM wl_identity.sessions WHERE NOT revoked").scalar_one()))
                        self.assertTrue(all(row[0] in (None, 'CANCELLED') for row in execute(conn, """SELECT state
                            FROM wl_ingestion.sets WHERE id IN (:r,:s)""", r=ready_set['id'], s=staged_set['id']).all()))
                        self.assertTrue(all(row[0] is None for row in execute(conn, 'SELECT context_bytes FROM wl_ingestion.members').all()))
                        for role in roles.values():
                            self.assertFalse(execute(conn, """SELECT pg_catalog.has_database_privilege(:role,current_database(),'CONNECT')""", role=role).scalar_one())
                finally:
                    database.close()
                status, body = self.restored_target_response(name, old_cookie)
                self.assertIsNone(status, body)
                self.assertEqual('create_app', body['stage'])
                self.assertEqual('instance_not_ready', body['error']['code'], body)
            self.assertNotEqual(restored[0].incarnation, restored[1].incarnation)
        # Refuse corrupt/missing/newer/nonempty/uninitialized restore inputs with the
        # wrapped PostgreSQL tools in PATH so a missing host binary cannot pass as a
        # real refusal. Post-load refusal branches are pinned under IMP-140.
        manifest_file = backup / 'manifest.json'
        archive_file = backup / 'ingestion.dump'
        original_manifest = manifest_file.read_bytes()
        original_archive = archive_file.read_bytes()
        corrupt_dir = self.path / ('corrupt-' + uuid.uuid4().hex[:8])
        corrupt_dir.mkdir(mode=0o700)
        (corrupt_dir / 'ingestion.dump').write_bytes(original_archive[:50])
        (corrupt_dir / 'manifest.json').write_bytes(original_manifest)
        (corrupt_dir / 'manifest.json').chmod(0o600)
        (corrupt_dir / 'ingestion.dump').chmod(0o600)
        missing_dir = self.path / ('missing-' + uuid.uuid4().hex[:8])
        missing_dir.mkdir(mode=0o700)
        from kurafolio.persistence.errors import PersistenceError
        def refuse_case(label, directory, receipt_value, *, target=None, code='restore_required'):
            name = target or self.fresh_database(revoke=True)
            with self.subTest(refusal=label):
                with self.assertRaises(PersistenceError) as caught:
                    restore_ingestion(self.make_config('migration', name), directory, receipt_value, roles)
                self.assertEqual(code, caught.exception.code, label)
                database = Database(self.make_config('migration', name))
                try:
                    try:
                        with database.engine.connect() as conn:
                            ready = execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()
                    except Exception as error:
                        # A fresh empty target legitimately has no instance_state relation;
                        # any other error, including a failed ready assertion, must surface.
                        if 'relation "wl_pg.instance_state" does not exist' not in str(error):
                            raise
                    else:
                        self.assertFalse(ready, (label, 'target became ready'))
                finally:
                    database.close()
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            refuse_case('corrupt_archive', corrupt_dir, receipt, target=self.fresh_database(revoke=True))
            refuse_case('missing_archive', missing_dir, receipt)
            def manifest_variant(update):
                changed = json.loads(original_manifest)
                update(changed)
                raw = json.dumps(changed, sort_keys=True, separators=(',', ':')).encode('ascii')
                variant = self.path / ('manifest-' + uuid.uuid4().hex[:8])
                variant.mkdir(mode=0o700)
                (variant / 'manifest.json').write_bytes(raw); (variant / 'manifest.json').chmod(0o600)
                (variant / 'ingestion.dump').write_bytes(original_archive); (variant / 'ingestion.dump').chmod(0o600)
                return variant, __import__('hashlib').sha256(raw).hexdigest()
            # foreign_manifest, dangling_relation and real dangling/uninitialized
            # archives are now pinned under IMP-140 (expectedFailure + defect twin):
            # they refuse restore_required after loading an archive whose live ready
            # flags are true and leave both target ready flags true.
            newer, newer_receipt = manifest_variant(lambda b: b.update(revision='9999_future'))
            refuse_case('newer_schema', newer, newer_receipt)
            refuse_case('wrong_receipt', backup, '0' * 64)
            # Nonempty and uninitialized targets are refused before restore.
            nonempty = self.fresh_database(revoke=True)
            self.admin_sql('CREATE TABLE public.synthetic_nonempty(id integer)', database=nonempty)
            refuse_case('nonempty_target', backup, receipt, target=nonempty)
            # `unrevoked_empty_target` is the label; the refusal code is restore_required.
            unrevoked_empty = self.fresh_database()
            refuse_case('unrevoked_empty_target', backup, receipt, target=unrevoked_empty)
            # Every restore finalization barrier fault leaves the target not ready and is resumable.
            for boundary in ('after_archive_load', 'after_restore_verification', 'after_restore_epoch',
                             'after_identity_invalidation', 'before_restore_commit',
                             'before_final_verification'):
                with self.subTest(barrier=boundary):
                    name = self.fresh_database(revoke=True)
                    config = self.make_config('migration', name)
                    def fault(phase, boundary=boundary):
                        if phase == boundary:
                            raise RuntimeError(boundary)
                    with self.assertRaises(RuntimeError):
                        restore_ingestion(config, backup.resolve(), receipt, roles, fault=fault)
                    if boundary == 'before_final_verification':
                        # The quarantine transaction has committed and cleared the restore marker;
                        # retrying resume is refused with the closed restore_required code.
                        with self.assertRaises(PersistenceError) as resume_error:
                            restore_ingestion(config, backup.resolve(), receipt, roles, resume=True)
                        self.assertEqual('restore_required', resume_error.exception.code)
                    else:
                        resumed = restore_ingestion(config, backup.resolve(), receipt, roles, resume=True)
                        self.assertFalse(resumed['ready'])
                    database = Database(config)
                    try:
                        with database.engine.connect() as conn:
                            self.assertFalse(execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one())
                            self.assertFalse(execute(conn, 'SELECT ready FROM wl_ingestion.instance_state').scalar_one())
                    finally:
                        database.close()
        # Ready-last on a restored target needs IMP-109 (IMP-126).
        self.assertFalse(result['ready'])

    def _quarantined_restore(self, *, wait_for_lock=False):
        from unittest.mock import patch
        from types import SimpleNamespace
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        self.provision('parser2')
        set_result, review, plan = self._ready()
        operation = str(uuid.uuid4())
        self._quarantined_cookie = self.client.cookies.get(self.settings.cookie_name)
        self._quarantined_headers = dict(self.headers)
        self._quarantined_operation = operation
        self._quarantined_review = review
        self._quarantined_plan = plan
        self._quarantined_realm = self.realm
        if wait_for_lock:
            import psycopg
            from kurafolio.persistence.identity import REALM_KEYS
            realm = dict(zip(REALM_KEYS, self.principal.realm))
            payload = {'operation_id': operation, 'preview_digest': codec.digest(plan),
                       'preview_id': review['id']}
            race_config = {'dsn': self.conninfo('gateway', self.dbname), 'fn': 'accept_preview_v1',
                           'session': self.principal.session_digest, 'user': self.principal.user_id,
                           'version': self.principal.credential_version, 'realm': realm,
                           'catalog': self.app.state.auth.imports.catalog_digest, 'payload': payload}
            blocker = psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False)
            process = None
            try:
                blocker.execute('SELECT 1 FROM wl_ingestion.sets WHERE id=%s FOR UPDATE',
                                (set_result['id'],))
                process = subprocess.Popen(
                    [sys.executable, '-c', self._race_worker_script(), json.dumps(race_config)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                line = process.stdout.readline().strip()
                if line != 'READY':
                    raise AssertionError('wait worker did not reach barrier: ' + line + process.stderr.read())
                process.stdin.write('GO\n')
                process.stdin.flush()
                deadline = time.monotonic() + 10
                waiting = 0
                while True:
                    with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as admin:
                        waiting = admin.execute("""SELECT count(*) FROM pg_catalog.pg_stat_activity
                            WHERE datname=current_database() AND pid<>pg_backend_pid()
                              AND wait_event_type='Lock' AND query ILIKE '%wl_ingestion.%'""").fetchone()[0]
                    if waiting >= 1:
                        break
                    if time.monotonic() >= deadline:
                        raise AssertionError(f'confirm did not wait on lock: waiting={waiting}')
                    time.sleep(0.02)
                self._quarantined_lock_wait_waiting = waiting
                blocker.rollback()
                blocker.close()
                row = json.loads(process.stdout.readline())
                process.wait(timeout=30)
                if process.returncode:
                    raise AssertionError('wait worker failed: ' + process.stderr.read())
                value = row['result']['value']
                self.assertIs(True, row['result']['ok'])
                receipt_id = value['id']
                accepted = SimpleNamespace(json=lambda: value, content=json.dumps(value).encode())
            finally:
                try:
                    blocker.close()
                except Exception:
                    pass
                if process is not None:
                    if process.poll() is None:
                        process.kill()
                    for pipe in (process.stdin, process.stdout, process.stderr):
                        try:
                            pipe.close()
                        except Exception:
                            pass
        else:
            accepted = self.accept(review, plan, operation=operation)
            self.assertEqual(200, accepted.status_code, accepted.text)
            receipt_id = accepted.json()['id']
        self._quarantined_receipt_bytes = accepted.content
        backup = self.path / ('backup-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        tools = self.path / ('tools-' + uuid.uuid4().hex[:8])
        tools.mkdir(mode=0o700)
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\n'
                               f'exec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                               f'-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING '
                               f'{self.container} {name} "$@"\n')
            wrapper.chmod(0o700)
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        target = self.fresh_database(revoke=True)
        config = self.make_config('migration', target)
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            result = restore_ingestion(config, backup.resolve(), receipt, roles)
        return target, config, receipt, roles, receipt_id, result

    def _restore_barrier_ready_states(self):
        """Restore a ready backup into fresh targets and observe effective readiness after each barrier fault."""
        from unittest.mock import patch
        import psycopg
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        self.provision('parser2')
        _, review, plan = self._ready()
        accepted = self.accept(review, plan)
        self.assertEqual(200, accepted.status_code, accepted.text)
        backup = self.path / ('backup-' + uuid.uuid4().hex[:8])
        backup.mkdir(mode=0o700)
        tools = self.path / ('tools-' + uuid.uuid4().hex[:8])
        tools.mkdir(mode=0o700)
        for name in ('pg_dump', 'pg_restore'):
            wrapper = tools / name
            wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\n'
                               f'exec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                               f'-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING '
                               f'{self.container} {name} "$@"\n')
            wrapper.chmod(0o700)
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'], market_role=self.roles['market'])
        states = []
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            for boundary in ('after_archive_load', 'after_restore_verification', 'after_restore_epoch',
                             'after_identity_invalidation', 'before_restore_commit',
                             'before_final_verification'):
                name = self.fresh_database(revoke=True)
                config = self.make_config('migration', name)
                def fault(phase, boundary=boundary):
                    if phase == boundary:
                        raise RuntimeError(boundary)
                with self.assertRaises(RuntimeError):
                    restore_ingestion(config, backup.resolve(), receipt, roles, fault=fault)
                database = Database(config)
                try:
                    with database.engine.connect() as conn:
                        pg_ready = bool(execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one())
                        ingestion_ready = bool(execute(conn, 'SELECT ready FROM wl_ingestion.instance_state').scalar_one())
                finally:
                    database.close()
                with psycopg.connect(**dict(self.admin, dbname=name), autocommit=True) as admin:
                    role_grants = {}
                    for role in roles.values():
                        connect = bool(admin.execute(
                            "SELECT pg_catalog.has_database_privilege(%s,current_database(),'CONNECT')",
                            (role,)).fetchone()[0])
                        usage = bool(admin.execute(
                            "SELECT pg_catalog.has_schema_privilege(%s,'wl_ingestion','USAGE')",
                            (role,)).fetchone()[0])
                        role_grants[role] = (connect, usage)
                api_status, api_body = self.restored_target_response(name)
                api_observation = (api_status, api_body.get('stage'),
                                   (api_body.get('error') or {}).get('code'))
                states.append({'boundary': boundary, 'ready': (pg_ready, ingestion_ready),
                               'role_grants': role_grants, 'api': api_observation})
        return states

    @unittest.expectedFailure
    def test_a07_34_barrier_fault_leaves_target_not_ready_imp_136(self):
        """A07-34; AC-IMP-007G-03; IMP-136: an interrupted restore barrier leaves the target not ready."""
        states = self._restore_barrier_ready_states()
        for state in states:
            with self.subTest(boundary=state['boundary']):
                self.assertEqual((False, False), state['ready'], state)
                self.assertFalse(any(connect or usage
                                     for connect, usage in state['role_grants'].values()), state)

    def test_defect_imp_136_barrier_fault_ready_flags_observed(self):
        """IMP-136 defect signature (delete when barrier faults leave ready flags false)."""
        states = self._restore_barrier_ready_states()
        observed = {state['boundary']: state for state in states}
        self.assertEqual({'after_archive_load', 'after_restore_verification',
                          'after_restore_epoch', 'after_identity_invalidation',
                          'before_restore_commit', 'before_final_verification'}, set(observed))
        for boundary in ('after_archive_load', 'after_restore_verification',
                         'after_restore_epoch', 'after_identity_invalidation',
                         'before_restore_commit'):
            self.assertEqual((True, True), observed[boundary]['ready'], observed[boundary])
        self.assertEqual((False, False), observed['before_final_verification']['ready'],
                         observed['before_final_verification'])
        for state in states:
            self.assertFalse(any(connect or usage
                                 for connect, usage in state['role_grants'].values()), state)
            self.assertEqual((None, 'create_app', 'instance_not_ready'), state['api'], state)

    @unittest.expectedFailure
    def test_a07_34_ready_last_after_restore_imp_126(self):
        """A07-34; AC-IMP-007G-03; IMP-126 (IMP-109): restored target ready last."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore()
        self.finalize_restored_target(target)
        self.activate_restored_target(target)
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                ready = execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()
                workers = execute(conn, 'SELECT enabled FROM wl_ingestion.workers').scalar_one()
        finally:
            database.close()
        self.assertEqual((True, True), (ready, workers))

    @unittest.expectedFailure
    def test_a07_21_restore_retry_receipt_imp_126(self):
        """A07-21; AC-IMP-007G-01; IMP-126 (IMP-109): restored target serves fresh retry."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore()
        self.finalize_restored_target(target)
        self.activate_restored_target(target)
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                ready = execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()
        finally:
            database.close()
        self.assertTrue(ready)
        with self.restored_app(target) as (client, settings, auth, headers):
            response = client.get('/api/v2/import-sets', headers=headers)
            self.assertEqual(200, response.status_code, response.text)

    @unittest.expectedFailure
    def test_a07_18_restore_after_wait_imp_126(self):
        """A07-18; AC-IMP-007G-01; IMP-126 (IMP-109): restored instance after lock wait denies with Δ0."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore(wait_for_lock=True)
        self.assertGreaterEqual(self._quarantined_lock_wait_waiting, 1)
        self.finalize_restored_target(target)
        self.activate_restored_target(target)
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                def restored_counts(connection):
                    return {
                        'inputs': int(execute(connection, 'SELECT count(*) FROM wl_ingestion.accepted_inputs').scalar_one()),
                        'plans': int(execute(connection, 'SELECT count(*) FROM wl_ingestion.accepted_plans').scalar_one()),
                        'revisions': int(execute(connection, 'SELECT count(*) FROM wl_ingestion.source_revisions').scalar_one()),
                        'receipts': int(execute(connection, """SELECT count(*) FROM wl_ingestion.receipts
                            WHERE operation_kind='ACCEPT'""").scalar_one()),
                        'outbox': int(execute(connection, 'SELECT count(*) FROM wl_ingestion.outbox').scalar_one()),
                        'roots': tuple(execute(connection, """SELECT accepted_generation,mapping_generation,
                            control_generation FROM wl_ingestion.roots""").one()),
                    }
                before_counts = restored_counts(conn)
        finally:
            database.close()
        status, body = self.restored_target_response(
            target, self._quarantined_cookie, method='POST',
            path=f"/api/v2/import-previews/{self._quarantined_review['id']}/confirm",
            json_body={'operation_id': self._quarantined_operation,
                       'preview_digest': codec.digest(self._quarantined_plan)},
            headers=self._quarantined_headers)
        self.assertEqual(401, status, body)
        self.assertEqual({'error'}, set(body), body)
        self.assertEqual('authentication_required', body['error']['code'], body)
        self.assertNotIn('700.00', json.dumps(body))
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                self.assertEqual(before_counts, restored_counts(conn))
        finally:
            database.close()

    def test_a07_26_no_forbidden_canary_in_tables_and_allowed_typed_values(self):
        """A07-26; AC-IMP-007G-01, AC-IMP-007G-06: canaries absent from durable surfaces, typed values retained."""
        import logging
        from unittest.mock import patch
        from kurafolio.persistence.ingestion_restore import backup_ingestion
        self.provision('bullbitcoin')
        canaries = (b'FORBIDDEN_ROW_ARCHIVE_R4', b'FORBIDDEN_UNUSED_CSV_R4',
                    b'FORBIDDEN_RECORD_ARCHIVE_R4', b'FORBIDDEN_ROW_ARCHIVE_CANARY',
                    b'FORBIDDEN_COMMENT_CANARY_7C', b'FORBIDDEN_FILENAME_CANARY_7D',
                    b'FORBIDDEN_ROW_ARCHIVE_CANARY_7B', b'FORBIDDEN_UNUSED_CSV_CANARY_7A')
        import csv
        import io
        source_raw = (ROOT / 'examples/data/bull-orders.csv').read_text()
        reader = csv.DictReader(io.StringIO(source_raw))
        fields = reader.fieldnames
        rows = list(reader)
        rows[0]['MESSAGE'] = 'FORBIDDEN_COMMENT_CANARY_7C'
        rows[0]['ORDER_NUMBER'] = 'FORBIDDEN_FILENAME_CANARY_7D'
        rows[0]['ADDRESS'] = 'FORBIDDEN_UNUSED_CSV_R4'
        rows[0]['TRANSACTION_ID'] = 'FORBIDDEN_ROW_ARCHIVE_CANARY'
        rows[1]['MESSAGE'] = 'FORBIDDEN_ROW_ARCHIVE_R4'
        rows[1]['ORDER_NUMBER'] = 'FORBIDDEN_RECORD_ARCHIVE_R4'
        stream = io.StringIO()
        writer = csv.DictWriter(stream, fieldnames=fields)
        writer.writeheader()
        writer.writerows(rows)
        raw = stream.getvalue().encode()
        records = []

        class Capture(logging.Handler):
            def emit(self, record):
                records.append(record)
        capture = Capture(logging.DEBUG)
        logger = logging.getLogger('kurafolio')
        level = logger.level
        logger.setLevel(logging.DEBUG)
        logger.addHandler(capture)
        try:
            set_result, review, plan, response = self.book_parsed(raw)
            self.assertEqual('READY', review['state'], review)
            self.assertEqual(200, response.status_code, response.text)
            worker = self.worker()

            def scan_surfaces(label):
                with self.owner_db.engine.begin() as conn:
                    columns = execute(conn, """SELECT table_schema,table_name,column_name,data_type
                        FROM information_schema.columns WHERE table_schema IN ('wl_ingestion','wl_sources','wl_identity','wl_pg')
                        AND data_type IN ('text','jsonb','bytea')""").all()
                    for schema_name, table, column, data_type in columns:
                        for canary in canaries:
                            if data_type == 'bytea':
                                found = execute(conn, f"""SELECT EXISTS(SELECT 1 FROM {schema_name}.{table}
                                    WHERE position(convert_to(:c,'UTF8') in {column})>0)""",
                                                c=canary.decode()).scalar_one()
                            else:
                                found = execute(conn, f"""SELECT EXISTS(SELECT 1 FROM {schema_name}.{table}
                                    WHERE position(:c in {column}::text)>0)""",
                                                c=canary.decode()).scalar_one()
                            self.assertFalse(found, (label, schema_name, table, column, canary))
                    typed_rows = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                        FROM wl_ingestion.source_revisions WHERE collection='records'""").scalars().all()
                self.assertTrue(typed_rows)
                joined = '\n'.join(typed_rows)
                self.assertIn('0.004', joined)
                self.assertIn('400', joined)
                for canary in canaries:
                    self.assertNotIn(canary.decode(), joined)
                dumped = subprocess.run(
                    ['docker', 'exec', self.container, 'pg_dump', '-U', 'postgres', '-d', self.dbname],
                    capture_output=True, timeout=60, check=True).stdout
                for canary in canaries:
                    self.assertNotIn(canary, dumped)
                marker_forms = (b'0.004', b'302e303034')
                self.assertTrue(any(form in dumped for form in marker_forms),
                                'positive control marker missing from pg_dump')
                wal_path = subprocess.run(
                    ['docker', 'exec', self.container, 'sh', '-c',
                     "find /var/lib/postgresql -type d -name pg_wal | head -1"],
                    capture_output=True, text=True, timeout=20, check=True).stdout.strip()
                self.assertTrue(wal_path.startswith('/var/lib/postgresql'), wal_path)
                wal_parent, wal_name = wal_path.rsplit('/', 1)
                wal_archive = self.path / ('pg_wal-' + uuid.uuid4().hex[:8] + '.tar')
                snapshot_name = 'imp007g-wal-' + uuid.uuid4().hex[:8]
                wal_archive.write_bytes(subprocess.run(
                    ['docker', 'exec', self.container, 'sh', '-c',
                     f'cp -a {wal_path} /tmp/{snapshot_name} && '
                     f'tar cf - -C /tmp {snapshot_name}; status=$?; '
                     f'rm -rf /tmp/{snapshot_name}; exit $status'],
                    capture_output=True, timeout=60, check=True).stdout)
                data = wal_archive.read_bytes()
                for canary in canaries:
                    self.assertNotIn(canary, data)
                self.assertTrue(any(form in data for form in marker_forms),
                                'positive control marker missing from WAL archive')
                backup = self.path / ('backup-scan-' + uuid.uuid4().hex[:8])
                backup.mkdir(mode=0o700)
                tools = self.path / ('tools-scan-' + uuid.uuid4().hex[:8])
                tools.mkdir(mode=0o700)
                for name in ('pg_dump', 'pg_restore'):
                    wrapper = tools / name
                    wrapper.write_text('#!/bin/sh\nexport PGHOST=127.0.0.1 PGPORT=5432\n'
                                       f'exec docker exec -i -e PGHOST -e PGPORT -e PGDATABASE '
                                       f'-e PGUSER -e PGPASSWORD -e PGSSLMODE -e PGCLIENTENCODING '
                                       f'{self.container} {name} "$@"\n')
                    wrapper.chmod(0o700)
                roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                             worker_role=self.roles['worker'], market_role=self.roles['market'])
                with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
                    backup_ingestion(self.configs['migration'], backup.resolve(), roles)
                for file in backup.rglob('*'):
                    if file.is_file():
                        data = file.read_bytes()
                        for canary in canaries:
                            self.assertNotIn(canary, data, file.name)
                restored_sql = subprocess.run(
                    ['docker', 'exec', '-i', self.container, 'pg_restore', '--no-owner',
                     '--no-privileges', '-f', '-'], input=(backup / 'ingestion.dump').read_bytes(),
                    capture_output=True, timeout=60, check=True).stdout
                for canary in canaries:
                    self.assertNotIn(canary, restored_sql)
                self.assertTrue(any(form in restored_sql for form in marker_forms),
                                'positive control marker missing from backup restore view')

            def scan_live(label, preview_status):
                surfaces = [response.content, json.dumps(self.last_raw_ack).encode()]
                for path, status in (
                        (f"/api/v2/import-sets/{set_result['id']}", 200),
                        (f"/api/v2/import-previews/{review['id']}", preview_status),
                        (f"/api/v2/import-receipts/{response.json()['id']}", 200),
                        ('/api/v2/import-sets', 200)):
                    live_response = self.client.get(path, headers=self.headers)
                    self.assertEqual(status, live_response.status_code,
                                     (label, path, live_response.text))
                    surfaces.append(live_response.content)
                for surface in surfaces:
                    self.assertNotIn(raw, surface)
                    for canary in canaries:
                        self.assertNotIn(canary, surface, (label, canary))

            scan_surfaces('before_cleanup')
            scan_live('before_cleanup', 200)
            with self.owner_db.engine.begin() as conn:
                self.assertEqual('pending', execute(conn, """SELECT cleanup_state FROM wl_ingestion.sets
                    WHERE id=:id""", id=set_result['id']).scalar_one())
            worker._cleanup_once()
            with self.owner_db.engine.begin() as conn:
                self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
                self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.previews').scalar_one()))
            scan_surfaces('after_cleanup')
            scan_live('after_cleanup', 404)
            surface = '\n'.join(record.getMessage() for record in records).encode()
            for canary in canaries:
                self.assertNotIn(canary, surface)
        finally:
            logger.removeHandler(capture)
            logger.setLevel(level)

    def _foreign_snapshot_record_revision(self):
        """Create a second tenant/portfolio revision and return its records revision ID."""
        from fastapi.testclient import TestClient
        from pwdlib import PasswordHash
        from kurafolio.web_v2.auth import digest as auth_digest
        user, portfolio = str(uuid.uuid4()), str(uuid.uuid4())
        encoded = PasswordHash.recommended().hash('Synthetic import password 123')
        with self.owner_db.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=user, p=portfolio)
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                    t=user, p=portfolio)
            execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                credential_incarnation,credential_epoch,created_at)
                SELECT :t,:p,'SyntheticOther','syntheticother',:h,incarnation,restore_epoch,clock_timestamp()
                FROM wl_pg.instance_state WHERE id=1""", t=user, p=portfolio, h=encoded)
        auth = self.app.state.auth
        with TestClient(self.app, base_url='http://localhost') as client:
            anonymous, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            auth.store.call('issue_anonymous_v1', auth_digest(anonymous))
            target = auth.store.call('login_target_v1', 'syntheticother')
            auth.store.call('login_commit_v1', target['user_id'], target['credential_version'],
                            auth_digest(anonymous), auth_digest(token))
            client.cookies.set(self.settings.cookie_name, token)
            headers = {'Origin': 'http://localhost', 'X-CSRF-Token': auth.csrf(token)}
            realm = client.get('/api/v2/sources', headers=headers).json()['realm']
            common = dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm)
            enabled = client.put(
                f'/api/v2/sources/{self.plugin_id}/capabilities/FILE_IMPORT', headers=headers,
                json=common | dict(enabled=True, installation_id=self.installation))
            self.assertEqual(200, enabled.status_code, enabled.text)
            created = client.post(
                '/api/v2/source-connections', headers=headers,
                json=common | dict(operation_id=str(uuid.uuid4()), plugin_id=self.plugin_id,
                                   capability='FILE_IMPORT', installation_id=self.installation,
                                   display_label='Synthetic foreign', parser_source_alias=None))
            self.assertEqual(201, created.status_code, created.text)
            connection = created.json()['resource']
            created_set = client.post(
                '/api/v2/import-sets', headers=headers,
                json={'operation_id': str(uuid.uuid4()), 'members': [{
                    'connection_id': connection['id'], 'installation_id': self.installation,
                    'format_version': self.format_version, 'declared_bytes': None}]})
            self.assertEqual(201, created_set.status_code, created_set.text)
            set_result = created_set.json()
            old_principal = self.principal
            self.principal = auth.resolve(token)
            try:
                if self.family == 'snapshot':
                    self.stage_fixture(set_result, set_result['members'][0],
                                       'snapshot-t2-complete-minimal.json', 'snapshot-t2-complete.csv',
                                       'snapshot-t2-complete-discovery.json')
                else:
                    self.stage_fixture(set_result, set_result['members'][0],
                                       'minimal-parser2.json', 'trade.csv', 'parser2.json')
                worker = self.worker()
                with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                    self.assertEqual('prepared', worker._prepare_once())
                _, review, plan = self.preview(set_result['id'])
                if review['state'] == 'NEEDS_MAPPING':
                    self.decide_proposed(set_result['id'], review)
                    worker = self.worker()
                    with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                        self.assertEqual('prepared', worker._prepare_once())
                    _, review, plan = self.preview(set_result['id'])
                self.assertEqual('READY', review['state'], review)
                record_revision = next(f['accepted_revision_id'] for f in plan['facts']
                                       if f['collection'] == 'records')
                accepted = client.post(
                    f"/api/v2/import-previews/{review['id']}/confirm", headers=headers,
                    json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
                self.assertEqual(200, accepted.status_code, accepted.text)
            finally:
                self.principal = old_principal
            return record_revision

    def test_a07_08_invalid_parents_reject_with_zero_effect(self):
        """A07-08; AC-IMP-007G-01, AC-IMP-007G-06: foreign/missing/fork/claimed parents fail closed."""
        for label in ('missing', 'foreign', 'remove', 'wrong_claim'):
            with self.subTest(parent=label):
                self.provision('snapshot')
                t3 = self._snapshot_minimal('T3-r1', '2026-03-01T12:00:00+00:00', {'A': '8'})
                _, _, plan_t3, response, decisions = self.accept_set(
                    minimal=t3, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
                    discovery=ORACLE['snapshot-t2-complete-discovery.json'])
                self.assertEqual(200, response.status_code, response.text)
                existing = self.existing_targets(decisions)
                facts = {(f['collection'], f['local_id']): f['accepted_revision_id']
                         for f in plan_t3['facts']}
                foreign_revision = (self._foreign_snapshot_record_revision()
                                    if label == 'foreign' else None)
                before = self.counts()
                prior_record = self._claim('holdings', 'A', 'T3-r1', 'T3-r1')
                if label == 'wrong_claim':
                    prior_record = self._claim('holdings', 'A', 'other', 'other')
                prior_cov = self._claim('coverage', 'positions', 'T3-r1', 'coverage-T3-r1')
                prior_snap = self._claim('snapshot', 'T3-r1', 'T3-r1', 'T3-r1')
                bad = self._snapshot_minimal(
                    'T3-r1', '2026-03-01T12:00:00+00:00', {'A': '9'}, revision='T3-r2',
                    coverage_revision='coverage-T3-r2', change='correction',
                    parent_snapshot=prior_snap, parent_coverage=prior_cov)
                bad['records'][0]['identity']['parent'] = prior_record
                parent_id = {'missing': str(uuid.uuid4()),
                             'foreign': foreign_revision}.get(label, facts[('records', '0')])
                parent_rows = [('coverage', '0', facts[('coverage', '0')], 'invalid parent'),
                               ('snapshots', '0', facts[('snapshots', '0')], 'invalid parent')]
                if label != 'remove':
                    parent_rows.insert(0, ('records', '0', parent_id, 'invalid parent'))
                bad_prestate = {}
                _, review_bad, plan_bad, response_bad, _ = self.accept_set(
                    minimal=bad, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
                    discovery=ORACLE['snapshot-t2-complete-discovery.json'], existing=existing,
                    parents=parent_rows, prestate=bad_prestate)
                self.assertIsNone(response_bad, review_bad)
                if label in ('missing', 'foreign'):
                    self.assertEqual('RECONCILING', review_bad.get('state'), review_bad)
                    self.assertTrue(any('code=import_invalid' in line
                                        for line in review_bad.get('refused', ())), review_bad)
                else:
                    self.assertEqual('CONFLICT', review_bad.get('state'), review_bad)
                    self.assertIsNone(plan_bad)
                self.assert_financial_prestate(bad_prestate['rows'], bad_prestate['counts'])
        # Snapshot coverage source claims whose parents name each other.
        self.provision('snapshot')
        snap_cycle = self._snapshot_minimal('T3-cycle', '2026-03-01T12:00:00+00:00', {'A': '8'})
        cov = deepcopy(snap_cycle['coverage'][0])
        cov0 = dict(cov, local_id='0', revision='c2',
                    parent=self._claim('coverage', 'positions', 'T3-cycle', 'c3'))
        cov1 = dict(cov, local_id='1', revision='c3',
                    parent=self._claim('coverage', 'positions', 'T3-cycle', 'c2'))
        snap_cycle['coverage'] = [cov0, cov1]
        snap_cycle['snapshots'][0]['coverage_local_ids'] = ['0', '1']
        cycle_prestate = {}
        _, review_cycle, plan_cycle, response_cycle, _ = self.accept_set(
            minimal=snap_cycle, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'], prestate=cycle_prestate)
        self.assertIsNone(response_cycle, review_cycle)
        self.assertEqual('RECONCILING', review_cycle.get('state'), review_cycle)
        self.assertTrue(any('code=import_conflict' in line
                            for line in review_cycle.get('refused', ())), review_cycle)
        self.assertIsNone(plan_cycle)
        self.assert_financial_prestate(cycle_prestate['rows'], cycle_prestate['counts'])

    def test_a07_11_transfer_balance_funding_fees_and_void_chain(self):
        """A07-11; AC-IMP-007G-01, AC-IMP-007G-06: non-BUY diagnostics and lifecycle chain."""
        self.provision('parser2')
        x = dict(id='purchase-x', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        minimal = self._trade_minimal([x])
        trade = minimal['records'][0]
        trade['fees'] = [{'account_local_id': '1', 'asset_local_id': '0', 'quantity': '2.00',
                          'included_in_cost': True, 'included_in_leg': True}]
        transfer = deepcopy(trade)
        transfer['local_id'] = '1'
        transfer['identity'].update(source_id='t', revision='r1')
        transfer['kind'] = 'TRANSFER'
        transfer['source_type'] = 'transfer'
        transfer['legs'] = [{'account_local_id': '0', 'asset_local_id': '1',
                             'quantity': '0.03000000', 'role': 'TRANSFER'}]
        transfer['acquisition_cost'] = None
        transfer['acquisition_cost_cad'] = None
        transfer['fees'] = None
        transfer['lifecycle']['source_type'] = 'transfer'
        transfer['lifecycle']['payin']['quantity'] = '0.00'
        transfer['lifecycle']['payout']['quantity'] = '0.03000000'
        funding = deepcopy(trade)
        funding['local_id'] = '2'
        funding['identity'].update(source_id='f', revision='r1')
        funding['kind'] = 'FUNDING'
        funding['source_type'] = 'deposit'
        funding['source_kind'] = 'cash_flows'
        funding['source_account_local_id'] = '1'
        funding['legs'] = []
        funding['acquisition_cost'] = None
        funding['acquisition_cost_cad'] = None
        funding['fees'] = None
        funding['cash_flow'] = {'cash_amount': {'amount': '2200.00', 'currency': 'CAD'},
                                'direction': 'in', 'boundary': 'internal',
                                'transfer_reference': None, 'counterpart': None,
                                'cash_leg_of': self._claim('crypto_transactions', 'purchase-x', '', 'r1',
                                                           account='crypto')}
        funding['lifecycle']['source_type'] = 'deposit'
        funding['lifecycle']['payin']['quantity'] = '2200.00'
        funding['lifecycle']['payout']['quantity'] = '0.00'
        # A balance observation is a position inside a partial holdings snapshot.
        balance = deepcopy(ORACLE['snapshot-t2-complete-minimal.json']['records'][0])
        balance['local_id'] = '3'
        balance['identity'].update(source_id='b', revision='r1', observation_id='balance')
        balance['source_account_local_id'] = '0'
        balance['as_of'] = _instant_dict('2026-01-04T12:00:00+00:00')
        balance['asset_local_id'] = '1'
        balance['name'] = 'Synthetic balance'
        balance['instrument_type'] = 'crypto'
        balance['exchange'] = ''
        balance['quantity'] = '0.03000000'
        balance['market_value'] = None
        balance['unit_price'] = None
        minimal['records'] = [trade, transfer, funding, balance]
        funding_cov = deepcopy(minimal['coverage'][0])
        funding_cov['local_id'] = '1'
        funding_cov['account_local_id'] = '1'
        funding_cov['kind'] = 'cash_flows'
        funding_cov['revision'] = 'coverage-cash'
        funding_cov['status'] = 'partial'
        holdings = deepcopy(minimal['coverage'][0])
        holdings['local_id'] = '2'
        holdings['kind'] = 'holdings'
        holdings['observation_id'] = 'balance'
        holdings['revision'] = 'coverage-balance'
        holdings['scope_id'] = 'positions'
        holdings['status'] = 'partial'
        holdings['time'] = {'tag': 'interval',
                            'start': _instant_dict('2025-01-01T00:00:00+00:00'),
                            'start_inclusive': True,
                            'end': _instant_dict('2027-01-01T00:00:00+00:00'),
                            'end_inclusive': True}
        minimal['coverage'].extend([funding_cov, holdings])
        minimal['snapshots'] = [{
            'local_id': '0', 'source_id': 'balance', 'revision': 'r1', 'parent': None,
            'as_of': _instant_dict('2026-01-04T12:00:00+00:00'),
            'account_local_ids': ['0'], 'coverage_local_ids': ['2'],
            'position_local_ids': ['3'], 'legacy': None}]
        _, review, plan, response, decisions = self.accept_set(
            minimal=minimal, raw=ORACLE['trade.csv'].encode(), discovery=ORACLE['parser2.json'])
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            rows = execute(conn, """SELECT collection,local_id,pg_catalog.convert_from(typed_bytes,'UTF8')
                FROM wl_ingestion.source_revisions WHERE collection='records'""").all()
            heads = execute(conn, """SELECT h.active,sr.local_id,
                pg_catalog.convert_from(sr.typed_bytes,'UTF8') FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)""").all()
            plan_json = execute(conn, 'SELECT pg_catalog.convert_from(canonical_bytes,\'UTF8\') FROM wl_ingestion.accepted_plans').scalar_one()
        records = {row[1]: json.loads(row[2]) for row in rows}
        eligible_buy = [json.loads(row[2])['identity']['source_id']
                        for row in heads if row[0] and json.loads(row[2])['kind'] == 'BUY']
        self.assertEqual(1, len(eligible_buy))
        self.assertEqual(['purchase-x'], eligible_buy)
        self.assertEqual('700.00', records['0']['acquisition_cost_cad']['amount'])
        self.assertNotEqual('702.00', records['0']['acquisition_cost_cad']['amount'])
        self.assertEqual('2.00', records['0']['fees'][0]['quantity'])
        self.assertTrue(records['0']['fees'][0]['included_in_cost'])
        self.assertTrue(records['0']['fees'][0]['included_in_leg'])
        self.assertEqual('purchase-x', records['0']['identity']['source_id'])
        self.assertEqual('TRANSFER', records['1']['kind'])
        self.assertEqual('FUNDING', records['2']['kind'])
        self.assertEqual('purchase-x', records['2']['cash_flow']['cash_leg_of']['source_id'])
        self.assertEqual('internal', records['2']['cash_flow']['boundary'])
        self.assertEqual('0.03000000', records['3']['quantity'])
        self.assertEqual(4, len(records))
        self.assertEqual({'BUY', 'TRANSFER', 'FUNDING'}, {records[key]['kind'] for key in ('0', '1', '2')})
        # Pending -> completed correction -> void retains all three revisions and active false.
        self.provision('parser2')
        pending = dict(id='x', created_at='2026-01-01T10:00:00+00:00',
                       completed_at='2026-01-01T11:00:00+00:00', payin_cad='700.00',
                       payout_btc='0.01000000', status='pending')
        pending_min, pending_raw, pending_disc = self._trade_fixture([pending])
        pending_min['records'][0]['status'] = 'pending'
        pending_min['records'][0]['source_status'] = 'pending'
        pending_min['records'][0]['lifecycle']['source_status'] = 'pending'
        pending_min['records'][0]['lifecycle']['payin_status'] = 'pending'
        pending_min['records'][0]['lifecycle']['payout_status'] = 'pending'
        _, review_p, plan_p, response_p, decisions_p = self.accept_set(
            minimal=pending_min, raw=pending_raw, discovery=pending_disc)
        self.assertEqual(200, response_p.status_code, response_p.text)
        chain_expected = a07_11_chain()['chain_after_each']
        def chain_state():
            with self.owner_db.engine.begin() as conn:
                head_rows = execute(conn, """SELECT h.active,sr.typed_bytes
                    FROM wl_ingestion.activity_heads h JOIN wl_ingestion.source_revisions sr
                      ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)""").all()
                history = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                    FROM wl_ingestion.source_revisions WHERE collection='records'
                    ORDER BY created_at""").scalars().all()
            self.assertEqual(1, len(head_rows))
            active, head = head_rows[0]
            record = json.loads(bytes(head))
            digest = Decimal(record['legs'][1]['quantity'])
            whole_sats = digest > 0 and digest == digest.quantize(Decimal('0.00000001'))
            eligible = bool(active and record['kind'] == 'BUY'
                            and record['status'] == 'completed' and whole_sats)
            return {
                'active': bool(active),
                'eligible': eligible,
                'status': record['status'],
                'head': record['identity']['source_id'] + '-' + record['identity']['revision'],
                'history': [json.loads(row)['identity']['source_id'] + '-' +
                            json.loads(row)['identity']['revision'] for row in history],
            }
        pending_state = chain_state()
        self.assertEqual(chain_expected[0]['eligible'], pending_state['eligible'])
        self.assertEqual(chain_expected[0]['head'], pending_state['head'])
        self.assertEqual(chain_expected[0]['history'], pending_state['history'])
        self.assertEqual('x-r1', pending_state['head'])
        self.assertEqual('pending', pending_state['status'])
        existing = self.existing_targets(decisions_p)
        facts_p = {(f['collection'], f['local_id']): f['accepted_revision_id']
                   for f in plan_p['facts']}
        completed = dict(id='x', created_at='2026-01-01T10:00:00+00:00',
                         completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                         payout_btc='0.01000000', revision='r2')
        completed_min, completed_raw, completed_disc = self._trade_fixture([completed])
        completed_min['records'][0]['identity'].update(change='correction',
            revision_reason='completed', parent=self._claim(
                'crypto_transactions', 'x', '', 'r1', account='crypto'))
        _, review_c, plan_c, response_c, _ = self.accept_set(
            minimal=completed_min, raw=completed_raw, discovery=completed_disc,
            existing=existing, parents=[('records', '0', facts_p[('records', '0')], 'completed')])
        self.assertEqual(200, response_c.status_code, response_c.text)
        completed_state = chain_state()
        self.assertEqual(chain_expected[1]['eligible'], completed_state['eligible'])
        self.assertEqual(chain_expected[1]['head'], completed_state['head'])
        self.assertEqual(chain_expected[1]['history'], completed_state['history'])
        self.assertEqual(('r2', 'completed'),
                         (completed_state['head'].split('-')[-1], completed_state['status']))
        facts_c = {(f['collection'], f['local_id']): f['accepted_revision_id']
                   for f in plan_c['facts']}
        void = dict(id='x', created_at='2026-01-01T10:00:00+00:00',
                    completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                    payout_btc='0.01000000', revision='r3', status='cancelled',
                    change='void', reason='void')
        void_min, void_raw, void_disc = self._trade_fixture([void])
        void_min['records'][0]['identity']['parent'] = self._claim(
            'crypto_transactions', 'x', '', 'r2', account='crypto')
        void_min['records'][0]['status'] = 'cancelled'
        void_min['records'][0]['source_status'] = 'cancelled'
        void_min['records'][0]['lifecycle']['source_status'] = 'cancelled'
        void_min['records'][0]['lifecycle']['payin_status'] = 'cancelled'
        void_min['records'][0]['lifecycle']['payout_status'] = 'cancelled'
        _, review_v, plan_v, response_v, _ = self.accept_set(
            minimal=void_min, raw=void_raw, discovery=void_disc, existing=existing,
            parents=[('records', '0', facts_c[('records', '0')], 'void')])
        self.assertEqual(200, response_v.status_code, response_v.text)
        void_state = chain_state()
        self.assertEqual(chain_expected[2]['active'], void_state['active'])
        self.assertEqual(chain_expected[2]['eligible'], void_state['eligible'])
        self.assertEqual(chain_expected[2]['head'], void_state['head'])
        self.assertEqual(chain_expected[2]['history'], void_state['history'])
        self.assertEqual(['x-r1', 'x-r2', 'x-r3'], void_state['history'])
        self.assertFalse(void_state['active'])
        # A completed fact later cancelled without an explicit void/correction is CONFLICT with no effect.
        self.provision('parser2')
        done = dict(id='cancelme', created_at='2026-01-01T11:00:00+00:00',
                    completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                    payout_btc='0.01000000')
        done_min, done_raw, done_disc = self._trade_fixture([done])
        _, _, plan_done, response_done, decisions_done = self.accept_set(
            minimal=done_min, raw=done_raw, discovery=done_disc)
        self.assertEqual(200, response_done.status_code, response_done.text)
        unlinked = dict(done, status='cancelled')
        unlinked_min, unlinked_raw, unlinked_disc = self._trade_fixture([unlinked])
        unlinked_min['records'][0]['status'] = 'cancelled'
        unlinked_min['records'][0]['source_status'] = 'cancelled'
        unlinked_min['records'][0]['lifecycle']['source_status'] = 'cancelled'
        before = self.counts()
        before_unlinked = {'rows': None, 'counts': None}
        _, review_u, plan_u, response_u, _ = self.accept_set(
            minimal=unlinked_min, raw=unlinked_raw, discovery=unlinked_disc,
            existing=self.existing_targets(decisions_done), prestate=before_unlinked)
        self.assertIsNone(response_u, review_u)
        self.assertEqual('CONFLICT', review_u.get('state'), review_u)
        self.assertIsNone(plan_u)
        delta_u = self.deltas(before, self.counts())
        expected_unlinked = a07_11_chain()['unlinked_cancel_deltas']
        self.assertEqual(expected_unlinked['accept_receipts'], delta_u['ACCEPT_receipts'])
        self.assertEqual(expected_unlinked['accept_audits'], delta_u['ACCEPT_audit'])
        self.assertEqual(expected_unlinked['accepted_generation'], delta_u['accepted_generation_delta'])
        self.assertEqual(expected_unlinked['financial_outbox'], delta_u['outbox'])
        self.assertEqual(expected_unlinked['mapping_generation'], delta_u['mapping_generation_delta'])
        self.assertEqual(0, delta_u['accepted_financial_rows'])
        self.assert_financial_prestate(before_unlinked['rows'], before_unlinked['counts'])
        # O07-22 negative cases: unclassified/external with cash_leg_of and internal
        # wrong-kind reject import_invalid at product admission; internal foreign scope
        # refuses before READY with zero accepted effects.
        from kurafolio.ingestion.worker_sql import WorkerCallError
        for label, mutate in (
                ('unclassified', lambda doc: doc['records'][2]['cash_flow'].update(
                    boundary='unclassified',
                    cash_leg_of=self._claim('crypto_transactions', 'purchase-x', '', 'r1', account='crypto'))),
                ('external_with_leg', lambda doc: doc['records'][2]['cash_flow'].update(
                    boundary='external',
                    cash_leg_of=self._claim('crypto_transactions', 'purchase-x', '', 'r1', account='crypto'))),
                ('internal_wrong_kind', lambda doc: doc['records'][2]['cash_flow'].update(
                    boundary='internal',
                    cash_leg_of=self._claim('holdings', 'x', '', 'r1', account='crypto',
                                            record_kind='holdings')))):
            with self.subTest(negative=label):
                self.provision('parser2')
                doc = deepcopy(minimal)
                mutate(doc)
                neg_set = self.create_set()
                before_neg = self.counts()
                before_neg_rows = self.financial_rows()
                with self.assertRaises(WorkerCallError) as caught_neg:
                    self._admit_unvalidated(doc, raw=ORACLE['trade.csv'].encode(),
                                            discovery=ORACLE['parser2.json'],
                                            set_result=neg_set)
                self.assertEqual('import_invalid', caught_neg.exception.code)
                self.assert_financial_prestate(before_neg_rows, before_neg)
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
        with self.subTest(negative='internal_foreign_scope'):
            self.provision('parser2')
            foreign_doc = deepcopy(minimal)
            foreign_doc['records'][2]['cash_flow'].update(
                boundary='internal',
                cash_leg_of=self._claim('crypto_transactions', 'foreign', '', 'r1', account='foreign'))
            foreign_prestate = {}
            _, review_neg, plan_neg, response_neg, _ = self.accept_set(
                minimal=foreign_doc, raw=ORACLE['trade.csv'].encode(),
                discovery=ORACLE['parser2.json'], prestate=foreign_prestate)
            self.assertIsNone(response_neg, review_neg)
            self.assertEqual('CONFLICT', review_neg['state'], review_neg)
            self.assertIsNone(plan_neg)
            self.assert_financial_prestate(foreign_prestate['rows'], foreign_prestate['counts'])



    def test_a07_12_signed_security_and_date_time_precision(self):
        """A07-12; AC-IMP-007G-01, AC-IMP-007G-06: signed security and date-only retention."""
        self.provision('snapshot')
        signed = self._snapshot_minimal('signed', '2026-02-01T12:00:00+00:00', {'A': '-3.2500'})
        signed['records'][0]['support'] = {'classification': 'unsupported',
                                          'reasons': ['signed_position']}
        # Readiness keeps signed positions unsupported but preserves the exact token.
        set_result, review, plan, response, decisions = self.accept_set(
            minimal=signed, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
            discovery=ORACLE['snapshot-t2-complete-discovery.json'])
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            typed = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                FROM wl_ingestion.source_revisions WHERE collection='records'""").scalar_one()
        record = json.loads(typed)
        self.assertEqual('-3.2500', record['quantity'])
        self.assertIn('signed_position', record['support']['reasons'])
        self.provision('parser2')
        dated = dict(id='dated', created_at='2026-01-01T11:00:00+00:00',
                     completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                     payout_btc='0.01000000')
        minimal = self._trade_minimal([dated])
        date = {'tag': 'date_only', 'token': '2026-01-01', 'zone': 'America/Toronto'}
        minimal['records'][0]['event_time'] = date
        minimal['records'][0]['lifecycle']['created_at'] = date
        minimal['records'][0]['lifecycle']['completed_at'] = date
        minimal['coverage'][0]['time'] = {'tag': 'point', 'at': date}
        _, review_d, plan_d, response_d, _ = self.accept_set(
            minimal=minimal, raw=ORACLE['trade.csv'].encode(), discovery=ORACLE['parser2.json'])
        self.assertIsNotNone(response_d, review_d)
        self.assertEqual(200, response_d.status_code, response_d.text)
        with self.owner_db.engine.begin() as conn:
            typed = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                FROM wl_ingestion.source_revisions WHERE collection='records'""").scalar_one()
        record = json.loads(typed)
        self.assertEqual(date, record['event_time'])
        self.assertEqual(date, record['lifecycle']['created_at'])
        self.assertEqual(date, record['lifecycle']['completed_at'])
        # O07-10: equal-instant offsets agree; date-only versus instant has no
        # policy-free ordering and no midnight is invented.
        equal_a = {'tag': 'instant', 'token': '2026-01-01T12:00:00Z', 'zone': None,
                   'fractional_digits': 0}
        equal_b = {'tag': 'instant', 'token': '2026-01-01T07:00:00-05:00', 'zone': None,
                   'fractional_digits': 0}
        self.assertEqual(0, codec.compare_time(equal_a, equal_b))
        from kurafolio.ingestion.contracts import IngestionError
        with self.assertRaises(IngestionError) as incomparable:
            codec.compare_time(date, equal_a)
        self.assertEqual('import_conflict', incomparable.exception.code)
        self.assertEqual('2026-01-01', record['lifecycle']['created_at']['token'])
        # Legacy-unspecified time keeps its original token and never invents UTC.
        self.provision('parser2')
        legacy_row = dict(id='legacy', created_at='2026-01-01T11:00:00+00:00',
                          completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                          payout_btc='0.01000000')
        legacy_min = self._trade_minimal([legacy_row])
        legacy = {'tag': 'legacy_unspecified', 'token': '2026-01-01 12:00:00',
                  'zone': None, 'legacy': None}
        legacy_min['records'][0]['event_time'] = legacy
        legacy_min['records'][0]['lifecycle']['created_at'] = legacy
        legacy_min['records'][0]['lifecycle']['completed_at'] = legacy
        legacy_min['coverage'][0]['time'] = {'tag': 'point', 'at': legacy}
        _, review_l, plan_l, response_l, _ = self.accept_set(
            minimal=legacy_min, raw=ORACLE['trade.csv'].encode(), discovery=ORACLE['parser2.json'])
        self.assertIsNotNone(response_l, review_l)
        self.assertEqual(200, response_l.status_code, response_l.text)
        with self.owner_db.engine.begin() as conn:
            typed = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                FROM wl_ingestion.source_revisions WHERE collection='records'""").scalar_one()
        record = json.loads(typed)
        self.assertEqual(legacy, record['event_time'])
        self.assertEqual(legacy, record['lifecycle']['completed_at'])



    def test_a07_15_extended_boundary_tampering_books_nothing(self):
        """A07-15; AC-IMP-007G-01, AC-IMP-007G-06: raw/discovery/minimal/ordinal/ref tampering."""
        from kurafolio.ingestion.worker_sql import WorkerCallError
        self.provision('parser2')
        set_result = self.create_set()
        before = self.counts()
        before_rows = self.financial_rows()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        raw = ORACLE['trade.csv'].encode()
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw), 'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        base_request = {**ids, 'version': 1, 'realm_digest': bound['realm_digest'],
                        'credential_epoch': '1', 'job_id': bound['job_id'],
                        'fence': bound['fence'], 'work_kind': 'normalize'}
        # Raw digest mismatch at claim.
        with self.assertRaises(WorkerCallError) as caught:
            self.worker_sql().call('claim_member_v1', dict(base_request,
                request_id=str(uuid.uuid4()), raw_digest='0' * 64,
                context_digest=sha(context)), token=token)
        self.assertEqual('import_stale', caught.exception.code)
        # Context digest mismatch at claim.
        with self.assertRaises(WorkerCallError) as caught:
            self.worker_sql().call('claim_member_v1', dict(base_request,
                request_id=str(uuid.uuid4()), raw_digest=sha(raw),
                context_digest=sha(b'other')), token=token)
        self.assertEqual('import_stale', caught.exception.code)
        # Valid claim, then only the request discovery digest mismatches the pinned stage.
        claim_request = dict(base_request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
                             context_digest=sha(context))
        self.worker_sql().call('claim_member_v1', claim_request, token=token)
        stage = deepcopy(ORACLE['minimal-parser2.json'])
        child = json.loads(context)
        pins = child['parser_context']
        discovery_bytes = cjson(ORACLE['parser2.json'])
        stage['provenance'].update(
            raw_sha256=sha(raw), discovery_sha256=sha(discovery_bytes),
            installation_id=child['installation_id'], image_digest=child['image_digest'],
            wrapper_profile_digest=child['wrapper_profile_digest'],
            evidence_reference=pins['source_reference'],
            evidence_at=_instant_dict(pins['evidence_at']))
        stage_bytes = codec.encode(codec.validate(stage, 'Minimal'))
        discovery_digest = sha(discovery_bytes)
        # Mutate the stage digest, each payload-byte header boundary side and the
        # discovery digest independently; each fails closed with no stage row.
        for label, overrides in (
                ('stage_digest', {'stage_digest': '0' * 64}),
                ('payload_bytes_minus_one', {'payload_bytes': len(stage_bytes) - 1}),
                ('payload_bytes_plus_one', {'payload_bytes': len(stage_bytes) + 1}),
                ('discovery_digest', {'discovery_digest': '0' * 64})):
            with self.subTest(tamper=label):
                call = dict(base_request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
                            discovery_digest=discovery_digest,
                            stage_digest=sha(stage_bytes), payload_bytes=len(stage_bytes))
                call.update(overrides)
                with self.assertRaises(WorkerCallError) as caught:
                    self.worker_sql().call('admit_stage_v1', call, stage_bytes, token=token)
                self.assertEqual('import_invalid', caught.exception.code)
                self.assert_financial_prestate(before_rows, before)
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual(0, int(execute(conn,
                        'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
        # Ordinal, local-reference and external-reference tampering are refused by
        # product admit_stage_v1 with import_invalid, no stage row and zero effect.
        for label, mutate in (
                ('ordinal', lambda doc: doc['records'][0].update(local_id='2')),
                ('local_ref', lambda doc: doc['records'][0]['legs'][0].update(account_local_id='9')),
                ('external_ref', lambda doc: doc['records'][0]['economic_references'].append({
                    'provider': 'synthetic.qa', 'source_account_key': None,
                    'kind': 'holdings', 'source_id': 'trade-x', 'observation_id': '',
                    'revision': 'r1', 'record_kind': None}))):
            with self.subTest(field=label):
                self.provision('parser2')
                doc = deepcopy(ORACLE['minimal-parser2.json'])
                mutate(doc)
                mutation_set = self.create_set()
                before_mutation = self.counts()
                before_mutation_rows = self.financial_rows()
                with self.assertRaises(WorkerCallError) as invalid:
                    self._admit_unvalidated(doc, raw=ORACLE['trade.csv'].encode(),
                                            discovery=ORACLE['parser2.json'],
                                            set_result=mutation_set)
                self.assertEqual('import_invalid', invalid.exception.code)
                self.assert_financial_prestate(before_mutation_rows, before_mutation)
                with self.owner_db.engine.begin() as conn:
                    self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
        # Closed API body rejects unknown fields with no private content.
        before_closed = self.counts()
        before_closed_rows = self.financial_rows()
        bad_body = deepcopy(self.create_body)
        bad_body['unknown'] = 'payload-123'
        response = self.client.post('/api/v2/import-sets', headers=self.headers, json=bad_body)
        self.assertEqual(422, response.status_code)
        self.assertNotIn('payload-123', response.text)
        self.assert_financial_prestate(before_closed_rows, before_closed)


    def _race_worker_script(self):
        return r'''
import json, sys, psycopg
cfg = json.loads(sys.argv[1])
conn = psycopg.connect(cfg["dsn"], autocommit=False)
print("READY", flush=True)
sys.stdin.readline()
try:
    with conn.transaction():
        row = conn.execute(
            "SELECT wl_ingestion." + cfg["fn"] + "(%s::text,%s::uuid,%s::bigint,%s::jsonb,%s::text,%s::jsonb)",
            (cfg["session"], cfg["user"], cfg["version"], json.dumps(cfg["realm"]), cfg["catalog"],
             json.dumps(cfg["payload"], sort_keys=True, separators=(",", ":"), ensure_ascii=False))
        ).fetchone()[0]
    print(json.dumps({"result": row}), flush=True)
except Exception as error:
    print(json.dumps({"error": getattr(error, "sqlstate", None), "message": str(error)[:200]}), flush=True)
finally:
    conn.close()
'''

    def _race_pair(self, operations, *, block_set_id=None, block_set_ids=None):
        """Run SQL gateway calls in separate processes, prove overlap on locks, then release."""
        import psycopg
        from kurafolio.persistence.identity import REALM_KEYS
        realm = dict(zip(REALM_KEYS, self.principal.realm))
        catalog = self.app.state.auth.imports.catalog_digest
        blocker = psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False)
        processes = []
        try:
            # Hold the set row so both product calls enter their transactions and block on the
            # same lock before either can proceed; pg_stat_activity proves the overlap.
            block_ids = list(block_set_ids) if block_set_ids is not None else [block_set_id]
            blocker.execute('SELECT 1 FROM wl_ingestion.sets WHERE id = ANY(%s) FOR UPDATE', (block_ids,))
            for function, payload in operations:
                config = {'dsn': self.conninfo('gateway', self.dbname), 'fn': function,
                          'session': self.principal.session_digest, 'user': self.principal.user_id,
                          'version': self.principal.credential_version, 'realm': realm,
                          'catalog': catalog, 'payload': payload}
                process = subprocess.Popen(
                    [sys.executable, '-c', self._race_worker_script(), json.dumps(config)],
                    stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
                processes.append(process)
            for process in processes:
                line = process.stdout.readline().strip()
                if line != 'READY':
                    raise AssertionError('Race worker did not reach barrier: ' + line + process.stderr.read())
            for process in processes:
                process.stdin.write('GO\n')
                process.stdin.flush()
            deadline = time.monotonic() + 10
            while True:
                with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as admin:
                    waiting = admin.execute("""SELECT count(*) FROM pg_catalog.pg_stat_activity
                        WHERE datname=current_database() AND pid<>pg_backend_pid()
                          AND wait_event_type='Lock' AND query ILIKE '%wl_ingestion.%'""").fetchone()[0]
                if waiting >= 2:
                    break
                if time.monotonic() >= deadline:
                    raise AssertionError(f'Race calls did not overlap on locks: waiting={waiting}')
                time.sleep(0.02)
            blocker.rollback()
            blocker.close()
            results = [json.loads(process.stdout.readline()) for process in processes]
            for process in processes:
                process.wait(timeout=30)
                if process.returncode:
                    raise AssertionError('Race worker failed: ' + process.stderr.read())
            return results
        finally:
            try:
                blocker.close()
            except Exception:
                pass
            for process in processes:
                if process.poll() is None:
                    process.kill()
                for pipe in (process.stdin, process.stdout, process.stderr):
                    try:
                        pipe.close()
                    except Exception:
                        pass

    def _prepare_race_set(self, row, *, family='parser2'):
        set_result = self.create_set()
        self.stage_member(set_result, set_result['members'][0], row[0], row[1], row[2])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'])
        return set_result, review, plan

    def test_a07_20_conflicting_confirms_cancel_commit_and_stale_worker(self):
        """A07-20; AC-IMP-007G-01, AC-IMP-007G-06: one effect per race across separate processes."""
        from kurafolio.web_v2.auth import RequestError
        same_op_wins = 0
        cancel_wins = 0
        commit_wins = 0
        for iteration in range(20):
            with self.subTest(race='same_operation', iteration=iteration):
                self.provision('parser2')
                row = dict(id=f'x{iteration}', created_at='2026-01-01T11:00:00+00:00',
                           completed_at=f'2026-01-{1 + iteration % 20:02d}T12:00:00+00:00',
                           payin_cad='700.00', payout_btc='0.01000000')
                set_result, review, plan = self._prepare_race_set(self._trade_fixture([row]))
                before = self.counts()
                op = str(uuid.uuid4())
                payload = {'operation_id': op, 'preview_digest': codec.digest(plan),
                           'preview_id': review['id']}
                results = self._race_pair([('accept_preview_v1', payload),
                                           ('accept_preview_v1', payload)],
                                          block_set_id=set_result['id'])
                self.assertTrue(all(r.get('result', {}).get('ok') is True for r in results), results)
                values = [r['result']['value'] for r in results]
                self.assertEqual(1, len({json.dumps(v, sort_keys=True) for v in values}), values)
                after = self.counts()
                delta = self.deltas(before, after)
                self.assertEqual(1, delta['ACCEPT_receipts'])
                self.assertEqual(1, delta['outbox'])
                self.assertEqual(1, delta['accepted_generation_delta'])
                same_op_wins += 1
        for iteration in range(20):
            with self.subTest(race='cancel_vs_commit', iteration=iteration):
                self.provision('parser2')
                row = dict(id=f'z{iteration}', created_at='2026-01-01T11:00:00+00:00',
                           completed_at=f'2026-01-{1 + iteration % 20:02d}T14:00:00+00:00',
                           payin_cad='50.00', payout_btc='0.00050000')
                set_result, review, plan = self._prepare_race_set(self._trade_fixture([row]))
                with self.owner_db.engine.begin() as conn:
                    current_revision = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                                               id=set_result['id']).scalar_one()
                before_counts = self.counts()
                before_rows = self.financial_rows()
                accept_payload = {'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan),
                                  'preview_id': review['id']}
                cancel_payload = {'operation_id': str(uuid.uuid4()),
                                  'expected_set_revision': str(current_revision),
                                  'set_id': set_result['id']}
                results = self._race_pair([('accept_preview_v1', accept_payload),
                                           ('cancel_set_v1', cancel_payload)],
                                          block_set_id=set_result['id'])
                self.assertTrue(all('result' in r for r in results), results)
                accept_result, cancel_result = (r['result'] for r in results)
                with self.owner_db.engine.begin() as conn:
                    state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                    id=set_result['id']).scalar_one()
                if state == 'COMMITTED':
                    commit_wins += 1
                    self.assertTrue(accept_result['ok'], results)
                    self.assertTrue(cancel_result['ok'], results)
                    self.assertEqual('COMMITTED', cancel_result['value']['state'], results)
                    delta = self.deltas(before_counts, self.counts())
                    self.assertEqual(1, delta['ACCEPT_receipts'])
                    self.assertEqual(1, delta['accepted_generation_delta'])
                else:
                    self.assertEqual('CANCELLED', state, results)
                    self.assertTrue(cancel_result['ok'], results)
                    self.assertFalse(accept_result['ok'], results)
                    self.assertEqual('import_stale', accept_result['code'], results)
                    delta = self.deltas(before_counts, self.counts())
                    for key in ('accepted_inputs_delta', 'accepted_plans_delta',
                                'source_revisions_delta', 'lineage_delta', 'activity_heads_delta',
                                'snapshot_heads_delta', 'mappings_delta', 'authority_links_delta',
                                'ACCEPT_receipts', 'ACCEPT_audit', 'accepted_financial_rows',
                                'accepted_generation_delta', 'mapping_generation_delta', 'outbox',
                                'foundation_accounts', 'foundation_instruments', 'foundation_issuers'):
                        self.assertEqual(0, delta[key], key)
                    cancel_wins += 1
        self.assertEqual(20, same_op_wins)
        self.assertEqual(20, cancel_wins + commit_wins)
        # Deterministic cancel-first order uses a fresh instance and product cancellation.
        self.provision('parser2')
        row = dict(id='order', created_at='2026-01-01T11:00:00+00:00',
                   completed_at='2026-01-15T12:00:00+00:00', payin_cad='10.00',
                   payout_btc='0.00010000')
        result_cancel, review_c, plan_c = self._prepare_race_set(self._trade_fixture([row]))
        with self.owner_db.engine.begin() as conn:
            cancel_revision = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                                      id=result_cancel['id']).scalar_one()
        cancelled = self.cancel_direct({'id': result_cancel['id'], 'revision': str(cancel_revision)})
        self.assertTrue(cancelled.get('state') == 'CANCELLED', cancelled)
        before_counts = self.counts()
        before_rows = self.financial_rows()
        with self.assertRaises(RequestError) as caught:
            self.accept_direct(review_c, plan_c)
        self.assertEqual('import_stale', caught.exception.code)
        self.assert_financial_prestate(before_rows, before_counts)
        # Deterministic commit-first order keeps the original receipt.
        self.provision('parser2')
        row2 = dict(id='order2', created_at='2026-01-01T11:00:00+00:00',
                    completed_at='2026-01-15T12:30:00+00:00', payin_cad='11.00',
                    payout_btc='0.00011000')
        result_commit, review_m, plan_m = self._prepare_race_set(self._trade_fixture([row2]))
        operation = str(uuid.uuid4())
        receipt = self.accept_direct(review_m, plan_m, operation=operation)
        with self.owner_db.engine.begin() as conn:
            commit_revision = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                                      id=result_commit['id']).scalar_one()
        cancelled = self.cancel_direct({'id': result_commit['id'], 'revision': str(commit_revision)})
        self.assertEqual('COMMITTED', cancelled.get('state'))
        with self.owner_db.engine.begin() as conn:
            state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                            id=result_commit['id']).scalar_one()
        self.assertEqual('COMMITTED', state)
        replay = self.accept_direct(review_m, plan_m, operation=operation)
        self.assertEqual(receipt, replay)
        # A stale duplicate worker lease cannot prepare or read, and a terminal set schedules no prepare.
        from kurafolio.ingestion.worker_sql import WorkerCallError
        self.provision('parser2')
        set_result = self.create_set()
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        token_a = secrets.token_hex(32)
        request = {'version': 1, 'realm_digest': self._worker_context, 'credential_epoch': '1',
                   'work_kind': 'prepare', 'claim_request_id': str(uuid.uuid4())}
        lease_a = self.worker_sql().call('claim_plan_v1', request, token=token_a)
        self.assertIsNotNone(lease_a['lease'])
        lease_until = lease_a['lease']['expires_at']['token']
        with self.clock_at(lease_until):
            fresh_worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                first = fresh_worker._prepare_once()
            self.assertEqual('prepared', first)
        _, review_s, plan_s = self.preview(set_result['id'])
        if review_s['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review_s)
            fresh_worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', fresh_worker._prepare_once())
            _, review_s, plan_s = self.preview(set_result['id'])
        self.assertEqual('READY', review_s['state'])
        accepted_s = self.accept_direct(review_s, plan_s)
        self.assertIsNotNone(accepted_s)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(1, int(execute(conn, """SELECT count(*) FROM wl_ingestion.receipts
                WHERE operation_kind='ACCEPT'""").scalar_one()))
            self.assertEqual('COMMITTED', execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                                  id=set_result['id']).scalar_one())
        old_request = {'version': 1, 'realm_digest': self._worker_context, 'credential_epoch': '1',
                       'job_id': lease_a['lease']['job_id'], 'set_id': set_result['id'],
                       'member_id': None, 'work_kind': 'prepare', 'fence': lease_a['lease']['fence'],
                       'request_id': str(uuid.uuid4()), 'resource': 'inputs', 'cursor': None,
                       'limit': 50}
        with self.assertRaises(WorkerCallError) as caught:
            self.worker_sql().call('read_plan_basis_v1', old_request, token=token_a)
        self.assertEqual('import_stale', caught.exception.code)
        self.assertEqual('no_work', self.worker()._prepare_once())

    def _distinct_operation_race(self, iteration=0):
        self.provision('parser2')
        row = dict(id=f'oprace{iteration}', created_at='2026-01-01T11:00:00+00:00',
                   completed_at=f'2026-01-{1 + iteration % 20:02d}T12:00:00+00:00',
                   payin_cad='700.00', payout_btc='0.01000000')
        set_result, review, plan = self._prepare_race_set(self._trade_fixture([row]))
        before = self.counts()
        digest = codec.digest(plan)
        payloads = [{'operation_id': str(uuid.uuid4()), 'preview_digest': digest,
                     'preview_id': review['id']} for _ in range(2)]
        results = self._race_pair([('accept_preview_v1', payload) for payload in payloads],
                                  block_set_id=set_result['id'])
        return before, results

    def test_defect_a07_20_distinct_operation_race_observed_imp_132(self):
        """IMP-132 defect signature for A07-20 distinct-operation race (delete when refused)."""
        for iteration in range(20):
            with self.subTest(iteration=iteration):
                before, results = self._distinct_operation_race(iteration)
                self.assertTrue(all(r.get('result', {}).get('ok') is True for r in results), results)
                values = [r['result']['value'] for r in results]
                self.assertEqual(values[0], values[1])
                delta = self.deltas(before, self.counts())
                self.assertEqual(1, delta['ACCEPT_receipts'])
                self.assertEqual(1, delta['outbox'])
                self.assertEqual(1, delta['accepted_generation_delta'])

    @unittest.expectedFailure
    def test_a07_20_distinct_operation_concurrent_confirm_imp_132(self):
        """A07-20; AC-IMP-007G-01, AC-IMP-007G-06: distinct concurrent confirms have one explicit loser.

        Observed loser code is pinned to single import_stale for IMP-132.
        """
        for iteration in range(20):
            with self.subTest(iteration=iteration):
                before, results = self._distinct_operation_race(iteration)
                self.assertTrue(all('result' in r for r in results), results)
                oks = [r['result'].get('ok') for r in results]
                self.assertEqual(1, oks.count(True), results)
                self.assertEqual(1, oks.count(False), results)
                loser = results[oks.index(False)]['result']
                self.assertEqual('import_stale', loser.get('code'), loser)
                delta = self.deltas(before, self.counts())
                self.assertEqual(1, delta['ACCEPT_receipts'])
                self.assertEqual(1, delta['outbox'])
                self.assertEqual(1, delta['accepted_generation_delta'])

    def _two_ready_sets_race(self, iteration=0):
        self.provision('parser2')
        row = dict(id=f'setrace{iteration}', created_at='2026-01-01T11:00:00+00:00',
                   completed_at=f'2026-01-{1 + iteration % 20:02d}T13:00:00+00:00',
                   payin_cad='700.00', payout_btc='0.01000000')
        fixture = self._trade_fixture([row])
        set_a, review_a, plan_a = self._prepare_race_set(fixture)
        set_b, review_b, plan_b = self._prepare_race_set(fixture)
        before = self.counts()
        payloads = [
            {'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan_a),
             'preview_id': review_a['id']},
            {'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan_b),
             'preview_id': review_b['id']}]
        results = self._race_pair([('accept_preview_v1', payload) for payload in payloads],
                                  block_set_ids=[set_a['id'], set_b['id']])
        return before, results, (set_a['id'], set_b['id'])

    def test_a07_20_two_ready_sets_same_facts_race(self):
        """A07-20; AC-IMP-007G-01, AC-IMP-007G-06: two READY sets over same facts have one explicit loser."""
        for iteration in range(20):
            with self.subTest(iteration=iteration):
                before, results, set_ids = self._two_ready_sets_race(iteration)
                self.assertTrue(all('result' in r for r in results), results)
                oks = [r['result'].get('ok') for r in results]
                self.assertEqual(1, oks.count(True), results)
                self.assertEqual(1, oks.count(False), results)
                loser = results[oks.index(False)]['result']
                self.assertEqual('import_stale', loser.get('code'), loser)
                delta = self.deltas(before, self.counts())
                self.assertEqual(1, delta['ACCEPT_receipts'])
                self.assertEqual(1, delta['outbox'])
                self.assertEqual(1, delta['accepted_generation_delta'])
                with self.owner_db.engine.begin() as conn:
                    states = [row[0] for row in execute(
                        conn, 'SELECT state FROM wl_ingestion.sets WHERE id IN (:a,:b)',
                        a=set_ids[0], b=set_ids[1]).all()]
                self.assertEqual(1, states.count('COMMITTED'), states)

    def test_a07_22_rollback_fault_after_each_booked_statement(self):
        """A07-22; AC-IMP-007G-01, AC-IMP-007G-06: a fault at any statement leaves no partial booking."""
        import psycopg
        from kurafolio.web_v2.auth import RequestError
        self.provision('parser2')
        set_result = self.create_set()
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False) as conn:
            with conn.transaction():
                conn.execute('SET LOCAL session_replication_role=replica')
                conn.execute('UPDATE wl_ingestion.roots SET accepted_generation=4')
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'], review)
        tables = ('accepted_inputs', 'accepted_plans', 'source_revisions', 'activity_heads',
                  'mappings', 'lineage', 'receipts', 'audit', 'outbox', 'roots',
                  'wl_pg.accounts', 'wl_pg.instruments')
        before = self.financial_rows()
        before_counts = self.counts()
        self.assertEqual(4, before_counts['accepted_generation'])
        digest = self.snapshot_structure_digest()
        try:
            for relation in tables:
                self.install_fault_trigger(relation, remaining=0)
            for relation in tables:
                with self.subTest(relation=relation):
                    qualified = self._relation(relation)
                    self.admin_target_sql(
                        'UPDATE public._imp007g_fault_target SET remaining=1,use_seq=false WHERE relation=%s',
                        (qualified,))
                    fired = self.fault_sequence()
                    result = self.gateway_call_direct('accept_preview_v1', {
                        'operation_id': str(uuid.uuid4()),
                        'preview_digest': codec.digest(plan), 'preview_id': review['id']})
                    self.assertIs(False, result.get('ok'), (relation, result))
                    self.assertEqual('import_invalid', result.get('code'), (relation, result))
                    self.assertEqual(fired + 1, self.fault_sequence(), relation)
                    self.assert_financial_prestate(before, before_counts)
                    self.admin_target_sql(
                        'UPDATE public._imp007g_fault_target SET remaining=0 WHERE relation=%s',
                        (qualified,))
        finally:
            self.remove_fault_triggers(tables)
        self.assertEqual(digest, self.snapshot_structure_digest())
        # After dropping the test triggers, the same review confirms once.
        recovered = self.accept_direct(review, plan)
        self.assertIsNotNone(recovered)
        after = self.counts()
        self.assertEqual(1, after['receipts'])
        self.assertEqual(5, after['accepted_generation'])
        with self.owner_db.engine.begin() as conn:
            head = execute(conn, """SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8')
                FROM wl_ingestion.activity_heads h JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalar_one()
        identity = json.loads(head)['identity']
        self.assertEqual('trade-x-r1', identity['source_id'] + '-' + identity['revision'])
        # A snapshot acceptance writes snapshot_heads and rolls back exactly the same way.
        self.provision('snapshot')
        set_result, review, plan = self._ready()
        before = self.financial_rows()
        before_counts = self.counts()
        digest = self.snapshot_structure_digest()
        try:
            self.install_fault_trigger('snapshot_heads', remaining=1)
            fired = self.fault_sequence()
            result = self.gateway_call_direct('accept_preview_v1', {
                'operation_id': str(uuid.uuid4()),
                'preview_digest': codec.digest(plan), 'preview_id': review['id']})
            self.assertIs(False, result.get('ok'), result)
            self.assertEqual('import_invalid', result.get('code'), result)
            self.assertEqual(fired + 1, self.fault_sequence())
            self.assert_financial_prestate(before, before_counts)
        finally:
            self.remove_fault_triggers(('snapshot_heads',))
        self.assertEqual(digest, self.snapshot_structure_digest())
        self.accept_direct(review, plan)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(1, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.snapshot_heads').scalar_one()))
        # authority_links is written only by an authority decision.
        row, existing, accepted_record = self._two_connection_first()
        connection2 = self.new_connection('Synthetic c2')
        independent = self._tfsa_rrsp_minimal([row])
        set_result = self.create_set(members=self.new_set_body(connection2))
        self.stage_member(set_result, set_result['members'][0], independent,
                          ORACLE['trade.csv'].encode(), ORACLE['parser2.json'])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review2, plan2 = self.preview(set_result['id'])
        if review2['state'] == 'NEEDS_MAPPING':
            authority_rows = [{
                'kind': 'independent', 'evidence_reference': 'synthetic-authority',
                'left': {'form': 'incoming', 'member_id': set_result['members'][0]['id'],
                         'collection': 'records', 'local_id': '0'},
                'right': {'form': 'accepted', 'accepted_revision_id': accepted_record},
            }]
            self.decide_proposed(set_result['id'], review2, existing=existing,
                                 authorities=authority_rows)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review2, plan2 = self.preview(set_result['id'])
        self.assertEqual('READY', review2['state'])
        before = self.financial_rows()
        before_counts = self.counts()
        digest = self.snapshot_structure_digest()
        try:
            self.install_fault_trigger('authority_links', remaining=1)
            fired = self.fault_sequence()
            result = self.gateway_call_direct('accept_preview_v1', {
                'operation_id': str(uuid.uuid4()),
                'preview_digest': codec.digest(plan2), 'preview_id': review2['id']})
            self.assertIs(False, result.get('ok'), result)
            self.assertEqual('import_invalid', result.get('code'), result)
            self.assertEqual(fired + 1, self.fault_sequence())
            self.assert_financial_prestate(before, before_counts)
        finally:
            self.remove_fault_triggers(('authority_links',))
        self.assertEqual(digest, self.snapshot_structure_digest())
        self.accept_direct(review2, plan2)
        with self.owner_db.engine.begin() as conn:
            self.assertGreaterEqual(
                int(execute(conn, 'SELECT count(*) FROM wl_ingestion.authority_links').scalar_one()), 1)

        # An issuer acceptance writes wl_pg.issuers and rolls back the same way.
        self.provision('parser2')
        issuer_min = deepcopy(ORACLE['minimal-parser2.json'])
        issuer_min['records'] = []
        issuer_min['coverage'] = []
        issuer_min['snapshots'] = []
        issuer_min['membership'] = None
        issuer_min['issuers'] = [{'local_id': '0', 'label': 'Synthetic issuer fault'}]
        set_result, review, plan, response, decisions = self.accept_set(
            minimal=issuer_min, raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'], accept=False)
        self.assertIsNone(response, review)
        self.assertEqual('READY', review['state'], review)
        before = self.financial_rows()
        before_counts = self.counts()
        digest = self.snapshot_structure_digest()
        try:
            self.install_fault_trigger('wl_pg.issuers', remaining=1)
            fired = self.fault_sequence()
            result = self.gateway_call_direct('accept_preview_v1', {
                'operation_id': str(uuid.uuid4()),
                'preview_digest': codec.digest(plan), 'preview_id': review['id']})
            self.assertIs(False, result.get('ok'), result)
            self.assertEqual('import_invalid', result.get('code'), result)
            self.assertEqual(fired + 1, self.fault_sequence())
            self.assert_financial_prestate(before, before_counts)
        finally:
            self.remove_fault_triggers(('wl_pg.issuers',))
        self.assertEqual(digest, self.snapshot_structure_digest())
        accepted = self.accept_direct(review, plan)
        self.assertIsNotNone(accepted)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(1, int(execute(conn,
                'SELECT count(*) FROM wl_pg.issuers').scalar_one()))

    def test_a07_23_retry_deadline_and_counter_overflow(self):
        """A07-23; AC-IMP-007G-01, AC-IMP-007G-06: three retries within deadline, no wrap."""
        from kurafolio.persistence.identity import IdentityError
        from kurafolio.web_v2.auth import RequestError
        for label, fail_count, codes, succeeds in (
                ('40001_twice', 2, ['40001'], True),
                ('40P01_once', 1, ['40P01'], True),
                ('40001_thrice', 3, ['40001'], False)):
            with self.subTest(case=label):
                self.provision('parser2')
                set_result, review, plan = self._ready()
                before = self.financial_rows()
                before_counts = self.counts()
                try:
                    self.install_fault_trigger('receipts', attempt_code=codes[0],
                                               fail_count=fail_count)
                    self.admin_target_sql('ALTER SEQUENCE public._imp007g_fault_seq RESTART WITH 1')
                    started = time.monotonic()
                    if succeeds:
                        self.accept_direct(review, plan)
                        with self.owner_db.engine.begin() as conn:
                            accepted = execute(conn, "SELECT count(*) FROM wl_ingestion.receipts WHERE operation_kind='ACCEPT'").scalar_one()
                            generations = execute(conn, 'SELECT accepted_generation FROM wl_ingestion.roots').scalar_one()
                        self.assertEqual((1, 1), (int(accepted), int(generations)))
                    else:
                        with self.assertRaises((IdentityError, RequestError)) as caught:
                            self.accept_direct(review, plan)
                        # protocol-appendix.md:59 permits the closed union internal_error
                        # or instance_not_ready; pin the observed product code.
                        self.assertEqual('instance_not_ready', caught.exception.code, caught.exception)
                        self.assert_financial_prestate(before, before_counts)
                    elapsed = time.monotonic() - started
                    self.assertLess(elapsed, 20)
                    attempts = self.fault_sequence()
                    self.assertEqual(fail_count + 1 if succeeds else 3, attempts)
                finally:
                    self.remove_fault_triggers(('receipts',))
        # Deadline stops retries with no partial effect and no hidden success.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        before = self.financial_rows()
        before_counts = self.counts()
        try:
            self.install_fault_trigger('receipts', attempt_code='40001', fail_count=100)
            self.admin_target_sql('ALTER SEQUENCE public._imp007g_fault_seq RESTART WITH 1')
            started = time.monotonic()
            with self.assertRaises((IdentityError, RequestError)) as caught:
                self.accept_direct(review, plan, deadline_seconds=0.05)
            self.assertEqual('instance_not_ready', caught.exception.code, caught.exception)
            self.assertLess(time.monotonic() - started, 20)
            attempts = self.fault_sequence()
            self.assertLessEqual(attempts, 3)
            self.assert_financial_prestate(before, before_counts)
        finally:
            self.remove_fault_triggers(('receipts',))
        # The product confirm path uses its 20-second source deadline literal, not a
        # test-supplied short deadline.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        original_call = self.app.state.auth.imports.call
        observed_budgets = []
        def recording_call(name, principal, payload, *, deadline):
            if name == 'accept_preview_v1':
                observed_budgets.append(deadline - time.monotonic())
            return original_call(name, principal, payload, deadline=deadline)
        self.app.state.auth.imports.call = recording_call
        try:
            response = self.accept(review, plan)
        finally:
            self.app.state.auth.imports.call = original_call
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(1, len(observed_budgets))
        self.assertGreater(observed_budgets[0], 18.5)
        self.assertLessEqual(observed_budgets[0], 20.0)
        # A held set lock hits the product 2-second lock_timeout bound inside the
        # 20-second deadline; no partial effect or hidden success.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        import psycopg
        blocker = psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False)
        try:
            blocker.execute('SELECT 1 FROM wl_ingestion.sets WHERE id=%s FOR UPDATE', (set_result['id'],))
            before = self.financial_rows()
            before_counts = self.counts()
            started = time.monotonic()
            with self.assertRaises((IdentityError, RequestError)) as caught:
                self.accept_direct(review, plan)
            elapsed = time.monotonic() - started
        finally:
            blocker.rollback()
            blocker.close()
        self.assertEqual('instance_not_ready', caught.exception.code, caught.exception)
        self.assertGreaterEqual(elapsed, 1.8)
        self.assertLess(elapsed, 5.0)
        self.assert_financial_prestate(before, before_counts)
        # Split overflow attribution into generations-only, fences-only, cancel
        # and a max-1 positive control. Setup uses replica only for max counters.
        maximum = 9223372036854775807

        def prepared_at(*, accepted=None, mapping=None, control=None):
            self.provision('parser2')
            set_result = self.create_set()
            self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                               'trade.csv', 'parser2.json')
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, initial_review, _ = self.preview(set_result['id'])
            if initial_review['state'] == 'NEEDS_MAPPING':
                self.decide_proposed(set_result['id'], initial_review)
            if accepted is not None:
                with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False) as conn:
                    with conn.transaction():
                        conn.execute('SET LOCAL session_replication_role=replica')
                        conn.execute('UPDATE wl_ingestion.roots SET accepted_generation=%s,'
                                     'mapping_generation=%s,control_generation=%s',
                                     (accepted, mapping, control))
            worker = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review, plan = self.preview(set_result['id'])
            self.assertEqual('READY', review['state'], review)
            return set_result, review, plan

        def set_fences(set_id, value=maximum):
            with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=False) as conn:
                with conn.transaction():
                    conn.execute('SET LOCAL session_replication_role=replica')
                    conn.execute('UPDATE wl_ingestion.members SET fence=%s WHERE set_id=%s',
                                 (value, set_id))
                    conn.execute('UPDATE wl_ingestion.leases SET fence=%s WHERE set_id=%s',
                                 (value, set_id))

        def set_fences_max(set_id):
            set_fences(set_id, maximum)

        # Generations-only: roots are max before prepare, so the READY preview
        # pins max and confirm overflows at generation increment.
        set_result, review, plan = prepared_at(accepted=maximum, mapping=maximum, control=maximum)
        with self.owner_db.engine.begin() as conn:
            expected_gens = execute(conn, """SELECT expected_accepted_generation,
                expected_mapping_generation,expected_control_generation
                FROM wl_ingestion.previews WHERE id=:id""", id=review['id']).one()
            fences_before = (execute(conn, 'SELECT max(fence) FROM wl_ingestion.members').scalar_one(),
                             execute(conn, 'SELECT max(fence) FROM wl_ingestion.leases').scalar_one())
        self.assertEqual((maximum,) * 3, tuple(int(value) for value in expected_gens))
        before = self.financial_rows()
        before_counts = self.counts()
        with self.assertRaises(RequestError) as caught:
            self.accept_direct(review, plan)
        self.assertEqual(('import_invalid', 422), (caught.exception.code, caught.exception.status))
        self.assert_financial_prestate(before, before_counts)
        with self.owner_db.engine.begin() as conn:
            generations = execute(conn, """SELECT accepted_generation,mapping_generation,control_generation
                FROM wl_ingestion.roots""").one()
            fences_after = (execute(conn, 'SELECT max(fence) FROM wl_ingestion.members').scalar_one(),
                            execute(conn, 'SELECT max(fence) FROM wl_ingestion.leases').scalar_one())
        self.assertEqual((maximum,) * 3, tuple(generations))
        self.assertEqual(fences_before, fences_after)

        # Positive control at max-1: accepted/mapping land exactly on int8 max;
        # control/fences already max and unchanged.
        set_result, review, plan = prepared_at(accepted=maximum - 1, mapping=maximum - 1,
                                               control=maximum)
        set_fences_max(set_result['id'])
        with self.owner_db.engine.begin() as conn:
            expected_gens = execute(conn, """SELECT expected_accepted_generation,
                expected_mapping_generation,expected_control_generation
                FROM wl_ingestion.previews WHERE id=:id""", id=review['id']).one()
        self.assertEqual((maximum - 1, maximum - 1, maximum),
                         tuple(int(value) for value in expected_gens))
        before = self.counts()
        self.accept_direct(review, plan)
        delta = self.deltas(before, self.counts())
        self.assertEqual(1, delta['ACCEPT_receipts'])
        with self.owner_db.engine.begin() as conn:
            generations = execute(conn, """SELECT accepted_generation,mapping_generation,control_generation
                FROM wl_ingestion.roots""").one()
            fences_after = (execute(conn, 'SELECT max(fence) FROM wl_ingestion.members').scalar_one(),
                            execute(conn, 'SELECT max(fence) FROM wl_ingestion.leases').scalar_one())
        self.assertEqual((maximum,) * 3, tuple(generations))
        self.assertEqual((maximum, maximum), fences_after)

        # Fences max-1 control at the same expiry instant: the expiry update can
        # increment to max without overflow, so refusal is import_expired, not
        # import_invalid. This attributes the max-fence refusal to overflow.
        set_result, review, plan = prepared_at()
        with self.owner_db.engine.begin() as conn:
            preview_expires = execute(conn, 'SELECT expires_at FROM wl_ingestion.previews WHERE id=:id',
                                      id=review['id']).scalar_one()
        set_fences(set_result['id'], maximum - 1)
        before = self.financial_rows()
        before_counts = self.counts()
        with self.clock_at(preview_expires):
            self.login('syntheticadmin', 'Synthetic import password 123')
            self.principal = self.app.state.auth.resolve(
                self.client.cookies.get(self.settings.cookie_name))
            with self.assertRaises(RequestError) as caught:
                self.accept_direct(review, plan)
        self.assertEqual('import_expired', caught.exception.code)
        self.assert_financial_prestate(before, before_counts)

        # Fences-only: expiry update increments a member fence from max; confirm
        # refuses with import_invalid and rolls back without changing state.
        set_result, review, plan = prepared_at()
        with self.owner_db.engine.begin() as conn:
            preview_expires = execute(conn, 'SELECT expires_at FROM wl_ingestion.previews WHERE id=:id',
                                      id=review['id']).scalar_one()
        set_fences_max(set_result['id'])
        before = self.financial_rows()
        before_counts = self.counts()
        with self.clock_at(preview_expires):
            self.login('syntheticadmin', 'Synthetic import password 123')
            self.principal = self.app.state.auth.resolve(
                self.client.cookies.get(self.settings.cookie_name))
            with self.assertRaises(RequestError) as caught:
                self.accept_direct(review, plan)
        self.assertEqual(('import_invalid', 422), (caught.exception.code, caught.exception.status))
        self.assert_financial_prestate(before, before_counts)
        with self.owner_db.engine.begin() as conn:
            state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                            id=set_result['id']).scalar_one()
            fences_after = (execute(conn, 'SELECT max(fence) FROM wl_ingestion.members').scalar_one(),
                            execute(conn, 'SELECT max(fence) FROM wl_ingestion.leases').scalar_one())
        self.assertEqual('READY', state)
        self.assertEqual((maximum, maximum), fences_after)

        # Cancel branch: cancellation increments a member fence from max and is
        # refused with import_invalid without changing state or financial rows.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        with self.owner_db.engine.begin() as conn:
            revision = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                               id=set_result['id']).scalar_one()
        set_fences_max(set_result['id'])
        before = self.financial_rows()
        before_counts = self.counts()
        with self.assertRaises(RequestError) as caught:
            self.cancel_direct({'id': set_result['id'], 'revision': str(revision)})
        self.assertEqual(('import_invalid', 422), (caught.exception.code, caught.exception.status))
        self.assert_financial_prestate(before, before_counts)
        with self.owner_db.engine.begin() as conn:
            state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                            id=set_result['id']).scalar_one()
            fences_after = (execute(conn, 'SELECT max(fence) FROM wl_ingestion.members').scalar_one(),
                            execute(conn, 'SELECT max(fence) FROM wl_ingestion.leases').scalar_one())
        self.assertEqual('READY', state)
        self.assertEqual((maximum, maximum), fences_after)


    def _precreate_start_fault(self):
        from types import SimpleNamespace
        from test_postgres_worker import _Inline, _metadata
        from test_ingestion_worker import FakeLauncher, INSTANCE
        from kurafolio.ingestion.worker import ImportWorker
        self.provision('parser2')
        set_result = self.create_set()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        raw = ORACLE['trade.csv'].encode()
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw), 'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        meta = _metadata(context, raw, token, bound['realm_digest'], set_result['id'],
                         member['id'], fence=bound['fence'])
        class FailStart(FakeLauncher):
            def start(self, metadata, context, raw):
                raise RuntimeError('crash before child create')
        launcher = FailStart(meta)
        instance = ImportWorker(
            SimpleNamespace(realm_digest=bound['realm_digest'], journal_directory=self.journal,
                            credential_epoch='1', instance_id=INSTANCE),
            sql=self.worker_sql(), launcher=launcher, profiles=[self.profile],
            descriptors=[(self.installation, primitive(self.descriptor))])
        instance._executor = _Inline()
        before = self.counts()
        before_rows = self.financial_rows()
        ack = instance.handoff(meta, context, raw)
        self.assertEqual('owned', ack['outcome'])
        instance._executor.run()
        self.assertEqual([], launcher.starts)
        with self.owner_db.engine.begin() as conn:
            member_state, member_error = execute(conn, """SELECT state,error_code
                FROM wl_ingestion.members WHERE id=:id""", id=member['id']).one()
            self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
        self.assertEqual(('reupload_required', 'import_runner_unavailable'),
                         (member_state, member_error))
        self.assert_financial_prestate(before_rows, before)
        return set_result, member, ids

    @unittest.expectedFailure
    def test_a07_25_precreate_retry_with_raw_imp_138(self):
        """A07-25; AC-IMP-007G-01; IMP-138: retry after pre-create fault needs raw."""
        set_result, member, ids = self._precreate_start_fault()
        retry = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 20)
        self.assertEqual('2', retry['fence'])
        raw2 = b'synthetic new raw after pre-create fault'
        token2 = secrets.token_hex(32)
        rebound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': retry['fence'], 'raw_sha256': sha(raw2),
            'raw_bytes': len(raw2), 'handoff_token_digest': sha(bytes.fromhex(token2))},
            deadline=time.monotonic() + 20)
        self.assertEqual('2', rebound['fence'])

    def test_defect_a07_25_precreate_retry_observed_imp_138(self):
        """IMP-138 defect signature (delete when pre-create retry can upload new raw)."""
        from kurafolio.web_v2.auth import RequestError
        set_result, member, ids = self._precreate_start_fault()
        with self.assertRaises(RequestError) as caught:
            self.gateway.call('reserve_member_v1', self.principal, ids | {
                'action': 'reserve', 'expected_set_revision': set_result['revision']},
                deadline=time.monotonic() + 20)
        self.assertEqual(('import_busy', 429), (caught.exception.code, caught.exception.status))
        with self.owner_db.engine.begin() as conn:
            raw_slot = execute(conn, """SELECT raw_slot FROM wl_ingestion.leases
                WHERE set_id=:id AND work_kind='normalize'""", id=set_result['id']).scalar_one()
        self.assertEqual('held', raw_slot)

    def test_a07_25_lifecycle_faults_and_terminal_fences(self):
        """A07-25; AC-IMP-007G-01, AC-IMP-007G-06: fault table, recovery and terminal fences."""
        from types import SimpleNamespace
        from test_postgres_worker import _Inline, _metadata
        from test_ingestion_worker import FakeLauncher, INSTANCE
        from kurafolio.ingestion.worker import ImportWorker
        from kurafolio.ingestion.worker_sql import WorkerCallError
        from kurafolio.web_v2.auth import RequestError
        # Row 1: expired unproven raw returns reupload_required and stores no stage.
        self.provision('parser2')
        set_result = self.create_set()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        raw = ORACLE['trade.csv'].encode()
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw), 'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        meta = _metadata(context, raw, token, bound['realm_digest'], set_result['id'],
                         member['id'], fence=bound['fence'])
        expired_meta = deepcopy(meta)
        expired_meta['raw_deadline'] = _instant_dict(
            (datetime.now(UTC) - timedelta(seconds=1)).isoformat(timespec='seconds'))
        with self.owner_db.engine.begin() as conn:
            raw_deadline = execute(conn, 'SELECT raw_deadline FROM wl_ingestion.members WHERE set_id=:s',
                                   s=set_result['id']).scalar_one()
        before = self.counts()
        before_rows = self.financial_rows()
        launcher = FakeLauncher(meta)
        instance = ImportWorker(
            SimpleNamespace(realm_digest=bound['realm_digest'], journal_directory=self.journal,
                            credential_epoch='1', instance_id=INSTANCE),
            sql=self.worker_sql(), launcher=launcher, profiles=[self.profile],
            descriptors=[(self.installation, primitive(self.descriptor))])
        instance._executor = _Inline()
        with self.clock_at(raw_deadline):
            ack = instance.handoff(expired_meta, context, raw)
            self.assertEqual('reupload_required', ack['outcome'])
            with self.assertRaises(Exception) as expired:
                instance.handoff(meta, context, raw)
            self.assertEqual('import_stale', getattr(expired.exception, 'code', None))
        with self.owner_db.engine.begin() as conn:
            stages = execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()
        self.assertEqual(0, stages)
        self.assert_financial_prestate(before_rows, before)

        # Row 2: after raw but before child create/start; no child start, no accepted
        # effect. Observed retry with raw is blocked by the held raw slot (IMP-138).
        set_fault, member_fault, ids_fault = self._precreate_start_fault()
        with self.assertRaises(RequestError) as blocked_retry:
            self.gateway.call('reserve_member_v1', self.principal, ids_fault | {
                'action': 'reserve', 'expected_set_revision': set_fault['revision']},
                deadline=time.monotonic() + 20)
        self.assertEqual(('import_busy', 429),
                         (blocked_retry.exception.code, blocked_retry.exception.status))

        # Row 3: after create before ownership journal, reconcile only the exact
        # launcher-instance nonce labels; never adopt or touch an unrelated child.
        from test_ingestion_launcher import (
            FakeEngine, Config as LauncherConfig, wrapper as launcher_wrapper,
            context as launcher_context, metadata as launcher_metadata, ENGINE_ID,
            LauncherJournal, Record as LauncherRecord, INSTANCE as LAUNCHER_INSTANCE)
        from kurafolio.ingestion.launcher import Launcher
        from kurafolio.ingestion.codec import sha256 as codec_sha256
        d = self.path / ('row3-' + uuid.uuid4().hex[:8])
        d.mkdir(mode=0o700)
        journal_dir = d / 'journal'
        journal_dir.mkdir(mode=0o700)
        profiles_file = d / 'profiles.json'
        profiles_file.write_text(json.dumps([launcher_wrapper()]))
        config = LauncherConfig()
        config.journal_directory = journal_dir
        config.profiles_file = profiles_file
        value = launcher_context()
        raw_row3 = b'synthetic,raw\n'
        meta_exact = launcher_metadata(value, raw_row3, nonce='a' * 64)
        meta_other = launcher_metadata(launcher_context(), raw_row3, nonce='b' * 64)
        def record(meta, nonce_digest):
            return LauncherRecord(
                instance_id=LAUNCHER_INSTANCE, peer='worker', credential_epoch='1',
                realm_digest=meta['realm_digest'], job_id=meta['job_id'],
                member_id=meta['member_id'], fence=meta['fence'],
                nonce_digest=nonce_digest, handle_digest='1' * 64, engine_id=None,
                image_digest=meta['image_digest'], deadline=meta['deadline'],
                state='created', outcome=None, cleanup_complete=False)
        journal_store = LauncherJournal(journal_dir)
        exact_digest = codec_sha256(meta_exact['nonce'].encode())
        other_digest = codec_sha256(meta_other['nonce'].encode())
        journal_store.create(record(meta_exact, exact_digest))
        journal_store.create(record(meta_other, other_digest))
        class LabelEngine(FakeEngine):
            def __init__(self, mapping):
                super().__init__()
                self.mapping = mapping
                self.find_calls = []
            def find(self, instance_id, nonce_digest):
                self.find_calls.append((instance_id, nonce_digest))
                return tuple(self.mapping.get(nonce_digest, ()))
        engine = LabelEngine({exact_digest: (ENGINE_ID,)})
        Launcher(config, engine)
        self.assertEqual([(LAUNCHER_INSTANCE, exact_digest), (LAUNCHER_INSTANCE, other_digest)],
                         sorted(engine.find_calls, key=lambda item: item[1] != exact_digest))
        self.assertIn(ENGINE_ID, engine.killed)
        self.assertIn(ENGINE_ID, engine.removed)
        exact_record = LauncherJournal(journal_dir).get(meta_exact['job_id'], meta_exact['fence'])
        other_record = LauncherJournal(journal_dir).get(meta_other['job_id'], meta_other['fence'])
        self.assertEqual(('finished', True, 'cancelled', ENGINE_ID),
                         (exact_record.state, exact_record.cleanup_complete,
                          exact_record.outcome, exact_record.engine_id))
        self.assertIsNone(other_record.engine_id)
        self.assertNotIn(meta_other['job_id'], json.dumps(sorted(str(x) for x in engine.removed)))

        # Row 4: after result before stage admission; crash leaves no durable
        # discovery/raw, no stage and no accepted effect; sweep requires re-upload.
        self.provision('parser2')
        set_result = self.create_set()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        raw = ORACLE['trade.csv'].encode()
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw), 'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        self._worker_context = bound['realm_digest']
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        meta = _metadata(context, raw, token, bound['realm_digest'], set_result['id'],
                         member['id'], fence=bound['fence'])
        before = self.counts()
        before_rows = self.financial_rows()
        launcher = FakeLauncher(meta, payload=b'{"synthetic":true}', payload_kind='parser_v2')
        instance = ImportWorker(
            SimpleNamespace(realm_digest=bound['realm_digest'], journal_directory=self.journal,
                            credential_epoch='1', instance_id=INSTANCE),
            sql=self.worker_sql(), launcher=launcher, profiles=[self.profile],
            descriptors=[(self.installation, primitive(self.descriptor))])
        instance._executor = _Inline()
        instance._admit = lambda *args, **kwargs: (_ for _ in ()).throw(SystemExit(99))
        ack = instance.handoff(meta, context, raw)
        self.assertEqual('owned', ack['outcome'])
        with self.assertRaises(SystemExit):
            instance._executor.run()
        with self.owner_db.engine.begin() as conn:
            member_state = execute(conn, 'SELECT state FROM wl_ingestion.members WHERE id=:id',
                                   id=member['id']).scalar_one()
            self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
            self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.accepted_inputs').scalar_one()))
            raw_deadline = execute(conn, 'SELECT raw_deadline FROM wl_ingestion.members WHERE id=:id',
                                   id=member['id']).scalar_one()
        self.assertEqual('normalizing', member_state)
        self.assert_financial_prestate(before_rows, before)
        with self.clock_at(raw_deadline + timedelta(seconds=1)):
            self.assertIn(self.worker()._prepare_once(), ('no_work', 'prepared'))
        with self.owner_db.engine.begin() as conn:
            swept = execute(conn, 'SELECT state,error_code FROM wl_ingestion.members WHERE id=:id',
                            id=member['id']).one()
            self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
        self.assertEqual(('reupload_required', 'import_reupload_required'), tuple(swept))
        self.assert_financial_prestate(before_rows, before)
        with self.assertRaises(RequestError) as blocked_result_retry:
            self.gateway.call('reserve_member_v1', self.principal, ids | {
                'action': 'reserve', 'expected_set_revision': set_result['revision']},
                deadline=time.monotonic() + 20)
        self.assertEqual(('import_busy', 429),
                         (blocked_result_retry.exception.code, blocked_result_retry.exception.status))

        # Lease-expiry and raw-deadline observation: after claim_member but before
        # stage admission, observe whether the raw slot stays held at and after both
        # boundaries (IMP-138; owner decision on Amendment 4 deviation).
        self.provision('parser2')
        set_result = self.create_set()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        raw = ORACLE['trade.csv'].encode()
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw), 'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        self._worker_context = bound['realm_digest']
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        request = {**ids, 'version': 1, 'realm_digest': bound['realm_digest'],
                   'credential_epoch': '1', 'job_id': bound['job_id'],
                   'fence': bound['fence'], 'work_kind': 'normalize'}
        self.worker_sql().call('claim_member_v1', dict(
            request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
            context_digest=sha(context)), token=token)
        with self.owner_db.engine.begin() as conn:
            lease_expiry = execute(conn, """SELECT expires_at FROM wl_ingestion.leases
                WHERE set_id=:id AND work_kind='normalize'""", id=set_result['id']).scalar_one()
            raw_deadline = execute(conn, 'SELECT raw_deadline FROM wl_ingestion.members WHERE id=:id',
                                   id=member['id']).scalar_one()
        before_slot_rows = self.financial_rows()
        before_slot_counts = self.counts()
        with self.clock_at(lease_expiry):
            self.assertEqual('no_work', self.worker()._prepare_once())
            with self.owner_db.engine.begin() as conn:
                lease_after_lease = tuple(execute(conn, """SELECT state,raw_slot FROM wl_ingestion.leases
                    WHERE set_id=:id AND work_kind='normalize'""", id=set_result['id']).one())
                member_after_lease = execute(conn,
                    'SELECT state,error_code FROM wl_ingestion.members WHERE id=:id',
                    id=member['id']).one()
            self.assertEqual(('active', 'held'), lease_after_lease)
            self.assertEqual(('normalizing', None), tuple(member_after_lease))
            with self.assertRaises(RequestError) as lease_retry:
                self.gateway.call('reserve_member_v1', self.principal, ids | {
                    'action': 'reserve', 'expected_set_revision': set_result['revision']},
                    deadline=time.monotonic() + 20)
            self.assertEqual(('import_busy', 429),
                             (lease_retry.exception.code, lease_retry.exception.status))
        with self.clock_at(raw_deadline + timedelta(seconds=1)):
            self.assertEqual('no_work', self.worker()._prepare_once())
            with self.owner_db.engine.begin() as conn:
                lease_after_raw = tuple(execute(conn, """SELECT state,raw_slot FROM wl_ingestion.leases
                    WHERE set_id=:id AND work_kind='normalize'""", id=set_result['id']).one())
                member_after_raw = execute(conn,
                    'SELECT state,error_code FROM wl_ingestion.members WHERE id=:id',
                    id=member['id']).one()
            self.assertEqual(('expired', 'held'), lease_after_raw)
            self.assertEqual(('reupload_required', 'import_reupload_required'),
                             tuple(member_after_raw))
            with self.assertRaises(RequestError) as raw_retry:
                self.gateway.call('reserve_member_v1', self.principal, ids | {
                    'action': 'reserve', 'expected_set_revision': set_result['revision']},
                    deadline=time.monotonic() + 20)
            self.assertEqual(('import_busy', 429),
                             (raw_retry.exception.code, raw_retry.exception.status))
        self.assert_financial_prestate(before_slot_rows, before_slot_counts)

        # Row 5: stage COMMIT succeeds and response is lost; repeat admit is
        # idempotent, stores one stage, and restart recovers it without parsing.
        self.provision('parser2')
        set_result = self.create_set()
        member = set_result['members'][0]
        ids = {'set_id': set_result['id'], 'member_id': member['id']}
        current = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'reserve', 'expected_set_revision': set_result['revision']},
            deadline=time.monotonic() + 30)
        token = secrets.token_hex(32)
        raw = ORACLE['trade.csv'].encode()
        bound = self.gateway.call('reserve_member_v1', self.principal, ids | {
            'action': 'bind', 'fence': current['fence'], 'raw_sha256': sha(raw),
            'raw_bytes': len(raw), 'handoff_token_digest': sha(bytes.fromhex(token))},
            deadline=time.monotonic() + 30)
        context = base64.b64decode(bound['context_unpadded_base64'] + '===')
        request = {**ids, 'version': 1, 'realm_digest': bound['realm_digest'],
                   'credential_epoch': '1', 'job_id': bound['job_id'],
                   'fence': bound['fence'], 'work_kind': 'normalize'}
        sql = self.worker_sql()
        sql.call('claim_member_v1', dict(request, request_id=str(uuid.uuid4()),
                                         raw_digest=sha(raw), context_digest=sha(context)), token=token)
        child = json.loads(context)
        pins = child['parser_context']
        discovery_bytes = cjson(ORACLE['parser2.json'])
        stage = deepcopy(ORACLE['minimal-parser2.json'])
        stage['provenance'].update(
            evidence_reference=pins['source_reference'],
            evidence_at=_instant_dict(pins['evidence_at']),
            installation_id=child['installation_id'], image_digest=child['image_digest'],
            raw_sha256=sha(raw), discovery_sha256=sha(discovery_bytes),
            wrapper_profile_digest=child['wrapper_profile_digest'],
            format_selection=child['format_version'], export_version=child['format_version'])
        stage_bytes = codec.encode(codec.validate(stage, 'Minimal'))
        admit_request = dict(request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
                             stage_digest=sha(stage_bytes), discovery_digest=sha(discovery_bytes),
                             payload_bytes=len(stage_bytes))
        first_ack = sql.call('admit_stage_v1', admit_request, stage_bytes, token=token)
        second_ack = sql.call('admit_stage_v1', admit_request, stage_bytes, token=token)
        self.assertEqual(('admitted', 'already_admitted'), (first_ack['outcome'], second_ack['outcome']))
        self.assertEqual(first_ack['stage_digest'], second_ack['stage_digest'])
        proof = {'job_id': bound['job_id'], 'fence': bound['fence'], 'state': 'not_created',
                 'launcher_instance_id': str(uuid.uuid4()), 'proof_digest': '1' * 64,
                 'checked_at': _instant_dict(datetime.now(UTC).replace(microsecond=0).isoformat())}
        sql.call('finish_member_v1', dict(request, request_id=str(uuid.uuid4()),
                                          outcome='stage_admitted', cleanup_proofs=[proof],
                                          error_code=None), token=token)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(1, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
        self._worker_context = bound['realm_digest']
        restarted = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', restarted._prepare_once())
        _, review_row5, plan_row5 = self.preview(set_result['id'])
        if review_row5['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review_row5)
            restarted = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', restarted._prepare_once())
            _, review_row5, plan_row5 = self.preview(set_result['id'])
        self.assertIsNotNone(plan_row5)
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(1, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))

        # Row 6: proven stage/raw deletion recovers within TTL without parser; after
        # TTL the preview expires, cleanup purges it, and a new set/upload is needed.
        self.provision('parser2')
        set_result = self.create_set()
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        with self.owner_db.engine.begin() as conn:
            normalize_slot = execute(conn, """SELECT raw_slot FROM wl_ingestion.leases
                WHERE set_id=:id AND work_kind='normalize'""", id=set_result['id']).scalar_one()
        self.assertEqual('released', normalize_slot)
        restarted = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', restarted._prepare_once())
        _, review6, plan6 = self.preview(set_result['id'])
        if review6['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review6)
            restarted = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', restarted._prepare_once())
            _, review6, plan6 = self.preview(set_result['id'])
        self.assertEqual('READY', review6['state'], review6)
        self.assertIsNotNone(plan6)
        with self.owner_db.engine.begin() as conn:
            expires_at = execute(conn, 'SELECT expires_at FROM wl_ingestion.sets WHERE id=:id',
                                 id=set_result['id']).scalar_one()
        before = self.counts()
        before_rows = self.financial_rows()
        with self.clock_at(expires_at):
            self.login('syntheticadmin', 'Synthetic import password 123')
            self.principal = self.app.state.auth.resolve(
                self.client.cookies.get(self.settings.cookie_name))
            expired_response = self.client.post(
                f"/api/v2/import-previews/{review6['id']}/confirm", headers=self.headers,
                json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan6)})
            self.assertEqual(409, expired_response.status_code, expired_response.text)
            self.assertEqual('import_expired', expired_response.json()['error']['code'],
                             expired_response.text)
            self.assert_financial_prestate(before_rows, before)
            restarted = self.worker()
            restarted._cleanup_once()
            with self.owner_db.engine.begin() as conn:
                self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()))
                self.assertEqual(0, int(execute(conn, 'SELECT count(*) FROM wl_ingestion.previews').scalar_one()))
                self.assertEqual(('EXPIRED', 'complete'), tuple(execute(conn, """SELECT state,cleanup_state
                    FROM wl_ingestion.sets WHERE id=:id""", id=set_result['id']).one()))
            new_set = self.create_set()
            self.stage_fixture(new_set, new_set['members'][0], 'minimal-parser2.json',
                               'trade.csv', 'parser2.json')

        # Terminal cancelled set cannot revive; old prepare fence cannot publish.
        self.provision('parser2')
        set_result = self.create_set()
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        token_a = secrets.token_hex(32)
        request = {'version': 1, 'realm_digest': self._worker_context, 'credential_epoch': '1',
                   'work_kind': 'prepare', 'claim_request_id': str(uuid.uuid4())}
        lease_a = self.worker_sql().call('claim_plan_v1', request, token=token_a)
        fence_a = lease_a['lease']['fence']
        token_b = secrets.token_hex(32)
        request_b = dict(request, claim_request_id=str(uuid.uuid4()))
        lease_until = lease_a['lease']['expires_at']['token']
        with self.clock_at(lease_until):
            lease_b = self.worker_sql().call('claim_plan_v1', request_b, token=token_b)
            self.assertGreater(int(lease_b['lease']['fence']), int(fence_a))
            old_request = {'version': 1, 'realm_digest': self._worker_context, 'credential_epoch': '1',
                           'job_id': lease_a['lease']['job_id'], 'set_id': set_result['id'],
                           'member_id': None, 'work_kind': 'prepare', 'fence': fence_a,
                           'request_id': str(uuid.uuid4()), 'resource': 'inputs', 'cursor': None,
                           'limit': 50}
            with self.assertRaises(WorkerCallError) as caught:
                self.worker_sql().call('read_plan_basis_v1', old_request, token=token_a)
            self.assertEqual('import_stale', caught.exception.code)
        cancel_op = str(uuid.uuid4())
        cancelled = self.cancel_direct(set_result, cancel_op)
        self.assertEqual('CANCELLED', cancelled.get('state'))
        with self.owner_db.engine.begin() as conn:
            state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                            id=set_result['id']).scalar_one()
        self.assertEqual('CANCELLED', state)
        self.assertEqual('no_work', self.worker()._prepare_once())
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(0, execute(conn, "SELECT count(*) FROM wl_ingestion.receipts WHERE operation_kind='ACCEPT'").scalar_one())


    def test_a07_36_failed_cleanup_keeps_quota(self):
        """A07-36; AC-IMP-007G-01, AC-IMP-007G-06: failed cleanup keeps quota, successful cleanup releases it."""
        self.provision('parser2')
        set_result, review, plan, response = self.book(
            'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            quota = execute(conn, """SELECT outstanding_sets,reserved_bytes FROM wl_ingestion.quotas
                WHERE tenant_id=:t AND portfolio_id=:p AND bucket='storage'""",
                            t=self.tenant, p=self.portfolio).one()
            self.assertEqual((1, 16777216), (int(quota[0]), int(quota[1])))
            window_start = execute(conn, """SELECT window_start FROM wl_ingestion.instance_budgets
                WHERE bucket='read'""").scalar_one()
        # Resetting the rate window releases only attempt counts, never live storage.
        with self.clock_at(window_start + timedelta(seconds=301)):
            self.assertEqual(200, self.client.get('/api/v2/import-sets', headers=self.headers).status_code)
            with self.owner_db.engine.begin() as conn:
                quota = execute(conn, """SELECT outstanding_sets,reserved_bytes FROM wl_ingestion.quotas
                    WHERE tenant_id=:t AND portfolio_id=:p AND bucket='storage'""",
                                t=self.tenant, p=self.portfolio).one()
                self.assertEqual((1, 16777216), (int(quota[0]), int(quota[1])))
        # A failing cleanup leaves the reservation held; a later successful cleanup releases once.
        from kurafolio.ingestion.worker_sql import WorkerCallError
        try:
            self.install_fault_trigger('sets', remaining=1)
            with self.assertRaises(WorkerCallError) as caught:
                self.worker()._cleanup_once()
            self.assertEqual('import_invalid', caught.exception.code)
        finally:
            self.remove_fault_triggers(('sets',))
        with self.owner_db.engine.begin() as conn:
            cleanup, outstanding, reserved = execute(conn, """SELECT s.cleanup_state,q.outstanding_sets,q.reserved_bytes
                FROM wl_ingestion.sets s JOIN wl_ingestion.quotas q
                  ON (q.tenant_id,q.portfolio_id)=(s.tenant_id,s.portfolio_id)
                WHERE s.id=:id AND q.bucket='storage'""", id=set_result['id']).one()
            self.assertNotEqual('complete', cleanup)
            self.assertEqual((1, 16777216), (int(outstanding), int(reserved)))
            lease_expiry = execute(conn, """SELECT max(expires_at) FROM wl_ingestion.leases
                WHERE set_id=:id AND work_kind='cleanup'""", id=set_result['id']).scalar_one()
        with self.clock_at(lease_expiry + timedelta(seconds=1)):
            self.worker()._cleanup_once()
        with self.owner_db.engine.begin() as conn:
            cleanup, outstanding, reserved = execute(conn, """SELECT s.cleanup_state,q.outstanding_sets,q.reserved_bytes
                FROM wl_ingestion.sets s JOIN wl_ingestion.quotas q
                  ON (q.tenant_id,q.portfolio_id)=(s.tenant_id,s.portfolio_id)
                WHERE s.id=:id AND q.bucket='storage'""", id=set_result['id']).one()
            self.assertEqual(('complete', 0, 0), (cleanup, int(outstanding), int(reserved)))

    def test_a07_13_dependency_free_accepts_facts_only(self):
        """A07-13; AC-IMP-007G-01, AC-IMP-007G-06: acceptance does not call render or references."""
        import ast
        from unittest.mock import patch
        self.provision('parser2')
        # Assert ingestion acceptance modules import no FX, quote or render module
        # (so from-import references cannot bypass the call-site patches).
        forbidden = ('kurafolio.fx', 'kurafolio.prices', 'kurafolio.reporting', 'kurafolio.combined')
        for path in list((ROOT / 'src/kurafolio/ingestion').glob('*.py')) + [
                ROOT / 'src/kurafolio/persistence/ingestion_store.py']:
            tree = ast.parse(path.read_text(encoding='utf-8'))
            for node in ast.walk(tree):
                names = []
                if isinstance(node, ast.Import):
                    names = [alias.name for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or '']
                for name in names:
                    self.assertFalse(any(name == item or name.startswith(item + '.')
                                         for item in forbidden), (path.name, name))
        with patch('kurafolio.fx.resolve_rates', side_effect=AssertionError('FX called')), \
             patch('kurafolio.prices.resolve_btc_price', side_effect=AssertionError('quote called')), \
             patch('kurafolio.reporting.generate_reports', side_effect=AssertionError('renderer called')):
            set_result, review, plan, response = self.book(
                'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(1, self.counts()['receipts'])
        realm = self.client.get('/api/v2/sources').json()['realm']
        before = self.counts()
        before_rows = self.financial_rows()
        # Unsupported PULL_API capability is unavailable on this instance.
        pulled = self.client.put(
            '/api/v2/sources/synthetic.qa/capabilities/PULL_API', headers=self.headers,
            json=dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm,
                      enabled=True, installation_id=self.installation))
        self.assertEqual((409, 'source_capability_unavailable'),
                         (pulled.status_code, pulled.json()['error']['code']), pulled.text)
        self.assert_financial_prestate(before_rows, before)
        # Unknown source plugin is not available.
        missing = self.client.post('/api/v2/source-connections', headers=self.headers, json={
            'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
            'plugin_id': 'unknown.qa', 'capability': 'FILE_IMPORT',
            'installation_id': self.installation, 'display_label': 'Unknown',
            'parser_source_alias': None})
        self.assertEqual((404, 'not_found'),
                         (missing.status_code, missing.json()['error']['code']), missing.text)
        self.assert_financial_prestate(before_rows, before)
        # Unsupported format version is rejected before any set/accept effect.
        bad_format = self.client.post('/api/v2/import-sets', headers=self.headers, json={
            'operation_id': str(uuid.uuid4()), 'members': [
                dict(self.create_body['members'][0], format_version='unknown-format-v9')]})
        self.assertEqual((409, 'source_unavailable'),
                         (bad_format.status_code, bad_format.json()['error']['code']), bad_format.text)
        # Unsupported wrapper profile/installation variant is unavailable before any effect.
        bad_profile = self.client.post('/api/v2/import-sets', headers=self.headers, json={
            'operation_id': str(uuid.uuid4()), 'members': [
                dict(self.create_body['members'][0], installation_id='f' * 64)]})
        self.assertEqual((409, 'source_unavailable'),
                         (bad_profile.status_code, bad_profile.json()['error']['code']), bad_profile.text)
        self.assert_financial_prestate(before_rows, before)

for _name in dir(pg.IngestionAppendOnlyPostgresTests):
    if _name.startswith('test_'):
        setattr(Imp007gBase, _name, None)
if __name__ == '__main__':
    unittest.main()
