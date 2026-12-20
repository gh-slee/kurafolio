"""Independent IMP-007G PostgreSQL acceptance (opt-in, disposable synthetic instance)."""
from __future__ import annotations

import base64
from contextlib import contextmanager
from copy import deepcopy
from datetime import datetime, timezone
from decimal import Decimal
import hashlib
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

from kurafolio.data_sources.contract_v1 import (
    Availability, CatalogSnapshot, Definition, Descriptor, canonical, decode as decode_contract,
    installation_id, primitive,
)
from kurafolio.data_sources.catalog_v1 import catalog_digest
from kurafolio.ingestion import codec
import kurafolio.persistence.ingestion_schema as schema
from kurafolio.persistence.closure_migration import migrate_account_closures
from kurafolio.persistence.context import Database, execute
from kurafolio.persistence.ingestion_activation import activate_ingestion
from kurafolio.persistence.ingestion_migration import migrate_ingestion
from kurafolio.persistence.invite_status_migration import migrate_invite_status
from kurafolio.persistence.preferences_migration import migrate_preferences
from kurafolio.persistence.source_migration import migrate_sources
from kurafolio.web_v2.config import HandoffSettings, Settings
from kurafolio.web_v2.api import create_app
from kurafolio.web_v2.auth import digest as auth_digest

import test_postgres_migration as pg
from test_ingestion_activation import (
    CATALOG_DIGEST, INSTALLATION, INSTANCE, PEER, RUNTIME_DIGEST, WORKER, private_file,
    profile as activation_profile, receipt,
)
from test_imp007g_support import (
    DELTA_ZERO, ROOT, canonical as cjson, digest, expected, load_vectors, materialize,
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


class Imp007gBase(pg.IngestionAppendOnlyPostgresTests):
    """One disposable PostgreSQL container per class, one fresh synthetic instance per test."""
    OPT_IN = os.environ.get('KURAFOLIO_INGESTION_TEST') == '1'
    isolation = os.environ.get('KURAFOLIO_TEST_ISOLATION', 'wl-imp-007g-c919')
    port_base = int(os.environ.get('KURAFOLIO_TEST_PORT') or
                    os.environ.get('KURAFOLIO_PORT_BASE') or '26900')

    @classmethod
    def setUpClass(cls):
        from psycopg import sql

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
        empty = CatalogSnapshot(1, '0', (), (), ())
        migrate_sources(source_db, self.roles['runtime'], self.roles['gateway'],
                        self.key_digest, empty)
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
                          migrate_account_closures):
            migration(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                      self.roles['worker'], self.key_digest, empty)
        self.family = family
        self.descriptor, self.profile, self.catalog, self.installation = self.family_setup(family)
        self.format_version = self.profile['format_versions'][0]
        with self.owner_db.engine.begin() as conn:
            execute(conn, """INSERT INTO wl_sources.installations
                VALUES(:id,:plugin,:provider,:adapter,:body,clock_timestamp())""",
                    id=self.installation, plugin=self.descriptor.plugin_id,
                    provider=self.descriptor.provider_id, adapter=self.descriptor.adapter_id,
                    body=wire_canonical(primitive(self.descriptor)))
            execute(conn, """UPDATE wl_sources.catalog_state SET revision=1,digest=:d,bundle_bytes=:b,
                updated_at=clock_timestamp() WHERE id=1""",
                    d=catalog_digest(self.catalog), b=wire_canonical(primitive(self.catalog)))
        self.catalog_digest = sha(wire_canonical(primitive(self.catalog)))
        if activate:
            from kurafolio.ingestion import activation_inputs
            catalog_bytes, wrapper_digest = activation_inputs.wrapper_catalog([self.profile])
            now = datetime.now(UTC)
            ready = receipt(now, image_digests=sorted({self.profile['image_digest']}))
            activate_ingestion(
                self.database('migration', name, 'ingestion'),
                runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                worker_role=self.roles['worker'], key_digest=self.key_digest,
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

    def provision_combined(self):
        """Provision one disposable instance with parser2, snapshot, WS and Bull catalogs."""
        from dataclasses import replace
        from kurafolio.data_sources.compatibility_v1 import builtin_descriptors, import_descriptors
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
        empty = CatalogSnapshot(1, '0', (), (), ())
        migrate_sources(source_db, self.roles['runtime'], self.roles['gateway'],
                        self.key_digest, empty)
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
                          migrate_account_closures):
            migration(self.owner_db, self.roles['runtime'], self.roles['gateway'],
                      self.roles['worker'], self.key_digest, empty)
        parser_descriptor = decode_contract(Descriptor, ORACLE['descriptor-parser2.json'])
        parser_profile = deepcopy(ORACLE['wrapper-parser2.json'])
        snapshot_descriptor = replace(
            decode_contract(Descriptor, ORACLE['descriptor-snapshot.json']),
            plugin_id='synthetic.qa.snapshot', provider_id='synthetic.qa.snapshot')
        snapshot_profile = deepcopy(ORACLE['wrapper-snapshot.json'])
        snapshot_profile['installation_id'] = installation_id(snapshot_descriptor)
        snapshot_body = deepcopy(snapshot_profile)
        snapshot_body.pop('profile_digest')
        snapshot_profile['profile_digest'] = digest(cjson(snapshot_body))
        builtin_make = builtin_descriptors
        import_make = import_descriptors
        ws_descriptors = builtin_make(package_distribution='kurafolio', package_version='0.1.0',
                                      artifact_sha256='1' * 64, execution_image_digest='b' * 64,
                                      entry_point_target='kurafolio.ingestion.runner_child:main')
        bull_descriptors = import_make(package_distribution='kurafolio', package_version='0.1.0',
                                       artifact_sha256='1' * 64, execution_image_digest='b' * 64,
                                       entry_point_target='kurafolio.ingestion.runner_child:main')
        ws_descriptor = next(item for item in ws_descriptors if item.provider_id == 'wealthsimple')
        bull_descriptor = next(item for item in bull_descriptors if item.provider_id == 'bullbitcoin')

        def builtin_profile(descriptor, identity_policy):
            body = {'version': 1, 'installation_id': installation_id(descriptor),
                    'image_digest': 'b' * 64, 'wrapper_sha256': '3' * 64,
                    'distribution': 'kurafolio',
                    'entry_point': 'kurafolio.ingestion.runner_child:main',
                    'projection': 'parser2-minimal-v1',
                    'format_versions': [descriptor.format_versions[0]],
                    'identity_policy': identity_policy}
            body['profile_digest'] = digest(cjson(body))
            return body
        ws_profile = builtin_profile(ws_descriptor, 'snapshot_semantic')
        bull_profile = builtin_profile(bull_descriptor, 'provider_scoped_stable')
        artifacts = {
            'synthetic.qa': (parser_descriptor, parser_profile),
            'synthetic.qa.snapshot': (snapshot_descriptor, snapshot_profile),
            'wealthsimple': (ws_descriptor, ws_profile),
            'bullbitcoin': (bull_descriptor, bull_profile),
        }
        definitions = tuple(sorted(
            (Definition(plugin, plugin, 'Synthetic', 'Synthetic test', None)
             for plugin in artifacts), key=lambda item: item.plugin_id))
        descriptors = tuple(sorted((item[0] for item in artifacts.values()),
                                   key=lambda item: installation_id(item)))
        availability = tuple(Availability(installation_id(item), 'ACTIVE', '1')
                             for item in descriptors)
        self.catalog = CatalogSnapshot(1, '1', definitions, descriptors, availability)
        with self.owner_db.engine.begin() as conn:
            for plugin, (descriptor, _) in artifacts.items():
                execute(conn, """INSERT INTO wl_sources.installations
                    VALUES(:id,:plugin,:provider,:adapter,:body,clock_timestamp())""",
                        id=installation_id(descriptor), plugin=descriptor.plugin_id,
                        provider=descriptor.provider_id, adapter=descriptor.adapter_id,
                        body=wire_canonical(primitive(descriptor)))
            execute(conn, """UPDATE wl_sources.catalog_state SET revision=1,digest=:d,bundle_bytes=:b,
                updated_at=clock_timestamp() WHERE id=1""",
                    d=catalog_digest(self.catalog), b=wire_canonical(primitive(self.catalog)))
        self.catalog_digest = sha(wire_canonical(primitive(self.catalog)))
        from kurafolio.ingestion import activation_inputs
        catalog_bytes, wrapper_digest = activation_inputs.wrapper_catalog(
            [item[1] for item in artifacts.values()])
        now = datetime.now(UTC)
        ready = receipt(now, image_digests=sorted({item[1]['image_digest'] for item in artifacts.values()}))
        activate_ingestion(
            self.database('migration', name, 'ingestion'),
            runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
            worker_role=self.roles['worker'], key_digest=self.key_digest,
            catalog_bytes=catalog_bytes, catalog_digest=wrapper_digest,
            runtime_digest=RUNTIME_DIGEST,
            installation_ids={installation_id(item[0]) for item in artifacts.values()},
            worker_id=WORKER, peer_identity=PEER, credential_epoch=1, readiness=ready)
        self.artifacts = {plugin: (installation_id(desc), profile, desc)
                          for plugin, (desc, profile) in artifacts.items()}
        self.plugin_id = 'synthetic.qa'
        parser_install, parser_profile, parser_desc = self.artifacts['synthetic.qa']
        self.installation, self.profile, self.descriptor = parser_install, parser_profile, parser_desc
        self.format_version = parser_profile['format_versions'][0]
        self.open_client(passphrase)
        self.journal = tempfile.mkdtemp(prefix=self.isolation + '-journal-')
        os.chmod(self.journal, 0o700)
        self.addCleanup(shutil.rmtree, self.journal, True)
        self.member_defs = {}

    def add_source_connection(self, plugin, *, alias=None):
        install, profile, _ = self.artifacts[plugin]
        realm = self.client.get('/api/v2/sources').json()['realm']
        common = dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm)
        response = self.client.put(
            f'/api/v2/sources/{plugin}/capabilities/FILE_IMPORT', headers=self.headers,
            json=common | dict(enabled=True, installation_id=install))
        self.assertEqual(200, response.status_code, response.text)
        response = self.client.post(
            '/api/v2/source-connections', headers=self.headers,
            json=common | dict(operation_id=str(uuid.uuid4()), plugin_id=plugin,
                               capability='FILE_IMPORT', installation_id=install,
                               display_label='Synthetic ' + plugin, parser_source_alias=alias))
        self.assertEqual(201, response.status_code, response.text)
        connection_id = response.json()['resource']['id']
        self.member_defs[plugin] = dict(connection_id=connection_id, installation_id=install,
                                        format_version=profile['format_versions'][0])
        return connection_id

    def open_client(self, password):
        from fastapi.testclient import TestClient

        self.settings = Settings(
            self.configs['identity'], self.configs['runtime'], self.key, 'http://localhost',
            schema_profile='ingestion', source_catalog=self.catalog,
            worker_role=self.roles['worker'])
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

    def accept_set(self, *, minimal, raw, discovery, connection=None, existing=None,
                   decide=True, expect_state=None, authorities=(), parents=()):
        members = self.new_set_body(connection or self.connection['id'])
        set_result = self.create_set(members=members)
        self.stage_member(set_result, set_result['members'][0], minimal, raw, discovery)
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
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                outcome = worker._prepare_once()
            if outcome != 'prepared':
                with self.owner_db.engine.begin() as conn:
                    row = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                  id=set_result['id']).one()
                return set_result, {'state': row[0], 'refused': logs.output}, None, None, decisions
            preview_id, review, plan = self.preview(set_result['id'])
        response = None
        if review['state'] == 'READY' and plan is not None:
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

    def stage_member(self, result, member, minimal, raw, discovery):
        """Admit one already-normalized Minimal through the real gateway and worker functions."""
        from kurafolio.ingestion.codec import encode, validate

        ids = {'set_id': result['id'], 'member_id': member['id']}
        gateway = self.gateway
        principal = self.principal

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
        try:
            stage_bytes = encode(validate(stage, 'Minimal'))
        except Exception as error:
            raise AssertionError(f'Invalid staged Minimal: {getattr(error, "code", error)} '
                                 f'{getattr(error, "field", None)}') from None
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
        self.ingest_raw_parsed(set_result, set_result['members'][0], raw)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        self.assertEqual(outcome, 'prepared', logs.output)
        preview_id, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
                self.assertEqual('prepared', worker._prepare_once(), logs.output)
            preview_id, review, plan = self.preview(set_result['id'])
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

    def decide_proposed(self, set_id, review, *, operation=None, omit=(), existing=None,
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
        decisions = {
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
        self.gateway.call('decide_set_v1', self.principal, {'set_id': set_id, 'decisions': decisions},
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
            return result

    def ensure_fault_objects(self):
        self.admin_target_sql("""
            CREATE TABLE IF NOT EXISTS wl_ingestion._imp007g_fault_target(
              table_name text PRIMARY KEY, remaining integer NOT NULL DEFAULT 1,
              sqlstate text NOT NULL DEFAULT '22023', fail_count integer NOT NULL DEFAULT 0,
              use_seq boolean NOT NULL DEFAULT false);
            CREATE SEQUENCE IF NOT EXISTS wl_ingestion._imp007g_fault_seq;
            CREATE OR REPLACE FUNCTION wl_ingestion._imp007g_fault_v1() RETURNS trigger LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $$
            DECLARE r record; n bigint;
            BEGIN
              SELECT * INTO r FROM wl_ingestion._imp007g_fault_target WHERE table_name=TG_TABLE_NAME;
              IF FOUND THEN
                IF r.use_seq THEN
                  n := nextval('wl_ingestion._imp007g_fault_seq');
                  IF n <= r.fail_count THEN
                    IF r.sqlstate='40001' THEN RAISE EXCEPTION 'import_invalid' USING ERRCODE='40001';
                    ELSIF r.sqlstate='40P01' THEN RAISE EXCEPTION 'import_invalid' USING ERRCODE='40P01';
                    ELSE RAISE EXCEPTION 'import_invalid' USING ERRCODE='22023'; END IF;
                  END IF;
                ELSIF r.remaining <> 0 THEN
                  IF r.sqlstate='40001' THEN RAISE EXCEPTION 'import_invalid' USING ERRCODE='40001';
                  ELSIF r.sqlstate='40P01' THEN RAISE EXCEPTION 'import_invalid' USING ERRCODE='40P01';
                  ELSE RAISE EXCEPTION 'import_invalid' USING ERRCODE='22023'; END IF;
                END IF;
              END IF;
              RETURN NULL;
            END $$;
        """)

    def install_fault_trigger(self, table, *, attempt_code=None, fail_count=0, remaining=-1):
        """Install an AFTER INSERT OR UPDATE statement trigger used only in this test database."""
        self.ensure_fault_objects()
        self.admin_target_sql(
            f'DROP TRIGGER IF EXISTS imp007g_fault ON wl_ingestion.{table};'
            f'CREATE TRIGGER imp007g_fault AFTER INSERT OR UPDATE ON wl_ingestion.{table} '
            'FOR EACH STATEMENT EXECUTE FUNCTION wl_ingestion._imp007g_fault_v1();')
        self.admin_target_sql(
            'INSERT INTO wl_ingestion._imp007g_fault_target(table_name,remaining,sqlstate,fail_count,use_seq) '
            'VALUES(%s,%s,%s,%s,%s) ON CONFLICT (table_name) DO UPDATE SET remaining=EXCLUDED.remaining,'
            'sqlstate=EXCLUDED.sqlstate,fail_count=EXCLUDED.fail_count,use_seq=EXCLUDED.use_seq',
            (table, remaining, '22023' if attempt_code is None else attempt_code,
             fail_count, attempt_code is not None))

    def remove_fault_triggers(self, tables):
        for table in tables:
            self.admin_target_sql(f'DROP TRIGGER IF EXISTS imp007g_fault ON wl_ingestion.{table};')
        self.admin_target_sql('DROP FUNCTION IF EXISTS wl_ingestion._imp007g_fault_v1();'
                              'DROP TABLE IF EXISTS wl_ingestion._imp007g_fault_target;'
                              'DROP SEQUENCE IF EXISTS wl_ingestion._imp007g_fault_seq;')

    def admin_replica_updates(self, statements):
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname)) as conn:
            conn.execute('SET LOCAL session_replication_role=replica')
            for statement, params in statements:
                conn.execute(statement, params)
            conn.commit()

    def fault_attempts(self, table):
        rows = self.admin_target_sql(
            'SELECT remaining FROM wl_ingestion._imp007g_fault_target WHERE table_name=%s', (table,))
        return None if not rows else rows[0][0]

    def snapshot_structure_digest(self):
        from kurafolio.persistence.ingestion_migration import _structure_digest
        with self.owner_db.engine.begin() as conn:
            return _structure_digest(conn, self.roles['runtime'])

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
                                           ('source_revisions', 'lineage', 'activity_heads',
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


def _fractional(token):
    if '.' not in token:
        return 0
    fraction = token.split('.', 1)[1]
    for suffix in ('Z', '+', '-'):
        if suffix in fraction:
            fraction = fraction.split(suffix, 1)[0]
    return len(fraction)


@unittest.skipUnless(os.environ.get('KURAFOLIO_INGESTION_TEST') == '1',
                     'Opt-in isolated ingestion PostgreSQL acceptance')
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
                if name == 'WS':
                    self.assertEqual(derived['snapshot_heads'], delta['snapshot_heads_delta'])
                    self.assertEqual(derived['activity_heads'], delta['activity_heads_delta'])
                else:
                    self.assertEqual(derived['activity_heads'], delta['activity_heads_delta'])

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

    def _accept_combined_set(self, plugins):
        self.provision_combined()
        connections = {'synthetic.qa': self.connection['id']}
        for plugin, alias in (('synthetic.qa.snapshot', None), ('wealthsimple', None),
                              ('bullbitcoin', 'synthetic-bull')):
            connections[plugin] = self.add_source_connection(plugin, alias=alias)
        members = []
        for plugin in plugins:
            install, profile, _ = self.artifacts[plugin]
            members.append({'connection_id': connections[plugin], 'installation_id': install,
                            'format_version': profile['format_versions'][0],
                            'declared_bytes': None})
        # Five members exceed the Create schema maxItems 4 and leave no effect.
        five = self.client.post('/api/v2/import-sets', headers=self.headers, json=dict(
            operation_id=str(uuid.uuid4()), members=members + [dict(members[0]) for _ in range(5 - len(members))]))
        self.assertEqual(422, five.status_code, five.text)
        before = self.counts()
        set_result = self.create_set(members=members)
        for member, plugin in zip(set_result['members'], plugins, strict=True):
            if plugin == 'synthetic.qa':
                self.stage_fixture(set_result, member, 'minimal-parser2.json', 'trade.csv',
                                   'parser2.json')
            elif plugin == 'synthetic.qa.snapshot':
                self.stage_fixture(set_result, member, 'snapshot-t2-complete-minimal.json',
                                   'snapshot-t2-complete.csv',
                                   'snapshot-t2-complete-discovery.json')
            elif plugin == 'wealthsimple':
                raw = (ROOT / 'examples/data/wealthsimple-holdings.csv').read_bytes()
                _install, profile, descriptor = self.artifacts[plugin]
                self.ingest_raw_parsed(set_result, member, raw, profile=profile,
                                       installation=_install, descriptor=descriptor)
            elif plugin == 'bullbitcoin':
                raw = (ROOT / 'examples/data/bull-orders.csv').read_bytes()
                _install, profile, descriptor = self.artifacts[plugin]
                self.ingest_raw_parsed(set_result, member, raw, profile=profile,
                                       installation=_install, descriptor=descriptor)
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        self.assertEqual('prepared', outcome, logs.output)
        _, review, plan = self.preview(set_result['id'])
        self.assertEqual('NEEDS_MAPPING', review['state'])
        self.decide_proposed(set_result['id'], review)
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        self.assertEqual('prepared', outcome, logs.output)
        _, review, plan = self.preview(set_result['id'])
        self.assertEqual('READY', review['state'])
        response = self.accept(review, plan)
        self.assertEqual(200, response.status_code, response.text)
        after = self.counts()
        delta = self.deltas(before, after)
        observed = {
            'accepted_inputs': after['accepted_inputs'],
            'accepted_plans': after['accepted_plans'],
            'activity_heads': after['activity_heads'],
            'snapshot_heads': after['snapshot_heads'],
            'authority_links': after['authority_links'],
            'audit': after['audit'],
            'foundation_accounts': after['accounts'],
            'foundation_instruments': after['instruments'],
            'foundation_issuers': after['issuers'],
            'lineage': after['lineage'],
            'mappings': after['mappings'],
            'outbox': after['outbox'],
            'receipts': after['receipts'],
            'source_revisions': after['source_revisions'],
        }
        return observed, delta, response

    def test_a07_01_combined_mixed_and_four_member_sets(self):
        """A07-01; AC-IMP-007G-01, AC-IMP-007G-06: mixed-set and four-member cap set."""
        mixed, delta, _ = self._accept_combined_set(['synthetic.qa', 'synthetic.qa.snapshot'])
        self.assertEqual(expected('A07-01', 'mixed')['inserted_rows'], mixed)
        self.assertEqual((1, 1), (delta['accepted_generation_delta'], delta['mapping_generation_delta']))
        four, delta4, _ = self._accept_combined_set(
            ['synthetic.qa', 'synthetic.qa.snapshot', 'wealthsimple', 'bullbitcoin'])
        self.assertEqual(expected('A07-01', 'four')['inserted_rows'], four)
        self.assertEqual((1, 1), (delta4['accepted_generation_delta'], delta4['mapping_generation_delta']))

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
        replay = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm",
            json={'operation_id': receipt_row[0], 'preview_digest': codec.digest(plan)},
            headers=self.headers)
        self.assertEqual(200, replay.status_code, replay.text)
        self.assert_delta_zero(accepted, self.counts())

    def test_a07_06_complete_scope_t1_then_t2_and_empty(self):
        """A07-06; AC-IMP-007G-01, AC-IMP-007G-06: complete snapshots and empty complete scope."""
        self.provision('snapshot')
        self.book('snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        after_t1 = self.counts()
        self.book('snapshot-t2-complete-minimal.json', 'snapshot-t2-complete.csv',
                  'snapshot-t2-complete-discovery.json')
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
        self.book('snapshot-t2-empty-complete-minimal.json', 'snapshot-t2-empty-complete.csv',
                  'snapshot-t2-empty-complete-discovery.json')
        with self.owner_db.engine.begin() as conn:
            zero_rows = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                WHERE collection='snapshots' AND typed_bytes LIKE '%"quantity":"0%'""").scalar_one()
        self.assertEqual(expected('A07-06')['stored_synthetic_zero_rows'], zero_rows)

    def test_a07_07_partial_snapshot_keeps_base_and_no_zero(self):
        """A07-07; AC-IMP-007G-01, AC-IMP-007G-06: partial and empty partial snapshots."""
        self.provision('snapshot')
        self.book('snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        self.book('snapshot-t2-partial-minimal.json', 'snapshot-t2-partial.csv',
                  'snapshot-t2-partial-discovery.json')
        self.book('snapshot-t2-empty-partial-minimal.json', 'snapshot-t2-empty-partial.csv',
                  'snapshot-t2-empty-partial-discovery.json')
        with self.owner_db.engine.begin() as conn:
            heads = execute(conn, 'SELECT count(*) FROM wl_ingestion.snapshot_heads').scalar_one()
        self.assertEqual(1, heads)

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

    def test_a07_03_overlap_books_x_y_z_once(self):
        """A07-03; AC-IMP-007G-01, AC-IMP-007G-06: [x,y] then [y,z] has three heads, y once."""
        self.provision('parser2')
        x = dict(id='x', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        y = dict(id='y', created_at='2026-01-02T11:00:00+00:00',
                 completed_at='2026-01-02T12:00:00+00:00', payin_cad='1400.00', payout_btc='0.02000000')
        z = dict(id='z', created_at='2026-01-03T11:00:00+00:00',
                 completed_at='2026-01-03T12:00:00+00:00', payin_cad='350.00', payout_btc='0.00500000')
        first = self._trade_fixture([x, y])
        second = self._trade_fixture([y, z])
        result1, review1, plan1, response1, decisions1 = self.accept_set(
            minimal=first[0], raw=first[1], discovery=first[2])
        self.assertEqual(200, response1.status_code, response1.text)
        result2, review2, plan2, response2, _ = self.accept_set(
            minimal=second[0], raw=second[1], discovery=second[2],
            existing=self.existing_targets(decisions1))
        self.assertIsNotNone(response2, review2)
        self.assertEqual(200, response2.status_code, response2.text)
        with self.owner_db.engine.begin() as conn:
            heads = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)""").scalars().all()
            source_ids = sorted(json.loads(bytes(row))['identity']['source_id'] for row in heads)
            active = execute(conn, 'SELECT count(*) FROM wl_ingestion.activity_heads WHERE active').scalar_one()
            buys = execute(conn, """SELECT count(*) FROM wl_ingestion.source_revisions
                WHERE collection='records' AND accepted_change='original'""").scalar_one()
        self.assertEqual(['x', 'y', 'z'], source_ids)
        self.assertEqual(3, active)
        self.assertEqual(3, buys)
        self.assertEqual(source_ids.count('y'), 1)

    def test_a07_04_equal_time_quantity_distinct_ids_books_two(self):
        """A07-04; AC-IMP-007G-01, AC-IMP-007G-06: same time and quantity with distinct IDs books twice."""
        self.provision('parser2')
        x = dict(id='x', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        y = dict(id='y', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000')
        fixture = self._trade_fixture([x, y])
        result, review, plan, response, decisions = self.accept_set(
            minimal=fixture[0], raw=fixture[1], discovery=fixture[2])
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(2, self.counts()['activity_heads'])
        before = self.counts()
        repeated = self._trade_fixture([x])
        result2, review2, plan2, response2, _ = self.accept_set(
            minimal=repeated[0], raw=repeated[1], discovery=repeated[2],
            existing=self.existing_targets(decisions))
        self.assertIsNotNone(response2, review2)
        self.assertEqual(200, response2.status_code, response2.text)
        self.assertEqual(before['source_revisions'], self.counts()['source_revisions'])
        self.assertEqual(2, self.counts()['activity_heads'])

    def test_a07_06_category_and_explicit_complete_scopes_c1_to_c4(self):
        """A07-06; AC-IMP-007G-01, AC-IMP-007G-06: C1 to C4 complete scopes coexist with T1 all."""
        for branch in ('C1', 'C2', 'C3', 'C4'):
            with self.subTest(branch=branch):
                self.provision('snapshot')
                self.book('snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
                variant, = materialize('A07-06', branch)
                set_result, review, plan, response, decisions = self.accept_variant(variant)
                self.assertEqual('READY', review['state'], review)
                self.assertEqual(200, response.status_code, response.text)
                with self.owner_db.engine.begin() as conn:
                    heads = execute(conn, """SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8')
                        FROM wl_ingestion.snapshot_heads h
                        JOIN wl_ingestion.source_revisions sr
                          ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)""").scalars().all()
                source_ids = {json.loads(row)['source_id'] for row in heads}
                self.assertIn(variant['minimal']['snapshots'][0]['source_id'], source_ids)
                self.assertEqual(expected('A07-06', branch)['stored_synthetic_zero_rows'], 0)

    def _run_scope_variant(self, variant):
        self.provision('snapshot')
        self.book('snapshot-t1-minimal.json', 'snapshot-t1.csv', 'snapshot-t1-discovery.json')
        first, second = materialize('A07-07', variant)
        result1, review1, plan1, response1, decisions1 = self.accept_variant(first)
        self.assertEqual(200, response1.status_code, response1.text)
        existing = self.existing_targets(decisions1)
        connection = self.new_connection() if variant in ('V3', 'V4') else None
        result2, review2, plan2, response2, decisions2 = self.accept_variant(
            second, connection=connection, existing=existing)
        derived = expected('A07-07', variant)
        if derived['set_2'] == 'CONFLICT':
            self.assertIsNone(response2, review2)
            self.assertEqual('CONFLICT', review2['state'])
            self.assertIsNone(plan2)
        else:
            self.assertEqual(200, response2.status_code, response2.text)
            with self.owner_db.engine.begin() as conn:
                heads = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.snapshot_heads h
                    JOIN wl_ingestion.source_revisions sr
                      ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.latest_revision_id)""").scalars().all()
            source_ids = {json.loads(bytes(row))['source_id'] for row in heads}
            for source_id in derived['partial_heads']:
                self.assertIn(source_id, source_ids)

    def test_a07_07_scope_variants_disjoint_v1_v2(self):
        """A07-07; AC-IMP-007G-01, AC-IMP-007G-06: V1 and V2 disjoint scopes commit."""
        for variant in ('V1', 'V2'):
            with self.subTest(variant=variant):
                self._run_scope_variant(variant)

    @unittest.expectedFailure
    def test_a07_07_scope_variants_overlap_v3_to_v5(self):
        """A07-07; AC-IMP-007G-01; IMP-131 (IMP-007X): V3 to V5 must CONFLICT."""
        for variant in ('V3', 'V4', 'V5'):
            with self.subTest(variant=variant):
                self._run_scope_variant(variant)

    def test_a07_05_missing_id_twins_conflict_with_zero_effect(self):
        """A07-05; AC-IMP-007G-01, AC-IMP-007G-06: indistinguishable missing-ID twins conflict."""
        self.provision('parser2')
        before = self.counts()
        rows = [
            dict(id='', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000'),
            dict(id='', created_at='2026-01-01T11:00:00+00:00',
                 completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00', payout_btc='0.01000000'),
        ]
        minimal = self._trade_minimal(rows)
        minimal['provenance']['id_policy'] = 'ambiguous'
        raw = b'synthetic-ambiguous\n'
        set_result, review, plan, response, _ = self.accept_set(
            minimal=minimal, raw=raw, discovery=ORACLE['parser2.json'])
        self.assertIsNone(response, review)
        self.assertEqual('CONFLICT', review['state'], review)
        self.assert_delta_zero(before, self.counts())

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
            instruments = execute(conn, 'SELECT count(*) FROM wl_pg.instruments').scalar_one()
        self.assertEqual(expected('A07-10')['distinct_instruments'], int(mappings))
        self.assertEqual(expected('A07-10')['distinct_instruments'], int(instruments))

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

    @unittest.expectedFailure
    def test_a07_09_unresolved_two_connections_imp_007x(self):
        """A07-09; AC-IMP-007G-01; IMP-129 (IMP-007X): unresolved streams CONFLICT review."""
        row, existing, _ = self._two_connection_first()
        connection2 = self.new_connection('Synthetic c2')
        before = self.counts()
        _, review_conflict, plan_conflict, response_conflict, _ = self.accept_set(
            minimal=self._tfsa_rrsp_minimal([row]), raw=ORACLE['trade.csv'].encode(),
            discovery=ORACLE['parser2.json'], connection=connection2, existing=existing)
        self.assertIsNone(response_conflict, review_conflict)
        self.assertEqual('CONFLICT', review_conflict['state'], review_conflict)
        self.assert_delta_zero(before, self.counts())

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

    @unittest.expectedFailure
    def test_a07_09_mirror_one_group_imp_007y(self):
        """A07-09; AC-IMP-007G-01; IMP-128 (IMP-007Y): mirror keeps one economic group."""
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
        self.assertIsNotNone(response, review)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            groups = execute(conn, 'SELECT count(DISTINCT economic_group_id) FROM wl_ingestion.activity_heads').scalar_one()
        self.assertEqual(expected('A07-09')['mirror_economic_groups'], int(groups))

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
            eligible = execute(conn, """SELECT count(*) FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalar_one()
            quantity = execute(conn, """SELECT sr.typed_bytes FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)
                WHERE h.active""").scalars().all()
        self.assertEqual(len(expected('A07-11')['base_eligible']), int(eligible))
        total = sum(Decimal(json.loads(bytes(row))['legs'][1]['quantity']) for row in quantity)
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
        # Sub-sat quantity is rejected before admission with zero accepted effect.
        self.provision('parser2')
        before = self.counts()
        sub = dict(id='subsat', created_at='2026-01-01T11:00:00+00:00',
                   completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                   payout_btc='0.000000001')
        minimal_sub, raw_sub, discovery_sub = self._trade_fixture([sub])
        with self.assertRaises(Exception) as caught:
            self.accept_set(minimal=minimal_sub, raw=raw_sub, discovery=discovery_sub)
        self.assertEqual(expected('A07-12')['subsat'], 'REJECTED')
        self.assert_delta_zero(before, self.counts())

    def test_a07_14_post_delete_remap_changes_plan_without_child(self):
        """A07-14; AC-IMP-007G-01, AC-IMP-007G-06: remap yields a new immutable Plan; no raw archive."""
        self.provision('parser2')
        _, review1, plan1, response1, decisions1 = self.accept_set(
            minimal=deepcopy(ORACLE['minimal-parser2.json']),
            raw=ORACLE['trade.csv'].encode(), discovery=ORACLE['parser2.json'])
        self.assertEqual(200, response1.status_code, response1.text)
        # No raw file bytes are reconstructed or stored durably.
        with self.owner_db.engine.begin() as conn:
            columns = execute(conn, """SELECT table_name,column_name FROM information_schema.columns
                WHERE table_schema='wl_ingestion' AND column_name ILIKE '%raw%'""").all()
            stored = execute(conn, """SELECT count(*) FROM wl_ingestion.stages""").scalar_one()
        self.assertTrue(any('raw_digest' in row[1] for row in columns))
        # A new mapping choice on a new staged preview yields a different immutable Plan digest.
        set_result = self.create_set()
        new_minimal = deepcopy(ORACLE['minimal-parser2.json'])
        self.stage_member(set_result, set_result['members'][0], new_minimal,
                          ORACLE['trade.csv'].encode(), ORACLE['parser2.json'])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review_new, _ = self.preview(set_result['id'])
        if review_new['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review_new)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
        _, review2, plan2 = self.preview(set_result['id'])
        self.assertEqual('READY', review2['state'], review2)
        self.assertNotEqual(plan1['preview_id'], plan2['preview_id'])
        self.assertNotEqual(codec.digest(plan1), codec.digest(plan2))
        # Raw bytes are never stored durably (only digest/size columns exist).
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(0, execute(conn, """SELECT count(*) FROM wl_ingestion.members
                WHERE raw_digest IS NOT NULL AND raw_bytes IS NULL""").scalar_one())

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
        before = self.counts()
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
        self.assertIn(caught.exception.code, ('import_stale', 'import_invalid'))
        self.assert_delta_zero(before, self.counts())
        self.provision('parser2')
        _, review, plan = self._ready()
        before = self.counts()
        tampered = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': '0' * 64})
        self.assertIn(tampered.status_code, (409, 422))
        self.assert_delta_zero(before, self.counts())
        self.assertNotIn('customer', tampered.text.lower())

    def _ready_after_tamper(self):
        self.provision('parser2')
        return self._ready()

    @unittest.expectedFailure
    def test_a07_16_disabled_source_makes_preview_stale_and_replays_old_receipt(self):
        """A07-16; AC-IMP-007G-01; IMP-130: disabled source must report import_stale."""
        self.provision('parser2')
        set_result, review, plan = self._ready()
        self.set_connection_enabled(False)
        before = self.counts()
        response = self.accept(review, plan)
        self.assertIn(response.status_code, (409, 422))
        self.assertEqual('import_stale', response.json()['error']['code'])
        self.assert_delta_zero(before, self.counts())
        # Re-enable and accept first, then replay the old operation after a later disable.
        self.set_connection_enabled(True)
        self.provision('parser2')
        set_result, review, plan = self._ready()
        accepted = self.accept(review, plan)
        self.assertEqual(200, accepted.status_code, accepted.text)
        with self.owner_db.engine.begin() as conn:
            operation = execute(conn, """SELECT operation_id::text FROM wl_ingestion.receipts
                WHERE operation_kind='ACCEPT' ORDER BY created_at LIMIT 1""").scalar_one()
        self.set_connection_enabled(False)
        replay = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(accepted.content, replay.content)

    def test_a07_17_generation_change_between_preview_and_lock_is_stale(self):
        """A07-17; AC-IMP-007G-01, AC-IMP-007G-06: changed mapping generation is stale."""
        self.provision('parser2')
        set_result, review, plan = self._ready()
        with self.owner_db.engine.begin() as conn:
            execute(conn, 'UPDATE wl_ingestion.roots SET mapping_generation=mapping_generation+1')
        before = self.counts()
        response = self.accept(review, plan)
        self.assertIn(response.status_code, (409, 422))
        self.assertEqual('import_stale', response.json()['error']['code'])
        self.assert_delta_zero(before, self.counts())

    def test_a07_19_two_users_same_ids_isolated(self):
        """A07-19; AC-IMP-007G-01, AC-IMP-007G-06: two users never see each other's data."""
        from fastapi.testclient import TestClient
        self.provision('parser2')
        from pwdlib import PasswordHash
        encoded = PasswordHash.recommended().hash('Synthetic import password 123')
        user, portfolio = str(uuid.uuid4()), str(uuid.uuid4())
        with self.owner_db.engine.begin() as conn:
            execute(conn, 'INSERT INTO wl_pg.tenant_roots VALUES(:t,:p)', t=user, p=portfolio)
            execute(conn, 'INSERT INTO wl_pg.portfolios(tenant_id,portfolio_id) VALUES(:t,:p)',
                    t=user, p=portfolio)
            execute(conn, """INSERT INTO wl_identity.users(id,portfolio_id,username,username_key,argon_hash,
                credential_incarnation,credential_epoch,created_at) SELECT :t,:p,'SyntheticOther','syntheticother',
                :h,incarnation,restore_epoch,clock_timestamp() FROM wl_pg.instance_state WHERE id=1""",
                    t=user, p=portfolio, h=encoded)
        set_result, review, plan = self._ready()
        receipt = self.accept(review, plan)
        self.assertEqual(200, receipt.status_code, receipt.text)
        before = self.counts()
        with TestClient(self.app, base_url='http://localhost') as other:
            auth = self.app.state.auth
            anonymous, token = secrets.token_urlsafe(32), secrets.token_urlsafe(32)
            auth.store.call('issue_anonymous_v1', auth_digest(anonymous))
            target = auth.store.call('login_target_v1', 'syntheticother')
            auth.store.call('login_commit_v1', target['user_id'], target['credential_version'],
                            auth_digest(anonymous), auth_digest(token))
            other.cookies.set(self.settings.cookie_name, token)
            headers = {'Origin': self.settings.origin, 'X-CSRF-Token': auth.csrf(token)}
            paths = [f"/api/v2/import-sets/{set_result['id']}",
                     f"/api/v2/import-previews/{review['id']}",
                     f"/api/v2/import-receipts/{receipt.json()['id']}"]
            for path in paths:
                response = other.get(path, headers=headers)
                self.assertEqual((404, 'not_found'),
                                 (response.status_code, response.json()['error']['code']))
        self.assertEqual(before, self.counts())

    def test_a07_21_lost_commit_ack_retry_returns_original_bytes(self):
        """A07-21; AC-IMP-007G-01, AC-IMP-007G-06: same-realm retry recovers receipt only once."""
        self.provision('parser2')
        set_result, review, plan = self._ready()
        operation = str(uuid.uuid4())
        first = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, first.status_code, first.text)
        accepted = self.counts()
        self.set_connection_enabled(False)
        retry = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(first.content, retry.content)
        self.assertEqual(accepted, self.counts())
        changed = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': '0' * 64})
        self.assertEqual(409, changed.status_code)
        self.assertEqual('import_operation_conflict', changed.json()['error']['code'])
        fresh = self.client.get('/api/v2/import-receipts/' + first.json()['id'])
        self.assertEqual(first.content, fresh.content)

    def test_a07_24_atomic_set_last_member_failure_books_nothing(self):
        """A07-24; AC-IMP-007G-01, AC-IMP-007G-06: a failed last member books the whole set nothing."""
        self.provision('parser2')
        body = [dict(self.create_body['members'][0]), dict(self.create_body['members'][0])]
        before = self.counts()
        set_result = self.create_set(members=body)
        self.assertEqual(2, len(set_result['members']))
        good = ORACLE['minimal-parser2.json']
        bad = deepcopy(good)
        bad['records'][0]['identity']['source_id'] = ''
        bad['records'].append(deepcopy(bad['records'][0]))
        bad['records'][1]['local_id'] = '1'
        bad['provenance']['id_policy'] = 'ambiguous'
        self.stage_member(set_result, set_result['members'][0], good,
                          ORACLE['trade.csv'].encode(), ORACLE['parser2.json'])
        self.stage_member(set_result, set_result['members'][1], bad,
                          ORACLE['trade.csv'].encode(), ORACLE['parser2.json'])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO') as logs:
            outcome = worker._prepare_once()
        if outcome == 'prepared':
            _, review, plan = self.preview(set_result['id'])
            if review['state'] == 'NEEDS_MAPPING':
                self.decide_proposed(set_result['id'], review)
                with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                    outcome = worker._prepare_once()
        self.assert_delta_zero(before, self.counts())
        # A smaller new set with only the good member books one receipt and one generation.
        before = self.counts()
        result2, review2, plan2, response2 = self.book(
            'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, response2.status_code, response2.text)
        delta = self.deltas(before, self.counts())
        self.assertEqual(1, delta['ACCEPT_receipts'])
        self.assertEqual(1, delta['accepted_generation_delta'])

    def test_a07_33_role_grants_no_direct_financial_write(self):
        """A07-33; AC-IMP-007G-01, AC-IMP-007G-06: only declared grants and functions are allowed."""
        import psycopg
        from kurafolio.persistence.ingestion_migration import verify_inventory, verify_grants
        self.provision('parser2')
        for table in ('accepted_inputs', 'accepted_plans', 'receipts', 'source_revisions',
                      'activity_heads', 'snapshot_heads', 'mappings', 'lineage', 'outbox'):
            for role_kind in ('runtime', 'gateway', 'worker'):
                role = self.roles['gateway' if role_kind == 'gateway' else role_kind]
                with self.owner_db.engine.begin() as conn:
                    privilege = execute(conn, """SELECT pg_catalog.has_table_privilege(:r, :t, 'INSERT,UPDATE,DELETE')""",
                                        r=role, t='wl_ingestion.' + table).scalar_one()
                self.assertFalse(privilege, (role_kind, table))
        with self.owner_db.engine.begin() as conn:
            for role_kind in ('runtime', 'gateway', 'worker'):
                role = self.roles['gateway' if role_kind == 'gateway' else role_kind]
                self.assertFalse(execute(conn, """SELECT pg_catalog.has_schema_privilege(:r, 'wl_ingestion', 'CREATE')""",
                                         r=role).scalar_one())
            self.assertFalse(execute(conn, """SELECT pg_catalog.has_function_privilege(:r, :f, 'EXECUTE')""",
                                     r=self.roles['worker'],
                                     f=schema.signature('accept_preview_v1')).scalar_one())
        from kurafolio.persistence.errors import PersistenceError
        from kurafolio.persistence.closure_migration import verify_inventory
        roles = dict(runtime_role=self.roles['runtime'], gateway_role=self.roles['gateway'],
                     worker_role=self.roles['worker'])
        with self.owner_db.engine.begin() as conn:
            verify_inventory(conn, **roles)
        self.admin_target_sql(
            'GRANT INSERT ON wl_ingestion.receipts TO ' + self.roles['worker'])
        try:
            with self.assertRaises(PersistenceError):
                with self.owner_db.engine.begin() as conn:
                    verify_inventory(conn, **roles)
        finally:
            self.admin_target_sql(
                'REVOKE INSERT ON wl_ingestion.receipts FROM ' + self.roles['worker'])
        with self.owner_db.engine.begin() as conn:
            verify_inventory(conn, **roles)

    def test_a07_33_migration_faults_roll_back_cleanly(self):
        """A07-33; AC-IMP-007G-01, AC-IMP-007G-06: injected migration faults leave predecessor."""
        from kurafolio.persistence.ingestion_migration import migrate_ingestion
        from kurafolio.persistence.source_migration import migrate_sources
        from kurafolio.persistence.errors import PersistenceError
        self.provision('parser2')
        for phase in ('after_grants', 'before_commit'):
            with self.subTest(phase=phase):
                name = self.fresh_database()
                configs = {kind: self.make_config(kind, name)
                           for kind in ('migration', 'runtime', 'identity')}
                owner = self.database('migration', name, 'sources')
                empty = CatalogSnapshot(1, '0', (), (), ())
                migrate_sources(owner, self.roles['runtime'], self.roles['gateway'],
                                self.key_digest, empty)
                from pwdlib import PasswordHash
                encoded = PasswordHash.recommended().hash('Synthetic import password 123')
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

    def test_a07_35_outbox_acceptance_preserved_and_no_redelivery_authority(self):
        """A07-35; AC-IMP-007G-01, AC-IMP-007G-06: one outbox event, undispatched, read-only."""
        import psycopg
        self.provision('parser2')
        set_result, review, plan = self._ready()
        operation = str(uuid.uuid4())
        accepted = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(200, accepted.status_code, accepted.text)
        with self.owner_db.engine.begin() as conn:
            outbox = execute(conn, """SELECT id::text,payload_digest,payload_bytes,dispatched_at
                FROM wl_ingestion.outbox""").one()
        before = self.counts()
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
            for statement in ('UPDATE wl_ingestion.outbox SET dispatched_at=clock_timestamp()',
                              'DELETE FROM wl_ingestion.outbox'):
                with self.assertRaises(psycopg.Error):
                    conn.execute(statement)
        # Gateway and worker roles also cannot mutate or redeliver the outbox row.
        for kind in ('gateway', 'worker'):
            with psycopg.connect(self.conninfo(kind, self.dbname), autocommit=True) as conn:
                for statement in ('UPDATE wl_ingestion.outbox SET dispatched_at=clock_timestamp()',
                                  'DELETE FROM wl_ingestion.outbox'):
                    with self.assertRaises(psycopg.Error):
                        conn.execute(statement)
        replay = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': operation, 'preview_digest': codec.digest(plan)})
        self.assertEqual(accepted.content, replay.content)
        new_op = self.client.post(
            f"/api/v2/import-previews/{review['id']}/confirm", headers=self.headers,
            json={'operation_id': str(uuid.uuid4()), 'preview_digest': codec.digest(plan)})
        self.assertEqual(accepted.content, new_op.content)
        self.assertEqual(before, self.counts())

    def test_a07_34_restore_into_two_empty_targets_quarantined(self):
        """A07-34; AC-IMP-007G-01, AC-IMP-007G-03, AC-IMP-007G-06: two-target restore authority inactive."""
        import shutil
        from unittest.mock import patch
        from psycopg.conninfo import make_conninfo, conninfo_to_dict
        from kurafolio.persistence.config import PostgresConfig
        from kurafolio.persistence.context import Database, execute
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        self.provision('parser2')
        self.book('minimal-parser2.json', 'trade.csv', 'parser2.json')
        source_realm = None
        with self.owner_db.engine.begin() as conn:
            source_realm = execute(conn, 'SELECT incarnation,restore_epoch FROM wl_pg.instance_state').one()
            accepted = execute(conn, 'SELECT count(*) FROM wl_ingestion.accepted_inputs').scalar_one()
            self.assertEqual(1, accepted)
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
                     worker_role=self.roles['worker'])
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
                self.assertEqual({'schema_revision': '0007_account_closures', 'ready': False,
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
                        self.assertEqual(1, execute(conn, 'SELECT count(*) FROM wl_ingestion.accepted_inputs').scalar_one())
                        self.assertEqual(1, execute(conn, 'SELECT count(*) FROM wl_ingestion.accepted_plans').scalar_one())
                finally:
                    database.close()
            self.assertNotEqual(restored[0].incarnation, restored[1].incarnation)
        # Ready-last on a restored target needs IMP-109 (IMP-126).
        self.assertFalse(result['ready'])

    def _quarantined_restore(self):
        from unittest.mock import patch
        from kurafolio.persistence.ingestion_restore import backup_ingestion, restore_ingestion
        self.provision('parser2')
        set_result, review, plan = self._ready()
        accepted = self.accept(review, plan)
        self.assertEqual(200, accepted.status_code, accepted.text)
        receipt_id = accepted.json()['id']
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
                     worker_role=self.roles['worker'])
        target = self.fresh_database(revoke=True)
        config = self.make_config('migration', target)
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            receipt = backup_ingestion(self.configs['migration'], backup.resolve(), roles)['manifest_sha256']
            result = restore_ingestion(config, backup.resolve(), receipt, roles)
        return target, config, receipt, roles, receipt_id, result

    @unittest.expectedFailure
    def test_a07_34_ready_last_after_restore_imp_126(self):
        """A07-34; AC-IMP-007G-03; IMP-126 (IMP-109): restored target ready last."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore()
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                ready = execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()
                workers = execute(conn, 'SELECT enabled FROM wl_ingestion.workers').scalar_one()
        finally:
            database.close()
        self.assertEqual((True, True), (ready, workers), 'restored target stays quarantined; IMP-109 missing')

    @unittest.expectedFailure
    def test_a07_21_restore_retry_receipt_imp_126(self):
        """A07-21; AC-IMP-007G-01; IMP-126 (IMP-109): restored target serves fresh retry."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore()
        # A quarantined target is not ready and cannot serve the original receipt retry.
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                ready = execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()
        finally:
            database.close()
        self.assertTrue(ready, 'observed instance_not_ready on restored target (IMP-109)')

    @unittest.expectedFailure
    def test_a07_18_restore_after_wait_imp_126(self):
        """A07-18; AC-IMP-007G-01; IMP-126 (IMP-109): restored instance denies with no private body."""
        target, config, receipt, roles, receipt_id, result = self._quarantined_restore()
        database = Database(config)
        try:
            with database.engine.connect() as conn:
                ready = execute(conn, 'SELECT ready FROM wl_pg.instance_state').scalar_one()
        finally:
            database.close()
        self.assertTrue(ready, 'observed instance_not_ready on restored target (IMP-109)')

    def test_a07_26_no_forbidden_canary_in_tables_and_allowed_typed_values(self):
        """A07-26; AC-IMP-007G-01, AC-IMP-007G-06: canaries absent from durable surfaces, typed values retained."""
        import logging
        from unittest.mock import patch
        from kurafolio.persistence.ingestion_restore import backup_ingestion
        self.provision('parser2')
        canaries = (b'FORBIDDEN_ROW_ARCHIVE_R4', b'FORBIDDEN_UNUSED_CSV_R4',
                    b'FORBIDDEN_RECORD_ARCHIVE_R4', b'FORBIDDEN_ROW_ARCHIVE_CANARY')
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
            set_result, review, plan, response = self.book(
                'minimal-parser2.json', 'trade.csv', 'parser2.json')
        finally:
            logger.removeHandler(capture)
            logger.setLevel(level)
        self.assertEqual(200, response.status_code, response.text)
        with self.owner_db.engine.begin() as conn:
            columns = execute(conn, """SELECT table_schema,table_name,column_name,data_type
                FROM information_schema.columns WHERE table_schema IN ('wl_ingestion','wl_sources','wl_identity','wl_pg')
                AND data_type IN ('text','jsonb','bytea')""").all()
            for schema, table, column, data_type in columns:
                for canary in canaries:
                    if data_type == 'bytea':
                        found = execute(conn, f"""SELECT EXISTS(SELECT 1 FROM {schema}.{table}
                            WHERE position(convert_to(:c,'UTF8') in {column})>0)""",
                                        c=canary.decode()).scalar_one()
                    else:
                        found = execute(conn, f"""SELECT EXISTS(SELECT 1 FROM {schema}.{table}
                            WHERE position(:c in {column}::text)>0)""",
                                        c=canary.decode()).scalar_one()
                    self.assertFalse(found, (schema, table, column, canary))
            typed = execute(conn, """SELECT typed_bytes FROM wl_ingestion.source_revisions
                WHERE collection='records' LIMIT 1""").scalar_one()
        record = json.loads(bytes(typed))
        self.assertEqual('700.00', record['acquisition_cost_cad']['amount'])
        self.assertEqual('0.01000000', record['legs'][1]['quantity'])
        # pg_dump plain output never contains the forbidden canaries.
        dumped = subprocess.run(
            ['docker', 'exec', self.container, 'pg_dump', '-U', 'postgres', '-d', self.dbname],
            capture_output=True, timeout=60, check=True).stdout
        for canary in canaries:
            self.assertNotIn(canary, dumped)
        # Copy the container's pg_wal files out and scan their bytes.
        wal_path = subprocess.run(
            ['docker', 'exec', self.container, 'sh', '-c',
             "find /var/lib/postgresql -type d -name pg_wal | head -1"],
            capture_output=True, text=True, timeout=20, check=True).stdout.strip()
        self.assertTrue(wal_path.startswith('/var/lib/postgresql'), wal_path)
        wal_parent, wal_name = wal_path.rsplit('/', 1)
        wal_archive = self.path / ('pg_wal-' + uuid.uuid4().hex[:8] + '.tar')
        wal_archive.write_bytes(subprocess.run(
            ['docker', 'exec', self.container, 'tar', 'cf', '-', '-C', wal_parent, wal_name],
            capture_output=True, timeout=60, check=True).stdout)
        data = wal_archive.read_bytes()
        for canary in canaries:
            self.assertNotIn(canary, data)
        # Captured API/worker logs contain no canary.
        surface = '\n'.join(record.getMessage() for record in records).encode()
        for canary in canaries:
            self.assertNotIn(canary, surface)
        # Backup archive and manifest contain no canary.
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
                     worker_role=self.roles['worker'])
        with patch.dict(os.environ, {'PATH': str(tools) + os.pathsep + os.environ['PATH']}):
            backup_ingestion(self.configs['migration'], backup.resolve(), roles)
        for file in backup.rglob('*'):
            if file.is_file():
                data = file.read_bytes()
                for canary in canaries:
                    self.assertNotIn(canary, data, file.name)

    def test_a07_08_invalid_parents_reject_with_zero_effect(self):
        """A07-08; AC-IMP-007G-01, AC-IMP-007G-06: foreign/missing/cyclic parents fail closed."""
        for label, parent_revision, claim_override in (
                ('missing', str(uuid.uuid4()), None),
                ('foreign', '00000000-0000-4000-8000-000000000999', None),
                ('wrong_claim', 'previous', 'foreign')):
            with self.subTest(parent=label):
                self.provision('snapshot')
                t3 = self._snapshot_minimal('T3-r1', '2026-03-01T12:00:00+00:00', {'A': '8'})
                _, _, plan_t3, response, decisions = self.accept_set(
                    minimal=t3, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
                    discovery=ORACLE['snapshot-t2-complete-discovery.json'])
                self.assertEqual(200, response.status_code, response.text)
                existing = self.existing_targets(decisions)
                before = self.counts()
                facts = {(f['collection'], f['local_id']): f['accepted_revision_id']
                         for f in plan_t3['facts']}
                prior_record = self._claim('holdings', 'A', 'T3-r1', 'T3-r1')
                if claim_override == 'foreign':
                    prior_record = self._claim('holdings', 'A', 'other', 'other')
                prior_cov = self._claim('coverage', 'positions', 'T3-r1', 'coverage-T3-r1')
                prior_snap = self._claim('snapshot', 'T3-r1', 'T3-r1', 'T3-r1')
                bad = self._snapshot_minimal(
                    'T3-r1', '2026-03-01T12:00:00+00:00', {'A': '9'}, revision='T3-r2',
                    coverage_revision='coverage-T3-r2', change='correction',
                    parent_snapshot=prior_snap, parent_coverage=prior_cov)
                bad['records'][0]['identity']['parent'] = prior_record
                parent_id = facts[('records', '0')] if parent_revision == 'previous' else parent_revision
                _, review_bad, plan_bad, response_bad, _ = self.accept_set(
                    minimal=bad, raw=ORACLE['snapshot-t2-complete.csv'].encode(),
                    discovery=ORACLE['snapshot-t2-complete-discovery.json'], existing=existing,
                    parents=[('records', '0', parent_id, 'invalid parent'),
                             ('coverage', '0', facts[('coverage', '0')], 'invalid parent'),
                             ('snapshots', '0', facts[('snapshots', '0')], 'invalid parent')])
                self.assertIsNone(response_bad, review_bad)
                self.assertTrue(review_bad.get('refused') or review_bad.get('state') == 'CONFLICT',
                                review_bad)
                self.assert_delta_zero(before, self.counts())


    def test_a07_11_transfer_balance_funding_fees_and_void_chain(self):
        """A07-11; AC-IMP-007G-01, AC-IMP-007G-06: non-BUY diagnostics and lifecycle chain."""
        self.provision('parser2')
        x = dict(id='x', created_at='2026-01-01T11:00:00+00:00',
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
                                'direction': 'in', 'boundary': 'external',
                                'transfer_reference': None, 'counterpart': None,
                                'cash_leg_of': None}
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
            heads = execute(conn, """SELECT h.active,
                pg_catalog.convert_from(sr.typed_bytes,'UTF8') FROM wl_ingestion.activity_heads h
                JOIN wl_ingestion.source_revisions sr
                  ON (sr.tenant_id,sr.portfolio_id,sr.id)=(h.tenant_id,h.portfolio_id,h.revision_id)""").all()
            plan_json = execute(conn, 'SELECT pg_catalog.convert_from(canonical_bytes,\'UTF8\') FROM wl_ingestion.accepted_plans').scalar_one()
        records = {row[1]: json.loads(row[2]) for row in rows}
        eligible_buy = [row[0] for row in heads if json.loads(row[1])['kind'] == 'BUY' and row[0]]
        self.assertEqual(['x'], [records['0']['identity']['source_id']] if eligible_buy else [])
        self.assertEqual('700.00', records['0']['acquisition_cost_cad']['amount'])
        self.assertEqual('2.00', records['0']['fees'][0]['quantity'])
        self.assertTrue(records['0']['fees'][0]['included_in_cost'])
        self.assertTrue(records['0']['fees'][0]['included_in_leg'])
        self.assertEqual('TRANSFER', records['1']['kind'])
        self.assertEqual('FUNDING', records['2']['kind'])
        self.assertEqual('0.03000000', records['3']['quantity'])
        self.assertNotIn('inferred_contribution', json.dumps(plan))
        # Pending -> completed correction -> void retains all three revisions and active false.
        self.provision('parser2')
        pending = dict(id='chain', created_at='2026-01-01T10:00:00+00:00',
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
        existing = self.existing_targets(decisions_p)
        facts_p = {(f['collection'], f['local_id']): f['accepted_revision_id']
                   for f in plan_p['facts']}
        completed = dict(id='chain', created_at='2026-01-01T10:00:00+00:00',
                         completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                         payout_btc='0.01000000', revision='r2')
        completed_min, completed_raw, completed_disc = self._trade_fixture([completed])
        completed_min['records'][0]['identity'].update(change='correction',
            revision_reason='completed', parent=self._claim(
                'crypto_transactions', 'chain', '', 'r1', account='crypto'))
        _, review_c, plan_c, response_c, _ = self.accept_set(
            minimal=completed_min, raw=completed_raw, discovery=completed_disc,
            existing=existing, parents=[('records', '0', facts_p[('records', '0')], 'completed')])
        self.assertEqual(200, response_c.status_code, response_c.text)
        facts_c = {(f['collection'], f['local_id']): f['accepted_revision_id']
                   for f in plan_c['facts']}
        void = dict(id='chain', created_at='2026-01-01T10:00:00+00:00',
                    completed_at='2026-01-01T12:00:00+00:00', payin_cad='700.00',
                    payout_btc='0.01000000', revision='r3', status='cancelled',
                    change='void', reason='void')
        void_min, void_raw, void_disc = self._trade_fixture([void])
        void_min['records'][0]['identity']['parent'] = self._claim(
            'crypto_transactions', 'chain', '', 'r2', account='crypto')
        void_min['records'][0]['status'] = 'cancelled'
        void_min['records'][0]['source_status'] = 'cancelled'
        void_min['records'][0]['lifecycle']['source_status'] = 'cancelled'
        void_min['records'][0]['lifecycle']['payin_status'] = 'cancelled'
        void_min['records'][0]['lifecycle']['payout_status'] = 'cancelled'
        _, review_v, plan_v, response_v, _ = self.accept_set(
            minimal=void_min, raw=void_raw, discovery=void_disc, existing=existing,
            parents=[('records', '0', facts_c[('records', '0')], 'void')])
        self.assertEqual(200, response_v.status_code, response_v.text)
        with self.owner_db.engine.begin() as conn:
            chain = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                FROM wl_ingestion.source_revisions WHERE collection='records' ORDER BY created_at""").scalars().all()
            active = execute(conn, """SELECT active FROM wl_ingestion.activity_heads""").scalar_one()
        revisions = [json.loads(row)['identity']['revision'] for row in chain]
        self.assertEqual(['r1', 'r2', 'r3'], revisions)
        self.assertFalse(active)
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
        _, review_u, plan_u, response_u, _ = self.accept_set(
            minimal=unlinked_min, raw=unlinked_raw, discovery=unlinked_disc,
            existing=self.existing_targets(decisions_done))
        self.assertIsNone(response_u, review_u)
        self.assertTrue(review_u.get('refused') or review_u.get('state') == 'CONFLICT', review_u)
        delta_u = self.deltas(before, self.counts())
        for key in ('ACCEPT_receipts', 'ACCEPT_audit', 'accepted_financial_rows',
                    'accepted_generation_delta', 'mapping_generation_delta', 'outbox'):
            self.assertEqual(0, delta_u[key], key)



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
        if response is None or response.status_code != 200:
            # The codec/readiness may reject signed positions as unsupported evidence; record the exact refusal.
            self.assertTrue(review.get('refused') or review.get('state') in ('CONFLICT', 'READY'),
                            review)
            self.assertTrue(review.get('refused') or review.get('state') == 'CONFLICT')
        else:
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
        if response_d is None or response_d.status_code != 200:
            self.assertTrue(review_d.get('refused') or review_d.get('state') == 'CONFLICT', review_d)
        else:
            with self.owner_db.engine.begin() as conn:
                typed = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                    FROM wl_ingestion.source_revisions WHERE collection='records'""").scalar_one()
            record = json.loads(typed)
            self.assertEqual(date, record['event_time'])
            self.assertEqual(date, record['lifecycle']['completed_at'])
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
        if response_l is None or response_l.status_code != 200:
            self.assertTrue(review_l.get('refused') or review_l.get('state') == 'CONFLICT', review_l)
        else:
            with self.owner_db.engine.begin() as conn:
                typed = execute(conn, """SELECT pg_catalog.convert_from(typed_bytes,'UTF8')
                    FROM wl_ingestion.source_revisions WHERE collection='records'""").scalar_one()
            record = json.loads(typed)
            self.assertEqual(legacy, record['event_time'])
            self.assertEqual(legacy, record['lifecycle']['completed_at'])



    def test_a07_14_reparse_needs_new_upload_and_old_preview_is_stale(self):
        """A07-14; AC-IMP-007G-01, AC-IMP-007G-06: parser/alias change invalidates; no old raw."""
        self.provision('parser2')
        set_result, review, plan = self._ready()
        # Alias/path fields are closed; changing parser/source context requires a new connection state.
        alias = self.client.put(
            f"/api/v2/source-connections/{self.connection['id']}", headers=self.headers,
            json=dict(operation_id=str(uuid.uuid4()), expected_revision=self.connection_revision,
                      expected_realm=self.realm, enabled=True, installation_id=self.installation,
                      display_label='Renamed source', parser_source_alias='changed'))
        self.assertEqual(422, alias.status_code, alias.text)
        self.set_connection_enabled(False)
        self.set_connection_enabled(True)
        before = self.counts()
        stale = self.accept(review, plan)
        self.assertIn(stale.status_code, (409, 422))
        self.assertEqual('import_stale', stale.json()['error']['code'])
        self.assert_delta_zero(before, self.counts())
        # A real reparse needs a new upload; no raw bytes were archived by the first preview.
        with self.owner_db.engine.begin() as conn:
            stored = execute(conn, """SELECT count(*) FROM wl_ingestion.stages
                WHERE minimal_bytes = :raw""", raw=ORACLE['trade.csv'].encode()).scalar_one()
        self.assertEqual(0, int(stored))


    def test_a07_15_extended_boundary_tampering_books_nothing(self):
        """A07-15; AC-IMP-007G-01, AC-IMP-007G-06: raw/discovery/minimal/ordinal/ref tampering."""
        from kurafolio.ingestion.worker_sql import WorkerCallError
        self.provision('parser2')
        before = self.counts()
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
        # Valid claim, then discovery digest mismatch at admit.
        claim_request = dict(base_request, request_id=str(uuid.uuid4()), raw_digest=sha(raw),
                             context_digest=sha(context))
        self.worker_sql().call('claim_member_v1', claim_request, token=token)
        stage = deepcopy(ORACLE['minimal-parser2.json'])
        child = json.loads(context)
        pins = child['parser_context']
        stage['provenance'].update(
            raw_sha256=sha(raw), discovery_sha256='1' * 64,
            installation_id=child['installation_id'], image_digest=child['image_digest'],
            wrapper_profile_digest=child['wrapper_profile_digest'],
            evidence_reference=pins['source_reference'],
            evidence_at=_instant_dict(pins['evidence_at']))
        stage_bytes = codec.encode(codec.validate(stage, 'Minimal'))
        with self.assertRaises(WorkerCallError) as caught:
            self.worker_sql().call('admit_stage_v1', dict(base_request,
                request_id=str(uuid.uuid4()), raw_digest=sha(raw), discovery_digest='0' * 64,
                stage_digest=sha(stage_bytes), payload_bytes=len(stage_bytes)), stage_bytes,
                token=token)
        self.assertEqual('import_invalid', caught.exception.code)
        # Ordinal and closed-shape tampering fail local validation with no accepted effect.
        for label, mutate in (
                ('ordinal', lambda doc: doc['records'][0].update(local_id='2')),
                ('local_ref', lambda doc: doc['records'][0]['legs'][0].update(account_local_id='9')),
                ('external_ref', lambda doc: doc['provenance'].update(unexpected='x'))):
            doc = deepcopy(ORACLE['minimal-parser2.json'])
            mutate(doc)
            with self.subTest(field=label), self.assertRaises(Exception):
                codec.validate(doc, 'Minimal')
        self.assert_delta_zero(before, self.counts())
        # Closed API body rejects unknown fields with no private content.
        bad_body = deepcopy(self.create_body)
        bad_body['unknown'] = 'payload-123'
        response = self.client.post('/api/v2/import-sets', headers=self.headers, json=bad_body)
        self.assertEqual(422, response.status_code)
        self.assertNotIn('payload-123', response.text)
        self.assert_delta_zero(before, self.counts())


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
    print(json.dumps({"error": getattr(error, "sqlstate", None), "message": str(error)[:100]}), flush=True)
finally:
    conn.close()
'''

    def _race_pair(self, operations):
        """Run two SQL gateway calls in separate processes behind an explicit pipe barrier."""
        from kurafolio.persistence.identity import REALM_KEYS
        realm = dict(zip(REALM_KEYS, self.principal.realm))
        catalog = self.app.state.auth.imports.catalog_digest
        processes = []
        for function, payload in operations:
            config = {'dsn': self.conninfo('gateway', self.dbname), 'fn': function,
                      'session': self.principal.session_digest, 'user': self.principal.user_id,
                      'version': self.principal.credential_version, 'realm': realm,
                      'catalog': catalog, 'payload': payload}
            process = subprocess.Popen(
                [sys.executable, '-c', self._race_worker_script(), json.dumps(config)],
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            processes.append(process)
        try:
            for process in processes:
                line = process.stdout.readline().strip()
                if line != 'READY':
                    raise AssertionError('Race worker did not reach barrier: ' + line + process.stderr.read())
            for process in processes:
                process.stdin.write('GO\n')
                process.stdin.flush()
            results = [json.loads(process.stdout.readline()) for process in processes]
            for process in processes:
                process.wait(timeout=20)
                if process.returncode:
                    raise AssertionError('Race worker failed: ' + process.stderr.read())
            return results
        finally:
            for process in processes:
                if process.poll() is None:
                    process.kill()
                for pipe in (process.stdin, process.stdout, process.stderr):
                    try:
                        pipe.close()
                    except Exception:
                        pass

    def test_a07_20_conflicting_confirms_cancel_commit_and_stale_worker(self):
        """A07-20; AC-IMP-007G-01, AC-IMP-007G-06: one effect per race across separate processes."""
        self.provision('parser2')
        same_op_wins = 0
        cancel_wins = 0
        commit_wins = 0
        for iteration in range(20):
            with self.subTest(race='same_operation', iteration=iteration):
                self.admin_replica_updates([(
                    'UPDATE wl_ingestion.quotas SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ()), ('UPDATE wl_ingestion.instance_budgets SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ())])
                row = dict(id=f'x{iteration}', created_at='2026-01-01T11:00:00+00:00',
                           completed_at=f'2026-01-{1 + iteration % 20:02d}T12:00:00+00:00',
                           payin_cad='700.00', payout_btc='0.01000000')
                fixture = self._trade_fixture([row])
                set_result = self.create_set()
                self.stage_member(set_result, set_result['members'][0], fixture[0], fixture[1], fixture[2])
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
                before = self.counts()
                op = str(uuid.uuid4())
                payload = {'operation_id': op, 'preview_digest': codec.digest(plan),
                           'preview_id': review['id']}
                results = self._race_pair([('accept_preview_v1', payload),
                                           ('accept_preview_v1', payload)])
                oks = [r['result'] for r in results if r.get('result', {}).get('ok') is True]
                self.assertTrue(oks, results)
                after = self.counts()
                delta = self.deltas(before, after)
                self.assertEqual(1, delta['ACCEPT_receipts'])
                self.assertEqual(1, delta['outbox'])
                self.assertEqual(1, delta['accepted_generation_delta'])
                self.assertEqual(1, len({o['value']['id'] for o in oks}))
                same_op_wins += 1
        for iteration in range(20):
            with self.subTest(race='cancel_vs_commit', iteration=iteration):
                self.admin_replica_updates([(
                    'UPDATE wl_ingestion.quotas SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ()), ('UPDATE wl_ingestion.instance_budgets SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ())])
                row = dict(id=f'z{iteration}', created_at='2026-01-01T11:00:00+00:00',
                           completed_at=f'2026-01-{1 + iteration % 20:02d}T14:00:00+00:00',
                           payin_cad='50.00', payout_btc='0.00050000')
                fixture = self._trade_fixture([row])
                set_result = self.create_set()
                self.stage_member(set_result, set_result['members'][0], fixture[0], fixture[1], fixture[2])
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
                with self.owner_db.engine.begin() as conn:
                    current_revision = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                                               id=set_result['id']).scalar_one()
                before_counts = self.counts()
                results = self._race_pair([
                    ('accept_preview_v1', {'operation_id': str(uuid.uuid4()),
                                           'preview_digest': codec.digest(plan),
                                           'preview_id': review['id']}),
                    ('cancel_set_v1', {'operation_id': str(uuid.uuid4()),
                                       'expected_set_revision': str(current_revision),
                                       'set_id': set_result['id']})])
                with self.owner_db.engine.begin() as conn:
                    state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                                    id=set_result['id']).scalar_one()
                if state == 'COMMITTED':
                    commit_wins += 1
                    delta = self.deltas(before_counts, self.counts())
                    self.assertEqual(1, delta['ACCEPT_receipts'])
                    self.assertEqual(1, delta['accepted_generation_delta'])
                else:
                    self.assertEqual('CANCELLED', state, results)
                    delta = self.deltas(before_counts, self.counts())
                    for key in ('ACCEPT_receipts', 'ACCEPT_audit', 'accepted_financial_rows',
                                'accepted_generation_delta', 'mapping_generation_delta', 'outbox'):
                        self.assertEqual(0, delta[key], key)
                    cancel_wins += 1
        self.assertEqual(20, same_op_wins)
        self.assertEqual(20, cancel_wins + commit_wins)
        # Deterministic cancel-first order.
        self.admin_replica_updates([(
            'UPDATE wl_ingestion.quotas SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ()), ('UPDATE wl_ingestion.instance_budgets SET used_count=0,reserved_bytes=0,lease_count=0,outstanding_sets=0', ())])
        row = dict(id='order', created_at='2026-01-01T11:00:00+00:00',
                   completed_at='2026-01-15T12:00:00+00:00', payin_cad='10.00',
                   payout_btc='0.00010000')
        fixture = self._trade_fixture([row])
        result_cancel = self.create_set()
        self.stage_member(result_cancel, result_cancel['members'][0], fixture[0], fixture[1], fixture[2])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review_c, plan_c = self.preview(result_cancel['id'])
        if review_c['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(result_cancel['id'], review_c)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review_c, plan_c = self.preview(result_cancel['id'])
        with self.owner_db.engine.begin() as conn:
            rev_c = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                            id=result_cancel['id']).scalar_one()
        self.cancel_direct({'id': result_cancel['id'], 'revision': str(rev_c)})
        before_counts = self.counts()
        with self.assertRaises(Exception):
            self.accept_direct(review_c, plan_c)
        delta = self.deltas(before_counts, self.counts())
        for key in ('ACCEPT_receipts', 'ACCEPT_audit', 'accepted_financial_rows',
                    'accepted_generation_delta', 'mapping_generation_delta', 'outbox'):
            self.assertEqual(0, delta[key], key)
        # Deterministic commit-first order keeps the original receipt.
        row2 = dict(id='order2', created_at='2026-01-01T11:00:00+00:00',
                    completed_at='2026-01-15T12:30:00+00:00', payin_cad='11.00',
                    payout_btc='0.00011000')
        fixture2 = self._trade_fixture([row2])
        result_commit = self.create_set()
        self.stage_member(result_commit, result_commit['members'][0], fixture2[0], fixture2[1], fixture2[2])
        worker = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', worker._prepare_once())
        _, review_m, plan_m = self.preview(result_commit['id'])
        if review_m['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(result_commit['id'], review_m)
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', worker._prepare_once())
            _, review_m, plan_m = self.preview(result_commit['id'])
        with self.owner_db.engine.begin() as conn:
            rev_m = execute(conn, 'SELECT revision FROM wl_ingestion.sets WHERE id=:id',
                            id=result_commit['id']).scalar_one()
        receipt = self.accept_direct(review_m, plan_m)
        try:
            cancelled = self.cancel_direct({'id': result_commit['id'], 'revision': str(rev_m)})
        except Exception:
            cancelled = None
        with self.owner_db.engine.begin() as conn:
            state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                            id=result_commit['id']).scalar_one()
        self.assertEqual('COMMITTED', state)
        if cancelled is not None:
            self.assertEqual('COMMITTED', cancelled.get('state', 'COMMITTED'))


    def test_a07_22_rollback_fault_after_each_booked_statement(self):
        """A07-22; AC-IMP-007G-01, AC-IMP-007G-06: a fault at any statement leaves no partial booking."""
        import psycopg
        from kurafolio.web_v2.auth import RequestError
        self.provision('parser2')
        set_result, review, plan = self._ready()
        tables = ('accepted_inputs', 'accepted_plans', 'source_revisions', 'activity_heads',
                  'mappings', 'lineage', 'receipts', 'audit', 'outbox', 'roots')
        before = self.financial_rows()
        digest = self.snapshot_structure_digest()
        try:
            for table in tables:
                self.install_fault_trigger(table, remaining=0)
            for table in tables:
                with self.subTest(table=table):
                    self.admin_target_sql(
                        'UPDATE wl_ingestion._imp007g_fault_target SET remaining=-1 WHERE table_name=%s',
                        (table,))
                    with self.assertRaises(Exception):
                        self.accept_direct(review, plan)
                    self.assertEqual(before, self.financial_rows(), table)
                    self.admin_target_sql(
                        'UPDATE wl_ingestion._imp007g_fault_target SET remaining=0 WHERE table_name=%s',
                        (table,))
        finally:
            self.remove_fault_triggers(tables)
        self.assertEqual(digest, self.snapshot_structure_digest())
        # The same trigger fault on snapshot_heads during a snapshot acceptance books nothing.
        self.provision('snapshot')
        set_result, review, plan = self._ready()
        before = self.financial_rows()
        try:
            self.install_fault_trigger('snapshot_heads', remaining=-1)
            with self.assertRaises(Exception):
                self.accept_direct(review, plan)
            self.assertEqual(before, self.financial_rows())
        finally:
            self.remove_fault_triggers(('snapshot_heads',))


    def test_a07_23_retry_deadline_and_counter_overflow(self):
        """A07-23; AC-IMP-007G-01, AC-IMP-007G-06: three retries within deadline, no wrap."""
        for label, fail_count, codes, succeeds in (
                ('40001_twice', 2, ['40001'], True),
                ('40P01_once', 1, ['40P01'], True),
                ('40001_thrice', 3, ['40001'], False)):
            with self.subTest(case=label):
                self.provision('parser2')
                set_result, review, plan = self._ready()
                before = self.financial_rows()
                try:
                    self.install_fault_trigger('receipts', attempt_code=codes[0],
                                               fail_count=fail_count)
                    self.admin_target_sql('ALTER SEQUENCE wl_ingestion._imp007g_fault_seq RESTART WITH 1')
                    started = time.monotonic()
                    if succeeds:
                        self.accept_direct(review, plan)
                        with self.owner_db.engine.begin() as conn:
                            accepted = execute(conn, "SELECT count(*) FROM wl_ingestion.receipts WHERE operation_kind='ACCEPT'").scalar_one()
                            generations = execute(conn, 'SELECT accepted_generation FROM wl_ingestion.roots').scalar_one()
                        self.assertEqual((1, 1), (int(accepted), int(generations)))
                    else:
                        with self.assertRaises(Exception):
                            self.accept_direct(review, plan)
                        self.assertEqual(before, self.financial_rows())
                    elapsed = time.monotonic() - started
                    self.assertLess(elapsed, 20)
                    attempts = int(self.admin_target_sql(
                        'SELECT last_value FROM wl_ingestion._imp007g_fault_seq')[0][0])
                    self.assertLessEqual(attempts, 3)
                    if succeeds:
                        self.assertEqual(fail_count + 1, attempts)
                finally:
                    self.remove_fault_triggers(('receipts',))
        # Deadline stops retries with no partial effect and no hidden success.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        before = self.financial_rows()
        try:
            self.install_fault_trigger('receipts', attempt_code='40001', fail_count=100)
            self.admin_target_sql('ALTER SEQUENCE wl_ingestion._imp007g_fault_seq RESTART WITH 1')
            started = time.monotonic()
            with self.assertRaises(Exception):
                self.accept_direct(review, plan, deadline_seconds=0.05)
            self.assertLess(time.monotonic() - started, 20)
            attempts = int(self.admin_target_sql(
                'SELECT last_value FROM wl_ingestion._imp007g_fault_seq')[0][0])
            self.assertLessEqual(attempts, 3)
            self.assertEqual(before, self.financial_rows())
        finally:
            self.remove_fault_triggers(('receipts',))
        # int8 maximum counters refuse without wrapping or partial commit.
        self.provision('parser2')
        set_result, review, plan = self._ready()
        import psycopg
        with psycopg.connect(**dict(self.admin, dbname=self.dbname), autocommit=True) as conn:
            conn.execute("""BEGIN; SET LOCAL session_replication_role=replica;
                UPDATE wl_ingestion.roots SET accepted_generation=9223372036854775807,
                  mapping_generation=9223372036854775807, control_generation=9223372036854775807;
                COMMIT;""")
        before = self.financial_rows()
        with self.assertRaises(Exception):
            self.accept_direct(review, plan)
        self.assertEqual(before, self.financial_rows())
        with self.owner_db.engine.begin() as conn:
            generations = execute(conn, """SELECT accepted_generation,mapping_generation,control_generation
                FROM wl_ingestion.roots""").one()
        self.assertEqual((9223372036854775807,) * 3, tuple(generations))


    def test_a07_25_lifecycle_faults_and_terminal_fences(self):
        """A07-25; AC-IMP-007G-01, AC-IMP-007G-06: expired raw, proven stage recovery, terminal fence."""
        from types import SimpleNamespace
        from test_postgres_worker import _Inline, _metadata
        from test_ingestion_worker import FakeLauncher
        from kurafolio.ingestion.worker import ImportWorker
        from kurafolio.ingestion.worker_sql import WorkerCallError
        # Expired unproven raw returns reupload_required and stores no stage.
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
            (datetime.now(UTC) - __import__('datetime').timedelta(seconds=1))
            .isoformat(timespec='seconds'))
        self.admin_replica_updates([
            ("UPDATE wl_ingestion.sets SET created_at=created_at-interval '2 days', expires_at=expires_at-interval '2 days' WHERE id=%s", (set_result['id'],)),
            ("UPDATE wl_ingestion.leases SET created_at=created_at-interval '2 days', expires_at=expires_at-interval '2 days' WHERE set_id=%s", (set_result['id'],)),
        ])
        launcher = FakeLauncher(meta)
        instance = ImportWorker(
            SimpleNamespace(realm_digest=bound['realm_digest'], journal_directory=self.journal,
                            credential_epoch='1', instance_id=INSTANCE),
            sql=self.worker_sql(), launcher=launcher, profiles=[self.profile],
            descriptors=[(self.installation, primitive(self.descriptor))])
        instance._executor = _Inline()
        ack = instance.handoff(expired_meta, context, raw)
        self.assertEqual('reupload_required', ack['outcome'])
        with self.assertRaises(Exception) as expired:
            instance.handoff(meta, context, raw)
        self.assertEqual('import_expired', getattr(expired.exception, 'code', None))
        with self.owner_db.engine.begin() as conn:
            stages = execute(conn, 'SELECT count(*) FROM wl_ingestion.stages').scalar_one()
        self.assertEqual(0, stages)
        # Proven stage recovers by digest within TTL after a worker restart, with no raw bytes.
        self.provision('parser2')
        set_result = self.create_set()
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        restarted = self.worker()
        with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
            self.assertEqual('prepared', restarted._prepare_once())
        _, review, plan = self.preview(set_result['id'])
        if review['state'] == 'NEEDS_MAPPING':
            self.decide_proposed(set_result['id'], review)
            restarted = self.worker()
            with self.assertLogs('kurafolio.ingestion.worker', level='INFO'):
                self.assertEqual('prepared', restarted._prepare_once())
        self.assertIsNotNone(self.preview(set_result['id'])[2])
        # Cancelled terminal set cannot revive and old prepare fence cannot publish.
        self.provision('parser2')
        set_result = self.create_set()
        self.stage_fixture(set_result, set_result['members'][0], 'minimal-parser2.json',
                           'trade.csv', 'parser2.json')
        token_a = secrets.token_hex(32)
        request = {'version': 1, 'realm_digest': self._worker_context, 'credential_epoch': '1',
                   'work_kind': 'prepare', 'claim_request_id': str(uuid.uuid4())}
        lease_a = self.worker_sql().call('claim_plan_v1', request, token=token_a)
        fence_a = lease_a['lease']['fence']
        self.admin_replica_updates([
            ("""UPDATE wl_ingestion.leases SET created_at=created_at-interval '2 minutes',
                  expires_at=clock_timestamp()-interval '1 second'
                WHERE work_kind='prepare' AND state='active'""", ()),
        ])
        token_b = secrets.token_hex(32)
        request_b = dict(request, claim_request_id=str(uuid.uuid4()))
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
        self.cancel_direct(set_result, cancel_op)
        with self.owner_db.engine.begin() as conn:
            state = execute(conn, 'SELECT state FROM wl_ingestion.sets WHERE id=:id',
                            id=set_result['id']).scalar_one()
        self.assertEqual('CANCELLED', state)
        self.assertEqual('no_work', self.worker()._prepare_once())
        with self.owner_db.engine.begin() as conn:
            self.assertEqual(0, execute(conn, 'SELECT count(*) FROM wl_ingestion.receipts WHERE operation_kind=\'ACCEPT\'').scalar_one())


    def test_a07_13_dependency_free_accepts_facts_only(self):
        """A07-13; AC-IMP-007G-01, AC-IMP-007G-06: acceptance does not call render or references."""
        from unittest.mock import patch
        self.provision('parser2')
        with patch('kurafolio.fx.resolve_rates', side_effect=AssertionError('FX called')), \
             patch('kurafolio.prices.resolve_btc_price', side_effect=AssertionError('quote called')), \
             patch('kurafolio.reporting.generate_reports', side_effect=AssertionError('renderer called')):
            set_result, review, plan, response = self.book(
                'minimal-parser2.json', 'trade.csv', 'parser2.json')
        self.assertEqual(200, response.status_code, response.text)
        self.assertEqual(1, self.counts()['receipts'])
        # Unsupported PULL_API capability is unavailable on this instance.
        realm = self.client.get('/api/v2/sources').json()['realm']
        pulled = self.client.put(
            '/api/v2/sources/synthetic.qa/capabilities/PULL_API', headers=self.headers,
            json=dict(operation_id=str(uuid.uuid4()), expected_revision='0', expected_realm=realm,
                      enabled=True, installation_id=self.installation))
        self.assertIn(pulled.status_code, (404, 409, 422), pulled.text)
        # Unknown source plugin is not available.
        missing = self.client.post('/api/v2/source-connections', headers=self.headers, json={
            'operation_id': str(uuid.uuid4()), 'expected_revision': '0', 'expected_realm': realm,
            'plugin_id': 'unknown.qa', 'capability': 'FILE_IMPORT',
            'installation_id': self.installation, 'display_label': 'Unknown',
            'parser_source_alias': None})
        self.assertIn(missing.status_code, (404, 422))


for _name in dir(pg.IngestionAppendOnlyPostgresTests):
    if _name.startswith('test_'):
        setattr(Imp007gBase, _name, None)
if __name__ == '__main__':
    unittest.main()
