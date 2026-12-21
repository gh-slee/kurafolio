"""Code-owned DDL for revision 0009_market_prices; no database access at import."""
import re

from . import preferences_schema as preferences
from . import validator_schema as validator

REVISION = "0009_market_prices"
PREDECESSOR = validator.REVISION
SCHEMA = "wl_market"
TABLES = ("quotes", "checks", "split_flags", "runner")
FUNCTIONS = validator.FUNCTIONS
MARKET_FUNCTIONS = ("request_refresh_v1", "acquire_lease_v1", "release_lease_v1", "begin_round_v1",
                    "finish_round_v1", "needed_listings_v1", "last_activity_v1")
RUNTIME_FUNCTIONS = ("request_refresh_v1",)
GUARDED = validator.GUARDED + len(MARKET_FUNCTIONS)

_DEFINITION = preferences._DEFINITION
_TOKEN = r'^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$'

SIGNATURES = {
    "request_refresh_v1": (),
    "acquire_lease_v1": ("uuid", "integer", "jsonb"),
    "release_lease_v1": ("uuid", "bigint"),
    "begin_round_v1": ("uuid", "bigint"),
    "finish_round_v1": ("uuid", "bigint", "bigint", "jsonb"),
    "needed_listings_v1": (),
    "last_activity_v1": (),
}
RETURNS = {name: ("timestamp with time zone" if name == "last_activity_v1" else "jsonb")
           for name in MARKET_FUNCTIONS}


def signature(name):
    if name not in SIGNATURES:
        raise ValueError("Unknown market function")
    return "wl_market." + name + "(" + ",".join(SIGNATURES[name]) + ")"


def inventory():
    """Describe the added schema objects, without changing predecessor oracles."""
    return {
        "schema": SCHEMA,
        "tables": list(TABLES),
        "functions": list(MARKET_FUNCTIONS),
        "runtime_functions": list(RUNTIME_FUNCTIONS),
        "guarded_functions": GUARDED,
    }


def schema_ddl():
    return "CREATE SCHEMA wl_market;\nREVOKE ALL ON SCHEMA wl_market FROM PUBLIC;\n"


def table_ddl():
    return r"""CREATE TABLE wl_market.quotes(
 listing_key text COLLATE "C" NOT NULL,
 kind text NOT NULL CHECK(kind IN ('security','crypto')),
 mic text COLLATE "C",
 symbol text COLLATE "C" NOT NULL,
 price numeric NOT NULL CHECK(price>0),
 price_token text COLLATE "C" NOT NULL,
 currency text COLLATE "C" NOT NULL CHECK(currency ~ '^[A-Z]{3}$'),
 as_of timestamptz NOT NULL,
 fetched_at timestamptz NOT NULL,
 source text COLLATE "C" NOT NULL CHECK(source ~ '^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$'),
 delay_class text NOT NULL CHECK(delay_class IN ('real_time','delayed','end_of_day')),
 evidence_sha256 text COLLATE "C" CHECK(evidence_sha256 ~ '^[0-9a-f]{64}$'),
 round bigint NOT NULL CHECK(round>0),
 recorded_at timestamptz NOT NULL,
 PRIMARY KEY(listing_key, as_of),
 CHECK(pg_catalog.isfinite(as_of) AND pg_catalog.isfinite(fetched_at) AND pg_catalog.isfinite(recorded_at)
       AND as_of <= fetched_at + interval '2 minutes'),
 CHECK((price_token ~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$')
       AND (CASE WHEN price_token ~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$'
                 THEN price_token::numeric = price ELSE false END)),
 CHECK((kind='security' AND mic ~ '^[A-Z0-9]{4}$' AND symbol ~ '^[A-Z0-9][A-Z0-9.-]{0,23}$'
        AND listing_key = mic||':'||symbol)
    OR (kind='crypto' AND mic IS NULL AND symbol ~ '^[A-Z0-9]{2,10}$'
        AND listing_key = 'CRYPTO:'||symbol||'-'||currency))
);
ALTER TABLE wl_market.quotes ENABLE ROW LEVEL SECURITY;
ALTER TABLE wl_market.quotes FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE wl_market.quotes FROM PUBLIC;

CREATE TABLE wl_market.checks(
 listing_key text COLLATE "C" PRIMARY KEY,
 kind text NOT NULL,
 mic text COLLATE "C",
 symbol text COLLATE "C" NOT NULL,
 status text NOT NULL CHECK(status IN ('fresh','stale','unavailable')),
 reason text COLLATE "C" CHECK(reason ~ '^[a-z][a-z0-9_]{0,47}$'),
 last_checked_at timestamptz NOT NULL,
 stale_since timestamptz,
 round bigint NOT NULL CHECK(round>0),
 CHECK(pg_catalog.isfinite(last_checked_at)),
 CHECK(stale_since IS NULL OR pg_catalog.isfinite(stale_since)),
 CHECK((status='fresh') = (reason IS NULL)),
 CHECK((status='stale') = (stale_since IS NOT NULL))
);
ALTER TABLE wl_market.checks ENABLE ROW LEVEL SECURITY;
ALTER TABLE wl_market.checks FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE wl_market.checks FROM PUBLIC;

CREATE TABLE wl_market.split_flags(
 listing_key text COLLATE "C" NOT NULL,
 before_as_of timestamptz NOT NULL,
 after_as_of timestamptz NOT NULL,
 factor_token text COLLATE "C" NOT NULL CHECK(factor_token ~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$'),
 detected_at timestamptz NOT NULL,
 PRIMARY KEY(listing_key, after_as_of),
 CHECK(pg_catalog.isfinite(before_as_of) AND pg_catalog.isfinite(after_as_of) AND pg_catalog.isfinite(detected_at)),
 CHECK(before_as_of < after_as_of)
);
ALTER TABLE wl_market.split_flags ENABLE ROW LEVEL SECURITY;
ALTER TABLE wl_market.split_flags FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE wl_market.split_flags FROM PUBLIC;

CREATE TABLE wl_market.runner(
 id smallint PRIMARY KEY CHECK(id=1),
 holder uuid,
 token bigint NOT NULL DEFAULT 0 CHECK(token>=0),
 lease_expires_at timestamptz,
 settings jsonb,
 next_round bigint NOT NULL DEFAULT 1 CHECK(next_round>0),
 running_round bigint,
 running_kind text CHECK(running_kind IN ('scheduled','manual')),
 manual_round bigint,
 manual_accepted_at timestamptz,
 last_manual_round bigint,
 completed_round bigint NOT NULL DEFAULT 0 CHECK(completed_round>=0),
 CHECK((running_round IS NULL) = (running_kind IS NULL)),
 CHECK((manual_round IS NULL) OR (manual_accepted_at IS NOT NULL)),
 CHECK(lease_expires_at IS NULL OR pg_catalog.isfinite(lease_expires_at)),
 CHECK(manual_accepted_at IS NULL OR pg_catalog.isfinite(manual_accepted_at))
);
INSERT INTO wl_market.runner(id) VALUES (1);
ALTER TABLE wl_market.runner ENABLE ROW LEVEL SECURITY;
ALTER TABLE wl_market.runner FORCE ROW LEVEL SECURITY;
REVOKE ALL ON TABLE wl_market.runner FROM PUBLIC;
"""


def guard_replacements():
    """Advance the revision literal in the 31 functions that 0008 leaves guarded."""
    old, new = f"'{PREDECESSOR}'", f"'{REVISION}'"
    text = validator.guard_replacements()
    definitions = list(_DEFINITION.finditer(text))
    if (len(definitions) != validator.GUARDED or len({m.group(1, 2) for m in definitions}) != validator.GUARDED
            or any(m.group().count(old) != 1 for m in definitions) or text.count(old) != validator.GUARDED):
        raise ValueError("Inherited guard provider changed")
    result = text.replace(old, new)
    if result.count(new) != validator.GUARDED or old in result:
        raise ValueError("Inherited guard provider changed")
    return result


def _ts(expression):
    return ("pg_catalog.to_char((" + expression +
            ") AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS.US\"Z\"')")


def _json_function(name, arguments, declarations, body):
    return (
        "CREATE FUNCTION wl_market." + name + "(" + arguments + ") RETURNS pg_catalog.jsonb "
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
        "REVOKE ALL ON FUNCTION " + signature(name) + " FROM PUBLIC;\n"
    )


def _request_refresh():
    body = (
        " SELECT * INTO r FROM wl_market.runner WHERE id=1 FOR UPDATE;\n"
        " n := pg_catalog.clock_timestamp();\n"
        " live := r.holder IS NOT NULL AND r.lease_expires_at IS NOT NULL"
        " AND r.lease_expires_at > n AND r.settings IS NOT NULL;\n"
        " running := r.running_round IS NOT NULL OR r.manual_round IS NOT NULL;\n"
        " IF NOT live THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('outcome','unavailable','round',NULL,"
        "'checked_at',NULL,'running',running);\n"
        " END IF;\n"
        " IF r.manual_round IS NOT NULL THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('outcome','joined','round',r.manual_round,"
        "'checked_at'," + _ts("r.manual_accepted_at") + ",'running',true);\n"
        " END IF;\n"
        " IF r.manual_accepted_at IS NOT NULL AND r.manual_accepted_at + "
        "(r.settings->>'manual_min_seconds')::pg_catalog.int4 * interval '1 second' > n THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('outcome','recent','round',r.last_manual_round,"
        "'checked_at'," + _ts("r.manual_accepted_at") + ",'running',running);\n"
        " END IF;\n"
        " UPDATE wl_market.runner SET manual_round=r.next_round, next_round=r.next_round+1,"
        " manual_accepted_at=n WHERE id=1;\n"
        " RETURN pg_catalog.jsonb_build_object('outcome','queued','round',r.next_round,"
        "'checked_at'," + _ts("n") + ",'running',true);"
    )
    return _json_function(
        "request_refresh_v1", "", " r wl_market.runner%ROWTYPE; n pg_catalog.timestamptz;\n"
        " live pg_catalog.bool; running pg_catalog.bool;", body)


def _acquire_lease():
    body = (
        " IF p_holder IS NULL OR p_seconds IS NULL OR p_seconds < 15 OR p_seconds > 300"
        " OR p_settings IS NULL OR pg_catalog.jsonb_typeof(p_settings) <> 'object' THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_config');\n"
        " END IF;\n"
        " IF (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(p_settings)) <> 1\n"
        "    OR NOT (p_settings ? 'manual_min_seconds')\n"
        "    OR pg_catalog.jsonb_typeof(p_settings->'manual_min_seconds') <> 'number'\n"
        "    OR (p_settings->>'manual_min_seconds') !~ '^(0|[1-9][0-9]*)$'\n"
        "    OR (p_settings->>'manual_min_seconds')::pg_catalog.int4 NOT BETWEEN 30 AND 3600 THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_config');\n"
        " END IF;\n"
        " SELECT * INTO r FROM wl_market.runner WHERE id=1 FOR UPDATE;\n"
        " n := pg_catalog.clock_timestamp();\n"
        " IF r.holder = p_holder AND r.lease_expires_at IS NOT NULL AND r.lease_expires_at > n THEN\n"
        "  UPDATE wl_market.runner SET lease_expires_at = n + p_seconds * interval '1 second',"
        " settings = p_settings WHERE id=1;\n"
        "  RETURN pg_catalog.jsonb_build_object('leader',true,'token',r.token,'now'," + _ts("n") + ");\n"
        " END IF;\n"
        " IF r.holder IS NULL OR r.lease_expires_at IS NULL OR r.lease_expires_at <= n THEN\n"
        "  UPDATE wl_market.runner SET holder=p_holder, token=r.token+1,"
        " lease_expires_at = n + p_seconds * interval '1 second', settings=p_settings,"
        " running_round=NULL, running_kind=NULL WHERE id=1;\n"
        "  RETURN pg_catalog.jsonb_build_object('leader',true,'token',r.token+1,'now'," + _ts("n") + ");\n"
        " END IF;\n"
        " RETURN pg_catalog.jsonb_build_object('leader',false);"
    )
    return _json_function(
        "acquire_lease_v1",
        "p_holder pg_catalog.uuid, p_seconds pg_catalog.int4, p_settings pg_catalog.jsonb",
        " r wl_market.runner%ROWTYPE; n pg_catalog.timestamptz;", body)


def _release_lease():
    body = (
        " IF p_holder IS NULL OR p_token IS NULL THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_config');\n"
        " END IF;\n"
        " SELECT * INTO r FROM wl_market.runner WHERE id=1 FOR UPDATE;\n"
        " IF r.holder = p_holder AND r.token = p_token THEN\n"
        "  UPDATE wl_market.runner SET holder=NULL, lease_expires_at=NULL WHERE id=1;\n"
        "  RETURN pg_catalog.jsonb_build_object('released',true);\n"
        " END IF;\n"
        " RETURN pg_catalog.jsonb_build_object('released',false);"
    )
    return _json_function(
        "release_lease_v1",
        "p_holder pg_catalog.uuid, p_token pg_catalog.int8",
        " r wl_market.runner%ROWTYPE;", body)


def _begin_round():
    body = (
        " SELECT * INTO r FROM wl_market.runner WHERE id=1 FOR UPDATE;\n"
        " n := pg_catalog.clock_timestamp();\n"
        " IF p_holder IS NULL OR p_token IS NULL OR r.holder IS DISTINCT FROM p_holder"
        " OR r.token IS DISTINCT FROM p_token OR r.lease_expires_at IS NULL"
        " OR r.lease_expires_at <= n THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('ok',false,'code','market_lease_lost');\n"
        " END IF;\n"
        " IF r.running_round IS NOT NULL THEN\n"
        "  RETURN pg_catalog.jsonb_build_object('ok',false,'code','market_round_running');\n"
        " END IF;\n"
        " IF r.manual_round IS NOT NULL THEN\n"
        "  UPDATE wl_market.runner SET running_round=r.manual_round, running_kind='manual' WHERE id=1;\n"
        "  RETURN pg_catalog.jsonb_build_object('round',r.manual_round,'kind','manual','now',"
        + _ts("n") + ");\n"
        " END IF;\n"
        " UPDATE wl_market.runner SET running_round=r.next_round, running_kind='scheduled',"
        " next_round=r.next_round+1 WHERE id=1;\n"
        " RETURN pg_catalog.jsonb_build_object('round',r.next_round,'kind','scheduled','now',"
        + _ts("n") + ");"
    )
    return _json_function(
        "begin_round_v1",
        "p_holder pg_catalog.uuid, p_token pg_catalog.int8",
        " r wl_market.runner%ROWTYPE; n pg_catalog.timestamptz;", body)


def _finish_round():
    body = r"""
 IF p_holder IS NULL OR p_token IS NULL OR p_round IS NULL OR p_results IS NULL
    OR pg_catalog.jsonb_typeof(p_results) <> 'array' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
 END IF;
 SELECT * INTO r FROM wl_market.runner WHERE id=1 FOR UPDATE;
 n := pg_catalog.clock_timestamp();
 IF r.holder IS DISTINCT FROM p_holder OR r.token IS DISTINCT FROM p_token
    OR r.lease_expires_at IS NULL OR r.lease_expires_at <= n
    OR r.running_round IS DISTINCT FROM p_round THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','market_lease_lost');
 END IF;
 IF pg_catalog.jsonb_array_length(p_results) > 5001 OR pg_catalog.octet_length(p_results::text) > 1048576 THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
 END IF;
 FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_results) LOOP
  IF pg_catalog.jsonb_typeof(item) <> 'object' OR NOT (item ? 'outcome') THEN
   IF pg_catalog.jsonb_typeof(item) = 'object' AND (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(item)) = 1
      AND (item ? 'flag') AND pg_catalog.jsonb_typeof(item->'flag') = 'object' THEN
    IF (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(item->'flag')) <> 4
       OR NOT ((item->'flag') ?& ARRAY['key','before_as_of','after_as_of','factor'])
       OR pg_catalog.jsonb_typeof(item->'flag'->'key') <> 'string'
       OR pg_catalog.jsonb_typeof(item->'flag'->'before_as_of') <> 'string'
       OR pg_catalog.jsonb_typeof(item->'flag'->'after_as_of') <> 'string'
       OR pg_catalog.jsonb_typeof(item->'flag'->'factor') <> 'string'
       OR (item->'flag'->>'key') !~ '^[A-Z0-9]{4}:[A-Z0-9][A-Z0-9.-]{0,23}$'
       OR (item->'flag'->>'before_as_of') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z$'
       OR (item->'flag'->>'after_as_of') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z$'
       OR (item->'flag'->>'factor') !~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$'
       OR (item->'flag'->>'factor')::numeric <= 0
       OR (item->'flag'->>'before_as_of')::pg_catalog.timestamptz >= (item->'flag'->>'after_as_of')::pg_catalog.timestamptz THEN
     RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
    END IF;
    CONTINUE;
   END IF;
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
  END IF;
  IF item->>'outcome' = 'quote' THEN
   IF (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(item)) <> 12
      OR (item - ARRAY['key','kind','mic','symbol','outcome','price','currency','as_of',
                       'fetched_at','source','delay_class','evidence_sha256']) <> '{}'::pg_catalog.jsonb
      OR NOT (item ?& ARRAY['key','kind','mic','symbol','outcome','price','currency','as_of',
                            'fetched_at','source','delay_class','evidence_sha256'])
      OR pg_catalog.jsonb_typeof(item->'key') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'price') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'currency') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'as_of') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'fetched_at') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'source') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'delay_class') <> 'string'
      OR (item->>'delay_class') NOT IN ('real_time','delayed','end_of_day')
      OR (item->>'price') !~ '^(0|[1-9][0-9]{0,37})(\.[0-9]{1,24})?$'
      OR (item->>'price')::numeric <= 0
      OR (item->>'currency') !~ '^[A-Z]{3}$'
      OR (item->>'as_of') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z$'
      OR (item->>'fetched_at') !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9:.+-]+Z$'
      OR (item->>'source') !~ '^[A-Za-z0-9][A-Za-z0-9 ._-]{0,63}$'
      OR NOT (item->'evidence_sha256' = 'null'::pg_catalog.jsonb
              OR (pg_catalog.jsonb_typeof(item->'evidence_sha256') = 'string'
                  AND (item->>'evidence_sha256') ~ '^[0-9a-f]{64}$'))
      OR (item->>'as_of')::pg_catalog.timestamptz > (item->>'fetched_at')::pg_catalog.timestamptz + interval '2 minutes'
      OR NOT ((item->>'kind' = 'security'
               AND pg_catalog.jsonb_typeof(item->'mic') = 'string'
               AND pg_catalog.jsonb_typeof(item->'symbol') = 'string'
               AND (item->>'mic') ~ '^[A-Z0-9]{4}$'
               AND (item->>'symbol') ~ '^[A-Z0-9][A-Z0-9.-]{0,23}$'
               AND (item->>'key') = (item->>'mic')||':'||(item->>'symbol'))
              OR (item->>'kind' = 'crypto'
                  AND item->'mic' = 'null'::pg_catalog.jsonb
                  AND pg_catalog.jsonb_typeof(item->'symbol') = 'string'
                  AND (item->>'symbol') ~ '^[A-Z0-9]{2,10}$'
                  AND (item->>'key') = 'CRYPTO:'||(item->>'symbol')||'-'||(item->>'currency'))) THEN
    RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
   END IF;
  ELSIF item->>'outcome' = 'failure' THEN
   IF (SELECT pg_catalog.count(*) FROM pg_catalog.jsonb_object_keys(item)) <> 6
      OR (item - ARRAY['key','kind','mic','symbol','outcome','reason']) <> '{}'::pg_catalog.jsonb
      OR NOT (item ?& ARRAY['key','kind','mic','symbol','outcome','reason'])
      OR pg_catalog.jsonb_typeof(item->'key') <> 'string'
      OR pg_catalog.jsonb_typeof(item->'reason') <> 'string'
      OR (item->>'reason') !~ '^[a-z][a-z0-9_]{0,47}$'
      OR pg_catalog.jsonb_typeof(item->'symbol') <> 'string'
      OR NOT ((item->>'kind' = 'security'
               AND pg_catalog.jsonb_typeof(item->'mic') = 'string'
               AND (item->>'mic') ~ '^[A-Z0-9]{4}$'
               AND (item->>'symbol') ~ '^[A-Z0-9][A-Z0-9.-]{0,23}$'
               AND (item->>'key') = (item->>'mic')||':'||(item->>'symbol'))
              OR (item->>'kind' = 'crypto'
                  AND item->'mic' = 'null'::pg_catalog.jsonb
                  AND (item->>'symbol') ~ '^[A-Z0-9]{2,10}$'
                  AND (item->>'key') = 'CRYPTO:'||(item->>'symbol')||'-USD')) THEN
    RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
   END IF;
  ELSE
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','invalid_results');
  END IF;
 END LOOP;

 quotes_count := 0;
 checks_count := 0;
 flags_count := 0;
 FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_results) LOOP
  IF item ? 'outcome' AND item->>'outcome' = 'quote' THEN
   INSERT INTO wl_market.quotes(listing_key,kind,mic,symbol,price,price_token,currency,as_of,fetched_at,
     source,delay_class,evidence_sha256,round,recorded_at)
   VALUES (item->>'key', item->>'kind',
     CASE WHEN item->>'kind' = 'crypto' THEN NULL ELSE item->>'mic' END,
     item->>'symbol', (item->>'price')::numeric, item->>'price', item->>'currency',
     (item->>'as_of')::timestamptz, (item->>'fetched_at')::timestamptz, item->>'source',
     item->>'delay_class', item->>'evidence_sha256', p_round, n)
   ON CONFLICT (listing_key, as_of) DO NOTHING;
   GET DIAGNOSTICS affected = ROW_COUNT;
   quotes_count := quotes_count + affected;
  END IF;
 END LOOP;
 FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(p_results) LOOP
  IF item ? 'outcome' AND item->>'outcome' = 'quote' THEN
   INSERT INTO wl_market.checks(listing_key,kind,mic,symbol,status,reason,last_checked_at,stale_since,round)
   VALUES (item->>'key', item->>'kind',
     CASE WHEN item->>'kind' = 'crypto' THEN NULL ELSE item->>'mic' END,
     item->>'symbol', 'fresh', NULL, n, NULL, p_round)
   ON CONFLICT (listing_key) DO UPDATE SET kind=EXCLUDED.kind, mic=EXCLUDED.mic,
     symbol=EXCLUDED.symbol, status='fresh', reason=NULL, stale_since=NULL,
     last_checked_at=EXCLUDED.last_checked_at, round=EXCLUDED.round;
   checks_count := checks_count + 1;
  ELSIF item ? 'outcome' AND item->>'outcome' = 'failure' THEN
   IF EXISTS (SELECT 1 FROM wl_market.quotes q WHERE q.listing_key = item->>'key') THEN
    INSERT INTO wl_market.checks(listing_key,kind,mic,symbol,status,reason,last_checked_at,stale_since,round)
    VALUES (item->>'key', item->>'kind',
      CASE WHEN item->>'kind' = 'crypto' THEN NULL ELSE item->>'mic' END,
      item->>'symbol', 'stale', item->>'reason', n, n, p_round)
    ON CONFLICT (listing_key) DO UPDATE SET kind=EXCLUDED.kind, mic=EXCLUDED.mic,
      symbol=EXCLUDED.symbol, status='stale', reason=EXCLUDED.reason,
      stale_since=COALESCE(wl_market.checks.stale_since, EXCLUDED.stale_since),
      last_checked_at=EXCLUDED.last_checked_at, round=EXCLUDED.round;
   ELSE
    INSERT INTO wl_market.checks(listing_key,kind,mic,symbol,status,reason,last_checked_at,stale_since,round)
    VALUES (item->>'key', item->>'kind',
      CASE WHEN item->>'kind' = 'crypto' THEN NULL ELSE item->>'mic' END,
      item->>'symbol', 'unavailable', item->>'reason', n, NULL, p_round)
    ON CONFLICT (listing_key) DO UPDATE SET kind=EXCLUDED.kind, mic=EXCLUDED.mic,
      symbol=EXCLUDED.symbol, status='unavailable', reason=EXCLUDED.reason,
      stale_since=NULL, last_checked_at=EXCLUDED.last_checked_at, round=EXCLUDED.round;
   END IF;
   checks_count := checks_count + 1;
  ELSIF item ? 'flag' THEN
   INSERT INTO wl_market.split_flags(listing_key,before_as_of,after_as_of,factor_token,detected_at)
   VALUES (item->'flag'->>'key', (item->'flag'->>'before_as_of')::pg_catalog.timestamptz,
     (item->'flag'->>'after_as_of')::pg_catalog.timestamptz, item->'flag'->>'factor', n)
   ON CONFLICT (listing_key, after_as_of) DO NOTHING;
   GET DIAGNOSTICS affected = ROW_COUNT;
   flags_count := flags_count + affected;
  END IF;
 END LOOP;
 UPDATE wl_market.runner SET completed_round = GREATEST(completed_round, p_round),
   running_round = NULL, running_kind = NULL,
   last_manual_round = CASE WHEN manual_round = p_round THEN p_round ELSE last_manual_round END,
   manual_round = CASE WHEN manual_round = p_round THEN NULL ELSE manual_round END
 WHERE id=1;
 RETURN pg_catalog.jsonb_build_object('quotes',quotes_count,'checks',checks_count,
   'split_flags',flags_count);
"""
    declarations = (
        " r wl_market.runner%ROWTYPE; n pg_catalog.timestamptz; item pg_catalog.jsonb;\n"
        " affected pg_catalog.int4; quotes_count pg_catalog.int4;"
        " checks_count pg_catalog.int4; flags_count pg_catalog.int4;"
    )
    return _json_function(
        "finish_round_v1",
        "p_holder pg_catalog.uuid, p_token pg_catalog.int8, p_round pg_catalog.int8, p_results pg_catalog.jsonb",
        declarations, body)


def _needed_listings():
    body = r"""
 out := '[]'::pg_catalog.jsonb;
 FOR head IN SELECT sh.tenant_id, sh.portfolio_id, sh.key_digest, sh.account_id, sh.account_version,
                    sh.scope_bytes, sh.latest_revision_id
             FROM wl_ingestion.snapshot_heads sh
             WHERE sh.fact_kind = 'holdings'
             ORDER BY sh.tenant_id, sh.portfolio_id, sh.key_digest LOOP
  SELECT a.id, a.role INTO account_row FROM wl_pg.accounts a
   WHERE a.tenant_id = head.tenant_id AND a.portfolio_id = head.portfolio_id
     AND a.id = head.account_id AND a.version = head.account_version;
  IF NOT FOUND OR account_row.role = 'funding' THEN
   CONTINUE;
  END IF;
  SELECT sr.id, sr.collection, sr.input_id, pg_catalog.convert_from(sr.typed_bytes,'UTF8')::pg_catalog.jsonb AS body
   INTO snap_row FROM wl_ingestion.source_revisions sr
   WHERE sr.tenant_id = head.tenant_id AND sr.portfolio_id = head.portfolio_id
     AND sr.id = head.latest_revision_id;
  IF NOT FOUND OR snap_row.collection <> 'snapshots' THEN
   CONTINUE;
  END IF;
  scope := pg_catalog.convert_from(head.scope_bytes,'UTF8')::pg_catalog.jsonb;
  IF scope IS NULL OR pg_catalog.jsonb_typeof(snap_row.body->'position_local_ids') <> 'array' THEN
   CONTINUE;
  END IF;
  FOR local_pos IN SELECT value AS local_id FROM pg_catalog.jsonb_array_elements_text(snap_row.body->'position_local_ids') LOOP
   SELECT pg_catalog.count(*), (pg_catalog.array_agg(l.source_revision_id))[1]
    INTO lineage_count, lineage_id
    FROM wl_ingestion.lineage l
    WHERE l.tenant_id = head.tenant_id AND l.portfolio_id = head.portfolio_id
      AND l.input_id = snap_row.input_id AND l.collection = 'records'
      AND l.local_id = local_pos.local_id;
   IF lineage_count <> 1 OR lineage_id IS NULL THEN
    CONTINUE;
   END IF;
   SELECT sr.id, sr.collection, pg_catalog.convert_from(sr.typed_bytes,'UTF8')::pg_catalog.jsonb AS body
    INTO revision_row FROM wl_ingestion.source_revisions sr
    WHERE sr.tenant_id = head.tenant_id AND sr.portfolio_id = head.portfolio_id
      AND sr.id = lineage_id;
   IF NOT FOUND OR revision_row.collection <> 'records'
      OR revision_row.body->>'record_type' IS DISTINCT FROM 'position' THEN
    CONTINUE;
   END IF;
   IF pg_catalog.jsonb_typeof(revision_row.body->'support'->'reasons') = 'array'
      AND pg_catalog.jsonb_array_length(revision_row.body->'support'->'reasons') > 0 THEN
    CONTINUE;
   END IF;
   fact_found := false;
   FOR plan_row IN SELECT ap.canonical_bytes
    FROM wl_ingestion.accepted_plans ap
    WHERE ap.tenant_id = head.tenant_id AND ap.portfolio_id = head.portfolio_id
    ORDER BY ap.created_at, ap.id LOOP
    plan_body := pg_catalog.convert_from(plan_row.canonical_bytes,'UTF8')::pg_catalog.jsonb;
    IF pg_catalog.jsonb_typeof(plan_body->'facts') <> 'array' THEN
     CONTINUE;
    END IF;
    FOR fact IN SELECT value FROM pg_catalog.jsonb_array_elements(plan_body->'facts') LOOP
     IF fact->>'accepted_revision_id' = lineage_id::text
        AND fact->>'action' IS DISTINCT FROM 'duplicate' THEN
      member := fact->>'member_id';
      fact_found := true;
      EXIT;
     END IF;
    END LOOP;
    IF fact_found THEN
     EXIT;
    END IF;
   END LOOP;
   IF NOT fact_found THEN
    CONTINUE;
   END IF;
   mapping_acc := NULL;
   mapping_inst := NULL;
   IF pg_catalog.jsonb_typeof(plan_body->'mappings') = 'array' THEN
    FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(plan_body->'mappings') LOOP
     IF mapping->>'member_id' = member AND mapping->>'entity_kind' = 'account'
        AND mapping->>'local_id' = revision_row.body->>'source_account_local_id' THEN
      mapping_acc := mapping;
     END IF;
     IF mapping->>'member_id' = member AND mapping->>'entity_kind' = 'instrument'
        AND mapping->>'local_id' = revision_row.body->>'asset_local_id' THEN
      mapping_inst := mapping;
     END IF;
    END LOOP;
   END IF;
   IF mapping_acc IS NULL OR mapping_inst IS NULL
      OR mapping_acc->'target'->>'id' IS DISTINCT FROM head.account_id::text THEN
    CONTINUE;
   END IF;
   IF pg_catalog.jsonb_typeof(mapping_inst->'target'->'id') IS DISTINCT FROM 'string'
      OR pg_catalog.jsonb_typeof(mapping_inst->'target'->'version') IS DISTINCT FROM 'string' THEN
    CONTINUE;
   END IF;
   SELECT i.id, i.kind, i.mic, i.ticker INTO inst_row FROM wl_pg.instruments i
    WHERE i.tenant_id = head.tenant_id AND i.portfolio_id = head.portfolio_id
      AND i.id = (mapping_inst->'target'->>'id')::pg_catalog.uuid
      AND i.version = mapping_inst->'target'->>'version';
   IF NOT FOUND OR inst_row.kind <> 'SECURITY' THEN
    CONTINUE;
   END IF;
   in_scope := false;
   IF scope->>'tag' = 'all' THEN
    in_scope := true;
   ELSIF scope->>'tag' = 'category' THEN
    in_scope := (scope->>'category' = inst_row.kind);
   ELSIF scope->>'tag' = 'instruments'
         AND pg_catalog.jsonb_typeof(scope->'instrument_ids') = 'array' THEN
    in_scope := EXISTS (SELECT 1 FROM pg_catalog.jsonb_array_elements_text(scope->'instrument_ids') x
                        WHERE x.value = inst_row.id::text);
   END IF;
   IF NOT in_scope THEN
    CONTINUE;
   END IF;
   IF inst_row.mic IS NOT NULL AND inst_row.ticker IS NOT NULL THEN
    mic_value := pg_catalog.upper(pg_catalog.btrim(inst_row.mic));
    symbol_value := pg_catalog.upper(pg_catalog.btrim(inst_row.ticker));
    IF mic_value ~ '^[A-Z0-9]{4}$' AND symbol_value ~ '^[A-Z0-9][A-Z0-9.-]{0,23}$' THEN
     out := out || pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object(
       'kind','security','mic',mic_value,'symbol',symbol_value));
    END IF;
   END IF;
  END LOOP;
 END LOOP;
 IF EXISTS (SELECT 1 FROM wl_pg.instruments i
            WHERE i.kind = 'CRYPTO'
              AND ((i.symbol = 'BTC' AND i.network = 'bitcoin')
                   OR (i.symbol = 'LBTC' AND i.network = 'liquid'))) THEN
  out := out || pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object(
    'kind','crypto','mic',NULL,'symbol','BTC'));
 END IF;
 SELECT COALESCE(pg_catalog.jsonb_agg(value), '[]'::pg_catalog.jsonb) INTO out FROM (
  SELECT value FROM (
   SELECT DISTINCT value, value->>'kind' AS kind_key,
          COALESCE(value->>'mic','') AS mic_key, value->>'symbol' AS symbol_key
   FROM pg_catalog.jsonb_array_elements(out)
  ) distinct_items
  ORDER BY kind_key, mic_key, symbol_key
  LIMIT 5000
 ) unique_items;
 RETURN out;
"""
    declarations = (
        " out pg_catalog.jsonb; head record; account_row record; snap_row record; scope pg_catalog.jsonb;\n"
        " local_pos record; lineage_count pg_catalog.int8; lineage_id pg_catalog.uuid; revision_row record;\n"
        " plan_row record; plan_body pg_catalog.jsonb; fact pg_catalog.jsonb; fact_found pg_catalog.bool;\n"
        " member pg_catalog.text; mapping pg_catalog.jsonb; mapping_acc pg_catalog.jsonb;\n"
        " mapping_inst pg_catalog.jsonb; inst_row record; in_scope pg_catalog.bool;\n"
        " mic_value pg_catalog.text; symbol_value pg_catalog.text;"
    )
    return _json_function("needed_listings_v1", "", declarations, body)


def _last_activity():
    return (
        "CREATE FUNCTION wl_market.last_activity_v1() RETURNS pg_catalog.timestamptz "
        "LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $market$\n"
        "DECLARE\n st wl_pg.instance_state%ROWTYPE; result pg_catalog.timestamptz;\n"
        "BEGIN\n"
        " SELECT * INTO st FROM wl_pg.instance_state WHERE id=1 FOR SHARE;\n"
        " IF st.id IS NULL OR NOT st.ready OR (SELECT pg_catalog.count(*)<>1 OR "
        "pg_catalog.max(version_num) IS DISTINCT FROM '" + REVISION + "' FROM wl_pg.alembic_version) THEN\n"
        "  RAISE EXCEPTION USING ERRCODE='P0001', MESSAGE='restore_required';\n"
        " END IF;\n"
        " SELECT max(s.last_activity) INTO result FROM wl_identity.sessions s\n"
        "  WHERE s.kind = 'authenticated' AND NOT s.revoked;\n"
        " RETURN result;\n"
        "END\n$market$;\n"
        "REVOKE ALL ON FUNCTION " + signature("last_activity_v1") + " FROM PUBLIC;\n"
    )


def function_ddl():
    return "\n".join((
        _request_refresh(), _acquire_lease(), _release_lease(), _begin_round(),
        _finish_round(), _needed_listings(), _last_activity(),
    ))


def policies_ddl(runtime_role, market_role, owner_role):
    roles = (runtime_role, market_role, owner_role)
    for role in roles:
        if (type(role) is not str or role == 'public'
                or not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', role, re.ASCII)):
            raise ValueError('Invalid migration role')
    if len(set(roles)) != 3:
        raise ValueError('Separate migration roles required')
    statements = []
    for name in TABLES:
        statements.extend([
            f'CREATE POLICY market_read ON wl_market.{name} FOR SELECT TO "{runtime_role}", "{market_role}" USING(true);',
            f'CREATE POLICY operator_scope ON wl_market.{name} TO "{owner_role}" USING(true) WITH CHECK(true);',
        ])
    return "\n".join(statements)


def phases(runtime_role, market_role, owner_role):
    return (
        ("after_schema", schema_ddl()),
        ("after_tables", table_ddl()),
        ("after_guards", guard_replacements()),
        ("after_functions", function_ddl()),
        ("after_policies", policies_ddl(runtime_role, market_role, owner_role)),
    )


def ddl(runtime_role, market_role, owner_role):
    return "\n".join(sql for _, sql in phases(runtime_role, market_role, owner_role))
