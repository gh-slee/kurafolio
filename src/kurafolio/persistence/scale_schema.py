"""Code-owned DDL for revision 0010_import_scale; no database access at import."""
import re

from . import ingestion_schema as ingestion
from . import market_schema as market
from . import preferences_schema as preferences

REVISION = "0010_import_scale"
PREDECESSOR = market.REVISION
FUNCTIONS = market.FUNCTIONS
GUARDED = market.GUARDED
TABLES = ("revision_bookings", "head_effects")
REPLACED = ("_immutable_v1", "_validate_minimal_v1", "admit_stage_v1", "_validate_plan_v1",
            "_references_v1", "_effects_v1", "read_plan_basis_v1", "prepare_preview_v1")
JIT_OFF = ("_validate_plan_v1", "prepare_preview_v1")

_SCOPE = ("tenant_id", "portfolio_id")
_REVISION_PRIMARY = (*_SCOPE, "revision_id")
_HEAD_PRIMARY = (*_SCOPE, "kind", "key_digest", "plan_id")
_REVISION_COLUMNS = (
    ("tenant_id", "uuid"), ("portfolio_id", "uuid"), ("revision_id", "uuid"), ("plan_id", "uuid"),
    ("plan_created_at", "timestamptz"), ("member_id", "uuid"), ("fact_bytes", "bytea"),
    ("fact_digest", "text"), ("account_target_bytes", "bytea"), ("instrument_target_bytes", "bytea"),
    ("created_at", "timestamptz"),
)
_HEAD_COLUMNS = (
    ("tenant_id", "uuid"), ("portfolio_id", "uuid"), ("kind", "text"), ("key_digest", "text"),
    ("plan_id", "uuid"), ("plan_created_at", "timestamptz"), ("next_revision_id", "uuid"),
    ("complete_base_id", "uuid"), ("active", "boolean"), ("connection_id", "uuid"),
    ("position_count", "bigint"), ("effect_bytes", "bytea"), ("effect_digest", "text"),
    ("created_at", "timestamptz"),
)
_REVISION_FKS = (
    ("revision_bookings_portfolio_fk", _SCOPE, "wl_pg.portfolios", _SCOPE),
    ("revision_bookings_source_fk", (*_SCOPE, "revision_id"), "wl_ingestion.source_revisions",
     (*_SCOPE, "id")),
    ("revision_bookings_plan_fk", (*_SCOPE, "plan_id"), "wl_ingestion.accepted_plans",
     (*_SCOPE, "id")),
)
_HEAD_FKS = (
    ("head_effects_portfolio_fk", _SCOPE, "wl_pg.portfolios", _SCOPE),
    ("head_effects_plan_fk", (*_SCOPE, "plan_id"), "wl_ingestion.accepted_plans", (*_SCOPE, "id")),
    ("head_effects_revision_fk", (*_SCOPE, "next_revision_id"), "wl_ingestion.source_revisions",
     (*_SCOPE, "id")),
    ("head_effects_base_fk", (*_SCOPE, "complete_base_id"), "wl_ingestion.source_revisions",
     (*_SCOPE, "id")),
)
_REVISION_INDEXES = (
    ("revision_bookings_pk", "PRIMARY_KEY", _REVISION_PRIMARY),
)
_HEAD_INDEXES = (
    ("head_effects_pk", "PRIMARY_KEY", _HEAD_PRIMARY),
    ("head_effects_revision_uq", "UNIQUE", (*_SCOPE, "kind", "key_digest", "next_revision_id")),
)
_REVISION_CHECKS = (
    "fact_digest COLLATE \"C\" ~ '^[0-9a-f]{64}$'",
    "pg_catalog.isfinite(plan_created_at)",
    "pg_catalog.isfinite(created_at)",
)
_HEAD_CHECKS = (
    "kind IN ('activity','snapshot')",
    "key_digest COLLATE \"C\" ~ '^[0-9a-f]{64}$'",
    "effect_digest COLLATE \"C\" ~ '^[0-9a-f]{64}$'",
    "pg_catalog.isfinite(plan_created_at)",
    "pg_catalog.isfinite(created_at)",
    "active IS NOT NULL",
    "((kind='snapshot' AND connection_id IS NOT NULL AND position_count IS NOT NULL AND position_count>=0)"
    " OR (kind='activity' AND connection_id IS NULL AND position_count IS NULL))",
)

_DEFINITION = preferences._DEFINITION
_MARKET_FUNCTION = re.compile(
    r"CREATE FUNCTION (wl_market\.([a-z_0-9]+)\([^;]*? AS \$[a-z_]*\$.*?\$[a-z_]*\$;)",
    re.S,
)


def _table_inventory(name, columns, primary, checks, fks, indexes):
    return {
        "name": name,
        "columns": [{"name": key, "type": kind, "nullable": key in {"complete_base_id",
                     "account_target_bytes", "instrument_target_bytes", "connection_id", "position_count"}}
                    for key, kind in columns],
        "immutable": True,
        "policies": ["runtime_scope", "operator_scope"],
        "primary_key": list(primary),
        "purgeable_transient": False,
        "rls": "ENABLED_AND_FORCED",
        "scope": "tenant",
        "_checks": list(checks),
    }


def inventory():
    tables = [
        _table_inventory("revision_bookings", _REVISION_COLUMNS, _REVISION_PRIMARY,
                         _REVISION_CHECKS, _REVISION_FKS, _REVISION_INDEXES),
        _table_inventory("head_effects", _HEAD_COLUMNS, _HEAD_PRIMARY,
                         _HEAD_CHECKS, _HEAD_FKS, _HEAD_INDEXES),
    ]
    for table in tables:
        table.pop("_checks", None)
    fks = [
        {"name": name, "table": table, "columns": list(columns), "target": target,
         "target_columns": list(target_columns), "on_delete": "NO ACTION", "on_update": "NO ACTION",
         "deferrable_initially_deferred": True}
        for table, definitions in (("revision_bookings", _REVISION_FKS), ("head_effects", _HEAD_FKS))
        for name, columns, target, target_columns in definitions
    ]
    indexes = [
        {"name": name, "kind": kind, "table": table, "columns": list(columns)}
        for table, definitions in (("revision_bookings", _REVISION_INDEXES),
                                   ("head_effects", _HEAD_INDEXES))
        for name, kind, columns in definitions
    ]
    triggers = [
        {"name": table + "_guard", "table": table, "function": "_immutable_v1",
         "events": ["INSERT", "UPDATE", "DELETE"], "timing": "BEFORE",
         "truncate_denied_by": "No app TRUNCATE grants; operator maintenance only"}
        for table in TABLES
    ]
    return {"tables": tables, "foreign_keys": fks, "indexes_and_unique_constraints": indexes,
            "triggers": triggers, "functions_replaced": list(REPLACED)}


def _columns_ddl(columns):
    return [f"{column} {kind}" + (' COLLATE "C"' if kind == "text" else "") +
            ("" if (column == "complete_base_id" or column == "account_target_bytes"
                    or column == "instrument_target_bytes" or column == "connection_id"
                    or column == "position_count") else " NOT NULL")
            for column, kind in columns]


def _constraints_ddl(name, primary, checks, fks, indexes):
    lines = []
    for constraint, kind, columns in indexes:
        if kind == "PRIMARY_KEY":
            lines.append(f"CONSTRAINT {constraint} PRIMARY KEY({','.join(columns)})")
        elif kind == "UNIQUE":
            lines.append(f"CONSTRAINT {constraint} UNIQUE({','.join(columns)})")
    for constraint, columns, target, target_columns in fks:
        lines.append(f"CONSTRAINT {constraint} FOREIGN KEY({','.join(columns)}) REFERENCES {target}"
                     f"({','.join(target_columns)}) ON UPDATE NO ACTION ON DELETE NO ACTION"
                     " DEFERRABLE INITIALLY DEFERRED")
    return lines


def table_ddl():
    revision_constraints = _constraints_ddl(
        "revision_bookings", _REVISION_PRIMARY, _REVISION_CHECKS, _REVISION_FKS, _REVISION_INDEXES)
    revision_checks = list(_REVISION_CHECKS) + list(ingestion._json_bytes("fact_bytes", 16384, "fact_digest")) \
        + list(ingestion._json_bytes("account_target_bytes", 16384, nullable=True)) \
        + list(ingestion._json_bytes("instrument_target_bytes", 16384, nullable=True))
    head_constraints = _constraints_ddl(
        "head_effects", _HEAD_PRIMARY, _HEAD_CHECKS, _HEAD_FKS, _HEAD_INDEXES)
    head_checks = list(_HEAD_CHECKS) + list(ingestion._json_bytes("effect_bytes", 16384, "effect_digest"))
    statements = []
    for name, columns, constraints, checks in (
            ("revision_bookings", _REVISION_COLUMNS, revision_constraints, revision_checks),
            ("head_effects", _HEAD_COLUMNS, head_constraints, head_checks)):
        lines = (_columns_ddl(columns) + constraints + [
            "CONSTRAINT " + name + "_values_ck CHECK(" +
            " AND ".join("(" + check + ")" for check in checks) + ")"])
        statements.append("CREATE TABLE wl_ingestion." + name + "(\n " + ",\n ".join(lines) + "\n);")
        statements.append("ALTER TABLE wl_ingestion." + name + " ENABLE ROW LEVEL SECURITY;")
        statements.append("ALTER TABLE wl_ingestion." + name + " FORCE ROW LEVEL SECURITY;")
        statements.append("REVOKE ALL ON TABLE wl_ingestion." + name + " FROM PUBLIC;")
    return "\n".join(statements)


def policies_ddl(runtime_role, market_role, owner_role):
    return ingestion.policies_ddl(runtime_role, owner_role, tables=TABLES)


def trigger_ddl():
    return "\n".join(
        f"CREATE TRIGGER {table}_guard BEFORE INSERT OR UPDATE OR DELETE ON wl_ingestion.{table}"
        " FOR EACH ROW EXECUTE FUNCTION wl_ingestion._immutable_v1();" for table in TABLES)


def validation_ddl():
    """Validate every stored accepted input and open-set stage once in the upgrade."""
    return r"""DO $import_scale_validation$
DECLARE refused_stages bigint:=0;refused_accepted_inputs bigint:=0;document record;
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
 IF refused_stages>0 OR refused_accepted_inputs>0 THEN
  RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid',
   DETAIL=pg_catalog.format('refused_stages=%s;refused_accepted_inputs=%s',refused_stages,refused_accepted_inputs);
 END IF;
END $import_scale_validation$;"""


def stale_ddl():
    """Make previews of portfolios with non-terminal sets stale once."""
    return r"""UPDATE wl_ingestion.roots r SET control_generation=control_generation+1
 WHERE EXISTS(SELECT 1 FROM wl_ingestion.sets s WHERE s.tenant_id=r.tenant_id AND s.portfolio_id=r.portfolio_id
  AND s.state NOT IN ('COMMITTED','REJECTED','CANCELLED','EXPIRED'));"""


def backfill_ddl():
    """Fill the new lookup tables from accepted plans and verify them."""
    head_inputs = (
        "SELECT plan_tenant AS tenant_id,plan_portfolio AS portfolio_id,"
        "h.value->>'key_digest' AS key_digest,(h.value->>'next_revision_id')::uuid AS next_revision_id "
        "FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) "
        "WHERE h.value->>'kind'='snapshot'")
    head_facts_sql = ingestion._head_facts_sql(head_inputs)
    holdings_sql = ingestion._current_holdings_sql('portfolio_row.tenant_id', 'portfolio_row.portfolio_id')
    return r"""DO $import_scale_backfill$
DECLARE plan_row record;portfolio_row record;payload jsonb;mapping_index jsonb;head_facts jsonb;
 plan_tenant uuid;plan_portfolio uuid;mismatch boolean;
BEGIN
 FOR plan_row IN SELECT ap.tenant_id,ap.portfolio_id,ap.id,ap.created_at,
   pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb AS data
  FROM wl_ingestion.accepted_plans ap ORDER BY ap.created_at,ap.id LOOP
  plan_tenant:=plan_row.tenant_id;plan_portfolio:=plan_row.portfolio_id;payload:=plan_row.data;
  SELECT COALESCE(pg_catalog.jsonb_object_agg(k,tgt),'{}'::jsonb) INTO mapping_index FROM (
   SELECT DISTINCT ON (k) k,tgt FROM (
    SELECT ((m.value->>'member_id')||':'||(m.value->>'entity_kind')||':'||(m.value->>'local_id')) AS k,
     m.value->'target' AS tgt,m.ordinal
    FROM pg_catalog.jsonb_array_elements(payload->'mappings') WITH ORDINALITY m(value,ordinal)
   ) s ORDER BY k,ordinal) g;
  IF EXISTS(
   SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') j(value)
   JOIN wl_ingestion.source_revisions sr ON sr.tenant_id=plan_tenant AND sr.portfolio_id=plan_portfolio
    AND sr.id=(j.value->>'accepted_revision_id')::uuid
   WHERE j.value->>'action'<>'duplicate' AND j.value->>'collection'='records' AND (
    mapping_index->((j.value->>'member_id')||':account:'||
     (pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'source_account_local_id')) IS NULL
    OR (pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'record_type'='position' AND
     mapping_index->((j.value->>'member_id')||':instrument:'||
      (pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'asset_local_id')) IS NULL))) THEN
   RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid'; END IF;
  INSERT INTO wl_ingestion.revision_bookings(tenant_id,portfolio_id,revision_id,plan_id,plan_created_at,
   member_id,fact_bytes,fact_digest,account_target_bytes,instrument_target_bytes,created_at)
  SELECT plan_tenant,plan_portfolio,(f.value->>'accepted_revision_id')::uuid,plan_row.id,plan_row.created_at,
   (f.value->>'member_id')::uuid,wl_ingestion._canonical_v1(f.value),
   pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(f.value)),'hex'),
   CASE WHEN f.value->>'collection'='records' THEN wl_ingestion._canonical_v1(
    mapping_index->((f.value->>'member_id')||':account:'||(f.typed->>'source_account_local_id'))) END,
   CASE WHEN f.value->>'collection'='records' AND f.typed->>'record_type'='position' THEN
    wl_ingestion._canonical_v1(mapping_index->((f.value->>'member_id')||':instrument:'||
     (f.typed->>'asset_local_id'))) END,
   plan_row.created_at
  FROM (
   SELECT j.value,j.ordinal,pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb AS typed
   FROM pg_catalog.jsonb_array_elements(payload->'facts') WITH ORDINALITY j(value,ordinal)
   JOIN wl_ingestion.source_revisions sr ON sr.tenant_id=plan_tenant AND sr.portfolio_id=plan_portfolio
    AND sr.id=(j.value->>'accepted_revision_id')::uuid
   WHERE j.value->>'action'<>'duplicate' ORDER BY j.ordinal
  ) f ON CONFLICT DO NOTHING;
  SELECT COALESCE(pg_catalog.jsonb_object_agg(f.key_digest,pg_catalog.jsonb_build_object(
    'connection_id',f.connection_id,'position_count',f.position_count)),'{}'::jsonb) INTO head_facts
  FROM (HEAD_FACTS_SQL) f;
  IF EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value)
   WHERE h.value->>'kind'='snapshot' AND (head_facts->(h.value->>'key_digest')->>'connection_id') IS NULL) THEN
   RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid'; END IF;
  INSERT INTO wl_ingestion.head_effects(tenant_id,portfolio_id,kind,key_digest,plan_id,plan_created_at,
   next_revision_id,complete_base_id,active,connection_id,position_count,effect_bytes,effect_digest,created_at)
  SELECT plan_tenant,plan_portfolio,h.head->>'kind',h.head->>'key_digest',plan_row.id,plan_row.created_at,
   (h.head->>'next_revision_id')::uuid,
   CASE WHEN h.head->>'complete_base_id' IS NULL THEN NULL ELSE (h.head->>'complete_base_id')::uuid END,
   (h.head->>'active')::boolean,
   CASE WHEN h.head->>'kind'='snapshot' THEN (head_facts->(h.head->>'key_digest')->>'connection_id')::uuid END,
   CASE WHEN h.head->>'kind'='snapshot' THEN (head_facts->(h.head->>'key_digest')->>'position_count')::bigint END,
   h.effect_bytes,pg_catalog.encode(pg_catalog.sha256(h.effect_bytes),'hex'),plan_row.created_at
  FROM (SELECT value AS head,ordinal,wl_ingestion._canonical_v1(value) AS effect_bytes
   FROM pg_catalog.jsonb_array_elements(payload->'heads') WITH ORDINALITY j(value,ordinal)) h
  ORDER BY h.ordinal;
 END LOOP;
 IF EXISTS(SELECT 1 FROM wl_ingestion.source_revisions sr LEFT JOIN wl_ingestion.revision_bookings rb
   ON (rb.tenant_id,rb.portfolio_id,rb.revision_id)=(sr.tenant_id,sr.portfolio_id,sr.id)
   WHERE rb.revision_id IS NULL)
  OR (SELECT count(*) FROM wl_ingestion.revision_bookings)<>(SELECT count(*) FROM wl_ingestion.source_revisions) THEN
  RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid'; END IF;
 IF EXISTS(
  WITH expected AS (
   SELECT DISTINCT ON (ap.tenant_id,ap.portfolio_id,f.value->>'accepted_revision_id')
    ap.tenant_id,ap.portfolio_id,(f.value->>'accepted_revision_id')::uuid AS revision_id,
    (f.value->>'member_id')::uuid AS member_id,ap.id AS plan_id,ap.created_at AS plan_created_at,
    f.value AS fact,ap.data->'mappings' AS mappings
   FROM (SELECT a.id,a.tenant_id,a.portfolio_id,a.created_at,
     pg_catalog.convert_from(a.canonical_bytes,'UTF8')::jsonb AS data
     FROM wl_ingestion.accepted_plans a) ap
   CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(ap.data->'facts') WITH ORDINALITY f(value,ordinality)
   WHERE f.value->>'action'<>'duplicate'
   ORDER BY ap.tenant_id,ap.portfolio_id,f.value->>'accepted_revision_id',ap.created_at,ap.id,f.ordinality
  ), checked AS (
   SELECT e.*,rb.revision_id AS booked_revision,rb.member_id AS booked_member,rb.plan_id AS booked_plan,
    rb.plan_created_at AS booked_created,rb.fact_bytes,rb.account_target_bytes,rb.instrument_target_bytes,
    pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb AS source_typed
   FROM expected e
   LEFT JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=e.tenant_id AND rb.portfolio_id=e.portfolio_id
    AND rb.revision_id=e.revision_id
   JOIN wl_ingestion.source_revisions sr ON sr.tenant_id=e.tenant_id AND sr.portfolio_id=e.portfolio_id
    AND sr.id=e.revision_id
  )
  SELECT 1 FROM checked WHERE booked_revision IS NULL OR booked_member IS DISTINCT FROM member_id
   OR booked_plan IS DISTINCT FROM plan_id OR booked_created IS DISTINCT FROM plan_created_at
   OR fact_bytes IS DISTINCT FROM wl_ingestion._canonical_v1(fact)
   OR (fact->>'collection'='records' AND account_target_bytes IS DISTINCT FROM (
    SELECT wl_ingestion._canonical_v1(m.value->'target') FROM pg_catalog.jsonb_array_elements(mappings) m(value)
    WHERE m.value->>'member_id'=fact->>'member_id' AND m.value->>'entity_kind'='account'
     AND m.value->>'local_id'=source_typed->>'source_account_local_id' LIMIT 1))
   OR (fact->>'collection'='records' AND source_typed->>'record_type'='position'
    AND instrument_target_bytes IS DISTINCT FROM (
    SELECT wl_ingestion._canonical_v1(m.value->'target') FROM pg_catalog.jsonb_array_elements(mappings) m(value)
    WHERE m.value->>'member_id'=fact->>'member_id' AND m.value->>'entity_kind'='instrument'
     AND m.value->>'local_id'=source_typed->>'asset_local_id' LIMIT 1))
   OR (fact->>'collection'<>'records' AND (account_target_bytes IS NOT NULL OR instrument_target_bytes IS NOT NULL))
   OR (fact->>'collection'='records' AND source_typed->>'record_type'<>'position'
    AND instrument_target_bytes IS NOT NULL)) THEN
  RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid'; END IF;
 FOR portfolio_row IN SELECT DISTINCT tenant_id,portfolio_id FROM wl_ingestion.accepted_plans
  UNION SELECT DISTINCT tenant_id,portfolio_id FROM wl_ingestion.snapshot_heads LOOP
  WITH expected AS (HOLDINGS_SQL), actual AS (
   SELECT sh.key_digest,e.connection_id,e.position_count
   FROM wl_ingestion.snapshot_heads sh
   LEFT JOIN wl_ingestion.head_effects e ON e.tenant_id=sh.tenant_id AND e.portfolio_id=sh.portfolio_id
    AND e.kind='snapshot' AND e.key_digest=sh.key_digest AND e.next_revision_id=sh.latest_revision_id
   WHERE sh.tenant_id=portfolio_row.tenant_id AND sh.portfolio_id=portfolio_row.portfolio_id
    AND sh.fact_kind='holdings'
  )
  SELECT EXISTS(
   SELECT 1 FROM expected x FULL JOIN actual y USING(key_digest)
   WHERE x.key_digest IS NULL OR y.key_digest IS NULL
    OR x.connection_id IS DISTINCT FROM y.connection_id
    OR x.position_count IS DISTINCT FROM y.position_count OR x.connection_id IS NULL
  ) INTO mismatch;
  IF mismatch THEN RAISE EXCEPTION USING ERRCODE='P0001',MESSAGE='migration_target_invalid'; END IF;
 END LOOP;
END $import_scale_backfill$;""".replace('HEAD_FACTS_SQL', head_facts_sql).replace('HOLDINGS_SQL', holdings_sql)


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
        lambda: ingestion.immutable_ddl(closures=True, scale=True),
        lambda: ingestion.minimal_validator_ddl(bounded=True, scale=True),
        lambda: ingestion.admit_stage_ddl(scale=True),
        lambda: ingestion.plan_validator_ddl(closures=True, bounded=True, scale=True),
        lambda: ingestion.reference_validator_ddl(closures=True, scale=True),
        lambda: ingestion.effects_ddl(closures=True, scale=True),
        lambda: ingestion.read_plan_basis_ddl(closures=True, scale=True),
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
        ("after_validation", validation_ddl()),
        ("after_stale", stale_ddl()),
    )


def ddl(runtime_role, market_role, owner_role):
    return "\n".join(sql for _, sql in phases(runtime_role, market_role, owner_role) if sql.strip())
