"""Code-owned DDL for revision 0012_market_fx; no database access at import."""
import re

from . import market_schema
from . import streams_schema

REVISION = "0012_market_fx"
PREDECESSOR = streams_schema.REVISION
FUNCTIONS = streams_schema.FUNCTIONS
GUARDED = streams_schema.GUARDED + 1
SCHEMA = "wl_market"
TABLES = ("fx_rates", "fx_checks")
MARKET_FUNCTIONS = market_schema.MARKET_FUNCTIONS + ("record_fx_v1",)
HELPER_FUNCTIONS = market_schema.HELPER_FUNCTIONS
HELPER_RETURNS = market_schema.HELPER_RETURNS
RUNTIME_FUNCTIONS = market_schema.RUNTIME_FUNCTIONS
SIGNATURES = {**market_schema.SIGNATURES, "record_fx_v1": ("uuid", "bigint", "jsonb")}
RETURNS = {**market_schema.RETURNS, "record_fx_v1": "jsonb"}
REPLACED = ()
BOC_BASES = ("USD", "TWD", "EUR", "GBP", "JPY", "AUD", "CHF", "HKD", "SGD", "CNY", "KRW")
ECB_QUOTES = ("USD", "GBP", "JPY", "AUD", "CHF", "HKD", "SGD", "CNY", "KRW")
_RATE_TOKEN = r"^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$"


def signature(name):
    if name not in SIGNATURES:
        raise ValueError("Unknown FX market function")
    return "wl_market." + name + "(" + ",".join(SIGNATURES[name]) + ")"


def inventory():
    """Describe the objects added by 0012 without changing predecessors."""
    return {
        "schema": SCHEMA,
        "tables": list(TABLES),
        "market_functions": ["record_fx_v1"],
        "guarded_functions": GUARDED,
        "functions_replaced": [],
    }


def _quoted(values):
    return ",".join("'" + value + "'" for value in values)


def table_ddl():
    boc_bases = _quoted(BOC_BASES)
    ecb_quotes = _quoted(ECB_QUOTES)
    return f"""CREATE TABLE wl_market.fx_rates(
 source text COLLATE "C" NOT NULL CHECK(source IN ('boc','ecb','cbc')),
 base text COLLATE "C" NOT NULL CHECK(base ~ '^[A-Z]{{3}}$'),
 quote text COLLATE "C" NOT NULL CHECK(quote ~ '^[A-Z]{{3}}$'),
 effective_date date NOT NULL,
 rate numeric NOT NULL CHECK(rate>0),
 rate_token text COLLATE "C" NOT NULL,
 source_url text COLLATE "C" NOT NULL CHECK(pg_catalog.length(source_url) BETWEEN 1 AND 1024),
 fetched_at timestamptz NOT NULL,
 evidence_sha256 text COLLATE "C" NOT NULL CHECK(evidence_sha256 ~ '^[0-9a-f]{{64}}$'),
 recorded_at timestamptz NOT NULL,
 PRIMARY KEY(source, base, quote, effective_date),
 CHECK(pg_catalog.isfinite(fetched_at) AND pg_catalog.isfinite(recorded_at)),
 CHECK((rate_token ~ '{_RATE_TOKEN}')
       AND (CASE WHEN rate_token ~ '{_RATE_TOKEN}' THEN rate_token::numeric = rate ELSE false END)),
 CHECK((source='boc' AND quote='CAD' AND base IN ({boc_bases}))
    OR (source='ecb' AND base='EUR' AND quote IN ({ecb_quotes}))
    OR (source='cbc' AND base='USD' AND quote='TWD'))
);
ALTER TABLE wl_market.fx_rates ENABLE ROW LEVEL SECURITY;
ALTER TABLE wl_market.fx_rates FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE wl_market.fx_rates FROM PUBLIC;

CREATE TABLE wl_market.fx_checks(
 source text COLLATE "C" PRIMARY KEY CHECK(source IN ('boc','ecb','cbc')),
 status text NOT NULL CHECK(status IN ('fresh','failed')),
 reason text COLLATE "C" CHECK(reason ~ '^[a-z][a-z0-9_]{{0,47}}$'),
 last_checked_at timestamptz NOT NULL,
 last_success_at timestamptz,
 CHECK(pg_catalog.isfinite(last_checked_at)),
 CHECK(last_success_at IS NULL OR pg_catalog.isfinite(last_success_at)),
 CHECK((status='fresh') = (reason IS NULL)),
 CHECK(status='failed' OR last_success_at IS NOT NULL)
);
ALTER TABLE wl_market.fx_checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE wl_market.fx_checks FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE wl_market.fx_checks FROM PUBLIC;
"""


def policies_ddl(runtime_role, market_role, owner_role):
    return market_schema.policies_ddl(runtime_role, market_role, owner_role, tables=TABLES)


def _record_fx():
    declarations = (
        " r_holder pg_catalog.uuid; r_token pg_catalog.int8; r_expires pg_catalog.timestamptz;\n"
        " n pg_catalog.timestamptz; item pg_catalog.jsonb; rate_item pg_catalog.jsonb;\n"
        " src pg_catalog.text; base_code pg_catalog.text; quote_code pg_catalog.text;\n"
        " token pg_catalog.text; checked_date pg_catalog.date; checked_at pg_catalog.timestamptz;\n"
        " seen_sources pg_catalog.text[]; rates_count pg_catalog.int4; checks_count pg_catalog.int4;\n"
        " affected pg_catalog.int4;"
    )
    body = r"""
 IF p_results IS NULL OR pg_catalog.jsonb_typeof(p_results) <> 'array' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
 END IF;
 IF pg_catalog.jsonb_array_length(p_results) NOT BETWEEN 1 AND 3
    OR pg_catalog.octet_length(p_results::text) > 262144 THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
 END IF;
 SELECT runner.holder, runner.token, runner.lease_expires_at INTO r_holder, r_token, r_expires
  FROM wl_market.runner AS runner WHERE runner.id=1 FOR UPDATE;
 n := pg_catalog.clock_timestamp();
 IF p_holder IS NULL OR p_token IS NULL OR r_holder IS DISTINCT FROM p_holder
    OR r_token IS DISTINCT FROM p_token OR r_expires IS NULL OR r_expires <= n THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','market_lease_lost');
 END IF;
 seen_sources := ARRAY[]::pg_catalog.text[];
 FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_results) LOOP
  IF pg_catalog.jsonb_typeof(item) <> 'object' THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
  END IF;
  src := item->>'source';
  IF src IS NULL OR src NOT IN ('boc','ecb','cbc') OR src = ANY(seen_sources) THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
  END IF;
  seen_sources := pg_catalog.array_append(seen_sources, src);
  IF item->>'status' = 'fresh' THEN
   IF (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(item)) <> 6
      OR NOT (item ?& ARRAY['source','status','source_url','fetched_at','evidence_sha256','rates'])
      OR (item - ARRAY['source','status','source_url','fetched_at','evidence_sha256','rates']) <> '{}'::pg_catalog.jsonb
      OR pg_catalog.jsonb_typeof(item->'source_url') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'fetched_at') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'evidence_sha256') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'rates') <> 'array'
      OR pg_catalog.length(item->>'source_url') NOT BETWEEN 1 AND 1024
      OR (item->>'evidence_sha256') !~ '^[0-9a-f]{64}$'
      OR (item->>'fetched_at') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z$' THEN
    RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
   END IF;
   BEGIN
    checked_at := (item->>'fetched_at')::pg_catalog.timestamptz;
   EXCEPTION WHEN others THEN
    RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
   END;
   IF NOT pg_catalog.isfinite(checked_at) THEN
    RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
   END IF;
   IF pg_catalog.jsonb_array_length(item->'rates') NOT BETWEEN 1 AND 200 THEN
    RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
   END IF;
   FOR rate_item IN SELECT value FROM pg_catalog.jsonb_array_elements(item->'rates') LOOP
    IF pg_catalog.jsonb_typeof(rate_item) <> 'object'
       OR (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(rate_item)) <> 4
       OR NOT (rate_item ?& ARRAY['base','quote','rate','effective_date'])
       OR (rate_item - ARRAY['base','quote','rate','effective_date']) <> '{}'::pg_catalog.jsonb
       OR pg_catalog.jsonb_typeof(rate_item->'base') <> 'string'
       OR pg_catalog.jsonb_typeof(rate_item->'quote') <> 'string'
       OR pg_catalog.jsonb_typeof(rate_item->'rate') <> 'string'
       OR pg_catalog.jsonb_typeof(rate_item->'effective_date') <> 'string' THEN
     RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
    END IF;
    base_code := rate_item->>'base';
    quote_code := rate_item->>'quote';
    token := rate_item->>'rate';
    IF base_code !~ '^[A-Z]{3}$' OR quote_code !~ '^[A-Z]{3}$'
       OR (rate_item->>'effective_date') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}$'
       OR token !~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$' THEN
     RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
    END IF;
    IF token::numeric <= 0 THEN
     RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
    END IF;
    IF NOT ((src='boc' AND quote_code='CAD' AND base_code IN ('USD','TWD','EUR','GBP','JPY','AUD','CHF','HKD','SGD','CNY','KRW'))
         OR (src='ecb' AND base_code='EUR' AND quote_code IN ('USD','GBP','JPY','AUD','CHF','HKD','SGD','CNY','KRW'))
         OR (src='cbc' AND base_code='USD' AND quote_code='TWD')) THEN
     RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
    END IF;
    BEGIN
     checked_date := (rate_item->>'effective_date')::pg_catalog.date;
    EXCEPTION WHEN others THEN
     RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
    END;
   END LOOP;
  ELSIF item->>'status' = 'failed' THEN
   IF (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(item)) <> 3
      OR NOT (item ?& ARRAY['source','status','reason'])
      OR (item - ARRAY['source','status','reason']) <> '{}'::pg_catalog.jsonb
      OR pg_catalog.jsonb_typeof(item->'reason') <> 'string'
      OR (item->>'reason') !~ '^[a-z][a-z0-9_]{0,47}$' THEN
    RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
   END IF;
  ELSE
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
  END IF;
 END LOOP;
 rates_count := 0;
 checks_count := 0;
 FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_results) LOOP
  src := item->>'source';
  IF item->>'status' = 'fresh' THEN
   FOR rate_item IN SELECT value FROM pg_catalog.jsonb_array_elements(item->'rates') LOOP
    INSERT INTO wl_market.fx_rates(source,base,quote,effective_date,rate,rate_token,source_url,
      fetched_at,evidence_sha256,recorded_at)
    VALUES (src, rate_item->>'base', rate_item->>'quote',
      (rate_item->>'effective_date')::pg_catalog.date, (rate_item->>'rate')::numeric,
      rate_item->>'rate', item->>'source_url', (item->>'fetched_at')::pg_catalog.timestamptz,
      item->>'evidence_sha256', n)
    ON CONFLICT (source,base,quote,effective_date) DO NOTHING;
    GET DIAGNOSTICS affected = ROW_COUNT;
    rates_count := rates_count + affected;
   END LOOP;
   INSERT INTO wl_market.fx_checks(source,status,reason,last_checked_at,last_success_at)
   VALUES (src, 'fresh', NULL, n, n)
   ON CONFLICT (source) DO UPDATE SET status='fresh', reason=NULL,
     last_checked_at=EXCLUDED.last_checked_at, last_success_at=EXCLUDED.last_success_at;
   checks_count := checks_count + 1;
  ELSE
   INSERT INTO wl_market.fx_checks(source,status,reason,last_checked_at,last_success_at)
   VALUES (src, 'failed', item->>'reason', n, NULL)
   ON CONFLICT (source) DO UPDATE SET status='failed', reason=EXCLUDED.reason,
     last_checked_at=EXCLUDED.last_checked_at;
   checks_count := checks_count + 1;
  END IF;
 END LOOP;
 RETURN pg_catalog.jsonb_build_object('ok',true,'rates',rates_count,'checks',checks_count);
"""
    return (
        "CREATE FUNCTION wl_market.record_fx_v1(p_holder pg_catalog.uuid, p_token pg_catalog.int8,"
        " p_results pg_catalog.jsonb) RETURNS pg_catalog.jsonb "
        "LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $market$\n"
        "DECLARE\n" + declarations + "\n"
        " st wl_pg.instance_state%ROWTYPE;\n"
        "BEGIN\n"
        " SELECT * INTO st FROM wl_pg.instance_state WHERE id=1 FOR SHARE;\n"
        " IF st.id IS NULL OR NOT st.ready OR (SELECT pg_catalog.count(*)<>1 OR "
        "pg_catalog.max(version_num) IS DISTINCT FROM '" + REVISION + "' FROM wl_pg.alembic_version) THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('ok',false,'code','restore_required');\n"
        " END IF;\n" + body + "\n"
        "END\n$market$;\n"
        "REVOKE ALL ON FUNCTION " + signature("record_fx_v1") + " FROM PUBLIC;\n"
    )


def function_ddl():
    return _record_fx()


def guard_replacements():
    """Advance the 38 inherited guards and add the guarded record_fx_v1."""
    old, new = f"'{PREDECESSOR}'", f"'{REVISION}'"
    inherited = streams_schema.guard_replacements()
    if inherited.count(old) != streams_schema.GUARDED:
        raise ValueError("Inherited guard provider changed")
    result = inherited.replace(old, new)
    if result.count(new) != streams_schema.GUARDED or old in result:
        raise ValueError("Inherited guard provider changed")
    record = _record_fx()
    if record.count(new) != 1 or record.count("CREATE FUNCTION ") != 1:
        raise ValueError("Market FX function provider changed")
    record = record.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)
    result = result + "\n" + record
    if result.count(new) != GUARDED or old in result:
        raise ValueError("Market FX function provider changed")
    return result


def phases(runtime_role, market_role, owner_role):
    return (
        ("after_tables", table_ddl()),
        ("after_replacement_guards", guard_replacements()),
        ("after_policies", policies_ddl(runtime_role, market_role, owner_role)),
        ("after_validation", streams_schema.validation_ddl()),
    )


def ddl(runtime_role, market_role, owner_role):
    return "\n".join(sql for _, sql in phases(runtime_role, market_role, owner_role) if sql.strip())
