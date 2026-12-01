"""Explicit operator migration and inventory for revision 0005_invite_status."""
from . import ingestion_migration
from . import invite_status_schema as schema

_NEW_FUNCTION = (
    r"CREATE FUNCTION wl_identity\.([a-z_0-9]+)\(([^)]*)\)\s+([^;]*?) AS (\$[a-z_]*\$)(.*?)\4;"
)
_EXTRA_FUNCTIONS = (("wl_identity", "invite_status_v1", ("text",)),)


def grants(conn, runtime_role, gateway_role, worker_role):
    """Re-run the 0004 matrix, then let only the gateway read an invitation's state."""
    from .context import execute
    from .migration import _role

    ingestion_migration.grants(conn, runtime_role, gateway_role, worker_role)
    execute(conn, f"GRANT EXECUTE ON FUNCTION {schema.signature('invite_status_v1')} TO {_role(gateway_role)}")


def _expected_extra():
    """Describe invite_status_v1 from the rendered text, never from the live catalog."""
    import re

    found = re.findall(_NEW_FUNCTION, schema.invite_status_ddl(), re.S)
    if len(found) != 1 or found[0][0] != "invite_status_v1":
        raise ValueError("Invite status provider changed")
    name, parameters, header, _, body = found[0]
    names = tuple(part.strip().split()[0] for part in parameters.split(",") if part.strip())
    if "STRICT" in header or "IMMUTABLE" in header or "STABLE" in header or "PARALLEL" in header:
        raise ValueError("Invite status provider changed")
    expected = (names, ", ".join(schema.SIGNATURES[name]), "jsonb", body, True,
                ("search_path=pg_catalog,pg_temp",), "plpgsql", False, "v", "u")
    return {("wl_identity", name): expected}


def _verify_installed(conn, owner, *, runtime_role, gateway_role, worker_role, quarantined):
    from .context import execute
    from .errors import PersistenceError
    from .migration import _identity_target_inventory
    from .source_migration import EXPECTED_STRUCTURE_SHA256 as SOURCE_STRUCTURE_SHA256
    from .source_migration import structure_digest as source_structure_digest

    namespaces = execute(conn, """
        SELECT nspname,pg_catalog.pg_get_userbyid(nspowner)
        FROM pg_catalog.pg_namespace
        WHERE nspname NOT LIKE 'pg_%' AND nspname NOT IN ('information_schema','public')
    """).all()
    if {tuple(row) for row in namespaces} != {
        (name, owner) for name in ("wl_pg", "wl_identity", "wl_sources", "wl_ingestion")
    }:
        raise PersistenceError("migration_target_invalid")
    _identity_target_inventory(conn, "0002_identity", extra_functions=_EXTRA_FUNCTIONS)
    # 0005 adds no relation, column, constraint, index, policy, type or trigger.
    if (source_structure_digest(conn) != SOURCE_STRUCTURE_SHA256
            or ingestion_migration._structure_digest(conn, runtime_role, restored=quarantined) != (
                ingestion_migration.EXPECTED_RESTORED_STRUCTURE_SHA256 if quarantined
                else ingestion_migration.EXPECTED_STRUCTURE_SHA256)):
        raise PersistenceError("migration_target_invalid")
    functions = ingestion_migration.verify_functions(conn, revision=schema.REVISION, extra=_expected_extra())
    if functions != schema.FUNCTIONS:
        raise PersistenceError("migration_target_invalid")
    ingestion_migration.verify_grants(conn, runtime_role, gateway_role, worker_role, quarantined=quarantined,
                                      owner=owner, extra_gateway=(("wl_identity", "invite_status_v1"),))
    return {"schema_revision": schema.REVISION, "functions": functions}


def verify_inventory(conn, *, runtime_role, gateway_role, worker_role, quarantined=False):
    """Operator check of the explicit 0005 catalog; needs database CREATE."""
    from .context import execute
    from .errors import PersistenceError
    from .migration import _operator

    if execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all() != [schema.REVISION]:
        raise PersistenceError("schema_unsupported")
    owner = _operator(conn)
    return _verify_installed(conn, owner, runtime_role=runtime_role, gateway_role=gateway_role,
                             worker_role=worker_role, quarantined=quarantined)


def verify_runtime_inventory(conn, *, runtime_role, gateway_role, worker_role):
    """Read-only inventory for the runtime login; operators use verify_inventory."""
    from sqlalchemy.exc import SQLAlchemyError

    from .context import execute
    from .errors import PersistenceError

    try:
        owner = ingestion_migration._runtime_owner(conn, runtime_role=runtime_role, gateway_role=gateway_role,
                                                   worker_role=worker_role)
        if execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all() != [schema.REVISION]:
            raise PersistenceError("schema_unsupported")
        return _verify_installed(conn, owner, runtime_role=runtime_role, gateway_role=gateway_role,
                                 worker_role=worker_role, quarantined=False)
    except SQLAlchemyError:
        raise PersistenceError("migration_target_invalid") from None


def migrate_invite_status(database, runtime_role, gateway_role, worker_role, key_digest, catalog,
                          *, fault=None):
    """Install 0005 only on a verified and initialized 0004 database."""
    import re
    from pathlib import Path

    from alembic import command
    from alembic.config import Config
    from sqlalchemy.exc import SQLAlchemyError

    from .context import execute
    from .errors import PersistenceError
    from .source_migration import _source_operator_lock
    from ..data_sources.catalog_v1 import catalog_digest, validate_catalog

    if type(key_digest) is not str or not re.fullmatch(r"[0-9a-f]{64}", key_digest):
        raise PersistenceError("invalid_config")
    validate_catalog(catalog)
    try:
        with database.engine.begin() as conn:
            ingestion_migration._checked_roles(conn, (runtime_role, gateway_role, worker_role))
            execute(conn, "SELECT pg_catalog.pg_advisory_xact_lock(1950174004)")
            configuration = Config()
            configuration.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
            configuration.attributes.update(connection=conn, invite_status_operator=True,
                                            invite_status_fault=fault)
            if not execute(conn, "SELECT pg_catalog.to_regclass('wl_pg.alembic_version') IS NOT NULL").scalar_one():
                raise PersistenceError("schema_unsupported")
            revisions = execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all()
            if revisions not in ([schema.PREDECESSOR], [schema.REVISION]):
                raise PersistenceError("schema_unsupported")
            _source_operator_lock(conn)
            state = execute(conn, """
                SELECT a.key_digest,st.ready,
                       a.bootstrap_closed AND u.id IS NOT NULL AS initialized
                FROM wl_identity.instance_auth_state a
                JOIN wl_pg.instance_state st ON st.id=a.id
                LEFT JOIN wl_identity.users u ON u.id=a.admin_user_id WHERE a.id=1
            """).mappings().one()
            if not state["ready"] or not state["initialized"]:
                raise PersistenceError("restore_required")
            if state["key_digest"] != key_digest:
                raise PersistenceError("invalid_config")
            if execute(conn, "SELECT digest FROM wl_sources.catalog_state WHERE id=1").scalar_one() != catalog_digest(catalog):
                raise PersistenceError("migration_target_invalid")
            roles = dict(runtime_role=runtime_role, gateway_role=gateway_role, worker_role=worker_role)
            if revisions == [schema.PREDECESSOR]:
                ingestion_migration.verify_inventory(conn, **roles)
                command.upgrade(configuration, schema.REVISION)
                grants(conn, runtime_role, gateway_role, worker_role)
                if fault is not None:
                    fault("after_grants")
            result = verify_inventory(conn, **roles)
            result["ready"] = execute(conn, "SELECT ready FROM wl_ingestion.instance_state WHERE id=1").scalar() is True
            if fault is not None:
                fault("before_commit")
        return result
    except SQLAlchemyError:
        raise PersistenceError("migration_target_invalid") from None
