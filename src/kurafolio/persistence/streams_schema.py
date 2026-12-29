"""Code-owned DDL for revision 0011_competing_streams; no database access at import."""
import re

from . import ingestion_schema as ingestion
from . import scale_schema
from . import market_schema

REVISION = "0011_competing_streams"
PREDECESSOR = scale_schema.REVISION
FUNCTIONS = scale_schema.FUNCTIONS
GUARDED = scale_schema.GUARDED
REPLACED = ("read_plan_basis_v1", "prepare_preview_v1")

_DEFINITION = re.compile(
    r"CREATE(?: OR REPLACE)? FUNCTION (wl_[a-z_0-9]+\.([a-z_0-9]+)\([^;]*? AS \$[a-z_]*\$.*?\$[a-z_]*\$;)",
    re.S,
)


def inventory():
    return {
        "tables": [],
        "foreign_keys": [],
        "indexes_and_unique_constraints": [],
        "triggers": [],
        "functions_replaced": list(REPLACED),
    }


def guard_replacements():
    """Advance the 0010 revision literal in the 38 guarded functions."""
    old, new = f"'{PREDECESSOR}'", f"'{REVISION}'"
    source = scale_schema.guard_replacements()
    definitions = list(_DEFINITION.finditer(source))
    if (len(definitions) != GUARDED
            or len({m.group(2) for m in definitions}) != GUARDED
            or any(m.group().count(old) != 1 for m in definitions)
            or source.count(old) != GUARDED):
        raise ValueError("Guarded function provider changed")
    result = source.replace(old, new)
    if result.count(new) != GUARDED or old in result:
        raise ValueError("Guarded function provider changed")
    return result


def function_ddl():
    """Render the two replaced functions with the competing-streams live profile."""
    renderers = (
        lambda: ingestion.read_plan_basis_ddl(closures=True, scale=True, streams=True),
        lambda: ingestion.prepare_preview_ddl(closures=True, scale=True, streams=True),
    )
    old, new = f"'{PREDECESSOR}'", f"'{REVISION}'"
    return "\n".join(render().replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1).replace(old, new)
                     for render in renderers)


def validation_ddl():
    """Validate stored accepted inputs, open stages and confirmable Plans once."""
    return r"""DO $competing_streams_validation$
DECLARE refused_stages bigint:=0;refused_accepted_inputs bigint:=0;stale_plans bigint:=0;
 expired_plans bigint:=0;validated_plans bigint:=0;document record;candidate record;
 now_value timestamptz:=wl_identity._clock_timestamp_v1();
BEGIN
 FOR document IN SELECT canonical_bytes FROM wl_ingestion.accepted_inputs LOOP
  BEGIN
   PERFORM wl_ingestion._validate_minimal_v1(document.canonical_bytes);
  EXCEPTION WHEN SQLSTATE '22023' THEN refused_accepted_inputs:=refused_accepted_inputs+1;
  END;
 END LOOP;
 FOR document IN SELECT s.minimal_bytes FROM wl_ingestion.stages s
  JOIN wl_ingestion.sets t ON t.tenant_id=s.tenant_id AND t.portfolio_id=s.portfolio_id AND t.id=s.set_id
  WHERE t.state NOT IN ('COMMITTED','REJECTED','CANCELLED','EXPIRED') LOOP
  BEGIN
   PERFORM wl_ingestion._validate_minimal_v1(document.minimal_bytes);
  EXCEPTION WHEN SQLSTATE '22023' THEN refused_stages:=refused_stages+1;
  END;
 END LOOP;
 FOR candidate IN
  SELECT p.tenant_id,p.portfolio_id,p.set_id,p.id,p.plan_bytes,p.expires_at,s.expires_at AS set_expires_at
  FROM wl_ingestion.previews p
  JOIN wl_ingestion.sets s ON s.tenant_id=p.tenant_id AND s.portfolio_id=p.portfolio_id AND s.id=p.set_id
  JOIN wl_ingestion.roots r ON r.tenant_id=p.tenant_id AND r.portfolio_id=p.portfolio_id
  WHERE s.state='READY' AND p.set_revision=s.revision AND p.plan_bytes IS NOT NULL
   AND p.expected_accepted_generation=r.accepted_generation
   AND p.expected_mapping_generation=r.mapping_generation
   AND p.expected_control_generation=r.control_generation
  ORDER BY p.tenant_id,p.portfolio_id,p.set_id,p.id
 LOOP
  IF candidate.expires_at<=now_value OR candidate.set_expires_at<=now_value THEN
   expired_plans:=expired_plans+1;
   CONTINUE;
  END IF;
  BEGIN
   PERFORM wl_ingestion._validate_plan_v1(candidate.tenant_id,candidate.portfolio_id,candidate.set_id,candidate.plan_bytes);
   validated_plans:=validated_plans+1;
  EXCEPTION WHEN SQLSTATE '22023' THEN
   IF SQLERRM='import_stale' THEN
    stale_plans:=stale_plans+1;
   ELSE
    RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid',
     DETAIL=pg_catalog.format('refused_stages=%s;refused_accepted_inputs=%s;stale_plans=%s;expired_plans=%s;validated_plans=%s',
      refused_stages,refused_accepted_inputs,stale_plans,expired_plans,validated_plans);
   END IF;
  END;
 END LOOP;
 IF refused_stages>0 OR refused_accepted_inputs>0 THEN
  RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid',
   DETAIL=pg_catalog.format('refused_stages=%s;refused_accepted_inputs=%s;stale_plans=%s;expired_plans=%s;validated_plans=%s',
    refused_stages,refused_accepted_inputs,stale_plans,expired_plans,validated_plans);
 END IF;
 PERFORM pg_catalog.set_config('kurafolio.competing_streams_counts',
  pg_catalog.jsonb_build_object('refused_stages',refused_stages,'refused_accepted_inputs',refused_accepted_inputs,
   'stale_plans',stale_plans,'expired_plans',expired_plans,'validated_plans',validated_plans)::text,true);
END $competing_streams_validation$;"""


def phases(runtime_role, market_role, owner_role):
    return (
        ("after_replacement_guards", guard_replacements()),
        ("after_functions", function_ddl()),
        ("after_validation", validation_ddl()),
    )


def ddl(runtime_role, market_role, owner_role):
    return "\n".join(sql for _, sql in phases(runtime_role, market_role, owner_role) if sql.strip())
