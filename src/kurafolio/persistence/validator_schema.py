"""Code-owned DDL for the explicit bounded validators revision."""
from . import closure_schema, ingestion_schema
from .preferences_schema import _DEFINITION

REVISION = "0008_bounded_validators"
PREDECESSOR = closure_schema.REVISION
FUNCTIONS = closure_schema.FUNCTIONS
GUARDED = 31
REPLACED = ("_validate_minimal_v1", "_validate_plan_v1")


def inventory():
    return {"tables": [], "foreign_keys": [], "indexes_and_unique_constraints": [],
            "triggers": [], "functions_replaced": list(REPLACED)}


def guard_replacements():
    old, new = f"'{PREDECESSOR}'", f"'{REVISION}'"
    text = closure_schema.guard_replacements()
    definitions = list(_DEFINITION.finditer(text))
    if (len(definitions) != GUARDED or len({m.group(1, 2) for m in definitions}) != GUARDED
            or any(m.group().count(old) != 1 for m in definitions) or text.count(old) != GUARDED):
        raise ValueError("Inherited guard provider changed")
    result = text.replace(old, new)
    if result.count(new) != GUARDED or old in result:
        raise ValueError("Inherited guard provider changed")
    return result


def function_ddl():
    return "\n".join(sql.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1) for sql in (
        ingestion_schema.minimal_validator_ddl(bounded=True),
        ingestion_schema.plan_validator_ddl(closures=True, bounded=True),
    ))


def phases(runtime_role, owner_role):
    return (("after_replacement_guards", guard_replacements()), ("after_functions", function_ddl()))


def ddl(runtime_role, owner_role):
    return "\n".join(sql for _, sql in phases(runtime_role, owner_role))
