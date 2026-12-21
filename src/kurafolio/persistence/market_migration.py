"""Explicit operator migration and inventory for revision 0009_market_prices."""
import re

from . import ingestion_migration
from . import market_schema as schema
from . import preferences_migration
from . import preferences_schema
from . import validator_migration
from . import validator_schema

# The four hashed namespaces stay unchanged; aliases follow validator_migration's digests.
EXPECTED_STRUCTURE_SHA256_0009 = validator_migration.EXPECTED_STRUCTURE_SHA256_0008
EXPECTED_RESTORED_STRUCTURE_SHA256_0009 = validator_migration.EXPECTED_RESTORED_STRUCTURE_SHA256_0008
# Re-frozen from the synthetic PG18 catalog for the round-2 market constraints and policies.
EXPECTED_MARKET_STRUCTURE_SHA256 = "40a16755c48312e8446ca6014683e2129db27fc80458670da3ee1015a93a2309"
EXPECTED_RESTORED_MARKET_STRUCTURE_SHA256 = "78bf70198f077c24ae73c56067ea4d24190fa265c6550c1dfd9f7f32374516a3"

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
    r"LANGUAGE plpgsql IMMUTABLE SET search_path=pg_catalog,pg_temp AS (\$[a-z_]*\$)(.*?)\4;",
    re.S,
)


def market_structure_digest(conn, runtime_role, *, market_role=None, restored=False):
    """Fingerprint only the wl_market schema objects."""
    import hashlib

    from ..data_sources.contract_v1 import canonical

    snapshot = ingestion_migration._structure_snapshot(
        conn, runtime_role, namespaces=("wl_market",), restored=restored, market_role=market_role)
    return hashlib.sha256(canonical(snapshot)).hexdigest()


def grants(conn, runtime_role, gateway_role, worker_role, market_role):
    """Extend the ingestion matrix with the public market store grants."""
    from .context import execute
    from .migration import _role

    validator_migration.grants(conn, runtime_role, gateway_role, worker_role)
    roles = (runtime_role, gateway_role, worker_role, market_role)
    _, quoted = ingestion_migration._checked_roles(conn, roles)
    runtime, gateway, worker, market = (quoted[role] for role in roles)
    execute(conn, f'REVOKE ALL ON SCHEMA wl_market FROM PUBLIC, {runtime}, {gateway}, {worker}, {market}')
    execute(conn, f'REVOKE ALL ON ALL TABLES IN SCHEMA wl_market FROM PUBLIC, {runtime}, {gateway}, {worker}, {market}')
    execute(conn, f'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA wl_market FROM PUBLIC, {runtime}, {gateway}, {worker}, {market}')
    other = "wl_pg, wl_identity, wl_sources, wl_ingestion"
    execute(conn, f'REVOKE ALL ON SCHEMA {other} FROM {market}')
    execute(conn, f'REVOKE ALL ON ALL TABLES IN SCHEMA {other} FROM {market}')
    execute(conn, f'REVOKE ALL ON ALL FUNCTIONS IN SCHEMA {other} FROM {market}')
    database = execute(conn, 'SELECT pg_catalog.quote_ident(pg_catalog.current_database())').scalar_one()
    execute(conn, f'REVOKE CREATE, TEMPORARY ON DATABASE {database} FROM {market}')
    execute(conn, f'REVOKE CREATE ON SCHEMA public FROM {market}')
    execute(conn, f'GRANT USAGE ON SCHEMA wl_market TO {runtime}, {market}')
    tables = ", ".join("wl_market." + name for name in schema.TABLES)
    execute(conn, f'GRANT SELECT ON TABLE {tables} TO {runtime}, {market}')
    for name in schema.RUNTIME_FUNCTIONS:
        execute(conn, f'GRANT EXECUTE ON FUNCTION {schema.signature(name)} TO {runtime}')
    for name in schema.MARKET_FUNCTIONS:
        if name not in schema.RUNTIME_FUNCTIONS:
            execute(conn, f'GRANT EXECUTE ON FUNCTION {schema.signature(name)} TO {market}')


def _expected_extra():
    return {key: (*definition[:3],
                  definition[3].replace(f"'{schema.PREDECESSOR}'", f"'{schema.REVISION}'"),
                  *definition[4:])
            for key, definition in validator_migration._expected_extra().items()}


def _expected_replaced():
    return validator_migration._expected_replaced()


def _expected_market_functions():
    declarations = schema.function_ddl()
    rendered = _FUNCTION.findall(declarations)
    if tuple(item[0] for item in rendered) != schema.MARKET_FUNCTIONS:
        raise ValueError("Market function provider changed")
    result = {}
    for name, parameters, returns, _, body in rendered:
        arguments = []
        names = []
        for part in parameters.split(","):
            part = part.strip()
            if not part:
                continue
            parameter, kind = part.split()
            names.append(parameter)
            if kind not in _TYPES:
                raise ValueError("Market function provider changed")
            arguments.append(_TYPES[kind])
        declared = returns.strip().removeprefix("pg_catalog.")
        expected_returns = "timestamp with time zone" if declared == "timestamptz" else declared
        if expected_returns != schema.RETURNS[name]:
            raise ValueError("Market function provider changed")
        result[name] = (tuple(names), ", ".join(arguments), schema.RETURNS[name], body, True,
                        ("search_path=pg_catalog,pg_temp",), "plpgsql", False, "v", "u")
    helpers = _HELPER.findall(declarations)
    if tuple(item[0] for item in helpers) != schema.HELPER_FUNCTIONS:
        raise ValueError("Market function provider changed")
    for name, parameters, returns, _, body in helpers:
        parameter, kind = parameters.strip().split()
        if kind not in _TYPES:
            raise ValueError("Market function provider changed")
        declared = returns.strip().removeprefix("pg_catalog.")
        if declared != schema.HELPER_RETURNS[name]:
            raise ValueError("Market function provider changed")
        result[name] = ((parameter,), _TYPES[kind], declared, body, False,
                        ("search_path=pg_catalog,pg_temp",), "plpgsql", False, "i", "u")
    expected_names = set(schema.MARKET_FUNCTIONS) | set(schema.HELPER_FUNCTIONS)
    if set(result) != expected_names:
        raise ValueError("Market function provider changed")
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
        extra_hashes=(preferences_schema.EXPECTED_CONSTRAINTS_SHA256, preferences_schema.EXPECTED_COLUMNS_SHA256),
    )
    structure = (EXPECTED_RESTORED_STRUCTURE_SHA256_0009 if quarantined
                 else EXPECTED_STRUCTURE_SHA256_0009)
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
    """Operator inventory check for the explicit 0009 catalog."""
    from .context import execute
    from .errors import PersistenceError
    from .migration import _operator

    if execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all() != [schema.REVISION]:
        raise PersistenceError("schema_unsupported")
    return _verify_installed(conn, _operator(conn), runtime_role=runtime_role,
                             gateway_role=gateway_role, worker_role=worker_role, market_role=market_role,
                             quarantined=quarantined)


def _runtime_owner(conn, *, runtime_role, gateway_role, worker_role, market_role):
    from .context import execute
    from .errors import PersistenceError

    roles = (runtime_role, gateway_role, worker_role, market_role)
    if not 180000 <= execute(conn, "SELECT current_setting('server_version_num')::integer").scalar_one() < 190000:
        raise PersistenceError("schema_unsupported")
    if execute(conn, "SELECT current_user").scalar_one() != runtime_role:
        raise PersistenceError("migration_role_required")
    namespaces = execute(conn, """
        SELECT nspname,pg_catalog.pg_get_userbyid(nspowner)
        FROM pg_catalog.pg_namespace
        WHERE nspname IN ('wl_pg','wl_identity','wl_sources','wl_ingestion','wl_market')
    """).all()
    owners = {row[1] for row in namespaces}
    if len(namespaces) != 5 or len(owners) != 1:
        raise PersistenceError("migration_target_invalid")
    owner = owners.pop()
    if len({owner, *roles}) != 5:
        raise PersistenceError("migration_role_required")
    return owner


def verify_runtime_inventory(conn, *, runtime_role, gateway_role, worker_role, market_role):
    """Verify the same catalog from the runtime login without mutating it."""
    from sqlalchemy.exc import SQLAlchemyError

    from .context import execute
    from .errors import PersistenceError

    try:
        owner = _runtime_owner(conn, runtime_role=runtime_role, gateway_role=gateway_role,
                               worker_role=worker_role, market_role=market_role)
        if execute(conn, "SELECT version_num FROM wl_pg.alembic_version").scalars().all() != [schema.REVISION]:
            raise PersistenceError("schema_unsupported")
        return _verify_installed(conn, owner, runtime_role=runtime_role, gateway_role=gateway_role,
                                 worker_role=worker_role, market_role=market_role, quarantined=False)
    except SQLAlchemyError:
        raise PersistenceError("migration_target_invalid") from None


def verify_market_runtime(conn):
    """Check that the market login can use a ready 0009 instance."""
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


def migrate_market(database, runtime_role, gateway_role, worker_role, market_role, key_digest, catalog,
                   *, fault=None):
    """Install 0009 only on a verified and initialized 0008 database."""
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
                connection=conn, market_roles=(runtime_role, market_role, owner),
                market_operator=owner, market_fault=fault)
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
                validator_migration.verify_inventory(conn, **roles)
                command.upgrade(config, schema.REVISION)
                grants(conn, runtime_role, gateway_role, worker_role, market_role)
                if fault is not None:
                    fault("after_grants")
            result = verify_inventory(conn, **roles, market_role=market_role)
            result["ready"] = execute(conn, "SELECT ready FROM wl_ingestion.instance_state WHERE id=1").scalar() is True
            if fault is not None:
                fault("before_commit")
        return result
    except SQLAlchemyError:
        raise PersistenceError("migration_target_invalid") from None
