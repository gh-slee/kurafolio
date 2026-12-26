"""Explicit operator migration and inventory for revision 0010_import_scale."""
import re

from . import ingestion_migration
from . import market_migration
from . import preferences_migration
from . import preferences_schema
from . import scale_schema as schema

EXPECTED_STRUCTURE_SHA256_0010 = "cb5ee082b6e64a0e7dbe7de123f08cce4acb0651b89a754d7c2991f69a398d13"
EXPECTED_RESTORED_STRUCTURE_SHA256_0010 = "7202ea0a96a2055914742e1b07dcceb7d71959ff6c33e6b42e0dc4e96a94eea9"
EXPECTED_MARKET_STRUCTURE_SHA256 = market_migration.EXPECTED_MARKET_STRUCTURE_SHA256
EXPECTED_RESTORED_MARKET_STRUCTURE_SHA256 = market_migration.EXPECTED_RESTORED_MARKET_STRUCTURE_SHA256

_FUNCTION = re.compile(
    r"CREATE FUNCTION wl_market\.([a-z_0-9]+)\(([^)]*)\)\s+RETURNS ([a-z_0-9. ]+?) "
    r"LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS (\$[a-z_]*\$)(.*?)\4;",
    re.S,
)
_TYPES = {"pg_catalog.uuid": "uuid", "pg_catalog.int4": "integer",
          "pg_catalog.int8": "bigint", "pg_catalog.jsonb": "jsonb",
          "pg_catalog.bytea": "bytea"}
_HELPER = re.compile(
    r"CREATE FUNCTION wl_market\.([a-z_0-9]+)\(([^)]*)\)\s+RETURNS ([a-z_0-9. ]+?) "
    r"LANGUAGE plpgsql STABLE SET search_path=pg_catalog,pg_temp AS (\$[a-z_]*\$)(.*?)\4;",
    re.S,
)


def market_structure_digest(conn, runtime_role, *, market_role=None, restored=False):
    """Fingerprint only the wl_market schema objects."""
    return market_migration.market_structure_digest(
        conn, runtime_role, market_role=market_role, restored=restored)


def grants(conn, runtime_role, gateway_role, worker_role, market_role):
    """Keep the 0009 grant matrix; the new lookup tables are owner-only."""
    market_migration.grants(conn, runtime_role, gateway_role, worker_role, market_role)


def _expected_extra():
    old, new = f"'{schema.PREDECESSOR}'", f"'{schema.REVISION}'"
    return {key: (*definition[:3], definition[3].replace(old, new), *definition[4:])
            for key, definition in market_migration._expected_extra().items()}


def _expected_replaced():
    from . import ingestion_schema

    pattern = (r"CREATE OR REPLACE FUNCTION wl_ingestion\.([a-z_0-9]+)\(([^)]*)\)\s+"
               r"([^;]*?) AS (\$[a-z_]*\$)(.*?)\4;")
    rendered = re.findall(pattern, schema.function_ddl(), re.S)
    if tuple(item[0] for item in rendered) != schema.REPLACED:
        raise ValueError("Import scale function provider changed")
    declarations = {item["name"]: item for item in ingestion_schema.inventory()["functions"]}
    result = market_migration._expected_replaced()
    for name, parameters, header, _, body in rendered:
        declaration = declarations[name]
        config = ("search_path=" + declaration["search_path"],)
        if name in schema.JIT_OFF:
            config += ("jit=off",)
        result[name] = (
            tuple(part.strip().split()[0] for part in parameters.split(",") if part.strip()),
            ", ".join(declaration["arguments"]), declaration["returns"], body,
            declaration["security_definer"], config,
            "sql" if "LANGUAGE sql" in header else "plpgsql", "STRICT" in header,
            "i" if "IMMUTABLE" in header else "s" if "STABLE" in header else "v",
            "s" if "PARALLEL SAFE" in header else "r" if "PARALLEL RESTRICTED" in header else "u",
        )
    return result


def _expected_market_functions():
    old, new = f"'{schema.PREDECESSOR}'", f"'{schema.REVISION}'"
    expected = market_migration._expected_market_functions()
    result = {}
    for name, item in expected.items():
        names, arguments, returns, body, *rest = item
        result[name] = (names, arguments, returns, body.replace(old, new), *rest)
    return result


def _verify_market_functions(conn, owner, runtime_role, market_role):
    from .context import execute
    from .errors import PersistenceError

    expected = _expected_market_functions()
    rows = execute(conn, """
        SELECT p.proname AS name, p.proargnames AS names,
               pg_catalog.oidvectortypes(p.proargtypes) AS arguments,
               pg_catalog.format_type(p.prorettype,NULL) AS returns, p.prosrc AS body,
               p.prosecdef AS definer, p.proconfig AS config, p.proowner=n.nspowner AS owned,
               p.prokind AS kind, l.lanname AS language, p.proisstrict AS strict,
               p.provolatile AS volatility, p.proparallel AS parallel, p.proleakproof AS leakproof,
               p.proargmodes AS argmodes, p.provariadic<>0 AS variadic, p.pronargdefaults AS defaults,
               n.nspowner = (SELECT oid FROM pg_catalog.pg_roles WHERE rolname=:owner) AS owner_match,
               EXISTS (SELECT 1 FROM pg_catalog.aclexplode(
                   COALESCE(p.proacl, pg_catalog.acldefault('f',p.proowner))) a
                   WHERE a.grantee=0) AS public_execute
        FROM pg_catalog.pg_proc p JOIN pg_catalog.pg_namespace n ON n.oid=p.pronamespace
        JOIN pg_catalog.pg_language l ON l.oid=p.prolang
        WHERE n.nspname='wl_market'
    """, owner=owner).mappings().all()
    if len(rows) != len(expected):
        raise PersistenceError("migration_target_invalid")
    seen = set()
    for row in rows:
        name = row["name"]
        if (name in seen or name not in expected or not row["owned"] or not row["owner_match"]
                or row["kind"] != "f" or row["leakproof"] or row["argmodes"] is not None
                or row["variadic"] or row["defaults"] or row["public_execute"]):
            raise PersistenceError("migration_target_invalid")
        seen.add(name)
        config = tuple(value.replace(" ", "") for value in row["config"] or ())
        actual = (tuple(row["names"] or ()), row["arguments"], row["returns"], row["body"],
                  row["definer"], config, row["language"], row["strict"],
                  row["volatility"], row["parallel"])
        if actual != expected[name]:
            raise PersistenceError("migration_target_invalid")
    if seen != set(expected):
        raise PersistenceError("migration_target_invalid")


def _verify_installed(conn, owner, *, runtime_role, gateway_role, worker_role, market_role, quarantined):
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
        (name, owner) for name in ("wl_pg", "wl_identity", "wl_sources", "wl_ingestion", "wl_market")
    }:
        raise PersistenceError("migration_target_invalid")
    _identity_target_inventory(
        conn, "0002_identity", extra_functions=preferences_migration._EXTRA_FUNCTIONS,
        extra_tables=(preferences_schema.TABLE,),
        extra_hashes=(preferences_schema.EXPECTED_CONSTRAINTS_SHA256,
                      preferences_schema.EXPECTED_COLUMNS_SHA256),
    )
    structure = (EXPECTED_RESTORED_STRUCTURE_SHA256_0010 if quarantined
                 else EXPECTED_STRUCTURE_SHA256_0010)
    market_structure = (EXPECTED_RESTORED_MARKET_STRUCTURE_SHA256 if quarantined
                        else EXPECTED_MARKET_STRUCTURE_SHA256)
    if (source_structure_digest(conn) != SOURCE_STRUCTURE_SHA256
            or ingestion_migration._structure_digest(conn, runtime_role, restored=quarantined) != structure
            or market_structure_digest(conn, runtime_role, market_role=market_role,
                                       restored=quarantined) != market_structure):
        raise PersistenceError("migration_target_invalid")
    functions = ingestion_migration.verify_functions(
        conn, revision=schema.REVISION, extra=_expected_extra(), replaced=_expected_replaced(),
    )
    if functions != schema.FUNCTIONS:
        raise PersistenceError("migration_target_invalid")
    _verify_market_functions(conn, owner, runtime_role, market_role)
    ingestion_migration.verify_grants(
        conn, runtime_role, gateway_role, worker_role, quarantined=quarantined, owner=owner,
        extra_gateway=preferences_migration._EXTRA_GATEWAY,
        extra_read=(("wl_ingestion", "account_closures"),), market_role=market_role,
    )
    return {"schema_revision": schema.REVISION, "functions": functions}


def verify_inventory(conn, *, runtime_role, gateway_role, worker_role, market_role, quarantined=False):
    """Operator inventory check for the explicit 0010 catalog."""
    from .context import execute
    from .errors import PersistenceError
    from .migration import _operator

    if execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all() != [schema.REVISION]:
        raise PersistenceError("schema_unsupported")
    return _verify_installed(conn, _operator(conn), runtime_role=runtime_role,
                             gateway_role=gateway_role, worker_role=worker_role,
                             market_role=market_role, quarantined=quarantined)


def verify_runtime_inventory(conn, *, runtime_role, gateway_role, worker_role, market_role):
    """Verify the same catalog from the runtime login without mutating it."""
    from sqlalchemy.exc import SQLAlchemyError

    from .context import execute
    from .errors import PersistenceError

    try:
        owner = market_migration._runtime_owner(
            conn, runtime_role=runtime_role, gateway_role=gateway_role,
            worker_role=worker_role, market_role=market_role)
        if execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all() != [schema.REVISION]:
            raise PersistenceError("schema_unsupported")
        return _verify_installed(conn, owner, runtime_role=runtime_role, gateway_role=gateway_role,
                                 worker_role=worker_role, market_role=market_role, quarantined=False)
    except SQLAlchemyError:
        raise PersistenceError("migration_target_invalid") from None


def verify_market_runtime(conn):
    """Check that the market login can use a ready 0010 instance."""
    from sqlalchemy.exc import SQLAlchemyError

    from .context import execute
    from .errors import PersistenceError

    try:
        safe = execute(conn, """
            SELECT r.rolcanlogin AND NOT (r.rolsuper OR r.rolbypassrls OR r.rolcreatedb
              OR r.rolcreaterole OR r.rolreplication) AND NOT EXISTS (
                SELECT 1 FROM pg_catalog.pg_auth_members m WHERE m.member=r.oid)
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_shdepend d
                WHERE d.refclassid='pg_catalog.pg_authid'::regclass AND d.refobjid=r.oid
                AND d.deptype='o' AND d.dbid IN (0,(
                  SELECT oid FROM pg_catalog.pg_database
                  WHERE datname=pg_catalog.current_database())))
              AND NOT EXISTS (SELECT 1 FROM pg_catalog.pg_namespace n
                WHERE n.nspname='wl_market' AND n.nspowner=r.oid)
            FROM pg_catalog.pg_roles r WHERE r.rolname=current_user
        """).scalar_one_or_none()
        if not safe:
            raise PersistenceError("migration_role_required")
        execute(conn, "SET LOCAL statement_timeout = '30s'")
        value = execute(conn, "SELECT wl_market.needed_listings_v1()").scalar_one()
        if isinstance(value, dict) and value.get("ok") is False:
            raise PersistenceError(value.get("code", "migration_target_invalid"))
        if not isinstance(value, list):
            raise PersistenceError("migration_target_invalid")
        return {"schema_revision": schema.REVISION, "ready": True}
    except PersistenceError:
        raise
    except SQLAlchemyError:
        raise PersistenceError("schema_unsupported") from None


def migrate_import_scale(database, runtime_role, gateway_role, worker_role, market_role, key_digest, catalog,
                         *, fault=None):
    """Install 0010 only on a verified and initialized 0009 database."""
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
            owner, _ = ingestion_migration._checked_roles(
                conn, (runtime_role, gateway_role, worker_role, market_role))
            execute(conn, "SELECT pg_catalog.pg_advisory_xact_lock(1950174004)")
            config = Config()
            config.set_main_option("script_location", str(Path(__file__).parent / "migrations"))
            config.attributes.update(
                connection=conn, scale_operator_roles=(runtime_role, market_role, owner),
                scale_operator=owner, scale_fault=fault)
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
                market_migration.verify_inventory(conn, **roles, market_role=market_role)
                command.upgrade(config, schema.REVISION)
                grants(conn, runtime_role, gateway_role, worker_role, market_role)
                if fault is not None:
                    fault("after_grants")
            result = verify_inventory(conn, **roles, market_role=market_role)
            result["refused_stages"] = 0
            result["refused_accepted_inputs"] = 0
            result["ready"] = execute(conn, "SELECT ready FROM wl_ingestion.instance_state WHERE id=1").scalar() is True
            if fault is not None:
                fault("before_commit")
        return result
    except SQLAlchemyError as error:
        texts = [str(error)]
        current = getattr(error, "orig", None)
        while current is not None:
            diag = getattr(current, "diag", None)
            if diag is not None:
                for attribute in ("message_detail", "message_primary"):
                    value = getattr(diag, attribute, None)
                    if value:
                        texts.append(str(value))
            texts.append(str(current))
            current = getattr(current, "__cause__", None)
        refused = next((m for m in (re.search(r'refused_stages=(\d+);refused_accepted_inputs=(\d+)', text)
                                    for text in texts) if m), None)
        failure = PersistenceError("migration_target_invalid")
        if refused is not None:
            failure.refused_stages = int(refused.group(1))
            failure.refused_accepted_inputs = int(refused.group(2))
        raise failure from None
