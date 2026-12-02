"""Code-owned DDL for revision 0006_user_preferences; no database access at import."""
import re

from . import identity_schema as identity
from . import invite_status_schema as invite

REVISION = "0006_user_preferences"
PREDECESSOR = invite.REVISION
TABLE = "user_preferences"
SIGNATURES = {
    "read_preferences_v1": ("text", "bigint"),
    "write_preferences_v1": ("text", "bigint", "bigint", "text", "text", "text"),
}
FUNCTIONS = invite.FUNCTIONS + len(SIGNATURES)
GUARDED = invite.GUARDED + 1
MAXIMUM = 9007199254740991
DEFAULTS_JSON = '{"locale":"en-CA","time_zone":"UTC","reporting_currency":"CAD","revision":0}'

# Frozen from the PG18 synthetic installation, never computed at startup. They cover the
# constraint and column rows of wl_identity.user_preferences in the form
# migration._identity_target_inventory hashes them.
EXPECTED_CONSTRAINTS_SHA256 = "4b7de4d8b9ab6131cda4e851033ce0bdfcbda9b8b52512707c40c3909f4628db"
EXPECTED_COLUMNS_SHA256 = "ffead16c4d314fecb9518be83695f1966dfcb7d70660c1033cfdf2caeea76336"

_PREDECESSOR_LITERAL = "'" + PREDECESSOR + "'"
_REVISION_LITERAL = "'" + REVISION + "'"
_DEFINITION = re.compile(
    r"CREATE OR REPLACE FUNCTION (wl_identity|wl_sources|wl_ingestion)\.([a-z_0-9]+)\("
    r"[^;]*? AS (\$[a-z_]*\$).*?\3;", re.S,
)

_TYPES = {"bigint": "int8"}


def signature(name):
    return "wl_identity." + name + "(" + ",".join(SIGNATURES[name]) + ")"


def table_ddl():
    return """CREATE TABLE wl_identity.user_preferences(
 user_id uuid NOT NULL,
 locale text COLLATE "C" NOT NULL,
 time_zone text COLLATE "C" NOT NULL,
 reporting_currency text COLLATE "C" NOT NULL,
 revision bigint NOT NULL,
 updated_at timestamptz NOT NULL,
 CONSTRAINT user_preferences_pkey PRIMARY KEY(user_id),
 CONSTRAINT user_preferences_user_fkey FOREIGN KEY(user_id) REFERENCES wl_identity.users(id),
 CONSTRAINT user_preferences_locale_format CHECK(locale ~ '^[a-z]{2}-[A-Z]{2}$'),
 CONSTRAINT user_preferences_zone_format CHECK(length(time_zone) BETWEEN 1 AND 64
   AND time_zone ~ '^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$'),
 CONSTRAINT user_preferences_currency_format CHECK(reporting_currency ~ '^[A-Z]{3}$'),
 CONSTRAINT user_preferences_revision_range CHECK(revision BETWEEN 1 AND 9007199254740991),
 CONSTRAINT user_preferences_updated_finite CHECK(pg_catalog.isfinite(updated_at))
);
REVOKE ALL ON TABLE wl_identity.user_preferences FROM PUBLIC;
"""


def guard_replacements():
    """Advance the revision literal in the 29 functions that 0005 leaves guarded."""
    definitions = [m.group() for m in _DEFINITION.finditer(invite.guard_replacements())]
    created = invite.invite_status_ddl()
    if created.count("CREATE FUNCTION ") != 1:
        raise ValueError("Inherited guard provider changed")
    definitions.append(created.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1))
    names = set()
    for text in definitions:
        found = _DEFINITION.search(text)
        if found is None:
            raise ValueError("Inherited guard provider changed")
        names.add(found.group(1, 2))
    if len(definitions) != GUARDED or len(names) != GUARDED:
        raise ValueError("Inherited guard provider changed")
    result = []
    for text in definitions:
        if text.count(_PREDECESSOR_LITERAL) != 1:
            raise ValueError("Inherited guard provider changed")
        result.append(text.replace(_PREDECESSOR_LITERAL, _REVISION_LITERAL))
    joined = "\n".join(result)
    if joined.count(_REVISION_LITERAL) != GUARDED or _PREDECESSOR_LITERAL in joined:
        raise ValueError("Inherited guard provider changed")
    return joined


def _guard():
    if identity.GUARD.count("'0002_identity'") != 1:
        raise ValueError("Frozen identity guard changed")
    return identity.GUARD.replace("'0002_identity'", _REVISION_LITERAL)


def _prologue():
    """The shared start: guard, session, user, clock and credential checks."""
    return (_guard() + identity.session_user("p_digest") + identity.session_lock("p_digest")
            + identity.CLOCK + identity.check_user(version="p_version") + identity.check_session()
            + "IF ss.user_id<>u.id OR ss.credential_version<>u.credential_version THEN "
            + identity.fail("session_changed") + " END IF;\n")


def _function(name, arguments, body):
    return (
        "CREATE FUNCTION wl_identity." + name + "(" + arguments + ") RETURNS pg_catalog.jsonb "
        "LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $identity$\nDECLARE\n"
        " st wl_pg.instance_state%ROWTYPE; a wl_identity.instance_auth_state%ROWTYPE;\n"
        " u wl_identity.users%ROWTYPE; ss wl_identity.sessions%ROWTYPE;\n"
        " n pg_catalog.timestamptz; uid pg_catalog.uuid;\n"
        " pr wl_identity.user_preferences%ROWTYPE;\n"
        "BEGIN\n" + body + "END\n$identity$;\n"
        "REVOKE ALL ON FUNCTION " + signature(name) + " FROM PUBLIC;\n"
    )


def _value(revision):
    return ("pg_catalog.jsonb_build_object('locale',pr.locale,'time_zone',pr.time_zone,"
            "'reporting_currency',pr.reporting_currency,'revision'," + revision + ")")


def read_ddl():
    body = (
        _prologue()
        + "SELECT * INTO pr FROM wl_identity.user_preferences WHERE user_id=u.id;\n"
        + "IF pr.user_id IS NULL THEN " + identity.success("'" + DEFAULTS_JSON + "'::pg_catalog.jsonb")
        + " END IF;\n"
        + identity.success(_value("pr.revision")) + "\n"
    )
    return _function("read_preferences_v1", "p_digest pg_catalog.text, p_version pg_catalog.int8", body)


def write_ddl():
    body = (
        _prologue()
        + "IF p_expected IS NULL OR p_locale IS NULL OR p_zone IS NULL OR p_currency IS NULL OR p_expected<0 "
        "OR p_locale !~ '^[a-z]{2}-[A-Z]{2}$' OR p_currency !~ '^[A-Z]{3}$' OR pg_catalog.length(p_zone)>64 "
        "OR p_zone !~ '^[A-Za-z0-9_+-]+(/[A-Za-z0-9_+-]+)*$' THEN "
        + identity.fail("instance_not_ready") + " END IF;\n"
        + "SELECT * INTO pr FROM wl_identity.user_preferences WHERE user_id=u.id FOR UPDATE;\n"
        + "IF COALESCE(pr.revision,0)<>p_expected THEN " + identity.fail("revision_conflict") + " END IF;\n"
        + "IF p_expected>=" + str(MAXIMUM) + " THEN " + identity.fail("instance_not_ready") + " END IF;\n"
        + "IF pr.user_id IS NULL THEN\n"
        " INSERT INTO wl_identity.user_preferences(user_id,locale,time_zone,reporting_currency,revision,updated_at)"
        " VALUES(u.id,p_locale,p_zone,p_currency,1,n);\n"
        "ELSE\n"
        " UPDATE wl_identity.user_preferences SET locale=p_locale,time_zone=p_zone,reporting_currency=p_currency,"
        "revision=revision+1,updated_at=n WHERE user_id=u.id;\n"
        "END IF;\n"
        + identity.success("pg_catalog.jsonb_build_object('locale',p_locale,'time_zone',p_zone,"
                           "'reporting_currency',p_currency,'revision',p_expected+1)") + "\n"
    )
    return _function(
        "write_preferences_v1",
        "p_digest pg_catalog.text, p_version pg_catalog.int8, p_expected pg_catalog.int8, "
        "p_locale pg_catalog.text, p_zone pg_catalog.text, p_currency pg_catalog.text", body)


def function_ddl():
    return read_ddl() + "\n" + write_ddl()


def ddl():
    return table_ddl() + "\n" + guard_replacements() + "\n" + function_ddl()
