"""Code-owned DDL for revision 0005_invite_status; no database access at import."""
import re

from . import identity_schema as identity
from . import ingestion_migration
from . import ingestion_schema as ingestion

REVISION = "0005_invite_status"
PREDECESSOR = ingestion.REVISION
SIGNATURES = {"invite_status_v1": ("text",)}
FUNCTIONS = 69
GUARDED = 28
STATES = ("usable", "expired", "revoked", "consumed")

_PREDECESSOR_LITERAL = "'" + PREDECESSOR + "'"
_REVISION_LITERAL = "'" + REVISION + "'"
_DEFINITION = re.compile(
    r"CREATE OR REPLACE FUNCTION (wl_identity|wl_sources|wl_ingestion)\.([a-z_0-9]+)\("
    r"[^;]*? AS (\$[a-z_]*\$).*?\3;", re.S,
)


def signature(name):
    return "wl_identity." + name + "(" + ",".join(SIGNATURES[name]) + ")"


def _replace_prefix(definition):
    return definition.replace("CREATE FUNCTION ", "CREATE OR REPLACE FUNCTION ", 1)


def predecessor_definitions():
    """Return the 28 revision-guarded 0004 definitions as replaceable text."""
    inherited = [m.group() for m in _DEFINITION.finditer(ingestion_migration.inherited_guard_replacements())]
    guards = [_replace_prefix(ingestion.user_guard_ddl()), _replace_prefix(ingestion.worker_guard_ddl())]
    definitions = inherited + guards
    names = {m.group(1, 2) for text in definitions for m in [_DEFINITION.search(text)] if m is not None}
    if len(inherited) != GUARDED - 2 or len(names) != GUARDED:
        raise ValueError("Inherited guard provider changed")
    return definitions


def guard_replacements():
    """Advance the revision literal in exactly the functions that carry it."""
    result = []
    for definition in predecessor_definitions():
        if definition.count(_PREDECESSOR_LITERAL) != 1:
            raise ValueError("Inherited guard provider changed")
        result.append(definition.replace(_PREDECESSOR_LITERAL, _REVISION_LITERAL))
    text = "\n".join(result)
    if text.count(_REVISION_LITERAL) != GUARDED or _PREDECESSOR_LITERAL in text:
        raise ValueError("Inherited guard provider changed")
    return text


def invite_status_ddl():
    """Render the anonymous gateway read of one invitation's state."""
    guard = identity.GUARD
    if guard.count("'0002_identity'") != 1:
        raise ValueError("Frozen identity guard changed")
    guard = guard.replace("'0002_identity'", _REVISION_LITERAL)
    # The answer is advisory: register_commit_v1 rechecks under FOR UPDATE, so the
    # invitation row is read without a lock and nothing but the clock row is written.
    body = (
        guard + identity.CLOCK + identity.validated_digest("p_digest")
        + "IF NOT a.bootstrap_closed THEN " + identity.fail("setup_required") + " END IF;\n"
        + "SELECT * INTO inv FROM wl_identity.invites WHERE token_digest=p_digest;\n"
        + "IF inv.id IS NULL THEN " + identity.fail("registration_rejected") + " END IF;\n"
        + "IF n<inv.created_at THEN " + identity.fail("instance_not_ready") + " END IF;\n"
        + "IF inv.status='issued' AND (inv.incarnation<>st.incarnation OR inv.epoch<>st.restore_epoch) THEN "
        + identity.fail("instance_not_ready") + " END IF;\n"
        + identity.success(
            "pg_catalog.jsonb_build_object('status',CASE WHEN inv.status='issued' THEN "
            "CASE WHEN n>=inv.expires_at THEN 'expired' ELSE 'usable' END ELSE inv.status END)")
        + "\n"
    )
    return (
        "CREATE FUNCTION wl_identity.invite_status_v1(p_digest pg_catalog.text) RETURNS pg_catalog.jsonb "
        "LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $identity$\nDECLARE\n"
        " st wl_pg.instance_state%ROWTYPE; a wl_identity.instance_auth_state%ROWTYPE;\n"
        " inv wl_identity.invites%ROWTYPE; n pg_catalog.timestamptz;\n"
        "BEGIN\n" + body + "END\n$identity$;\n"
        "REVOKE ALL ON FUNCTION " + signature("invite_status_v1") + " FROM PUBLIC;\n"
    )


def ddl():
    return guard_replacements() + "\n" + invite_status_ddl()
