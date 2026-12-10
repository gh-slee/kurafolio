"""Code-owned DDL for the explicit 0007 account closures revision."""
from . import ingestion_schema as ingestion
from . import preferences_schema as preferences

REVISION = "0007_account_closures"
PREDECESSOR = preferences.REVISION
TABLE = "account_closures"
FUNCTIONS = preferences.FUNCTIONS
GUARDED = 31
REPLACED = ("_immutable_v1", "_validate_plan_v1", "_references_v1", "_effects_v1",
            "decide_set_v1", "read_plan_basis_v1", "prepare_preview_v1")

_SCOPE = ("tenant_id", "portfolio_id")
_PRIMARY = (*_SCOPE, "id")
_COLUMNS = (
    ("tenant_id", "uuid"), ("portfolio_id", "uuid"), ("id", "uuid"), ("plan_id", "uuid"),
    ("connection_id", "uuid"), ("account_id", "uuid"), ("account_version", "text"),
    ("heads_bytes", "bytea"), ("heads_digest", "text"), ("closing_time_bytes", "bytea"),
    ("closed_at", "timestamptz"), ("created_at", "timestamptz"),
)
_FOREIGN_KEYS = (
    ("account_closures_portfolio_fk", _SCOPE, "wl_pg.portfolios", _SCOPE),
    ("account_closures_plan_fk", (*_SCOPE, "plan_id"), "wl_ingestion.accepted_plans", _PRIMARY),
    ("account_closures_account_fk", (*_SCOPE, "account_id", "account_version"), "wl_pg.accounts",
     (*_PRIMARY, "version")),
)
_INDEXES = (
    ("account_closures_pk", "PRIMARY_KEY", _PRIMARY),
    ("account_closures_plan_account_unique", "UNIQUE", (*_SCOPE, "plan_id", "account_id")),
    ("account_closures_account_idx", "INDEX", (*_SCOPE, "account_id")),
)


def inventory():
    """Describe the added objects, without changing the predecessor oracle."""
    return {
        "tables": [{
            "name": TABLE, "columns": [{"name": name, "type": kind, "nullable": False}
                                       for name, kind in _COLUMNS],
            "immutable": True, "policies": ["runtime_scope", "operator_scope"],
            "primary_key": list(_PRIMARY), "purgeable_transient": False,
            "rls": "ENABLED_AND_FORCED", "scope": "tenant",
        }],
        "foreign_keys": [{
            "name": name, "table": TABLE, "columns": list(columns), "target": target,
            "target_columns": list(target_columns), "on_delete": "NO ACTION", "on_update": "NO ACTION",
            "deferrable_initially_deferred": True,
        } for name, columns, target, target_columns in _FOREIGN_KEYS],
        "indexes_and_unique_constraints": [
            {"name": name, "kind": kind, "table": TABLE, "columns": list(columns)}
            for name, kind, columns in _INDEXES
        ],
        "triggers": [{
            "name": "account_closures_guard", "table": TABLE, "function": "_immutable_v1",
            "events": ["INSERT", "UPDATE", "DELETE"], "timing": "BEFORE",
            "truncate_denied_by": "No app TRUNCATE grants; operator maintenance only",
        }],
        "functions_replaced": list(REPLACED),
    }


def table_ddl():
    name = "wl_ingestion." + TABLE
    lines = [f"{column} {kind}" + (' COLLATE "C"' if kind == "text" else "") + " NOT NULL"
             for column, kind in _COLUMNS]
    for constraint, kind, columns in _INDEXES[:2]:
        lines.append(f"CONSTRAINT {constraint} {kind.replace('_', ' ')}({','.join(columns)})")
    for constraint, columns, target, target_columns in _FOREIGN_KEYS:
        lines.append(f"CONSTRAINT {constraint} FOREIGN KEY({','.join(columns)})"
                     f" REFERENCES {target}({','.join(target_columns)})"
                     " ON UPDATE NO ACTION ON DELETE NO ACTION DEFERRABLE INITIALLY DEFERRED")
    checks = [
        *ingestion._json_bytes("heads_bytes", 16384, "heads_digest"),
        *ingestion._json_bytes("closing_time_bytes", 1024),
        "account_version ~ '^[0-9a-f]{64}$'", "heads_digest ~ '^[0-9a-f]{64}$'",
        "pg_catalog.isfinite(closed_at)", "pg_catalog.isfinite(created_at)",
    ]
    lines.append("CONSTRAINT account_closures_values_ck CHECK(" +
                 " AND ".join(f"({check})" for check in checks) + ")")
    index, _, columns = _INDEXES[-1]
    return (f"CREATE TABLE {name}(\n " + ",\n ".join(lines) + "\n);\n"
            f"ALTER TABLE {name} ENABLE ROW LEVEL SECURITY;\n"
            f"ALTER TABLE {name} FORCE ROW LEVEL SECURITY;\n"
            f"REVOKE ALL ON TABLE {name} FROM PUBLIC;\n"
            f"CREATE INDEX {index} ON {name}({','.join(columns)});")


def policies_ddl(runtime_role, owner_role):
    return ingestion.policies_ddl(runtime_role, owner_role, tables=(TABLE,))


def trigger_ddl():
    return ("CREATE TRIGGER account_closures_guard BEFORE INSERT OR UPDATE OR DELETE ON"
            " wl_ingestion.account_closures FOR EACH ROW EXECUTE FUNCTION wl_ingestion._immutable_v1();")


def guard_replacements():
    old, new = f"'{PREDECESSOR}'", f"'{REVISION}'"
    text = preferences.guard_replacements() + "\n" + preferences.function_ddl().replace(
        "CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ",
    )
    definitions = list(preferences._DEFINITION.finditer(text))
    if (len(definitions) != GUARDED or len({m.group(1, 2) for m in definitions}) != GUARDED
            or any(m.group().count(old) != 1 for m in definitions) or text.count(old) != GUARDED):
        raise ValueError("Inherited guard provider changed")
    result = text.replace(old, new)
    if result.count(new) != GUARDED or old in result:
        raise ValueError("Inherited guard provider changed")
    return result


def function_ddl():
    renderers = (
        ingestion.immutable_ddl, ingestion.plan_validator_ddl, ingestion.reference_validator_ddl,
        ingestion.effects_ddl, ingestion.decide_ddl, ingestion.read_plan_basis_ddl,
        ingestion.prepare_preview_ddl,
    )
    return "\n".join(render(closures=True).replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)
                     for render in renderers)


def phases(runtime_role, owner_role):
    return (
        ("after_table", table_ddl()),
        ("after_replacement_guards", guard_replacements()),
        ("after_functions", function_ddl()),
        ("after_policies", policies_ddl(runtime_role, owner_role)),
        ("after_triggers", trigger_ddl()),
    )


def ddl(runtime_role, owner_role):
    return "\n".join(sql for _, sql in phases(runtime_role, owner_role))

