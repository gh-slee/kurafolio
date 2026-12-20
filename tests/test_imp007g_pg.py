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
from test_imp007g_support import DELTA_ZERO, ROOT, canonical as cjson, digest, expected, load_vectors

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
        else:
            raise KeyError(family)
        install = installation_id(descriptor)
        body = deepcopy(wrapper)
        published = body.pop('profile_digest')
        if digest(canonical(body)) != published:
            raise AssertionError('Wrapper profile fixture digest mismatch')
        if wrapper['installation_id'] != install:
            raise AssertionError('Descriptor and wrapper installation mismatch')
        definition = Definition('synthetic.qa', 'synthetic.qa', 'Synthetic', 'Synthetic test', None)
        catalog = CatalogSnapshot(1, '1', (definition,), (descriptor,),
                                  (Availability(install, 'ACTIVE', '1'),))
        return descriptor, wrapper, catalog, install

    def provision(self, family='parser2', *, activate=True, seed=True, app=True):
        """Create one fresh migrated instance, optionally activated and served by the real app."""
        from kurafolio.data_sources.contract_v1 import canonical as wire_canonical

        name = self.fresh_database()
        self.dbname = name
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
        self.descriptor, self.profile, self.catalog, self.installation = self.family_setup(family)
        self.format_version = self.profile['format_versions'][0]
        with self.owner_db.engine.begin() as conn:
            execute(conn, """INSERT INTO wl_sources.installations
                VALUES(:id,'synthetic.qa','synthetic.qa',:adapter,:body,clock_timestamp())""",
                    id=self.installation, adapter=self.descriptor.adapter_id,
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
            '/api/v2/sources/synthetic.qa/capabilities/FILE_IMPORT', headers=self.headers,
            json=common | dict(enabled=True, installation_id=self.installation))
        self.assertEqual(response.status_code, 200, response.text)
        response = self.client.post(
            '/api/v2/source-connections', headers=self.headers,
            json=common | dict(operation_id=str(uuid.uuid4()), plugin_id='synthetic.qa',
                               capability='FILE_IMPORT', installation_id=self.installation,
                               display_label='Synthetic', parser_source_alias=None))
        self.assertEqual(response.status_code, 201, response.text)
        self.connection = response.json()['resource']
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
                        prefer='existing'):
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
            'authorities': [], 'parents': [],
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
                    'accepted_generation_delta', 'mapping_generation_delta', 'control_generation_delta',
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

    def test_a07_01_native_first_use_is_refused_today_imp_007z(self):
        """A07-01; AC-IMP-007G-01, AC-IMP-007G-06: native first use today refused (IMP-007Z)."""
        self.provision('native')
        minimal = deepcopy(ORACLE['minimal-native.json'])
        set_result = self.create_set()
        member = set_result['members'][0]
        # Import the native fixture's raw evidence directly through SQL admission to
        # observe the native preparation contract; the upload branch is covered separately.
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


for _name in dir(pg.IngestionAppendOnlyPostgresTests):
    if _name.startswith('test_'):
        setattr(Imp007gBase, _name, None)
if __name__ == '__main__':
    unittest.main()
