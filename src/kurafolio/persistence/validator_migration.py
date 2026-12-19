"""Explicit operator migration and inventory for revision 0008_bounded_validators."""
from . import closure_migration, ingestion_migration, preferences_schema
from . import preferences_migration as preferences
from . import validator_schema as schema

EXPECTED_STRUCTURE_SHA256_0008 = closure_migration.EXPECTED_STRUCTURE_SHA256_0007
EXPECTED_RESTORED_STRUCTURE_SHA256_0008 = closure_migration.EXPECTED_RESTORED_STRUCTURE_SHA256_0007


def grants(conn, runtime_role, gateway_role, worker_role):
    """Keep the predecessor grant matrix unchanged."""
    closure_migration.grants(conn, runtime_role, gateway_role, worker_role)


def _expected_replaced():
    import re

    from . import ingestion_schema

    pattern = (r"CREATE OR REPLACE FUNCTION wl_ingestion\.([a-z_0-9]+)\(([^)]*)\)\s+"
               r"([^;]*?) AS (\$[a-z_]*\$)(.*?)\4;")
    rendered = re.findall(pattern, schema.function_ddl(), re.S)
    if tuple(item[0] for item in rendered) != schema.REPLACED:
        raise ValueError("Bounded validator function provider changed")
    declarations = {item["name"]: item for item in ingestion_schema.inventory()["functions"]}
    own = {}
    for name, parameters, header, _, body in rendered:
        declaration = declarations[name]
        own[name] = (
            tuple(part.strip().split()[0] for part in parameters.split(",") if part.strip()),
            ", ".join(declaration["arguments"]), declaration["returns"], body,
            declaration["security_definer"], ("search_path=" + declaration["search_path"],),
            "sql" if "LANGUAGE sql" in header else "plpgsql", "STRICT" in header,
            "i" if "IMMUTABLE" in header else "s" if "STABLE" in header else "v",
            "s" if "PARALLEL SAFE" in header else "r" if "PARALLEL RESTRICTED" in header else "u",
        )
    return {**closure_migration._expected_replaced(), **own}


def _expected_extra():
    return {key: (*definition[:3], definition[3].replace(f"'{schema.PREDECESSOR}'", f"'{schema.REVISION}'"),
                  *definition[4:]) for key, definition in closure_migration._expected_extra().items()}


def _verify_installed(conn, owner, *, runtime_role, gateway_role, worker_role, quarantined):
    from .context import execute
    from .errors import PersistenceError
    from .migration import _identity_target_inventory
    from .source_migration import EXPECTED_STRUCTURE_SHA256, structure_digest

    namespaces = execute(conn, """
        SELECT nspname,pg_catalog.pg_get_userbyid(nspowner)
        FROM pg_catalog.pg_namespace
        WHERE nspname NOT LIKE 'pg_%' AND nspname NOT IN ('information_schema','public')
    """).all()
    if {tuple(row) for row in namespaces} != {
        (name, owner) for name in ("wl_pg", "wl_identity", "wl_sources", "wl_ingestion")
    }:
        raise PersistenceError("migration_target_invalid")
    _identity_target_inventory(
        conn, "0002_identity", extra_functions=preferences._EXTRA_FUNCTIONS,
        extra_tables=(preferences_schema.TABLE,),
        extra_hashes=(preferences_schema.EXPECTED_CONSTRAINTS_SHA256, preferences_schema.EXPECTED_COLUMNS_SHA256),
    )
    structure = EXPECTED_RESTORED_STRUCTURE_SHA256_0008 if quarantined else EXPECTED_STRUCTURE_SHA256_0008
    if (structure_digest(conn) != EXPECTED_STRUCTURE_SHA256
            or ingestion_migration._structure_digest(conn, runtime_role, restored=quarantined) != structure):
        raise PersistenceError("migration_target_invalid")
    functions = ingestion_migration.verify_functions(
        conn, revision=schema.REVISION, extra=_expected_extra(), replaced=_expected_replaced(),
    )
    if functions != schema.FUNCTIONS:
        raise PersistenceError("migration_target_invalid")
    ingestion_migration.verify_grants(
        conn, runtime_role, gateway_role, worker_role, quarantined=quarantined, owner=owner,
        extra_gateway=preferences._EXTRA_GATEWAY, extra_read=(("wl_ingestion", "account_closures"),),
    )
    return {"schema_revision": schema.REVISION, "functions": functions}


def verify_inventory(conn, *, runtime_role, gateway_role, worker_role, quarantined=False):
    """Verify the explicit bounded validator catalog as the operator."""
    from .context import execute
    from .errors import PersistenceError
    from .migration import _operator

    if execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all() != [schema.REVISION]:
        raise PersistenceError("schema_unsupported")
    return _verify_installed(conn, _operator(conn), runtime_role=runtime_role, gateway_role=gateway_role,
                             worker_role=worker_role, quarantined=quarantined)


def verify_runtime_inventory(conn, *, runtime_role, gateway_role, worker_role):
    """Verify the same catalog from the runtime login without mutating it."""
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


def migrate_bounded_validators(database, runtime_role, gateway_role, worker_role, key_digest, catalog, *, fault=None):
    """Install bounded validators only on a verified, initialized 0007 database."""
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
            owner, _ = ingestion_migration._checked_roles(conn, (runtime_role, gateway_role, worker_role))
            execute(conn, "SELECT pg_catalog.pg_advisory_xact_lock(1950174004)")
            config = Config()
            config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
            config.attributes.update(connection=conn, validators_operator_roles=(runtime_role, owner),
                                     validators_fault=fault)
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
                closure_migration.verify_inventory(conn, **roles)
                command.upgrade(config, schema.REVISION)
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
