"""Code-owned DDL for revision 0010_import_scale; no database access at import."""
import re

from . import ingestion_schema as ingestion
from . import market_schema as market
from . import preferences_schema as preferences

REVISION = "0010_import_scale"
PREDECESSOR = market.REVISION
FUNCTIONS = market.FUNCTIONS
GUARDED = market.GUARDED
TABLES = ()
REPLACED = ("_validate_minimal_v1", "admit_stage_v1", "_validate_plan_v1",
            "_references_v1", "_effects_v1", "prepare_preview_v1")

_DEFINITION = preferences._DEFINITION
_MARKET_FUNCTION = re.compile(
    r"CREATE FUNCTION (wl_market\.([a-z_0-9]+)\([^;]*? AS \$[a-z_]*\$.*?\$[a-z_]*\$;)",
    re.S,
)


def inventory():
    return {"tables": [], "foreign_keys": [], "indexes_and_unique_constraints": [],
            "triggers": [], "functions_replaced": list(REPLACED)}


def table_ddl():
    return ""


def policies_ddl(runtime_role, market_role, owner_role):
    return ""


def trigger_ddl():
    return ""


def backfill_ddl():
    return ""


def guard_replacements():
    """Advance the predecessor literal in the 38 guarded functions that 0009 leaves."""
    old, new = f"'{PREDECESSOR}'", f"'{REVISION}'"
    inherited = market.guard_replacements()
    definitions = list(_DEFINITION.finditer(inherited))
    if (len(definitions) != market.GUARDED - len(market.MARKET_FUNCTIONS)
            or len({m.group(1, 2) for m in definitions}) != market.GUARDED - len(market.MARKET_FUNCTIONS)
            or any(m.group().count(old) != 1 for m in definitions)
            or inherited.count(old) != market.GUARDED - len(market.MARKET_FUNCTIONS)):
        raise ValueError("Inherited guard provider changed")
    result = inherited.replace(old, new)
    if result.count(new) != market.GUARDED - len(market.MARKET_FUNCTIONS) or old in result:
        raise ValueError("Inherited guard provider changed")
    market_text = market.function_ddl()
    matches = {}
    for definition, name in _MARKET_FUNCTION.findall(market_text):
        if name in market.MARKET_FUNCTIONS:
            matches.setdefault(name, []).append(definition)
        elif name != "_decode_json_v1":
            raise ValueError("Market function provider changed")
    if tuple(sorted(matches)) != tuple(sorted(market.MARKET_FUNCTIONS)):
        raise ValueError("Market function provider changed")
    market_result = []
    for name in market.MARKET_FUNCTIONS:
        definition = matches[name][0]
        if len(matches[name]) != 1 or definition.count(old) != 1:
            raise ValueError("Market function provider changed")
        if not definition.startswith("CREATE FUNCTION "):
            definition = "CREATE FUNCTION " + definition
        definition = definition.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)
        market_result.append(definition.replace(old, new))
    result = result + "\n" + "\n".join(market_result)
    if result.count(new) != market.GUARDED or old in result:
        raise ValueError("Market function provider changed")
    return result


def function_ddl():
    renderers = (
        lambda: ingestion.minimal_validator_ddl(bounded=True, scale=True),
        lambda: ingestion.admit_stage_ddl(scale=True),
        lambda: ingestion.plan_validator_ddl(closures=True, bounded=True, scale=True),
        lambda: ingestion.reference_validator_ddl(closures=True, scale=True),
        lambda: ingestion.effects_ddl(closures=True, scale=True),
        lambda: ingestion.prepare_preview_ddl(closures=True, scale=True),
    )
    return "\n".join(render().replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)
                     for render in renderers)


def phases(runtime_role, market_role, owner_role):
    return (
        ("after_tables", table_ddl()),
        ("after_replacement_guards", guard_replacements()),
        ("after_functions", function_ddl()),
        ("after_policies", policies_ddl(runtime_role, market_role, owner_role)),
        ("after_triggers", trigger_ddl()),
        ("after_backfill", backfill_ddl()),
        ("after_validation", ""),
        ("after_stale", ""),
    )


def ddl(runtime_role, market_role, owner_role):
    return "\n".join(sql for _, sql in phases(runtime_role, market_role, owner_role) if sql.strip())
