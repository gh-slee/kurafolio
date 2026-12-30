"""Explicit, atomic activation of the served ingestion schema."""
from datetime import datetime, timedelta
import hmac
import json

from sqlalchemy.exc import SQLAlchemyError

from ..ingestion.activation_inputs import RECEIPT_MAX_AGE_SECONDS
from ..ingestion.codec import sha256
from ..ingestion.contracts import IngestionError
from . import fx_migration, fx_schema, market_migration, market_schema, scale_migration, scale_schema, streams_migration, streams_schema
from .context import execute
from .errors import PersistenceError
from .ingestion_migration import _checked_roles
from .source_migration import _source_operator_lock

INVENTORIES = {market_schema.REVISION: market_migration.verify_inventory,
               scale_schema.REVISION: scale_migration.verify_inventory,
               streams_schema.REVISION: streams_migration.verify_inventory,
               fx_schema.REVISION: fx_migration.verify_inventory}
_BUCKETS = ('read', 'control', 'raw', 'storage')
_CATALOG_STATE = 'SELECT * FROM wl_ingestion.instance_state WHERE id=1'


def _catalog_values(row):
    return (bytes(row['wrapper_catalog_bytes']), row['wrapper_catalog_digest'],
            row['runtime_profile_digest'])


def activate_ingestion(database, *, runtime_role, gateway_role, worker_role, market_role, key_digest,
                       catalog_bytes, catalog_digest, runtime_digest, installation_ids,
                       worker_id, peer_identity, credential_epoch, readiness, fault=None):
    """Activate from validated inputs; a refusal leaves all three tables unchanged."""
    if database.schema_mode != 'ingestion':
        raise PersistenceError('invalid_config')
    served = database.revision
    if served not in INVENTORIES:
        raise PersistenceError('schema_unsupported')

    def checkpoint(name):
        if fault is not None:
            fault(name)

    desired = (catalog_bytes, catalog_digest, runtime_digest)
    profiles = len(json.loads(catalog_bytes))
    params = dict(catalog_bytes=catalog_bytes, digest=catalog_digest, runtime=runtime_digest)
    try:
        with database.engine.begin() as conn:
            _checked_roles(conn, (runtime_role, gateway_role, worker_role, market_role))
            execute(conn, 'SELECT pg_catalog.pg_advisory_xact_lock(1950174004)')
            if not execute(conn, "SELECT pg_catalog.to_regclass('wl_pg.alembic_version') IS NOT NULL").scalar_one():
                raise PersistenceError('schema_unsupported')
            if execute(conn, 'SELECT version_num FROM wl_pg.alembic_version').scalars().all() != [served]:
                raise PersistenceError('schema_unsupported')
            _source_operator_lock(conn)
            INVENTORIES[served](conn, runtime_role=runtime_role, gateway_role=gateway_role,
                                worker_role=worker_role, market_role=market_role, quarantined=False)
            state = execute(conn, """
                SELECT a.key_digest,st.ready,
                       a.bootstrap_closed AND u.id IS NOT NULL AS initialized
                FROM wl_identity.instance_auth_state a
                JOIN wl_pg.instance_state st ON st.id=a.id
                LEFT JOIN wl_identity.users u ON u.id=a.admin_user_id WHERE a.id=1
            """).mappings().one()
            if not state['ready'] or not state['initialized']:
                raise PersistenceError('restore_required')
            if not hmac.compare_digest(state['key_digest'], key_digest):
                raise PersistenceError('invalid_config')
            for installation in sorted(installation_ids):
                if execute(conn, 'SELECT id FROM wl_sources.installations WHERE id=:id',
                           id=installation).scalar_one_or_none() is None:
                    raise PersistenceError('invalid_config')
            checkpoint('after_inventory')

            row = execute(conn, _CATALOG_STATE + ' FOR UPDATE').mappings().one_or_none()
            changed = False
            if row is None:
                execute(conn, """
                    INSERT INTO wl_ingestion.instance_state
                    (id,wrapper_catalog_bytes,wrapper_catalog_digest,runtime_profile_digest,ready)
                    VALUES(1,:catalog_bytes,:digest,:runtime,false)
                """, **params)
                changed = True
            elif _catalog_values(row) != desired:
                if row['ready']:
                    raise PersistenceError('invalid_config')
                execute(conn, """
                    UPDATE wl_ingestion.instance_state SET wrapper_catalog_bytes=:catalog_bytes,
                        wrapper_catalog_digest=:digest,runtime_profile_digest=:runtime WHERE id=1
                """, **params)
                changed = True
            checkpoint('after_catalog')

            for bucket in _BUCKETS:
                inserted = execute(conn, """
                    INSERT INTO wl_ingestion.instance_budgets
                    (bucket,window_start,used_count,reserved_bytes,lease_count,outstanding_sets)
                    VALUES(:bucket,pg_catalog.clock_timestamp(),0,0,0,0)
                    ON CONFLICT (bucket) DO NOTHING
                """, bucket=bucket)
                changed |= inserted.rowcount == 1
            if set(execute(conn, 'SELECT bucket FROM wl_ingestion.instance_budgets').scalars()) != set(_BUCKETS):
                raise PersistenceError('migration_target_invalid')
            checkpoint('after_budgets')

            workers = execute(conn, 'SELECT * FROM wl_ingestion.workers ORDER BY id FOR UPDATE').mappings()
            selected = None
            for worker in workers:
                if str(worker['id']) == worker_id:
                    selected = worker
                elif worker['enabled']:
                    raise PersistenceError('invalid_config')
            if selected is None:
                # A disabled worker does not authorize a different worker on a ready instance.
                if row is not None and row['ready']:
                    raise PersistenceError('invalid_config')
                execute(conn, """
                    INSERT INTO wl_ingestion.workers (id,login_role,peer_identity,enabled,credential_epoch)
                    VALUES(:id,:role,:peer,true,:epoch)
                """, id=worker_id, role=worker_role, peer=peer_identity, epoch=credential_epoch)
                changed = True
            else:
                if (selected['login_role'], selected['peer_identity'], selected['credential_epoch']) != (
                        worker_role, peer_identity, credential_epoch):
                    raise PersistenceError('invalid_config')
                enabled = execute(conn, 'UPDATE wl_ingestion.workers SET enabled=true WHERE id=:id AND NOT enabled',
                                  id=worker_id)
                changed |= enabled.rowcount == 1
            checkpoint('after_worker')

            now = execute(conn, 'SELECT wl_identity._clock_timestamp_v1()').scalar_one()
            age = now - datetime.fromisoformat(readiness['checked_at']['token'])
            if not -timedelta(seconds=60) <= age <= timedelta(seconds=RECEIPT_MAX_AGE_SECONDS):
                raise IngestionError('native_readiness_failed')
            checkpoint('before_ready')

            ready = execute(conn, 'UPDATE wl_ingestion.instance_state SET ready=true WHERE id=1 AND NOT ready')
            changed |= ready.rowcount == 1
            row = execute(conn, _CATALOG_STATE).mappings().one()
            if not row['ready'] or _catalog_values(row) != desired or sha256(bytes(row['wrapper_catalog_bytes'])) != catalog_digest:
                raise PersistenceError('migration_target_invalid')
            checkpoint('before_commit')
    except SQLAlchemyError:
        raise PersistenceError('migration_target_invalid') from None
    return dict(ready=True, schema_revision=served, wrapper_catalog_digest=catalog_digest,
                runtime_profile_digest=runtime_digest, profiles=profiles,
                budget_buckets=len(_BUCKETS), worker_enabled=True, changed=changed)
