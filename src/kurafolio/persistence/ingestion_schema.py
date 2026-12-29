"""Code-owned storage inventory for the explicit ingestion profile.

This provider is under implementation. Table fragments alone are not an operator
migration or a runnable ingestion profile. Default services and old providers do
not import or activate it. Full migration must install and verify the complete
function, policy and trigger inventory before granting any application access.
"""
from __future__ import annotations

import hashlib
import json
import re

from . import identity_schema as _identity

SCHEMA = "wl_ingestion"
REVISION = "0004_ingestion"
PREDECESSOR = "0003_source_lifecycle"

_TABLES = (
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"accepted_generation","nullable":false,"type":"bigint"},{"name":"mapping_generation","nullable":false,"type":"bigint"},{"name":"control_generation","nullable":false,"type":"bigint"}],"immutable":false,"name":"roots","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"actor_user_id","nullable":false,"type":"uuid"},{"name":"creation_operation_id","nullable":false,"type":"uuid"},{"name":"request_digest","nullable":false,"type":"text"},{"name":"incarnation","nullable":false,"type":"uuid"},{"name":"restore_epoch","nullable":false,"type":"bigint"},{"name":"realm_digest","nullable":false,"type":"text"},{"name":"state","nullable":false,"type":"text"},{"name":"revision","nullable":false,"type":"bigint"},{"name":"created_at","nullable":false,"type":"timestamptz"},{"name":"expires_at","nullable":false,"type":"timestamptz"},{"name":"member_count","nullable":false,"type":"integer"},{"name":"reserved_bytes","nullable":false,"type":"bigint"},{"name":"receipt_id","nullable":true,"type":"uuid"},{"name":"cleanup_state","nullable":false,"type":"text"},{"name":"prepare_session_digest","nullable":true,"type":"text"},{"name":"prepare_credential_version","nullable":true,"type":"bigint"}],"immutable":false,"name":"sets","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"set_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"ordinal","nullable":false,"type":"integer"},{"name":"connection_id","nullable":false,"type":"uuid"},{"name":"connection_version","nullable":false,"type":"text"},{"name":"installation_id","nullable":false,"type":"text"},{"name":"format_version","nullable":false,"type":"text"},{"name":"context_digest","nullable":false,"type":"text"},{"name":"context_bytes","nullable":true,"type":"bytea"},{"name":"raw_digest","nullable":true,"type":"text"},{"name":"raw_bytes","nullable":true,"type":"bigint"},{"name":"state","nullable":false,"type":"text"},{"name":"error_code","nullable":true,"type":"text"},{"name":"stage_digest","nullable":true,"type":"text"},{"name":"fence","nullable":false,"type":"bigint"},{"name":"connection_generation","nullable":false,"type":"bigint"},{"name":"enablement_generation","nullable":false,"type":"bigint"},{"name":"availability_generation","nullable":false,"type":"bigint"},{"name":"wrapper_profile_digest","nullable":false,"type":"text"},{"name":"raw_deadline","nullable":true,"type":"timestamptz"}],"immutable":false,"name":"members","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","set_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"set_id","nullable":false,"type":"uuid"},{"name":"member_id","nullable":true,"type":"uuid"},{"name":"work_kind","nullable":false,"type":"text"},{"name":"attempt","nullable":false,"type":"bigint"},{"name":"fence","nullable":false,"type":"bigint"},{"name":"worker_id","nullable":false,"type":"uuid"},{"name":"token_digest","nullable":true,"type":"text"},{"name":"session_digest","nullable":false,"type":"text"},{"name":"credential_version","nullable":false,"type":"bigint"},{"name":"incarnation","nullable":false,"type":"uuid"},{"name":"restore_epoch","nullable":false,"type":"bigint"},{"name":"created_at","nullable":false,"type":"timestamptz"},{"name":"expires_at","nullable":false,"type":"timestamptz"},{"name":"state","nullable":false,"type":"text"},{"name":"claim_request_id","nullable":true,"type":"uuid"},{"name":"claim_request_digest","nullable":true,"type":"text"},{"name":"last_request_id","nullable":true,"type":"uuid"},{"name":"last_request_digest","nullable":true,"type":"text"},{"name":"last_result_bytes","nullable":true,"type":"bytea"},{"name":"raw_slot","nullable":true,"type":"text"},{"name":"cleanup_proof_bytes","nullable":true,"type":"bytea"},{"name":"prepare_set_revision","nullable":true,"type":"bigint"},{"name":"prepare_accepted_generation","nullable":true,"type":"bigint"},{"name":"prepare_mapping_generation","nullable":true,"type":"bigint"},{"name":"prepare_control_generation","nullable":true,"type":"bigint"}],"immutable":false,"name":"leases","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"set_id","nullable":false,"type":"uuid"},{"name":"member_id","nullable":false,"type":"uuid"},{"name":"digest","nullable":false,"type":"text"},{"name":"codec","nullable":false,"type":"text"},{"name":"minimal_bytes","nullable":false,"type":"bytea"},{"name":"created_at","nullable":false,"type":"timestamptz"},{"name":"purge_at","nullable":false,"type":"timestamptz"}],"immutable":false,"name":"stages","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","set_id","member_id","digest"],"purgeable_transient":true,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"set_id","nullable":false,"type":"uuid"},{"name":"revision","nullable":false,"type":"bigint"},{"name":"request_digest","nullable":false,"type":"text"},{"name":"canonical_bytes","nullable":false,"type":"bytea"},{"name":"digest","nullable":false,"type":"text"},{"name":"created_at","nullable":false,"type":"timestamptz"},{"name":"purge_at","nullable":false,"type":"timestamptz"}],"immutable":false,"name":"decisions","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","set_id","revision"],"purgeable_transient":true,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"set_id","nullable":false,"type":"uuid"},{"name":"set_revision","nullable":false,"type":"bigint"},{"name":"decision_revision","nullable":false,"type":"bigint"},{"name":"plan_bytes","nullable":true,"type":"bytea"},{"name":"plan_digest","nullable":true,"type":"text"},{"name":"expected_accepted_generation","nullable":false,"type":"bigint"},{"name":"expected_mapping_generation","nullable":false,"type":"bigint"},{"name":"expected_control_generation","nullable":false,"type":"bigint"},{"name":"incarnation","nullable":false,"type":"uuid"},{"name":"restore_epoch","nullable":false,"type":"bigint"},{"name":"realm_digest","nullable":false,"type":"text"},{"name":"expires_at","nullable":false,"type":"timestamptz"},{"name":"created_at","nullable":false,"type":"timestamptz"},{"name":"purge_at","nullable":false,"type":"timestamptz"},{"name":"review_bytes","nullable":false,"type":"bytea"},{"name":"review_digest","nullable":false,"type":"text"}],"immutable":false,"name":"previews","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":true,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"codec","nullable":false,"type":"text"},{"name":"canonical_bytes","nullable":false,"type":"bytea"},{"name":"digest","nullable":false,"type":"text"},{"name":"raw_digest","nullable":false,"type":"text"},{"name":"discovery_digest","nullable":false,"type":"text"},{"name":"installation_id","nullable":false,"type":"text"},{"name":"created_at","nullable":false,"type":"timestamptz"}],"immutable":true,"name":"accepted_inputs","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"preview_id","nullable":false,"type":"uuid"},{"name":"codec","nullable":false,"type":"text"},{"name":"canonical_bytes","nullable":false,"type":"bytea"},{"name":"digest","nullable":false,"type":"text"},{"name":"receipt_id","nullable":false,"type":"uuid"},{"name":"created_at","nullable":false,"type":"timestamptz"}],"immutable":true,"name":"accepted_plans","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"source_key","nullable":false,"type":"text"},{"name":"source_revision","nullable":false,"type":"text"},{"name":"financial_digest","nullable":false,"type":"text"},{"name":"source_change","nullable":false,"type":"text"},{"name":"accepted_change","nullable":false,"type":"text"},{"name":"parent_id","nullable":true,"type":"uuid"},{"name":"input_id","nullable":false,"type":"uuid"},{"name":"collection","nullable":false,"type":"text"},{"name":"local_id","nullable":false,"type":"text"},{"name":"typed_bytes","nullable":false,"type":"bytea"},{"name":"typed_digest","nullable":false,"type":"text"},{"name":"created_at","nullable":false,"type":"timestamptz"}],"immutable":true,"name":"source_revisions","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"economic_group_id","nullable":false,"type":"uuid"},{"name":"revision_id","nullable":false,"type":"uuid"},{"name":"active","nullable":false,"type":"boolean"}],"immutable":false,"name":"activity_heads","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","economic_group_id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"key_digest","nullable":false,"type":"text"},{"name":"account_id","nullable":false,"type":"uuid"},{"name":"account_version","nullable":false,"type":"text"},{"name":"fact_kind","nullable":false,"type":"text"},{"name":"scope_bytes","nullable":false,"type":"bytea"},{"name":"latest_revision_id","nullable":false,"type":"uuid"},{"name":"complete_base_revision_id","nullable":true,"type":"uuid"}],"immutable":false,"name":"snapshot_heads","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","key_digest"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"revision","nullable":false,"type":"bigint"},{"name":"connection_id","nullable":false,"type":"uuid"},{"name":"source_key","nullable":false,"type":"text"},{"name":"entity_kind","nullable":false,"type":"text"},{"name":"entity_id","nullable":false,"type":"uuid"},{"name":"entity_version","nullable":false,"type":"text"},{"name":"evidence_digest","nullable":false,"type":"text"},{"name":"plan_id","nullable":false,"type":"uuid"},{"name":"account_id","nullable":true,"type":"uuid"},{"name":"account_version","nullable":true,"type":"text"},{"name":"instrument_id","nullable":true,"type":"uuid"},{"name":"instrument_version","nullable":true,"type":"text"},{"name":"issuer_id","nullable":true,"type":"uuid"},{"name":"issuer_version","nullable":true,"type":"text"}],"generated_columns":{"entity_id":"coalesce(account_id,instrument_id,issuer_id)","entity_version":"coalesce(account_version,instrument_version,issuer_version)"},"immutable":true,"name":"mappings","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id","revision"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"revision","nullable":false,"type":"bigint"},{"name":"left_revision_id","nullable":false,"type":"uuid"},{"name":"right_revision_id","nullable":true,"type":"uuid"},{"name":"decision_kind","nullable":false,"type":"text"},{"name":"evidence_reference","nullable":false,"type":"text"},{"name":"evidence_digest","nullable":false,"type":"text"},{"name":"plan_id","nullable":false,"type":"uuid"}],"immutable":true,"name":"authority_links","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id","revision"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"source_revision_id","nullable":false,"type":"uuid"},{"name":"raw_digest","nullable":false,"type":"text"},{"name":"installation_id","nullable":false,"type":"text"},{"name":"evidence_digest","nullable":false,"type":"text"},{"name":"input_id","nullable":false,"type":"uuid"},{"name":"collection","nullable":false,"type":"text"},{"name":"local_id","nullable":false,"type":"text"},{"name":"source_claim_bytes","nullable":false,"type":"bytea"}],"immutable":true,"name":"lineage","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","source_revision_id","input_id","collection","local_id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"incarnation","nullable":false,"type":"uuid"},{"name":"restore_epoch","nullable":false,"type":"bigint"},{"name":"operation_id","nullable":false,"type":"uuid"},{"name":"operation_kind","nullable":false,"type":"text"},{"name":"request_digest","nullable":false,"type":"text"},{"name":"preview_id","nullable":true,"type":"uuid"},{"name":"accepted_plan_id","nullable":true,"type":"uuid"},{"name":"plan_digest","nullable":true,"type":"text"},{"name":"result_bytes","nullable":false,"type":"bytea"},{"name":"created_at","nullable":false,"type":"timestamptz"}],"immutable":true,"name":"receipts","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"receipt_id","nullable":false,"type":"uuid"},{"name":"action","nullable":false,"type":"text"},{"name":"before_accepted_generation","nullable":false,"type":"bigint"},{"name":"after_accepted_generation","nullable":false,"type":"bigint"},{"name":"before_mapping_generation","nullable":false,"type":"bigint"},{"name":"after_mapping_generation","nullable":false,"type":"bigint"},{"name":"created_at","nullable":false,"type":"timestamptz"}],"immutable":true,"name":"audit","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"id","nullable":false,"type":"uuid"},{"name":"receipt_id","nullable":false,"type":"uuid"},{"name":"version","nullable":false,"type":"smallint"},{"name":"type","nullable":false,"type":"text"},{"name":"accepted_generation","nullable":false,"type":"bigint"},{"name":"plan_digest","nullable":false,"type":"text"},{"name":"payload_bytes","nullable":false,"type":"bytea"},{"name":"payload_digest","nullable":false,"type":"text"},{"name":"created_at","nullable":false,"type":"timestamptz"},{"name":"dispatched_at","nullable":true,"type":"timestamptz"}],"immutable":false,"name":"outbox","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","id"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"tenant_id","nullable":false,"type":"uuid"},{"name":"portfolio_id","nullable":false,"type":"uuid"},{"name":"bucket","nullable":false,"type":"text"},{"name":"window_start","nullable":false,"type":"timestamptz"},{"name":"used_count","nullable":false,"type":"bigint"},{"name":"reserved_bytes","nullable":false,"type":"bigint"},{"name":"lease_count","nullable":false,"type":"bigint"},{"name":"outstanding_sets","nullable":false,"type":"bigint"}],"immutable":false,"name":"quotas","policies":["runtime_scope","operator_scope"],"primary_key":["tenant_id","portfolio_id","bucket"],"purgeable_transient":false,"rls":"ENABLED_AND_FORCED","scope":"tenant"}',
    '{"columns":[{"name":"id","nullable":false,"type":"smallint"},{"name":"wrapper_catalog_bytes","nullable":false,"type":"bytea"},{"name":"wrapper_catalog_digest","nullable":false,"type":"text"},{"name":"runtime_profile_digest","nullable":false,"type":"text"},{"name":"ready","nullable":false,"type":"boolean"}],"immutable":false,"name":"instance_state","policies":[],"primary_key":["id"],"purgeable_transient":false,"rls":"NO_APP_RAW_ACCESS","scope":"instance"}',
    '{"columns":[{"name":"bucket","nullable":false,"type":"text"},{"name":"window_start","nullable":false,"type":"timestamptz"},{"name":"used_count","nullable":false,"type":"bigint"},{"name":"reserved_bytes","nullable":false,"type":"bigint"},{"name":"lease_count","nullable":false,"type":"bigint"},{"name":"outstanding_sets","nullable":false,"type":"bigint"}],"immutable":false,"name":"instance_budgets","policies":[],"primary_key":["bucket"],"purgeable_transient":false,"rls":"NO_APP_RAW_ACCESS","scope":"instance"}',
    '{"columns":[{"name":"id","nullable":false,"type":"uuid"},{"name":"login_role","nullable":false,"type":"name"},{"name":"peer_identity","nullable":false,"type":"text"},{"name":"enabled","nullable":false,"type":"boolean"},{"name":"credential_epoch","nullable":false,"type":"bigint"}],"immutable":false,"name":"workers","policies":[],"primary_key":["id"],"purgeable_transient":false,"rls":"NO_APP_RAW_ACCESS","scope":"instance"}',
)

_FOREIGN_KEYS = (
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"roots_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"roots","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"sets_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"sets","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"members_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"members","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"leases_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"leases","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"stages_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"stages","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"decisions_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"decisions","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"previews_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"previews","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"accepted_inputs_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"accepted_inputs","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"accepted_plans_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"accepted_plans","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"source_revisions_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"source_revisions","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"activity_heads_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"activity_heads","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"snapshot_heads_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"snapshot_heads","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"mappings_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"mappings","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"authority_links_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"authority_links","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"lineage_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"lineage","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"receipts_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"receipts","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"audit_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"audit","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"outbox_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"outbox","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id"],"deferrable_initially_deferred":true,"name":"quotas_portfolio_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"quotas","target":"wl_pg.portfolios","target_columns":["tenant_id","portfolio_id"]}',
    '{"columns":["tenant_id","portfolio_id","set_id"],"deferrable_initially_deferred":true,"name":"members_set_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"members","target":"wl_ingestion.sets","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","set_id"],"deferrable_initially_deferred":true,"name":"leases_set_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"leases","target":"wl_ingestion.sets","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","set_id"],"deferrable_initially_deferred":true,"name":"stages_set_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"stages","target":"wl_ingestion.sets","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","set_id"],"deferrable_initially_deferred":true,"name":"decisions_set_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"decisions","target":"wl_ingestion.sets","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","set_id"],"deferrable_initially_deferred":true,"name":"previews_set_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"previews","target":"wl_ingestion.sets","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","set_id","member_id"],"deferrable_initially_deferred":true,"name":"stage_member_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"stages","target":"wl_ingestion.members","target_columns":["tenant_id","portfolio_id","set_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","input_id"],"deferrable_initially_deferred":true,"name":"source_input_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"source_revisions","target":"wl_ingestion.accepted_inputs","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","parent_id"],"deferrable_initially_deferred":true,"name":"source_parent_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"source_revisions","target":"wl_ingestion.source_revisions","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","revision_id"],"deferrable_initially_deferred":true,"name":"activity_heads_revision_id_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"activity_heads","target":"wl_ingestion.source_revisions","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","latest_revision_id"],"deferrable_initially_deferred":true,"name":"snapshot_heads_latest_revision_id_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"snapshot_heads","target":"wl_ingestion.source_revisions","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","complete_base_revision_id"],"deferrable_initially_deferred":true,"name":"snapshot_heads_complete_base_revision_id_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"snapshot_heads","target":"wl_ingestion.source_revisions","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","left_revision_id"],"deferrable_initially_deferred":true,"name":"authority_links_left_revision_id_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"authority_links","target":"wl_ingestion.source_revisions","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","right_revision_id"],"deferrable_initially_deferred":true,"name":"authority_links_right_revision_id_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"authority_links","target":"wl_ingestion.source_revisions","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","source_revision_id"],"deferrable_initially_deferred":true,"name":"lineage_source_revision_id_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"lineage","target":"wl_ingestion.source_revisions","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","accepted_plan_id"],"deferrable_initially_deferred":true,"name":"receipt_plan_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"receipts","target":"wl_ingestion.accepted_plans","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","receipt_id"],"deferrable_initially_deferred":true,"name":"plan_receipt_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"accepted_plans","target":"wl_ingestion.receipts","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","receipt_id"],"deferrable_initially_deferred":true,"name":"audit_receipt_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"audit","target":"wl_ingestion.receipts","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","receipt_id"],"deferrable_initially_deferred":true,"name":"outbox_receipt_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"outbox","target":"wl_ingestion.receipts","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","plan_id"],"deferrable_initially_deferred":true,"name":"mappings_plan_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"mappings","target":"wl_ingestion.accepted_plans","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","plan_id"],"deferrable_initially_deferred":true,"name":"authority_links_plan_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"authority_links","target":"wl_ingestion.accepted_plans","target_columns":["tenant_id","portfolio_id","id"]}',
    '{"columns":["tenant_id","portfolio_id","account_id","account_version"],"deferrable_initially_deferred":true,"name":"snapshot_account_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"snapshot_heads","target":"wl_pg.accounts","target_columns":["tenant_id","portfolio_id","id","version"]}',
    '{"columns":["tenant_id","portfolio_id","connection_id","connection_version"],"deferrable_initially_deferred":true,"name":"member_connection_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"members","target":"wl_pg.connections","target_columns":["tenant_id","portfolio_id","id","version"]}',
    '{"columns":["tenant_id","portfolio_id","connection_id","connection_version"],"deferrable_initially_deferred":true,"name":"member_source_connection_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"members","target":"wl_sources.connection_lifecycle","target_columns":["tenant_id","portfolio_id","id","connection_version"]}',
    '{"columns":["tenant_id","portfolio_id","account_id","account_version"],"deferrable_initially_deferred":true,"name":"mapping_account_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"mappings","target":"wl_pg.accounts","target_columns":["tenant_id","portfolio_id","id","version"]}',
    '{"columns":["tenant_id","portfolio_id","instrument_id","instrument_version"],"deferrable_initially_deferred":true,"name":"mapping_instrument_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"mappings","target":"wl_pg.instruments","target_columns":["tenant_id","portfolio_id","id","version"]}',
    '{"columns":["tenant_id","portfolio_id","issuer_id","issuer_version"],"deferrable_initially_deferred":true,"name":"mapping_issuer_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"mappings","target":"wl_pg.issuers","target_columns":["tenant_id","portfolio_id","id","version"]}',
    '{"columns":["tenant_id","portfolio_id","set_id","member_id"],"deferrable_initially_deferred":true,"name":"lease_member_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"leases","target":"wl_ingestion.members","target_columns":["tenant_id","portfolio_id","set_id","id"]}',
    '{"columns":["worker_id"],"deferrable_initially_deferred":true,"name":"lease_worker_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"leases","target":"wl_ingestion.workers","target_columns":["id"]}',
    '{"columns":["id"],"deferrable_initially_deferred":true,"name":"instance_root_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"instance_state","target":"wl_pg.instance_state","target_columns":["id"]}',
    '{"columns":["installation_id"],"deferrable_initially_deferred":true,"name":"members_installation_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"members","target":"wl_sources.installations","target_columns":["id"]}',
    '{"columns":["installation_id"],"deferrable_initially_deferred":true,"name":"accepted_inputs_installation_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"accepted_inputs","target":"wl_sources.installations","target_columns":["id"]}',
    '{"columns":["actor_user_id"],"deferrable_initially_deferred":true,"name":"set_actor_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"sets","target":"wl_identity.users","target_columns":["id"]}',
    '{"columns":["tenant_id","portfolio_id","input_id"],"deferrable_initially_deferred":true,"name":"lineage_input_fk","on_delete":"NO ACTION","on_update":"NO ACTION","table":"lineage","target":"wl_ingestion.accepted_inputs","target_columns":["tenant_id","portfolio_id","id"]}',
)

_INDEXES = (
    '{"columns":["tenant_id","portfolio_id"],"kind":"PRIMARY_KEY","name":"roots_pk","table":"roots"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"sets_pk","table":"sets"}',
    '{"columns":["tenant_id","portfolio_id","set_id","id"],"kind":"PRIMARY_KEY","name":"members_pk","table":"members"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"leases_pk","table":"leases"}',
    '{"columns":["tenant_id","portfolio_id","set_id","member_id","digest"],"kind":"PRIMARY_KEY","name":"stages_pk","table":"stages"}',
    '{"columns":["tenant_id","portfolio_id","set_id","revision"],"kind":"PRIMARY_KEY","name":"decisions_pk","table":"decisions"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"previews_pk","table":"previews"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"accepted_inputs_pk","table":"accepted_inputs"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"accepted_plans_pk","table":"accepted_plans"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"source_revisions_pk","table":"source_revisions"}',
    '{"columns":["tenant_id","portfolio_id","economic_group_id"],"kind":"PRIMARY_KEY","name":"activity_heads_pk","table":"activity_heads"}',
    '{"columns":["tenant_id","portfolio_id","key_digest"],"kind":"PRIMARY_KEY","name":"snapshot_heads_pk","table":"snapshot_heads"}',
    '{"columns":["tenant_id","portfolio_id","id","revision"],"kind":"PRIMARY_KEY","name":"mappings_pk","table":"mappings"}',
    '{"columns":["tenant_id","portfolio_id","id","revision"],"kind":"PRIMARY_KEY","name":"authority_links_pk","table":"authority_links"}',
    '{"columns":["tenant_id","portfolio_id","source_revision_id","input_id","collection","local_id"],"kind":"PRIMARY_KEY","name":"lineage_pk","table":"lineage"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"receipts_pk","table":"receipts"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"audit_pk","table":"audit"}',
    '{"columns":["tenant_id","portfolio_id","id"],"kind":"PRIMARY_KEY","name":"outbox_pk","table":"outbox"}',
    '{"columns":["tenant_id","portfolio_id","bucket"],"kind":"PRIMARY_KEY","name":"quotas_pk","table":"quotas"}',
    '{"columns":["id"],"kind":"PRIMARY_KEY","name":"instance_state_pk","table":"instance_state"}',
    '{"columns":["bucket"],"kind":"PRIMARY_KEY","name":"instance_budgets_pk","table":"instance_budgets"}',
    '{"columns":["id"],"kind":"PRIMARY_KEY","name":"workers_pk","table":"workers"}',
    '{"columns":["tenant_id","portfolio_id","set_id","ordinal"],"kind":"UNIQUE","name":"members_ordinal_uq","table":"members"}',
    '{"columns":["tenant_id","portfolio_id","incarnation","restore_epoch","operation_id"],"kind":"UNIQUE","name":"receipts_operation_uq","table":"receipts"}',
    '{"columns":["tenant_id","portfolio_id","source_key","source_revision"],"kind":"UNIQUE","name":"source_revision_uq","table":"source_revisions"}',
    '{"columns":["tenant_id","portfolio_id","digest"],"kind":"UNIQUE","name":"input_digest_uq","table":"accepted_inputs"}',
    '{"columns":["tenant_id","portfolio_id","digest"],"kind":"UNIQUE","name":"plan_digest_uq","table":"accepted_plans"}',
    '{"columns":["tenant_id","portfolio_id","receipt_id","action"],"kind":"UNIQUE","name":"audit_action_uq","table":"audit"}',
    '{"columns":["tenant_id","portfolio_id","receipt_id","type"],"kind":"UNIQUE","name":"outbox_type_uq","table":"outbox"}',
    '{"columns":["tenant_id","portfolio_id","set_id","member_id"],"kind":"UNIQUE_PARTIAL_NORMALIZE_ACTIVE","name":"live_member_lease_uq","table":"leases"}',
    '{"columns":["tenant_id","portfolio_id","set_id"],"kind":"UNIQUE_PARTIAL_PREPARE_ACTIVE","name":"live_plan_lease_uq","table":"leases"}',
    '{"columns":["expires_at","state"],"kind":"INDEX","name":"sets_expiry_idx","table":"sets"}',
    '{"columns":["expires_at","state"],"kind":"INDEX","name":"lease_expiry_idx","table":"leases"}',
    '{"columns":["purge_at"],"kind":"INDEX","name":"stage_purge_idx","table":"stages"}',
    '{"columns":["purge_at"],"kind":"INDEX","name":"decision_purge_idx","table":"decisions"}',
    '{"columns":["purge_at"],"kind":"INDEX","name":"preview_purge_idx","table":"previews"}',
    '{"columns":["tenant_id","portfolio_id","parent_id"],"kind":"INDEX","name":"source_revision_parent_idx","table":"source_revisions"}',
    '{"columns":["tenant_id","portfolio_id","revision_id"],"kind":"INDEX","name":"activity_head_revision_idx","table":"activity_heads"}',
    '{"columns":["worker_id","claim_request_id"],"kind":"UNIQUE_PARTIAL_CLAIM_REQUEST_NOT_NULL","name":"worker_claim_request_uq","table":"leases"}',
)

_TRIGGERS = (
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"roots_guard","table":"roots","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"sets_guard","table":"sets","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"members_guard","table":"members","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"leases_guard","table":"leases","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"stages_guard","table":"stages","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"decisions_guard","table":"decisions","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"previews_guard","table":"previews","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"accepted_inputs_guard","table":"accepted_inputs","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"accepted_plans_guard","table":"accepted_plans","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"source_revisions_guard","table":"source_revisions","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_head_v1","name":"activity_heads_guard","table":"activity_heads","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_head_v1","name":"snapshot_heads_guard","table":"snapshot_heads","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"mappings_guard","table":"mappings","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"authority_links_guard","table":"authority_links","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"lineage_guard","table":"lineage","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"receipts_guard","table":"receipts","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_immutable_v1","name":"audit_guard","table":"audit","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_outbox_guard_v1","name":"outbox_guard","table":"outbox","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"quotas_guard","table":"quotas","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"instance_state_guard","table":"instance_state","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"instance_budgets_guard","table":"instance_budgets","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
    '{"events":["INSERT","UPDATE","DELETE"],"function":"_transition_v1","name":"workers_guard","table":"workers","timing":"BEFORE","truncate_denied_by":"No app TRUNCATE grants; operator maintenance only"}',
)

_FUNCTIONS = (
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"create_set_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"read_sets_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"read_set_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"decide_set_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"read_preview_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"accept_preview_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"cancel_set_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"read_receipt_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","jsonb"],"execute":"identity_source_gateway","name":"reserve_member_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text","text"],"execute":"identity_source_gateway","name":"admit_rate_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"claim_member_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"renew_member_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"admit_stage_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"prepare_preview_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"finish_member_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"cleanup_set_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"claim_plan_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb","bytea"],"execute":"ingestion_worker_only","name":"read_plan_basis_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["text","uuid","bigint","jsonb","text"],"execute":"operator_owner_only","name":"_guard_user_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","text","jsonb"],"execute":"operator_owner_only","name":"_guard_worker_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["jsonb"],"execute":"operator_owner_only","name":"_canonical_v1","returns":"bytea","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["bytea"],"execute":"operator_owner_only","name":"_validate_minimal_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","uuid","uuid","bytea"],"execute":"operator_owner_only","name":"_validate_plan_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","uuid","text","bigint","bigint"],"execute":"operator_owner_only","name":"_quota_v1","returns":"void","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","uuid","uuid"],"execute":"operator_owner_only","name":"_references_v1","returns":"void","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","uuid","uuid","bigint","uuid","text","text"],"execute":"operator_owner_only","name":"_replay_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","uuid","uuid","uuid"],"execute":"operator_owner_only","name":"_effects_v1","returns":"jsonb","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":["uuid","uuid","uuid"],"execute":"operator_owner_only","name":"_purge_v1","returns":"void","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":[],"execute":"operator_owner_only","name":"_immutable_v1","returns":"trigger","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":[],"execute":"operator_owner_only","name":"_transition_v1","returns":"trigger","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":[],"execute":"operator_owner_only","name":"_head_v1","returns":"trigger","search_path":"pg_catalog,pg_temp","security_definer":true}',
    '{"arguments":[],"execute":"operator_owner_only","name":"_outbox_guard_v1","returns":"trigger","search_path":"pg_catalog,pg_temp","security_definer":true}',
)

def inventory():
    """Isolated copies of fixed catalog expectations, never sampled from a DB."""
    return {"tables": [json.loads(x) for x in _TABLES],
            "foreign_keys": [json.loads(x) for x in _FOREIGN_KEYS],
            "indexes_and_unique_constraints": [json.loads(x) for x in _INDEXES],
            "triggers": [json.loads(x) for x in _TRIGGERS],
            "functions": [json.loads(x) for x in _FUNCTIONS]}


TABLES = tuple(json.loads(x)["name"] for x in _TABLES)
TENANT_TABLES = tuple(json.loads(x)["name"] for x in _TABLES
                      if json.loads(x)["scope"] == "tenant")
READ_TABLES = ("roots", "accepted_inputs", "accepted_plans", "source_revisions",
               "activity_heads", "snapshot_heads", "mappings", "authority_links",
               "lineage", "receipts", "audit", "outbox")
GATEWAY = tuple(json.loads(x)["name"] for x in _FUNCTIONS
                if json.loads(x)["execute"] == "identity_source_gateway")
WORKER = tuple(json.loads(x)["name"] for x in _FUNCTIONS
               if json.loads(x)["execute"] == "ingestion_worker_only")


def signature(name):
    for row in _FUNCTIONS:
        value = json.loads(row)
        if value["name"] == name:
            return SCHEMA + "." + name + "(" + ",".join(value["arguments"]) + ")"
    raise ValueError("Unknown ingestion function")


# These expressions are generated only from code-owned closed schemas. They
# check shape/scalars, not local graph, current authority or acceptance effects.
# No SQL function is installed or granted by this renderer.
class _SchemaPredicate:
    def __init__(self, *, profile='r7'):
        self.ordinal = 0
        self.profile = profile

    @staticmethod
    def literal(value):
        return "E'" + value.replace("\\", "\\\\").replace("'", "''") + "'"

    def compile(self, value='payload', schema=None, namespace='core', trail=()):
        from ..ingestion.contracts import definition
        schema = definition('Minimal', profile=self.profile) if schema is None else schema
        allowed = {'$ref', 'additionalProperties', 'anyOf', 'enum', 'items', 'maxItems',
                   'maxLength', 'maximum', 'minItems', 'minimum', 'pattern', 'properties', 'required', 'type'}
        if schema.keys() - allowed:
            raise ValueError('Unknown schema keyword')
        if '$ref' in schema:
            prefix, name = schema['$ref'].split('#/$defs/', 1)
            namespace = namespace if not prefix else {'codec-schema.json': 'core',
                'wire-contracts.json': 'wire', 'frozen-shapes.json': 'frozen'}[prefix]
            if (name, namespace) in trail:
                raise ValueError('Recursive source schema')
            return self.compile(value, definition(name, namespace, profile=self.profile), namespace,
                                (*trail, (name, namespace)))
        if 'anyOf' in schema:
            return '(COALESCE((' + ' OR '.join(self.compile(value, x, namespace, trail)
                                              for x in schema['anyOf']) + '),false))'
        checks = []
        if 'enum' in schema:
            choices = []
            for item in schema['enum']:
                literal = self.literal(json.dumps(item, ensure_ascii=False, separators=(',', ':')))
                comparison = '(' + value + ')=' + literal + '::jsonb'
                # JSONB numeric equality ignores scale: 1.0 equals 1. Retain
                # the integer enum's canonical numeric representation here.
                # A byte entry point must also reject lost exponent spelling.
                if type(item) is int:
                    comparison += ' AND (' + value + ')::text=' + self.literal(str(item))
                choices.append('(' + comparison + ')')
            checks.append('(' + ' OR '.join(choices) + ')')
        kind = schema.get('type')
        if kind is None:
            if not checks:
                raise ValueError('Unconstrained schema')
            return '(COALESCE((' + ' AND '.join(checks) + '),false))'
        if kind == 'object':
            properties = schema['properties']
            names = 'ARRAY[' + ','.join(self.literal(x) for x in properties) + ']::text[]'
            required = 'ARRAY[' + ','.join(self.literal(x) for x in schema['required']) + ']::text[]'
            checks.append('(' + value + ') ?& ' + required)
            if schema['additionalProperties'] is not False:
                raise ValueError('Only closed objects supported')
            checks.append('(' + value + ')-' + names + "='{}'::jsonb")
            for name, child in properties.items():
                predicate = self.compile('(' + value + ')->' + self.literal(name), child, namespace, trail)
                if name not in schema['required']:
                    predicate = '(NOT ((' + value + ') ? ' + self.literal(name) + ') OR ' + predicate + ')'
                checks.append(predicate)
        elif kind == 'array':
            self.ordinal += 1
            alias = 'child_' + str(self.ordinal)
            checks.append('pg_catalog.jsonb_array_length(' + value + ')<=' + str(schema['maxItems']))
            if 'minItems' in schema:
                checks.append('pg_catalog.jsonb_array_length(' + value + ')>=' + str(schema['minItems']))
            predicate = self.compile(alias + '.value', schema['items'], namespace, trail)
            checks.append('NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(' + value + ') '
                          + alias + '(value) WHERE NOT ' + predicate + ')')
        elif kind == 'string':
            text = '((' + value + ")#>>'{}')"
            checks.append('pg_catalog.length(' + text + ')<=' + str(schema.get('maxLength', 4096)))
            # JSONB already rejects U+0000. Check the remaining C0 code points
            # explicitly; regex control classes can also reject allowed C1 text.
            controls = '||'.join('pg_catalog.chr(' + str(code) + ')' for code in range(1, 32))
            checks.append('pg_catalog.translate(' + text + ',' + controls + ",E'')=" + text)
            if 'pattern' in schema:
                pattern = schema['pattern'].replace(r'\d', '[0-9]').replace(r'\w', '[A-Za-z0-9_]')
                checks.append(text + ' COLLATE "C" ~ ' + self.literal(pattern))
        elif kind == 'integer':
            text = '((' + value + ")#>>'{}')"
            checks.append(text + ' COLLATE "C" ~ \'^-?(0|[1-9][0-9]*)$\'')
            if 'minimum' in schema:
                checks.append(text + '::numeric>=' + str(schema['minimum']))
            if 'maximum' in schema:
                checks.append(text + '::numeric<=' + str(schema['maximum']))
        elif kind not in {'boolean', 'null'}:
            raise ValueError('Unknown structural type')
        actual_kind = 'number' if kind == 'integer' else kind
        inner = ' AND '.join('(' + x + ')' for x in checks) or 'true'
        return '(CASE WHEN pg_catalog.jsonb_typeof(' + value + ')=' + self.literal(actual_kind) + \
               ' THEN COALESCE((' + inner + '),false) ELSE false END)'




class _MinimalScalarPredicate(_SchemaPredicate):
    def compile(self, value='payload', schema=None, namespace='core', trail=()):
        result = super().compile(value, schema, namespace, trail)
        if schema is None or '$ref' not in schema:
            return result
        prefix, name = schema['$ref'].split('#/$defs/', 1)
        ns = namespace if not prefix else {'codec-schema.json': 'core',
            'wire-contracts.json': 'wire', 'frozen-shapes.json': 'frozen'}[prefix]
        extra = self.scalar(name, value) if ns == 'core' else None
        if extra is None:
            return result
        return '(CASE WHEN ' + result + ' THEN COALESCE((' + extra + '),false) ELSE false END)'

    @staticmethod
    def text(value):
        return '((' + value + ")#>>'{}')"

    def scalar(self, name, value):
        text = self.text(value)
        null = "'null'::jsonb"
        if name == 'Counter':
            return '(pg_catalog.length(' + text + ')<19 OR ' + text + ' COLLATE "C"<=\'9223372036854775807\')'
        if name == 'UUID':
            return text + "<>'00000000-0000-0000-0000-000000000000'"
        if name == 'Decimal':
            digits = 'pg_catalog.replace(pg_catalog.replace(' + text + ",'-',''),'.','')"
            return ('pg_catalog.length(pg_catalog.rtrim(pg_catalog.ltrim(' + digits + ",'0'),'0'))<=38 AND "
                'pg_catalog.length(pg_catalog.rtrim(pg_catalog.split_part(' + text + ",'.',2),'0'))<=24 AND "
                'pg_catalog.length(pg_catalog.ltrim(pg_catalog.split_part(pg_catalog.ltrim(' + text +
                ",'-'),'.',1),'0'))<=38")
        if name in {'Instant', 'Date', 'LegacyTime'}:
            return self.time(value, name)
        if name == 'Identity':
            return ("CASE WHEN (" + value + ")->>'change'='original' THEN (" + value + ")->'parent'=" + null +
                ' AND (' + value + ")->'revision_reason'=" + null + ' ELSE (' + value + ")->'parent'<>" + null +
                ' AND (' + value + ")->'revision_reason'<>" + null + ' AND (' + value + ")->>'revision_reason'<>'' END")
        if name in {'Claim', 'SourceKey'}:
            kind = '(' + value + ")->>'kind'"
            account = '(' + value + ")->'source_account_key'"
            record = '(' + value + ")->'record_kind'"
            result = ('CASE WHEN ' + kind + " IN ('holdings','cash_flows','crypto_transactions','activity') THEN " +
                account + '<>' + null + ' AND ' + record + '=' + null + ' WHEN ' + kind + "='coverage' THEN " +
                account + '<>' + null + ' AND ' + record + '<>' + null + ' ELSE ' + account + '=' + null +
                ' AND ' + record + '=' + null + ' AND (' + value + ")->>'observation_id'='' END")
            if name == 'SourceKey':
                result += (' AND (' + value + ")->>'collection'=CASE WHEN " + kind +
                    " IN ('holdings','cash_flows','crypto_transactions','activity') THEN 'records' WHEN " +
                    kind + "='snapshot' THEN 'snapshots' ELSE " + kind + ' END')
            return result
        if name in {'InstrumentScope', 'CanonicalInstrumentScope'}:
            key = 'asset_local_ids' if name == 'InstrumentScope' else 'instrument_ids'
            ids = '(' + value + ')->' + self.literal(key)
            return ('(SELECT pg_catalog.count(*)=pg_catalog.count(DISTINCT entry.value) AND COALESCE('
                "pg_catalog.jsonb_agg(entry.value ORDER BY entry.value#>>'{}' COLLATE \"C\"),'[]'::jsonb)=" + ids +
                ' FROM pg_catalog.jsonb_array_elements(' + ids + ') entry(value)) AND CASE (' + value +
                ")->>'tag' WHEN 'all' THEN " + ids + "='[]'::jsonb AND (" + value + ")->'category'=" + null +
                " WHEN 'category' THEN " + ids + "='[]'::jsonb AND (" + value + ")->'category'<>" + null +
                " ELSE " + ids + "<>'[]'::jsonb AND (" + value + ")->'category'=" + null + ' END')
        if name == 'Support':
            reasons = '(' + value + ")->'reasons'"
            return ('(SELECT pg_catalog.count(*)=pg_catalog.count(DISTINCT entry.value) '
                'FROM pg_catalog.jsonb_array_elements(' + reasons + ') entry(value)) AND '
                '(((' + value + ")->>'classification'='supported_shape')=(" + reasons + "='[]'::jsonb))")
        if name == 'Diagnostic':
            rows = '(' + value + ")->'row_count'"
            duplicates = '(' + value + ")->'duplicate_count'"
            return ('CASE WHEN (' + value + ")->>'code'='observed_order_rows' THEN " + rows + '<>' + null +
                ' AND ' + duplicates + '<>' + null + ' AND (' + value + ")->>'duplicate_count' IS NOT NULL AND "
                '((' + value + ")->>'duplicate_count')::numeric<=((" + value + ")->>'row_count')::numeric ELSE " +
                rows + '=' + null + ' AND ' + duplicates + '=' + null + ' END')
        return None

    def time(self, value, name):
        zone = '(' + value + ")->>'zone'"
        result = ('CASE WHEN (' + value + ")->'zone'='null'::jsonb THEN true ELSE " + zone +
            " COLLATE \"C\" ~ '^[A-Za-z0-9_+./-]+$' AND NOT pg_catalog.string_to_array(" + zone +
            ",'/') && ARRAY['.','..'] END")
        token = '(' + value + ")->>'token'"
        if name == 'LegacyTime':
            whitespace = [9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760,
                          *range(8192, 8203), 8232, 8233, 8239, 8287, 12288]
            chars = '||'.join('pg_catalog.chr(' + str(x) + ')' for x in whitespace)
            return '(' + result + ') AND pg_catalog.btrim(' + token + ',' + chars + ")<>''"
        year = 'pg_catalog.substr(' + token + ',1,4)::integer'
        month = 'pg_catalog.substr(' + token + ',6,2)::integer'
        day = 'pg_catalog.substr(' + token + ',9,2)::integer'
        leap = '(' + year + '%4=0 AND (' + year + '%100<>0 OR ' + year + '%400=0))'
        result = ('(' + result + ') AND ' + year + '>=1 AND ' + month + ' BETWEEN 1 AND 12 AND ' +
            day + '>=1 AND ' + day + '<=CASE WHEN ' + month + ' IN (1,3,5,7,8,10,12) THEN 31 WHEN ' +
            month + ' IN (4,6,9,11) THEN 30 WHEN ' + leap + ' THEN 29 ELSE 28 END')
        if name == 'Instant':
            result += (' AND pg_catalog.substr(' + token + ',12,2)::integer<=23 AND pg_catalog.substr(' +
                token + ',15,2)::integer<=59 AND pg_catalog.substr(' + token + ',18,2)::integer<=59 AND (' +
                value + ")->'fractional_digits'=pg_catalog.to_jsonb(COALESCE(pg_catalog.length((" +
                'pg_catalog.regexp_match(' + token + ',' + self.literal(r'\.([0-9]+)') + '))[1]),0)) AND CASE WHEN ' +
                'pg_catalog.right(' + token + ",1)='Z' THEN true ELSE pg_catalog.right(" + token +
                ",6)<>'-00:00' AND pg_catalog.substr(pg_catalog.right(" + token + ',6),2,2)::integer<=23 AND ' +
                'pg_catalog.substr(pg_catalog.right(' + token + ',6),5,2)::integer<=59 END')
        return result


def _minimal_shape_predicate():
    """Render only structural/scalar checks for a fixed SQL payload variable.

    A checked Minimal entry point must additionally verify canonical input bytes,
    graph/reference/financial semantics and its operation's live authority. This
    expression cannot by itself admit a stage or enable an ingestion profile.
    """
    return _MinimalScalarPredicate().compile()




class _MinimalErrorPredicate(_MinimalScalarPredicate):

    def __init__(self, *, profile='r7', bounded=False, static_properties=frozenset(), namespace='core',
                 fenced=False):
        super().__init__(profile=profile)
        self.bounded = bounded
        self.static_properties = frozenset(static_properties)
        self.namespace = namespace
        self.fenced = fenced

    def first_error(self, expressions):
        if self.bounded and expressions:
            # COALESCE tries each child once in order, stopping at the first
            # non-zero status; the frozen render uses an eager VALUES scan.
            return '(COALESCE(' + ','.join(f'NULLIF({expr},0)' for expr in expressions) + ',0))'
        rows = ','.join((f'({i},{expression})' for i, expression in enumerate(expressions)))
        return '(COALESCE((SELECT e.status FROM (VALUES ' + rows + ') AS e(ordinal,status) WHERE e.status<>0 ORDER BY e.ordinal LIMIT 1),0))' if expressions else '0'

    def object_keys(self, value, schema):
        required = 'ARRAY[' + ','.join((self.literal(x) for x in schema['required'])) + ']::text[]'
        names = 'ARRAY[' + ','.join((self.literal(x) for x in schema['properties'])) + ']::text[]'
        return '(' + value + ') ?& ' + required + ' AND (' + value + ')-' + names + "='{}'::jsonb"

    def property_status(self, value, key, child, required, namespace, trail):
        literal = self.literal(key)
        status = self.status('(' + value + ')->' + literal, child, namespace, trail)
        if key in required:
            return status
        return '(CASE WHEN (' + value + ') ? ' + literal + ' THEN ' + status + ' ELSE 0 END)'

    def _check_static_properties(self, schema):
        if not self.static_properties:
            return
        if not self.bounded:
            raise ValueError('static_properties requires bounded=True')
        properties = schema.get('properties', {})
        if not set(self.static_properties) <= set(properties):
            raise ValueError('static_properties must name root properties of the schema')

    def assignments(self, schema):
        self._check_static_properties(schema)
        if not self.bounded:
            return 'shape_status:=' + self.status(schema=schema, namespace=self.namespace) + ';\n'
        return self._bounded_assignments(
            schema, lambda expr: self._uncached_shape_statement(expr, fenced=self.fenced),
            self.static_properties)

    def static_assignments(self, schema):
        """Render the split static checks used before uncached shape planning."""
        self._check_static_properties(schema)
        return self._bounded_assignments(schema, lambda expr: f'shape_status:={expr};')

    @staticmethod
    def _uncached_shape_statement(expr, fenced=False):
        # Permit only the generated references to payload, never an alias
        # declaration that could shadow the wrapper's single input column.
        references = re.sub(r'pg_catalog\.jsonb_typeof\(payload\)|\(payload\)(?=\s*[?-])', '', expr)
        if ('$shape$' in expr or 'shape_input' in expr.casefold()
                or re.search(r'\bpayload\b', references, re.IGNORECASE)):
            raise ValueError('Unsafe reference or delimiter in bounded shape expression')
        fence = ' OFFSET 0' if fenced else ''
        return (f'EXECUTE $shape$SELECT {expr} FROM (SELECT $1{fence}) AS shape_input(payload)'
                '$shape$ INTO shape_status USING payload;')

    def _bounded_assignments(self, schema, statement, static_properties=frozenset()):
        """Compile independent top-level statements with the same first status."""
        if 'anyOf' in schema:
            lines = ['shape_status:=1;\n']
            for branch in schema['anyOf']:
                lines.extend(('IF shape_status<>0 THEN\n',
                              self._bounded_assignments(branch, statement), 'END IF;\n'))
            # An anyOf failure is invalid even if an alternative hit a limit.
            lines.append('IF shape_status<>0 THEN shape_status:=1; END IF;\n')
            return ''.join(lines)
        if schema.get('type') != 'object' or set(schema) - {
                'type', 'properties', 'required', 'additionalProperties'}:
            raise ValueError('Unexpected bounded validator root shape')
        keys = self.object_keys('payload', schema)
        root = (f"CASE WHEN pg_catalog.jsonb_typeof(payload)='object' "
                f"THEN CASE WHEN {keys} THEN 0 ELSE 1 END ELSE 1 END")
        lines = [statement(root) + '\n']
        for key, child in schema['properties'].items():
            state = self.property_status('payload', key, child, schema['required'], self.namespace, ())
            if key in static_properties:
                lines.append(f'IF shape_status=0 THEN shape_status:={state}; END IF;\n')
            else:
                lines.append(f'IF shape_status=0 THEN {statement(state)} END IF;\n')
        return ''.join(lines)

    def status(self, value='payload', schema=None, namespace='core', trail=()):
        from ..ingestion.contracts import definition
        schema = definition('Minimal', profile=self.profile) if schema is None else schema
        self.compile(value, schema, namespace, trail)
        if '$ref' in schema:
            prefix, name = schema['$ref'].split('#/$defs/', 1)
            namespace = namespace if not prefix else {'codec-schema.json': 'core', 'wire-contracts.json': 'wire', 'frozen-shapes.json': 'frozen'}[prefix]
            state = self.status(value, definition(name, namespace, profile=self.profile), namespace, (*trail, (name, namespace)))
            extra = self.scalar(name, value) if namespace == 'core' else None
            if extra is None:
                return state
            fence = ' OFFSET 0' if self.bounded else ''
            return '(SELECT CASE WHEN checked.status=0 THEN CASE WHEN COALESCE((' + extra + '),false) THEN 0 ELSE 1 END ELSE checked.status END FROM (SELECT ' + state + fence + ') checked(status))'
        if 'anyOf' in schema:
            return '(CASE WHEN ' + ' OR '.join(('(' + self.status(value, item, namespace, trail) + ')=0' for item in schema['anyOf'])) + ' THEN 0 ELSE 1 END)'
        kind = schema.get('type')
        guard = []
        if 'enum' in schema:
            enum_schema = {'enum': schema['enum']}
            guard.append(self.compile(value, enum_schema, namespace, trail))
        if kind is not None:
            actual = 'number' if kind == 'integer' else kind
            guard.append('pg_catalog.jsonb_typeof(' + value + ')=' + self.literal(actual))
        guard = ' AND '.join(('(' + x + ')' for x in guard)) or 'true'
        if kind == 'object':
            content = self.first_error([
                self.property_status(value, key, child, schema['required'], namespace, trail)
                for key, child in schema['properties'].items()])
            inner = 'CASE WHEN ' + self.object_keys(value, schema) + ' THEN ' + content + ' ELSE 1 END'
        elif kind == 'array':
            self.ordinal += 1
            alias = 'error_child_' + str(self.ordinal)
            child = self.status(alias + '.value', schema['items'], namespace, trail)
            length = 'pg_catalog.jsonb_array_length(' + value + ')'
            minimum = (' WHEN ' + length + '<' + str(schema['minItems']) + ' THEN 1'
                       if 'minItems' in schema else '')
            # Keep the planner from copying the child into both the projection
            # and the filter. Ordinality still determines the first error.
            fence = ' OFFSET 0' if self.bounded else ''
            inner = 'CASE WHEN ' + length + '>' + str(schema['maxItems']) + ' THEN 2' + minimum + ' ELSE COALESCE((SELECT x.status FROM (SELECT ' + child + ' AS status,' + alias + '.ordinal FROM pg_catalog.jsonb_array_elements(' + value + ') WITH ORDINALITY ' + alias + '(value,ordinal)' + fence + ') x WHERE x.status<>0 ORDER BY x.ordinal LIMIT 1),0) END'
        elif kind == 'string':
            text = self.text(value)
            inner = 'CASE WHEN pg_catalog.length(' + text + ')>' + str(schema.get('maxLength', 4096)) + ' THEN 2 WHEN ' + self.compile(value, schema, namespace, trail) + ' THEN 0 ELSE 1 END'
        else:
            inner = 'CASE WHEN ' + self.compile(value, schema, namespace, trail) + ' THEN 0 ELSE 1 END'
        return '(CASE WHEN COALESCE((' + guard + '),false) THEN ' + inner + ' ELSE 1 END)'

def _minimal_clock_sql(value):
    """Read explicit offsets for evidence comparison, never head authority.

    Frozen legacy ISO tokens may contain offset seconds and microseconds. Keep
    their unspecified precision and require the same canonical spelling as the
    existing Python evidence comparator; arbitrary legacy text stays unknown.
    """
    compiler = _MinimalScalarPredicate()
    token = '(' + value + ")->>'token'"
    instant_local = 'pg_catalog.regexp_replace(' + token + ", '(Z|[+-][0-9]{2}:[0-9]{2})$','')"
    instant_offset = '(CASE WHEN pg_catalog.right(' + token + ",1)='Z' THEN 0 ELSE (pg_catalog.substr(pg_catalog.right(" + token + ',6),2,2)::integer*60+pg_catalog.substr(pg_catalog.right(' + token + ",6),5,2)::integer)*CASE WHEN pg_catalog.substr(pg_catalog.right(" + token + ",6),1,1)='-' THEN -1 ELSE 1 END END)"
    instant = 'EXTRACT(EPOCH FROM (' + instant_local + ')::timestamp)-60*' + instant_offset
    offset_pattern = r'([+-])([0-9]{2}):([0-9]{2})(:([0-9]{2})(\.([0-9]{6}))?)?$'
    suffix_pattern = r'[+-][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{6})?)?$'
    whole_pattern = r'^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{6})?[+-][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]{6})?)?$'
    local = 'pg_catalog.regexp_replace(' + token + ',' + compiler.literal(suffix_pattern) + ",'')"
    # Validate only local calendar/time with a neutral offset; a real negative
    # offset of -00:00:01 must not be mistaken for the forbidden -00:00 token.
    fake = "pg_catalog.jsonb_build_object('tag','instant','token',(" + local + ")||'+00:00','zone',(" + value + ")->'zone','fractional_digits',CASE WHEN " + local + " LIKE '%.%' THEN 6 ELSE 0 END)"
    parts = 'legacy_parts.parts'
    hours = '(' + parts + ')[2]::integer'
    minutes = '(' + parts + ')[3]::integer'
    seconds = 'COALESCE((' + parts + ')[5]::integer,0)'
    micros = 'COALESCE((' + parts + ')[7]::integer,0)'
    canonical = (hours + '<=23 AND ' + minutes + '<=59 AND ' + seconds + '<=59 AND ' +
        token + " NOT LIKE '%.000000%' AND CASE WHEN (" + parts + ')[4] IS NULL THEN NOT ((' +
        parts + ")[1]='-' AND " + hours + '=0 AND ' + minutes + '=0) ELSE (' + seconds + '>0 OR ' +
        micros + '>0) AND (' + hours + '+' + minutes + '+' + seconds + '>0) END')
    offset = ('(' + hours + '*3600+' + minutes + '*60+' + seconds + '+' + micros +
        "/1000000::numeric)*CASE WHEN (" + parts + ")[1]='-' THEN -1 ELSE 1 END")
    legacy = ('(SELECT CASE WHEN ' + token + ' COLLATE "C" ~ ' + compiler.literal(whole_pattern) +
        ' THEN CASE WHEN (' + compiler.time(fake, 'Instant') + ') AND (' + canonical + ') THEN '
        'EXTRACT(EPOCH FROM (' + local + ')::timestamp)-(' + offset + ') ELSE NULL END ELSE NULL END '
        'FROM (SELECT pg_catalog.regexp_match(' + token + ',' + compiler.literal(offset_pattern) +
        ') AS parts) legacy_parts)')
    return '(CASE WHEN (' + value + ")->>'tag'='instant' THEN " + instant + ' WHEN (' + value + ")->>'tag'='legacy_unspecified' THEN " + legacy + ' ELSE NULL END)'


def _minimal_order_sql(left, right):
    """Return -1/0/1, or SQL NULL when evidence cannot establish comparison."""
    return '(SELECT CASE WHEN lhs-\'legacy\'=rhs-\'legacy\' THEN 0 WHEN lhs->>\'tag\'=\'date_only\' AND rhs->>\'tag\'=\'date_only\' AND lhs->\'zone\'<>\'null\'::jsonb AND lhs->\'zone\'=rhs->\'zone\' THEN CASE WHEN (lhs->>\'token\') COLLATE "C"<(rhs->>\'token\') COLLATE "C" THEN -1 WHEN lhs->>\'token\'=rhs->>\'token\' THEN 0 ELSE 1 END ELSE pg_catalog.sign((' + _minimal_clock_sql('lhs') + ')-(' + _minimal_clock_sql('rhs') + '))::integer END FROM (SELECT (' + left + ') AS lhs,(' + right + ') AS rhs) times)'

def _minimal_contains_sql(selector, at):
    point = _minimal_order_sql(f"({selector})->'at'", at)
    start = _minimal_order_sql(f"({selector})->'start'", at)
    end = _minimal_order_sql(f"({selector})->'end'", at)
    return f"(CASE WHEN ({selector})->>'tag'='point' THEN {point}=0 ELSE ({start}<0 OR ({start}=0 AND (({selector})->>'start_inclusive')::boolean)) AND ({end}>0 OR ({end}=0 AND (({selector})->>'end_inclusive')::boolean)) END)"

def _minimal_unique_sql(array):
    return f'(SELECT count(*)=count(DISTINCT entry.value) FROM pg_catalog.jsonb_array_elements({array}) entry(value))'

def _minimal_ref_sql(table, key):
    return f"((payload->'{table}')->(({key})::integer)) IS NOT NULL"

def _minimal_scope_sql(scope, asset):
    return f"(({scope})->>'tag'='all' OR (({scope})->>'tag'='category' AND (payload->'assets'->(({asset})::integer))->'kind'=({scope})->'category') OR ({scope})->'asset_local_ids' ? ({asset}))"

def _minimal_covered_sql(at, asset=None, selected=False):
    condition = f"cv.value->'account_local_id'=r->'source_account_local_id' AND cv.value->'kind'=r->'source_kind' AND cv.value->'observation_id'=r->'identity'->'observation_id' AND {_minimal_contains_sql("cv.value->'time'", at)}"
    if asset is not None:
        condition += ' AND ' + _minimal_scope_sql("cv.value->'instrument_scope'", asset)
    if selected:
        condition += " AND s->'coverage_local_ids' ? (cv.value->>'local_id')"
    return "EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'coverage') AS cv(value) WHERE " + condition + ')'

def _minimal_graph_sql():
    statements = []

    def emit(sql):
        statements.append(sql)

    def check(predicate, code='import_invalid'):
        emit('IF (' + predicate + ") IS NOT TRUE THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='" + code + "'; END IF;")
    emit("FOREACH name IN ARRAY ARRAY['accounts','assets','issuers','records','coverage','snapshots'] LOOP")
    check("NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->name) WITH ORDINALITY AS t(v,n) WHERE v->>'local_id'<>(n-1)::text)")
    emit('END LOOP;')
    check("pg_catalog.jsonb_array_length(payload->'records')+pg_catalog.jsonb_array_length(payload->'coverage')+pg_catalog.jsonb_array_length(payload->'snapshots')+CASE WHEN payload->'membership'='null'::jsonb THEN 0 ELSE 1 END<=10000", 'import_limit')
    check("(SELECT count(*)=count(DISTINCT (v->'provider',v->'source_account_key')) FROM pg_catalog.jsonb_array_elements(payload->'accounts') t(v))")
    whitespace = [9, 10, 11, 12, 13, 28, 29, 30, 31, 32, 133, 160, 5760, *range(8192, 8203), 8232, 8233, 8239, 8287, 12288]
    chars = '||'.join(('pg_catalog.chr(' + str(x) + ')' for x in whitespace))
    emit("FOR a IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'accounts') LOOP")
    check("a->'provider'=payload->'provenance'->'provider_id' AND pg_catalog.btrim(a->>'source_account_key'," + chars + ")<>''")
    emit('END LOOP;')
    emit("FOR a IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'assets') LOOP")
    check("a->'issuer_local_id'='null'::jsonb OR " + _minimal_ref_sql('issuers', "a->>'issuer_local_id'"))
    check("(SELECT count(*)=count(DISTINCT (v->'scheme',v->'value')) FROM pg_catalog.jsonb_array_elements(a->'identifiers') t(v))")
    check("a->>'kind'<>'CASH' OR (a->'currency'<>'null'::jsonb AND (a->'symbol'='null'::jsonb OR a->'symbol'=a->'currency') AND a->'ticker'='null'::jsonb AND a->'mic'='null'::jsonb AND a->'network'='null'::jsonb AND a->'settlement_identity'='null'::jsonb)")
    check("a->>'kind'<>'SECURITY' OR (a->'currency'<>'null'::jsonb AND COALESCE(a->>'ticker','')<>'' AND COALESCE(a->>'mic','')<>'' AND a->'network'='null'::jsonb AND a->'settlement_identity'='null'::jsonb AND (a->'symbol'='null'::jsonb OR a->'symbol'=a->'ticker'))")
    check("a->>'kind'<>'CRYPTO' OR (COALESCE(a->>'symbol','')<>'' AND COALESCE(a->>'network','')<>'' AND a->'ticker'='null'::jsonb AND a->'mic'='null'::jsonb)")
    emit('END LOOP;')
    emit("IF payload->'membership'<>'null'::jsonb THEN")
    check(_minimal_unique_sql("payload->'membership'->'account_local_ids'"))
    emit("FOR id IN SELECT value FROM pg_catalog.jsonb_array_elements_text(payload->'membership'->'account_local_ids') LOOP")
    check(_minimal_ref_sql('accounts', 'id'))
    emit('END LOOP; END IF;')
    emit("FOR c IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'coverage') LOOP")
    check(_minimal_ref_sql('accounts', "c->>'account_local_id'"))
    emit("FOR id IN SELECT value FROM pg_catalog.jsonb_array_elements_text(c->'instrument_scope'->'asset_local_ids') LOOP")
    check(_minimal_ref_sql('assets', 'id'))
    emit('END LOOP;')
    emit("IF c->'time'->>'tag'='interval' THEN")
    emit('comparison:=' + _minimal_order_sql("c->'time'->'start'", "c->'time'->'end'") + ';')
    check('comparison IS NOT NULL', 'import_conflict')
    check('comparison<=0')
    emit('END IF; END LOOP;')
    emit("FOR r IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'records') LOOP")
    check(_minimal_ref_sql('accounts', "r->>'source_account_local_id'"))
    emit("at_value:=CASE WHEN r->>'record_type'='position' THEN r->'as_of' ELSE r->'event_time' END;")
    check(_minimal_covered_sql('at_value'))

    def amount(value):
        check(_minimal_ref_sql('assets', '(' + value + ")->>'asset_local_id'"))
        emit("a:=payload->'assets'->(((" + value + ")->>'asset_local_id')::integer);")
        check('NOT (a->>\'kind\' IN (\'CRYPTO\',\'UNSUPPORTED\') AND pg_catalog.upper(COALESCE(a->>\'symbol\',\'\') COLLATE "C") IN (\'BTC\',\'LBTC\')) OR pg_catalog.substr(pg_catalog.split_part((' + value + ')->>\'quantity\',\'.\',2),9) COLLATE "C" !~ \'[1-9]\'')
    emit("required:=ARRAY[]::text[];IF r->>'record_type'='position' THEN a:=payload->'assets'->((r->>'asset_local_id')::integer);")
    amount('r')
    emit("IF (r->>'quantity')::numeric<0 THEN required:=required||'signed_position'::text;END IF;")
    emit("IF a->>'kind'='UNSUPPORTED' THEN required:=required||'unsupported_instrument'::text;END IF;")
    check("r->'identity'->>'change'<>'void' AND r->'support'->'reasons' ?& required")
    check(_minimal_covered_sql('at_value', "r->>'asset_local_id'"))
    emit("FOREACH field IN ARRAY ARRAY['market_value','unit_price','cost_native','unrealized'] LOOP")
    check("r->field='null'::jsonb OR a->'currency'='null'::jsonb OR r->field->'currency'=a->'currency'")
    emit('END LOOP;')
    check("r->'cost_cad'='null'::jsonb OR r->'cost_cad'->>'currency'='CAD'")
    emit('CONTINUE; END IF;')
    check("pg_catalog.btrim(r->>'source_type'," + chars + ")<>'' AND pg_catalog.btrim(r->>'source_status'," + chars + ")<>''")
    check('r->>\'kind\'=CASE pg_catalog.lower((r->>\'source_type\') COLLATE "C") WHEN \'purchase\' THEN \'BUY\' WHEN \'buy\' THEN \'BUY\' WHEN \'sale\' THEN \'SELL\' WHEN \'sell\' THEN \'SELL\' WHEN \'transfer\' THEN \'TRANSFER\' WHEN \'fee\' THEN \'FEE\' WHEN \'income\' THEN \'INCOME\' WHEN \'deposit\' THEN \'FUNDING\' WHEN \'withdrawal\' THEN \'FUNDING\' WHEN \'funding\' THEN \'FUNDING\' WHEN \'corporate_action\' THEN \'CORPORATE_ACTION\' ELSE \'UNSUPPORTED\' END')
    check("(r->>'source_kind'='cash_flows' OR r->>'kind'='FUNDING')=(r->'cash_flow'<>'null'::jsonb)")
    emit("IF r->'cash_flow'<>'null'::jsonb THEN")
    check("(r->'cash_flow'->'cash_amount'->>'amount')::numeric>0 AND r->'legs'='[]'::jsonb")
    check('pg_catalog.lower((r->>\'source_type\') COLLATE "C") NOT IN (\'deposit\',\'income\') OR r->\'cash_flow\'->>\'direction\'=\'in\'')
    check('pg_catalog.lower((r->>\'source_type\') COLLATE "C") NOT IN (\'withdrawal\',\'fee\') OR r->\'cash_flow\'->>\'direction\'=\'out\'')
    check("r->'cash_flow'->'cash_leg_of'='null'::jsonb OR (r->'cash_flow'->'cash_leg_of'->>'kind'='crypto_transactions' AND r->'cash_flow'->>'boundary'='internal')")
    emit("ELSE IF r->'legs'='[]'::jsonb THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';END IF;END IF;")
    emit("FOR link IN SELECT value FROM pg_catalog.jsonb_array_elements(r->'economic_references'||CASE WHEN r->'cash_flow'='null'::jsonb THEN '[]'::jsonb ELSE pg_catalog.jsonb_build_array(r->'cash_flow'->'counterpart',r->'cash_flow'->'cash_leg_of') END) WHERE value<>'null'::jsonb LOOP")
    check("link->>'kind' IN ('cash_flows','crypto_transactions','activity') AND (link->'revision'<>'null'::jsonb OR r->'identity'->'legacy'<>'null'::jsonb)")
    emit('END LOOP;')
    emit("IF r->>'kind' IN ('UNSUPPORTED','CORPORATE_ACTION') THEN required:=required||'unsupported_activity'::text;END IF;IF r->>'status'='unsupported' THEN required:=required||'unsupported_status'::text;END IF;")
    emit("FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(r->'legs') LOOP")
    check(_minimal_ref_sql('accounts', "item->>'account_local_id'"))
    amount('item')
    check(_minimal_covered_sql('at_value', "item->>'asset_local_id'"))
    emit("IF payload->'assets'->((item->>'asset_local_id')::integer)->>'kind'='UNSUPPORTED' THEN required:=required||'unsupported_instrument'::text;END IF; END LOOP;")
    emit("IF r->>'kind'='BUY' THEN SELECT COALESCE(pg_catalog.jsonb_agg(value),'[]'::jsonb) INTO acquisitions FROM pg_catalog.jsonb_array_elements(r->'legs') WHERE value->>'role'='ACQUISITION'; SELECT COALESCE(pg_catalog.jsonb_agg(value),'[]'::jsonb) INTO payments FROM pg_catalog.jsonb_array_elements(r->'legs') WHERE value->>'role'='PAYMENT';")
    check("acquisitions<>'[]'::jsonb AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(acquisitions) t(v) WHERE (v->>'quantity')::numeric<=0 OR payload->'assets'->((v->>'asset_local_id')::integer)->>'kind' NOT IN ('CRYPTO','SECURITY') OR payload->'accounts'->((v->>'account_local_id')::integer)->>'role'='funding')")
    check("NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payments) t(v) WHERE (v->>'quantity')::numeric>=0)")
    check("payload->'provenance'->'parser_api'<>'2'::jsonb OR (pg_catalog.jsonb_array_length(acquisitions)=1 AND payments<>'[]'::jsonb AND pg_catalog.jsonb_array_length(acquisitions)+pg_catalog.jsonb_array_length(payments)=pg_catalog.jsonb_array_length(r->'legs'))", 'import_evidence_unsupported')
    emit('END IF;')
    emit("FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(CASE WHEN r->'fees'='null'::jsonb THEN '[]'::jsonb ELSE r->'fees' END) LOOP")
    check(_minimal_ref_sql('accounts', "item->>'account_local_id'"))
    amount('item')
    check("(item->>'quantity')::numeric>=0")
    emit("IF payload->'assets'->((item->>'asset_local_id')::integer)->>'kind'='UNSUPPORTED' THEN required:=required||'unsupported_instrument'::text;END IF;END LOOP;")
    check("r->'support'->'reasons' ?& required")
    check("r->'identity'->>'change'<>'void' OR r->>'status'='cancelled'")
    check("CASE WHEN r->>'source_status' IN ('completed','pending','cancelled') THEN r->'status'=r->'source_status' ELSE r->>'status'='unsupported' END")
    check("r->'lifecycle_reference'='null'::jsonb OR r->'lifecycle'<>'null'::jsonb", 'import_evidence_unsupported')
    emit("life:=r->'lifecycle';IF life<>'null'::jsonb THEN")
    amount("life->'payin'")
    amount("life->'payout'")
    emit("FOREACH field IN ARRAY ARRAY['completed_at','sent_at'] LOOP IF life->field<>'null'::jsonb THEN")
    emit('comparison:=' + _minimal_order_sql('life->field', "life->'created_at'") + ';')
    check('comparison IS NOT NULL', 'import_conflict')
    check('comparison>=0')
    emit('END IF;END LOOP;')
    check("(life->'payin'->>'quantity')::numeric>=0 AND (life->'payout'->>'quantity')::numeric>=0")
    emit("IF r->>'status'='completed' THEN")
    check("life->'completed_at'<>'null'::jsonb AND " + _minimal_order_sql("r->'event_time'", "life->'completed_at'") + '=0')
    emit('END IF;')
    emit("IF r->>'kind'='BUY' AND payload->'provenance'->'parser_api'='2'::jsonb AND r->'support'->>'classification'='supported_shape' THEN")
    check("pg_catalog.jsonb_array_length(acquisitions)=1 AND pg_catalog.jsonb_array_length(payments)=1 AND pg_catalog.jsonb_array_length(r->'legs')=2", 'import_evidence_unsupported')
    check("acquisitions->0->'asset_local_id'=life->'payout'->'asset_local_id' AND payments->0->'asset_local_id'=life->'payin'->'asset_local_id' AND (acquisitions->0->>'quantity')::numeric=(life->'payout'->>'quantity')::numeric AND pg_catalog.abs((payments->0->>'quantity')::numeric)=(life->'payin'->>'quantity')::numeric")
    emit('END IF;END IF;')
    check("r->'acquisition_cost_cad'='null'::jsonb OR r->'acquisition_cost_cad'->>'currency'='CAD'")
    emit('END LOOP;')
    emit("FOR s IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'snapshots') LOOP")
    for field, table in [('account_local_ids', 'accounts'), ('coverage_local_ids', 'coverage'), ('position_local_ids', 'records')]:
        check(_minimal_unique_sql("s->'" + field + "'"))
        emit("FOR id IN SELECT value FROM pg_catalog.jsonb_array_elements_text(s->'" + field + "') LOOP")
        check(_minimal_ref_sql(table, 'id'))
        emit('END LOOP;')
    check("s->'account_local_ids'<>'[]'::jsonb")
    emit("FOR id IN SELECT value FROM pg_catalog.jsonb_array_elements_text(s->'coverage_local_ids') LOOP c:=payload->'coverage'->(id::integer);")
    check("c->>'kind'='holdings' AND s->'account_local_ids' ? (c->>'account_local_id') AND c->'observation_id'=s->'source_id'")
    check(_minimal_contains_sql("c->'time'", "s->'as_of'"))
    emit('END LOOP;')
    check("NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements_text(s->'account_local_ids') t(id) WHERE NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'coverage') q(value) WHERE s->'coverage_local_ids' ? (q.value->>'local_id') AND q.value->>'account_local_id'=t.id))")
    emit("FOR id IN SELECT value FROM pg_catalog.jsonb_array_elements_text(s->'position_local_ids') LOOP r:=payload->'records'->(id::integer);")
    check("r->>'record_type'='position' AND s->'account_local_ids' ? (r->>'source_account_local_id') AND r->'identity'->'observation_id'=s->'source_id' AND r->'identity'->'revision'=s->'revision'")
    check(_minimal_order_sql("r->'as_of'", "s->'as_of'") + '=0')
    check(_minimal_covered_sql("r->'as_of'", "r->>'asset_local_id'", selected=True))
    emit('seen:=pg_catalog.array_append(seen,id);END LOOP;END LOOP;')
    check("(SELECT count(*)=count(DISTINCT value) FROM pg_catalog.unnest(seen) t(value)) AND pg_catalog.cardinality(seen)=(SELECT count(*) FROM pg_catalog.jsonb_array_elements(payload->'records') t(value) WHERE t.value->>'record_type'='position')")
    emit("FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'provenance'->'diagnostics') LOOP FOR id IN SELECT value FROM pg_catalog.jsonb_array_elements_text(item->'record_local_ids') LOOP")
    check(_minimal_ref_sql('records', 'id'))
    emit('END LOOP;')
    check(_minimal_unique_sql("item->'record_local_ids'"))
    emit('END LOOP;')
    emit('RETURN payload;')
    return '\n'.join(statements)

def minimal_validator_ddl(*, bounded=False, scale=False):
    """Render the declared local-evidence validator; installation stays explicit.

    This helper does not establish selected-profile, session, lease or accepted
    reference authority. New admission/preparation must enforce those live guards.
    """
    if scale:
        from ..ingestion.contracts import SUPPORTED_SET_ROWS, SUPPORTED_SET_SNAPSHOTS
        scale_check = (
            " IF pg_catalog.jsonb_typeof(payload->'records')='array' AND\n"
            "  pg_catalog.jsonb_typeof(payload->'coverage')='array' AND\n"
            "  pg_catalog.jsonb_typeof(payload->'snapshots')='array' THEN\n"
            "  IF pg_catalog.jsonb_array_length(payload->'records')+pg_catalog.jsonb_array_length(payload->'coverage')\n"
            "   +pg_catalog.jsonb_array_length(payload->'snapshots')\n"
            "   +(CASE WHEN payload->'membership' IS NULL OR payload->'membership'='null'::jsonb THEN 0 ELSE 1 END)\n"
            f"   > {SUPPORTED_SET_ROWS} OR pg_catalog.jsonb_array_length(payload->'snapshots') > {SUPPORTED_SET_SNAPSHOTS} THEN\n"
            "   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;\n"
            " END IF;\n"
        )
    else:
        scale_check = ''
    header = "\nCREATE FUNCTION wl_ingestion._validate_minimal_v1(p_bytes bytea) RETURNS jsonb\nLANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $minimal$\nDECLARE payload jsonb; shape_status integer; comparison integer; cursor integer;\n depth integer:=0; quoted boolean:=false; escaped boolean:=false; current_byte integer;\n name text; field text; id text; a jsonb; c jsonb; r jsonb; item jsonb; s jsonb;\n link jsonb; life jsonb; at_value jsonb; required text[]; seen text[]:=ARRAY[]::text[];\n acquisitions jsonb; payments jsonb; has_array_limit boolean; has_object_limit boolean;\nBEGIN\n IF p_bytes IS NULL OR pg_catalog.octet_length(p_bytes)=0 OR\n  pg_catalog.octet_length(p_bytes)>4194304 THEN\n  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit';\n END IF;\n -- Bound nesting before JSONB allocates a tree, including strings with escapes.\n FOR cursor IN 0..pg_catalog.octet_length(p_bytes)-1 LOOP\n  current_byte:=pg_catalog.get_byte(p_bytes,cursor);\n  IF quoted THEN\n   IF escaped THEN escaped:=false;\n   ELSIF current_byte=92 THEN escaped:=true;\n   ELSIF current_byte=34 THEN quoted:=false; END IF;\n  ELSIF current_byte=34 THEN quoted:=true;\n  ELSIF current_byte IN (91,123) THEN\n   depth:=depth+1;\n   IF depth>32 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;\n  ELSIF current_byte IN (93,125) THEN depth:=depth-1; END IF;\n END LOOP;\n payload:=pg_catalog.convert_from(p_bytes,'UTF8')::jsonb;\n WITH RECURSIVE nodes(value) AS (\n  SELECT payload UNION ALL\n  SELECT child.value FROM nodes CROSS JOIN LATERAL (\n   SELECT value FROM pg_catalog.jsonb_each(CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='object' THEN nodes.value ELSE '{}'::jsonb END)\n   UNION ALL\n   SELECT value FROM pg_catalog.jsonb_array_elements(CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='array' THEN nodes.value ELSE '[]'::jsonb END)\n  ) child\n ) SELECT pg_catalog.bool_or(CASE WHEN pg_catalog.jsonb_typeof(value)='array'\n   THEN pg_catalog.jsonb_array_length(value)>131072 ELSE false END),\n  pg_catalog.bool_or(CASE WHEN pg_catalog.jsonb_typeof(value)='object'\n   THEN (SELECT count(*) FROM pg_catalog.jsonb_object_keys(value))>131072 ELSE false END)\n INTO has_array_limit,has_object_limit FROM nodes;\n IF has_array_limit THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;\n IF has_object_limit THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;\n IF p_bytes<>wl_ingestion._canonical_v1(payload) THEN\n  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';\n END IF;\n"
    from ..ingestion.contracts import definition
    predicate = (_MinimalErrorPredicate(bounded=True, static_properties=frozenset({'records'}))
                 if bounded else _MinimalErrorPredicate())
    checked = predicate.assignments(definition('Minimal', profile='r7'))
    checked += "IF shape_status<>0 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE=CASE WHEN shape_status=2 THEN 'import_limit' ELSE 'import_invalid' END; END IF;\n"
    footer = "\nEXCEPTION WHEN SQLSTATE '22023' THEN\n IF SQLERRM IN ('import_invalid','import_limit','import_conflict','import_evidence_unsupported') THEN RAISE; END IF;\n RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';\nWHEN data_exception THEN\n RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';\nWHEN OTHERS THEN\n RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';\nEND $minimal$;\nREVOKE ALL ON FUNCTION wl_ingestion._validate_minimal_v1(bytea) FROM PUBLIC;\n"
    return header + scale_check + checked + _minimal_graph_sql() + footer


def _checked_bytes_sql(maximum):
    """Shared byte boundary for declared checked SQL entry points."""
    return r"""
 IF p_bytes IS NULL OR pg_catalog.octet_length(p_bytes)=0 OR
  pg_catalog.octet_length(p_bytes)>MAXIMUM THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit';
 END IF;
 FOR cursor IN 0..pg_catalog.octet_length(p_bytes)-1 LOOP
  current_byte:=pg_catalog.get_byte(p_bytes,cursor);
  IF quoted THEN
   IF escaped THEN escaped:=false;
   ELSIF current_byte=92 THEN escaped:=true;
   ELSIF current_byte=34 THEN quoted:=false; END IF;
  ELSIF current_byte=34 THEN quoted:=true;
  ELSIF current_byte IN (91,123) THEN
   depth:=depth+1;
   IF depth>32 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
  ELSIF current_byte IN (93,125) THEN depth:=depth-1; END IF;
 END LOOP;
 payload:=pg_catalog.convert_from(p_bytes,'UTF8')::jsonb;
 IF EXISTS(WITH RECURSIVE nodes(value) AS (
  SELECT payload UNION ALL SELECT child.value FROM nodes CROSS JOIN LATERAL (
   SELECT value FROM pg_catalog.jsonb_each(CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='object' THEN nodes.value ELSE '{}'::jsonb END)
   UNION ALL SELECT value FROM pg_catalog.jsonb_array_elements(CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='array' THEN nodes.value ELSE '[]'::jsonb END)
  ) child
 ) SELECT 1 FROM nodes WHERE CASE WHEN pg_catalog.jsonb_typeof(value)='array' THEN pg_catalog.jsonb_array_length(value)>131072 ELSE false END) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
 IF p_bytes<>wl_ingestion._canonical_v1(payload) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
""".replace('MAXIMUM', str(maximum))


_PLAN_STATE_CHECKS_SQL = r""" SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND id=SET_EXPR;
 SELECT * INTO root FROM wl_ingestion.roots WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio;
 IF selected.id IS NULL OR root.tenant_id IS NULL OR
  NOT ((selected.state='READY' AND payload->>'expected_set_revision'=selected.revision::text) OR
   (selected.state='RECONCILING' AND selected.revision<9223372036854775807 AND
    (payload->>'expected_set_revision')::numeric=selected.revision::numeric+1)) OR
  payload->>'expected_accepted_generation' IS DISTINCT FROM root.accepted_generation::text OR
  payload->>'expected_mapping_generation' IS DISTINCT FROM root.mapping_generation::text OR
  payload->>'expected_control_generation' IS DISTINCT FROM root.control_generation::text OR
  payload->>'incarnation' IS DISTINCT FROM selected.incarnation::text OR
  payload->>'restore_epoch' IS DISTINCT FROM selected.restore_epoch::text OR
  payload->>'realm_digest' IS DISTINCT FROM selected.realm_digest OR
  (payload->'expires_at'->>'token')::timestamptz IS DISTINCT FROM selected.expires_at THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale';
 END IF;
 SELECT * INTO decision FROM wl_ingestion.decisions WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio
  AND set_id=SET_EXPR ORDER BY revision DESC LIMIT 1;
 IF decision.set_id IS NULL OR payload->>'decision_digest' IS DISTINCT FROM decision.digest OR
  pg_catalog.encode(pg_catalog.sha256(decision.canonical_bytes),'hex')<>decision.digest OR
  decision.canonical_bytes<>wl_ingestion._canonical_v1(pg_catalog.convert_from(decision.canonical_bytes,'UTF8')::jsonb) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale';
 END IF;
 -- The complete reviewed decision arrays, not browser-derived facts, bind a Plan.
 evidence:=pg_catalog.convert_from(decision.canonical_bytes,'UTF8')::jsonb;
 FOREACH name IN ARRAY ARRAY['mappings','new_entities','authorities','parents'] LOOP
  IF payload->name IS DISTINCT FROM evidence->name THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict';
  END IF;
 END LOOP;
 SELECT array_agg(id::text ORDER BY id::text COLLATE "C") INTO all_members FROM wl_ingestion.members
  WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND set_id=SET_EXPR;
 IF COALESCE(pg_catalog.cardinality(all_members),0)<>selected.member_count OR
  pg_catalog.jsonb_array_length(payload->'inputs')<>selected.member_count OR
  pg_catalog.jsonb_array_length(payload->'pinned_sources')<>selected.member_count OR
  (SELECT count(DISTINCT value->>'member_id') FROM pg_catalog.jsonb_array_elements(payload->'inputs'))<>selected.member_count OR
  (SELECT count(DISTINCT value->>'member_id') FROM pg_catalog.jsonb_array_elements(payload->'pinned_sources'))<>selected.member_count THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 FOR input IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'inputs') LOOP
  SELECT * INTO member FROM wl_ingestion.members WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio
   AND set_id=SET_EXPR AND id=(input->>'member_id')::uuid;
  SELECT value INTO pin FROM pg_catalog.jsonb_array_elements(payload->'pinned_sources') WHERE value->>'member_id'=input->>'member_id';
  IF member.id IS NULL OR pin IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  IF member.state<>'admitted' OR pin-'member_id' IS DISTINCT FROM pg_catalog.jsonb_build_object(
   'connection_id',member.connection_id::text,'connection_version',member.connection_version,
   'connection_generation',member.connection_generation::text,'enablement_generation',member.enablement_generation::text,
   'availability_generation',member.availability_generation::text,'installation_id',member.installation_id,
   'wrapper_profile_digest',member.wrapper_profile_digest,'format_version',member.format_version,
   'context_digest',member.context_digest) OR input->>'raw_digest' IS DISTINCT FROM member.raw_digest OR
   input->>'stage_digest' IS DISTINCT FROM member.stage_digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale';
  END IF;
  SELECT * INTO stage FROM wl_ingestion.stages WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio
   AND set_id=SET_EXPR AND member_id=member.id AND digest=member.stage_digest;
  IF stage.member_id IS NULL OR stage.codec<>'minimal-evidence-v1' OR
   pg_catalog.encode(pg_catalog.sha256(stage.minimal_bytes),'hex') IS DISTINCT FROM stage.digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale';
  END IF;
  evidence:=pg_catalog.convert_from(stage.minimal_bytes,'UTF8')::jsonb;
  staged:=pg_catalog.jsonb_set(staged,ARRAY[member.id::text],evidence);
  IF evidence->'provenance'->>'raw_sha256' IS DISTINCT FROM input->>'raw_digest' OR
   evidence->'provenance'->>'discovery_sha256' IS DISTINCT FROM input->>'discovery_digest' OR
   evidence->'provenance'->>'installation_id' IS DISTINCT FROM pin->>'installation_id' OR
   evidence->'provenance'->>'wrapper_profile_digest' IS DISTINCT FROM pin->>'wrapper_profile_digest' OR
   evidence->'provenance'->>'format_selection' IS DISTINCT FROM pin->>'format_version' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale';
  END IF;"""


def _plan_state_checks_sql(set_expr):
    """Shared Plan state, decision, member pin and stored-stage checks."""
    return _PLAN_STATE_CHECKS_SQL.replace('SET_EXPR', set_expr)


_EXISTING_TARGET_CHECK_SQL = r"""    replacement:=NULL;
    IF kind='account' THEN SELECT e.body INTO replacement FROM wl_pg.accounts e WHERE e.tenant_id=p_tenant AND e.portfolio_id=p_portfolio AND e.id=(target->>'id')::uuid AND e.version=target->>'version';
    ELSIF kind='issuer' THEN SELECT e.body INTO replacement FROM wl_pg.issuers e WHERE e.tenant_id=p_tenant AND e.portfolio_id=p_portfolio AND e.id=(target->>'id')::uuid AND e.version=target->>'version';
    ELSE SELECT e.body INTO replacement FROM wl_pg.instruments e WHERE e.tenant_id=p_tenant AND e.portfolio_id=p_portfolio AND e.id=(target->>'id')::uuid AND e.version=target->>'version'; END IF;
    IF replacement IS NULL OR pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(replacement)),'hex')<>target->>'version' OR replacement->'id'<>identity THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;"""


def _existing_target_check_sql():
    """Shared existing-target digest and identity check for a Plan mapping."""
    return _EXISTING_TARGET_CHECK_SQL



def _plan_indexes_sql(*, mappings_by_member=False, mapping_index=False, facts_by_key=False,
                      facts_by_revision=False, facts_by_member=False, parents_by_key=False,
                      sorted_members=False, snapshot_head_counts=False, facts_children=False,
                      heads_by_rev_kind=False):
    """Build per-call JSONB lookup objects once for scale validators."""
    parts = []
    if mappings_by_member:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, arr),'{}'::jsonb) INTO mappings_by_member FROM (
  SELECT value->>'member_id' AS k, pg_catalog.jsonb_agg(value ORDER BY ordinal) AS arr
  FROM pg_catalog.jsonb_array_elements(payload->'mappings') WITH ORDINALITY j(value,ordinal)
  GROUP BY 1) g;
""")
    if sorted_members:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, arr),'{}'::jsonb) INTO mappings_by_member_sorted FROM (
  SELECT j.value->>'member_id' AS k,
   pg_catalog.jsonb_agg(j.value ORDER BY j.value->>'entity_kind',(j.value->>'local_id')::integer) AS arr
  FROM pg_catalog.jsonb_array_elements(payload->'mappings') j(value) GROUP BY 1) g;
""")
    if mapping_index:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, tgt),'{}'::jsonb) INTO mapping_index FROM (
  SELECT DISTINCT ON (k) k,tgt FROM (
   SELECT (j.value->>'member_id')||':'||(j.value->>'entity_kind')||':'||(j.value->>'local_id') AS k,
    j.value->'target' AS tgt, j.ordinal
   FROM pg_catalog.jsonb_array_elements(payload->'mappings') WITH ORDINALITY j(value,ordinal)
  ) s ORDER BY k,ordinal) g;
""")
    if facts_by_key:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, v),'{}'::jsonb) INTO facts_by_key FROM (
  SELECT DISTINCT ON (k) k,v FROM (
   SELECT (j.value->>'member_id')||':'||(j.value->>'collection')||':'||(j.value->>'local_id') AS k,
    j.value AS v, j.ordinal
   FROM pg_catalog.jsonb_array_elements(payload->'facts') WITH ORDINALITY j(value,ordinal)
  ) s ORDER BY k,ordinal) g;
""")
    if facts_by_revision:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, v),'{}'::jsonb) INTO facts_by_revision FROM (
  SELECT DISTINCT ON (k) k,v FROM (
   SELECT j.value->>'accepted_revision_id' AS k, j.value AS v, j.ordinal
   FROM pg_catalog.jsonb_array_elements(payload->'facts') WITH ORDINALITY j(value,ordinal)
   WHERE j.value->>'action'<>'duplicate'
  ) s ORDER BY k,ordinal) g;
""")
    if facts_by_member:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, arr),'{}'::jsonb) INTO facts_by_member FROM (
  SELECT value->>'member_id' AS k, pg_catalog.jsonb_agg(value ORDER BY ordinal) AS arr
  FROM pg_catalog.jsonb_array_elements(payload->'facts') WITH ORDINALITY j(value,ordinal)
  GROUP BY 1) g;
""")
    if sorted_members:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, arr),'{}'::jsonb) INTO facts_by_member_sorted FROM (
  SELECT j.value->>'member_id' AS k,
   pg_catalog.jsonb_agg(j.value ORDER BY j.value->>'collection',(j.value->>'local_id')::integer) AS arr
  FROM pg_catalog.jsonb_array_elements(payload->'facts') j(value) GROUP BY 1) g;
""")
    if parents_by_key:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, v),'{}'::jsonb) INTO parents_by_key FROM (
  SELECT DISTINCT ON (k) k,v FROM (
   SELECT (j.value->>'member_id')||':'||(j.value->>'collection')||':'||(j.value->>'local_id') AS k,
    j.value AS v, j.ordinal
   FROM pg_catalog.jsonb_array_elements(payload->'parents') WITH ORDINALITY j(value,ordinal)
  ) s ORDER BY k,ordinal) g;
""")
    if snapshot_head_counts:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, c),'{}'::jsonb) INTO snapshot_head_counts FROM (
  SELECT j.value->>'next_revision_id' AS k, pg_catalog.count(*) AS c
  FROM pg_catalog.jsonb_array_elements(payload->'heads') j(value)
  WHERE j.value->>'kind'='snapshot' GROUP BY 1) g;
""")
    if facts_children:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, 'true'::jsonb),'{}'::jsonb) INTO facts_children FROM (
  SELECT DISTINCT j.value->>'parent_revision_id' AS k
  FROM pg_catalog.jsonb_array_elements(payload->'facts') j(value)
  WHERE j.value->'parent_revision_id'<>'null'::jsonb AND j.value->>'action'<>'duplicate') g
 WHERE k IS NOT NULL;
""")
    if heads_by_rev_kind:
        parts.append("""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, 'true'::jsonb),'{}'::jsonb) INTO heads_by_rev_kind FROM (
  SELECT DISTINCT (j.value->>'kind')||':'||(j.value->>'next_revision_id') AS k
  FROM pg_catalog.jsonb_array_elements(payload->'heads') j(value)) g;
""")
    return '\n'.join(parts)


def _plan_material_sql(*, scale=False):
    """Render the exact material preimages; never use a submitted digest as proof.

    Mirrors reconciliation.financial_projection with literal cross-language
    vectors. Only declared local reference keys and lineage locations change.
    """
    sql = r"""
 materials:='{}'::jsonb; source_keys:='{}'::jsonb;
 FOR collection IN SELECT unnest(ARRAY['records','coverage','snapshots','membership']) LOOP
  FOR source IN SELECT value FROM pg_catalog.jsonb_array_elements(CASE WHEN collection='membership'
   THEN CASE WHEN evidence->'membership'='null'::jsonb THEN '[]'::jsonb
    ELSE pg_catalog.jsonb_build_array(evidence->'membership') END ELSE evidence->collection END) LOOP
   local_id:=CASE WHEN collection='membership' THEN '0' ELSE source->>'local_id' END;
   source_key:=pg_catalog.jsonb_build_object('version',1,'tenant_id',p_tenant::text,
    'portfolio_id',p_portfolio::text,'connection_id',pin->>'connection_id','collection',collection,
    'provider',evidence->'provenance'->>'provider_id','source_account_key',null,
    'kind',CASE collection WHEN 'records' THEN source->>'source_kind'
     WHEN 'coverage' THEN 'coverage' WHEN 'snapshots' THEN 'snapshot' ELSE 'membership' END,
    'record_kind',CASE WHEN collection='coverage' THEN source->>'kind' ELSE null END,
    'source_id',CASE collection WHEN 'records' THEN source->'identity'->>'source_id'
     WHEN 'snapshots' THEN source->>'source_id' ELSE source->>'scope_id' END,
    'observation_id',CASE collection WHEN 'records' THEN source->'identity'->>'observation_id'
     WHEN 'coverage' THEN source->>'observation_id' ELSE '' END);
   IF collection IN ('records','coverage') THEN
    source_key:=source_key||pg_catalog.jsonb_build_object('source_account_key',
     evidence->'accounts'->((CASE WHEN collection='records' THEN source->>'source_account_local_id'
      ELSE source->>'account_local_id' END)::integer)->'source_account_key');
   END IF;
   source_keys:=pg_catalog.jsonb_set(source_keys,ARRAY[collection||':'||local_id],source_key);
   IF collection='records' THEN
    material:=source-ARRAY['local_id','lifecycle_reference'];
    material:=pg_catalog.jsonb_set(material,ARRAY['identity'],
     pg_catalog.jsonb_build_object('source_id',source->'identity'->'source_id','observation_id',source->'identity'->'observation_id'));
    -- Walk the closed record once; local source references are kind-specific.
    FOR edit IN WITH RECURSIVE nodes(value,path) AS (
     SELECT material,ARRAY[]::text[] UNION ALL
     SELECT child.value,nodes.path||child.key FROM nodes CROSS JOIN LATERAL (
      SELECT o.key,o.value FROM pg_catalog.jsonb_each(CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='object'
       THEN nodes.value ELSE '{}'::jsonb END) o
      UNION ALL SELECT (ordinal-1)::text,value FROM pg_catalog.jsonb_array_elements(
       CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='array' THEN nodes.value ELSE '[]'::jsonb END)
       WITH ORDINALITY a(value,ordinal)
     ) child
    ) SELECT nodes.value,nodes.path FROM nodes WHERE nodes.path[pg_catalog.cardinality(nodes.path)] IN
     ('account_local_id','source_account_local_id','asset_local_id') LOOP
     field:=edit.path[pg_catalog.cardinality(edit.path)];
     kind:=CASE WHEN field='asset_local_id' THEN 'instrument' ELSE 'account' END;
     ref:=CASE WHEN edit.value='null'::jsonb THEN 'null'::jsonb
      ELSE refs->(kind||':'||(edit.value#>>'{}')) END;
     IF ref IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_mapping_required'; END IF;
     path:=edit.path[1:pg_catalog.cardinality(edit.path)-1];
     replacement:=(material#>path)-field||pg_catalog.jsonb_build_object(
      CASE field WHEN 'asset_local_id' THEN 'instrument' WHEN 'source_account_local_id'
       THEN 'source_account' ELSE 'account' END,ref);
     IF pg_catalog.cardinality(path)=0 THEN material:=replacement;
     ELSE material:=pg_catalog.jsonb_set(material,path,replacement); END IF;
    END LOOP;
    field:=CASE WHEN source->>'record_type'='position' THEN 'as_of' ELSE 'event_time' END;
    IF material->field->>'tag'='legacy_unspecified' THEN
     material:=pg_catalog.jsonb_set(material,ARRAY[field],(material->field)-'legacy');
    END IF;
    IF material->'lifecycle'<>'null'::jsonb THEN
     FOREACH field IN ARRAY ARRAY['created_at','completed_at','sent_at'] LOOP
      IF material->'lifecycle'->field->>'tag'='legacy_unspecified' THEN
       material:=pg_catalog.jsonb_set(material,ARRAY['lifecycle',field],
        (material->'lifecycle'->field)-'legacy');
      END IF;
     END LOOP;
    END IF;
   ELSIF collection='coverage' THEN
    selector:=source->'time';
    FOREACH field IN ARRAY ARRAY['at','start','end'] LOOP
     IF selector->field->>'tag'='legacy_unspecified' THEN
      selector:=pg_catalog.jsonb_set(selector,ARRAY[field],(selector->field)-'legacy');
     END IF;
    END LOOP;
    SELECT COALESCE(pg_catalog.jsonb_agg(refs->('instrument:'||(value#>>'{}'))
     ORDER BY wl_ingestion._canonical_v1(refs->('instrument:'||(value#>>'{}')))),'[]'::jsonb)
     INTO children FROM pg_catalog.jsonb_array_elements(source->'instrument_scope'->'asset_local_ids');
    material:=source-ARRAY['local_id','revision','account_local_id','time','instrument_scope','legacy','parent']||
     pg_catalog.jsonb_build_object('account',refs->('account:'||(source->>'account_local_id')),
      'time',selector,'instrument_scope',(source->'instrument_scope')-'asset_local_ids'||
       pg_catalog.jsonb_build_object('instruments',children));
   ELSIF collection='membership' THEN
    SELECT COALESCE(pg_catalog.jsonb_agg(refs->('account:'||(value#>>'{}'))
     ORDER BY wl_ingestion._canonical_v1(refs->('account:'||(value#>>'{}')))),'[]'::jsonb)
     INTO children FROM pg_catalog.jsonb_array_elements(source->'account_local_ids');
    material:=source-ARRAY['revision','account_local_ids','parent']||pg_catalog.jsonb_build_object('accounts',children);
   ELSE
    SELECT COALESCE(pg_catalog.jsonb_agg(refs->('account:'||(value#>>'{}'))
     ORDER BY wl_ingestion._canonical_v1(refs->('account:'||(value#>>'{}')))),'[]'::jsonb)
     INTO children FROM pg_catalog.jsonb_array_elements(source->'account_local_ids');
    material:=pg_catalog.jsonb_build_object('source_id',source->'source_id','as_of',
     CASE WHEN source->'as_of'->>'tag'='legacy_unspecified' THEN (source->'as_of')-'legacy'
      ELSE source->'as_of' END,'accounts',children);
    FOREACH field IN ARRAY ARRAY['coverage','positions'] LOOP
     name:=CASE WHEN field='positions' THEN 'records' ELSE 'coverage' END;
     SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'source_key',source_keys->(name||':'||(value#>>'{}')),
      'financial_digest',pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(
       materials->(name||':'||(value#>>'{}')))),'hex'))
      ORDER BY wl_ingestion._canonical_v1(source_keys->(name||':'||(value#>>'{}')))),'[]'::jsonb)
      INTO children FROM pg_catalog.jsonb_array_elements(source->CASE WHEN field='positions'
       THEN 'position_local_ids' ELSE 'coverage_local_ids' END);
     material:=material||pg_catalog.jsonb_build_object(field,children);
    END LOOP;
   END IF;
   materials:=pg_catalog.jsonb_set(materials,ARRAY[collection||':'||local_id],material);
  END LOOP;
 END LOOP;
"""
    if scale:
        init_old = " materials:='{}'::jsonb; source_keys:='{}'::jsonb;\n"
        assert sql.count(init_old) == 1
        sql = sql.replace(init_old, " materials:='{}'::jsonb; source_keys:='{}'::jsonb; material_digests:='{}'::jsonb; source_key_order:='{}'::jsonb; source_key_digests:='{}'::jsonb; material_keys:=ARRAY[]::text[]; material_entries:=ARRAY[]::jsonb[];\n", 1)
        loop_start = " FOR collection IN SELECT unnest(ARRAY['records','coverage','snapshots','membership']) LOOP\n"
        assert sql.count(loop_start) == 1
        source_maps = r""" WITH source_rows AS (
  SELECT 'records'::text AS collection,src.value->>'local_id' AS local_id,src.value AS source
  FROM pg_catalog.jsonb_array_elements(evidence->'records') src(value)
  UNION ALL
  SELECT 'coverage'::text,src.value->>'local_id',src.value
  FROM pg_catalog.jsonb_array_elements(evidence->'coverage') src(value)
  UNION ALL
  SELECT 'snapshots'::text,src.value->>'local_id',src.value
  FROM pg_catalog.jsonb_array_elements(evidence->'snapshots') src(value)
  UNION ALL
  SELECT 'membership'::text,'0',src.value
  FROM pg_catalog.jsonb_array_elements(CASE WHEN evidence->'membership'='null'::jsonb THEN '[]'::jsonb
   ELSE pg_catalog.jsonb_build_array(evidence->'membership') END) src(value)
 ), built AS (
  SELECT r.collection||':'||r.local_id AS key,
   pg_catalog.jsonb_build_object('version',1,'tenant_id',p_tenant::text,
    'portfolio_id',p_portfolio::text,'connection_id',pin->>'connection_id','collection',r.collection,
    'provider',evidence->'provenance'->>'provider_id','source_account_key',null,
    'kind',CASE r.collection WHEN 'records' THEN r.source->>'source_kind'
     WHEN 'coverage' THEN 'coverage' WHEN 'snapshots' THEN 'snapshot' ELSE 'membership' END,
    'record_kind',CASE WHEN r.collection='coverage' THEN r.source->>'kind' ELSE null END,
    'source_id',CASE r.collection WHEN 'records' THEN r.source->'identity'->>'source_id'
     WHEN 'snapshots' THEN r.source->>'source_id' ELSE r.source->>'scope_id' END,
    'observation_id',CASE r.collection WHEN 'records' THEN r.source->'identity'->>'observation_id'
     WHEN 'coverage' THEN r.source->>'observation_id' ELSE '' END)
   || CASE WHEN r.collection IN ('records','coverage') THEN pg_catalog.jsonb_build_object(
      'source_account_key',evidence->'accounts'->((CASE WHEN r.collection='records'
       THEN r.source->>'source_account_local_id' ELSE r.source->>'account_local_id' END)::integer
       )->'source_account_key')
     ELSE '{}'::jsonb END AS source_key
  FROM source_rows r
 ), rendered AS (
  SELECT b.key,b.source_key,wl_ingestion._canonical_v1(b.source_key) AS source_key_bytes
  FROM built b
 )
 SELECT COALESCE(pg_catalog.jsonb_object_agg(rd.key,rd.source_key),'{}'::jsonb),
  COALESCE(pg_catalog.jsonb_object_agg(rd.key,pg_catalog.to_jsonb(
   pg_catalog.encode(rd.source_key_bytes,'hex'))),'{}'::jsonb),
  COALESCE(pg_catalog.jsonb_object_agg(rd.key,pg_catalog.to_jsonb(
   pg_catalog.encode(pg_catalog.sha256(rd.source_key_bytes),'hex'))),'{}'::jsonb)
  INTO source_keys,source_key_order,source_key_digests FROM rendered rd;
"""
        sql = sql.replace(loop_start, source_maps + loop_start + "  previous_material_count:=COALESCE(pg_catalog.cardinality(material_keys),0);\n", 1)
        drop_start = sql.index("   source_key:=pg_catalog.jsonb_build_object('version',1,'tenant_id',p_tenant::text,\n")
        drop_end = sql.index("   IF collection='records' THEN\n    material:=source-ARRAY['local_id','lifecycle_reference'];")
        assert drop_start < drop_end
        sql = sql[:drop_start] + sql[drop_end:]
        children_old = (
            "      'financial_digest',pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(\n"
            "       materials->(name||':'||(value#>>'{}')))),'hex'))\n"
            "      ORDER BY wl_ingestion._canonical_v1(source_keys->(name||':'||(value#>>'{}')))),'[]'::jsonb)")
        assert sql.count(children_old) == 1
        children_new = (
            "      'financial_digest',material_digests->>(name||':'||(value#>>'{}')))\n"
            "      ORDER BY (source_key_order->>(name||':'||(value#>>'{}'))) COLLATE \"C\"),'[]'::jsonb)")
        sql = sql.replace(children_old, children_new, 1)
        material_set = "   materials:=pg_catalog.jsonb_set(materials,ARRAY[collection||':'||local_id],material);\n"
        assert sql.count(material_set) == 1
        sql = sql.replace(material_set,
            "   material_keys:=material_keys||(collection||':'||local_id);\n"
            "   material_entries:=material_entries||ARRAY[material];\n", 1)
        loop_close = "  END LOOP;\n END LOOP;\n"
        assert sql.count(loop_close) == 1
        sql = sql.replace(loop_close,
            "  END LOOP;\n"
            "  SELECT material_digests||COALESCE(pg_catalog.jsonb_object_agg(material_keys[gs.s],\n"
            "   pg_catalog.to_jsonb(pg_catalog.encode(pg_catalog.sha256(\n"
            "    wl_ingestion._canonical_v1(material_entries[gs.s])),'hex'))),'{}'::jsonb)\n"
            "   INTO material_digests FROM pg_catalog.generate_subscripts(material_keys,1) gs(s)\n"
            "   WHERE gs.s>previous_material_count;\n"
            " END LOOP;\n"
            " SELECT COALESCE(pg_catalog.jsonb_object_agg(material_keys[gs.s],material_entries[gs.s]),'{}'::jsonb)\n"
            "  INTO materials FROM pg_catalog.generate_subscripts(material_keys,1) gs(s);\n", 1)
    return sql


def _plan_local_relations_sql(*, scale=False):
    """Check Plan-local edges without claiming current accepted-chain authority."""
    sql = r"""
 seen:=ARRAY[]::text[];
 FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') LOOP
  key:=(effect->>'member_id')||':'||(effect->>'collection')||':'||(effect->>'local_id');
  IF effect->>'action'<>'duplicate' THEN
   IF (effect->>'accepted_revision_id')=ANY(seen) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   seen:=seen||(effect->>'accepted_revision_id');
  END IF;
  evidence:=staged->(effect->>'member_id');
  source:=CASE WHEN effect->>'collection'='membership' THEN evidence->'membership'
   ELSE evidence->(effect->>'collection')->((effect->>'local_id')::integer) END;
  IF ((source->>'record_type'='activity') IS TRUE)<>(effect->'economic_group_id'<>'null'::jsonb) OR
   effect->'accepted_revision_id'=effect->'parent_revision_id' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  SELECT value INTO proposal FROM pg_catalog.jsonb_array_elements(payload->'parents') WHERE
   value->'member_id'=effect->'member_id' AND value->'collection'=effect->'collection' AND value->'local_id'=effect->'local_id';
  IF effect->>'action' IN ('correction','void') THEN
   IF effect->'parent_revision_id'='null'::jsonb OR
    ((effect->>'action'='void') IS DISTINCT FROM (COALESCE(source->'identity'->>'change','original')='void')) OR
    (proposal IS NULL AND COALESCE(source->'identity'->'parent',source->'parent','null'::jsonb)='null'::jsonb) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  ELSIF effect->>'action'='append' AND (effect->'parent_revision_id'<>'null'::jsonb OR
   COALESCE(source->'identity'->'parent',source->'parent','null'::jsonb)<>'null'::jsonb) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict';
  END IF;
  IF proposal IS NOT NULL AND (proposal->'parent_revision_id'<>effect->'parent_revision_id' OR
   effect->>'action' NOT IN ('correction','void') OR proposal->>'reason'='') THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 END LOOP;
 seen:=ARRAY[]::text[];
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'parents') LOOP
  key:=(proposal->>'member_id')||':'||(proposal->>'collection')||':'||(proposal->>'local_id');
  IF key=ANY(seen) OR NOT key=ANY(all_facts) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  seen:=seen||key;
 END LOOP;
 seen:=ARRAY[]::text[];
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'authorities') LOOP
  IF (proposal->>'kind'='historical_only')<>(proposal->'right'='null'::jsonb) OR
   proposal->'left'=proposal->'right' OR proposal->>'evidence_reference'='' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  key:=pg_catalog.encode(wl_ingestion._canonical_v1(proposal),'hex');
  IF key=ANY(seen) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  seen:=seen||key;
  FOREACH field IN ARRAY ARRAY['left','right'] LOOP
   ref:=proposal->field;
   IF ref<>'null'::jsonb AND ref->>'form'='incoming' THEN
    key:=(ref->>'member_id')||':'||(ref->>'collection')||':'||(ref->>'local_id');
    IF NOT key=ANY(all_facts) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   END IF;
  END LOOP;
 END LOOP;
 seen:=ARRAY[]::text[];
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'heads') LOOP
  key:=(proposal->>'kind')||':'||(proposal->>'key_digest');
  IF key=ANY(seen) OR proposal->'next_revision_id'=proposal->'prior_revision_id' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  seen:=seen||key;
  SELECT value INTO effect FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE
   value->'accepted_revision_id'=proposal->'next_revision_id' AND value->>'action'<>'duplicate';
  IF effect IS NULL OR effect->>'action' IN ('historical','mirror') THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  evidence:=staged->(effect->>'member_id');
  source:=CASE WHEN effect->>'collection'='membership' THEN evidence->'membership'
   ELSE evidence->(effect->>'collection')->((effect->>'local_id')::integer) END;
  IF proposal->>'kind'='activity' THEN
   IF source->>'record_type' IS DISTINCT FROM 'activity' OR proposal->'complete_base_id'<>'null'::jsonb OR
    (proposal->>'active')::boolean<>(effect->>'action'<>'void') OR
    proposal->>'key_digest'<>pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(
     pg_catalog.jsonb_build_object('version',1,'tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,
      'economic_group_id',effect->'economic_group_id'))),'hex') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  ELSE
   IF effect->>'collection'<>'snapshots' OR proposal->>'active'<>'true' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   -- A snapshot can update only its explicitly covered canonical domain.
   expected:=ARRAY[]::text[];
   FOR selector IN SELECT evidence->'coverage'->((value#>>'{}')::integer)
    FROM pg_catalog.jsonb_array_elements(source->'coverage_local_ids') LOOP
    IF selector->>'kind'<>'holdings' THEN CONTINUE; END IF;
    SELECT value->'target'->>'id' INTO name FROM pg_catalog.jsonb_array_elements(payload->'mappings')
     WHERE value->'member_id'=effect->'member_id' AND value->>'entity_kind'='account' AND value->'local_id'=selector->'account_local_id';
    SELECT COALESCE(pg_catalog.jsonb_agg(m.value->'target'->'id' ORDER BY m.value->'target'->>'id' COLLATE "C"),'[]'::jsonb)
     INTO children FROM pg_catalog.jsonb_array_elements(payload->'mappings') m(value)
     WHERE m.value->'member_id'=effect->'member_id' AND m.value->>'entity_kind'='instrument'
      AND selector->'instrument_scope'->'asset_local_ids' ? (m.value->>'local_id');
    replacement:=pg_catalog.jsonb_build_object('version',1,'tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,
     'account_id',name,'record_kind','holdings','instrument_scope',
     (selector->'instrument_scope')-'asset_local_ids'||pg_catalog.jsonb_build_object('instrument_ids',children));
    key:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(replacement)),'hex');
    expected:=expected||key;
    IF key=proposal->>'key_digest' AND ((selector->>'status'='complete')<>(proposal->'complete_base_id'=proposal->'next_revision_id')) THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   END LOOP;
   IF NOT (proposal->>'key_digest')=ANY(expected) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END IF;
 END LOOP;
"""
    if scale:
        sql=sql.replace("  SELECT value INTO proposal FROM pg_catalog.jsonb_array_elements(payload->'parents') WHERE\n   value->'member_id'=effect->'member_id' AND value->'collection'=effect->'collection' AND value->'local_id'=effect->'local_id';","  proposal:=parents_by_key->((effect->>'member_id')||':'||(effect->>'collection')||':'||(effect->>'local_id'));")
        sql=sql.replace("  SELECT value INTO effect FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE\n   value->'accepted_revision_id'=proposal->'next_revision_id' AND value->>'action'<>'duplicate';","  effect:=facts_by_revision->(proposal->>'next_revision_id');")
        sql=sql.replace("    SELECT value->'target'->>'id' INTO name FROM pg_catalog.jsonb_array_elements(payload->'mappings')\n     WHERE value->'member_id'=effect->'member_id' AND value->>'entity_kind'='account' AND value->'local_id'=selector->'account_local_id';","    name:=mapping_index->((effect->>'member_id')||':account:'||(selector->>'account_local_id'))->>'id';")
        sql=sql.replace('    SELECT COALESCE(pg_catalog.jsonb_agg(m.value->\'target\'->\'id\' ORDER BY m.value->\'target\'->>\'id\' COLLATE "C"),\'[]\'::jsonb)\n     INTO children FROM pg_catalog.jsonb_array_elements(payload->\'mappings\') m(value)\n     WHERE m.value->\'member_id\'=effect->\'member_id\' AND m.value->>\'entity_kind\'=\'instrument\'\n      AND selector->\'instrument_scope\'->\'asset_local_ids\' ? (m.value->>\'local_id\');','    SELECT COALESCE(pg_catalog.jsonb_agg(mapping_index->((effect->>\'member_id\')||\':instrument:\'||v)->\'id\'\n      ORDER BY mapping_index->((effect->>\'member_id\')||\':instrument:\'||v)->>\'id\' COLLATE "C"),\'[]\'::jsonb)\n     INTO children FROM pg_catalog.jsonb_array_elements_text(selector->\'instrument_scope\'->\'asset_local_ids\') v\n     WHERE mapping_index ? ((effect->>\'member_id\')||\':instrument:\'||v);')
    return sql


# Exact proposed entity body from stored evidence, shared by Plan validation
# and acceptance so both check and insert the same canonical body.
_ENTITY_BODY_SQL = r"""
   identity:=pg_catalog.jsonb_build_object('tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,'kind',kind,'value',target->>'id');
   issuer:='null'::jsonb;
   IF kind='instrument' AND source->'issuer_local_id'<>'null'::jsonb THEN
    issuer:=pg_catalog.jsonb_build_object('tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,
     'kind','issuer','value',refs->('issuer:'||(source->>'issuer_local_id'))->>'id');
   END IF;
   IF kind='account' THEN body:=pg_catalog.jsonb_build_object('id',identity,'category',source->'category','role',source->'role','label',source->'label');
   ELSIF kind='issuer' THEN body:=pg_catalog.jsonb_build_object('id',identity,'label',source->'label');
   ELSE
    body:=source-ARRAY['local_id','identifier','issuer_local_id'];
    IF source->>'kind' IN ('CASH','SECURITY') THEN body:=body||pg_catalog.jsonb_build_object('symbol',null); END IF;
    IF source->>'kind'='CRYPTO' AND source->'settlement_identity'='null'::jsonb THEN
     body:=body||pg_catalog.jsonb_build_object('settlement_identity',source->'network'); END IF;
    body:=body||pg_catalog.jsonb_build_object('id',identity,'issuer',issuer,'evidence_reference',evidence->'provenance'->'evidence_reference');
    IF source->'identifier'<>'null'::jsonb AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(body->'identifiers') WHERE value->'value'=source->'identifier') THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_evidence_unsupported';
    END IF;
   END IF;
""".lstrip('\n')


_CLOSURE_PLAN_BUDGET = r"""
 IF payload->>'version'='2' THEN
  IF (CASE WHEN pg_catalog.jsonb_typeof(payload->'heads')='array'
       THEN pg_catalog.jsonb_array_length(payload->'heads') ELSE 0 END)
   +(CASE WHEN pg_catalog.jsonb_typeof(payload->'closures')='array' THEN (
      SELECT COALESCE(sum(CASE WHEN pg_catalog.jsonb_typeof(j.value->'heads')='array'
       THEN pg_catalog.jsonb_array_length(j.value->'heads') ELSE 0 END),0)
      FROM pg_catalog.jsonb_array_elements(payload->'closures') j(value)) ELSE 0 END)>40000 THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
 END IF;
"""

_CLOSURE_PLAN_BOUNDS = r"""
 IF payload->>'version'='2' THEN
  IF EXISTS (
   SELECT 1 FROM (
    SELECT j.value->>'account_id' AS account,
     pg_catalog.lag(j.value->>'account_id') OVER (ORDER BY j.ordinal) AS previous
    FROM pg_catalog.jsonb_array_elements(payload->'closures') WITH ORDINALITY j(value,ordinal)
   ) ordered WHERE ordered.account COLLATE "C"<=ordered.previous COLLATE "C"
  ) OR EXISTS (
   SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'closures') j(value)
   CROSS JOIN LATERAL (
    SELECT p.value->>'key_digest' AS digest,
     pg_catalog.lag(p.value->>'key_digest') OVER (ORDER BY p.ordinal) AS previous
    FROM pg_catalog.jsonb_array_elements(j.value->'heads') WITH ORDINALITY p(value,ordinal)
   ) pins WHERE pins.digest COLLATE "C"<=pins.previous COLLATE "C"
          OR EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value)
                     WHERE h.value->>'key_digest'=pins.digest)
  ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 END IF;
"""

_CLOSURE_PLAN_MEMBERS = r"""
 IF EXISTS(
  SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'closures') c(value)
  WHERE staged->(c.value->>'closing_member_id')->'provenance'->'evidence_at'
        IS DISTINCT FROM c.value->'closing_time'
   OR NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'pinned_sources') p(value)
    WHERE p.value->'member_id'=c.value->'closing_member_id'
      AND p.value->'connection_id'=c.value->'connection_id')
 ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
"""



def _review_bundle_shape_sql(profile):
    """Bounded ReviewBundle shape: root keys, then Plan and ReviewDocument separately."""
    from ..ingestion.contracts import definition
    plan_shape = _MinimalErrorPredicate(profile=profile, bounded=True, namespace='core',
                                        fenced=True).assignments(
        definition('Plan', profile=profile)).replace('USING payload;', "USING (payload->'plan');")
    review_shape = _MinimalErrorPredicate(profile=profile, bounded=True, namespace='wire',
                                          fenced=True).assignments(
        definition('ReviewDocument', 'wire', profile=profile)).replace(
            'USING payload;', "USING (payload->'review');")
    root = (
        "shape_status:=CASE WHEN pg_catalog.jsonb_typeof(payload)='object' THEN CASE WHEN "
        "((payload) ?& ARRAY['version','review','plan']::text[]) AND "
        "(((payload)-ARRAY['version','review','plan']::text[])='{}'::jsonb) AND "
        "(((payload)->'version')='1'::jsonb) THEN 0 ELSE 1 END ELSE 1 END;\n")
    return (root +
            "IF shape_status=0 AND payload->'plan'<>'null'::jsonb THEN\n" + plan_shape +
            "END IF;\nIF shape_status=0 THEN\n" + review_shape + "END IF;\n")


def plan_validator_ddl(*, closures=False, bounded=False, scale=False):
    """Render Plan checks against stored stages, member pins and entity bodies.

    Call only under the operation's authenticated locks. This read-only helper
    does not authorize a session/lease, change a head or perform acceptance.
    """
    from ..ingestion.contracts import definition
    header = r"""
CREATE FUNCTION wl_ingestion._validate_plan_v1(p_tenant uuid,p_portfolio uuid,p_set uuid,p_bytes bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $plan$
DECLARE payload jsonb;shape_status integer;cursor integer;depth integer:=0;
 quoted boolean:=false;escaped boolean:=false;current_byte integer;
 selected wl_ingestion.sets%ROWTYPE;root wl_ingestion.roots%ROWTYPE;
 member wl_ingestion.members%ROWTYPE;stage wl_ingestion.stages%ROWTYPE;
 decision wl_ingestion.decisions%ROWTYPE;
 input jsonb;pin jsonb;evidence jsonb;mapping jsonb;target jsonb;source jsonb;body jsonb;
 identity jsonb;issuer jsonb;proposal jsonb;effect jsonb;ref jsonb;replacement jsonb;
 material jsonb;materials jsonb;source_key jsonb;source_keys jsonb;selector jsonb;children jsonb;
 refs jsonb;seen text[];declared text[]:=ARRAY[]::text[];expected text[];
 staged jsonb:='{}'::jsonb;proposed jsonb:='{}'::jsonb;entity_bodies jsonb:='{}'::jsonb;all_facts text[]:=ARRAY[]::text[];
 all_members text[];field text;kind text;name text;key text;local_id text;collection text;path text[];
 edit record;
BEGIN
"""
    if scale:
        header = header.replace(' edit record;\nBEGIN\n',
            ' edit record;\n mappings_by_member jsonb;mapping_index jsonb;facts_by_member jsonb;facts_by_key jsonb;facts_by_revision jsonb;parents_by_key jsonb;material_digests jsonb:=\'{}\'::jsonb;source_key_order jsonb:=\'{}\'::jsonb;source_key_digests jsonb:=\'{}\'::jsonb;material_digest_bytes bytea;source_key_bytes bytea;material_keys text[]:=ARRAY[]::text[];material_entries jsonb[]:=ARRAY[]::jsonb[];previous_material_count integer;\nBEGIN\n', 1)
    profile = 'scale' if scale else 'closures' if closures else 'r7'
    checked = _MinimalErrorPredicate(profile=profile, bounded=bounded, fenced=scale).assignments(
        definition('Plan', profile=profile))
    checked += "IF shape_status<>0 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE=CASE WHEN shape_status=2 THEN 'import_limit' ELSE 'import_invalid' END; END IF;\n"
    if closures:
        checked = _CLOSURE_PLAN_BUDGET + checked + _CLOSURE_PLAN_BOUNDS
    body = r"""
 IF p_tenant IS NULL OR p_portfolio IS NULL OR p_set IS NULL OR
  payload->>'tenant_id' IS DISTINCT FROM p_tenant::text OR
  payload->>'portfolio_id' IS DISTINCT FROM p_portfolio::text OR
  payload->>'set_id' IS DISTINCT FROM p_set::text THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
""" + _plan_state_checks_sql('p_set') + r"""
  refs:='{}'::jsonb;seen:=ARRAY[]::text[];expected:=ARRAY[]::text[];
  FOREACH kind IN ARRAY ARRAY['account','instrument','issuer'] LOOP
   name:=CASE kind WHEN 'account' THEN 'accounts' WHEN 'instrument' THEN 'assets' ELSE 'issuers' END;
   FOR source IN SELECT value FROM pg_catalog.jsonb_array_elements(evidence->name) LOOP
    expected:=expected||(kind||':'||(source->>'local_id'));
   END LOOP;
  END LOOP;
  FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=member.id::text LOOP
   key:=(mapping->>'entity_kind')||':'||(mapping->>'local_id');
   IF key=ANY(seen) OR NOT key=ANY(expected) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   seen:=seen||key;
   refs:=pg_catalog.jsonb_set(refs,ARRAY[key],(mapping->'target')-'mode');
  END LOOP;
  IF NOT expected<@seen THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_mapping_required'; END IF;
  FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=member.id::text LOOP
   kind:=mapping->>'entity_kind';local_id:=mapping->>'local_id';target:=mapping->'target';
   source:=evidence->CASE kind WHEN 'account' THEN 'accounts' WHEN 'instrument' THEN 'assets' ELSE 'issuers' END->(local_id::integer);
""" + _ENTITY_BODY_SQL + r"""   key:=kind||':'||(target->>'id');
   IF target->>'mode'='proposed' THEN
    IF pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(body)),'hex')<>target->>'version' OR
     (entity_bodies ? key AND entity_bodies->key<>body) THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    entity_bodies:=pg_catalog.jsonb_set(entity_bodies,ARRAY[key],body);
    proposed:=pg_catalog.jsonb_set(proposed,ARRAY[member.id::text||':'||kind||':'||local_id],target);
   ELSE
""" + _existing_target_check_sql() + r"""
    IF kind='account' THEN
     IF replacement->'category'<>source->'category' OR replacement->'role'<>source->'role' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    ELSIF kind='issuer' THEN
     IF replacement->'label'<>source->'label' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    ELSE
     FOREACH field IN ARRAY ARRAY['kind','currency','ticker','mic','symbol','network','settlement_identity','issuer'] LOOP
      IF replacement->field IS DISTINCT FROM body->field THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
     END LOOP;
     IF source->'identifier'<>'null'::jsonb THEN
      IF NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(replacement->'identifiers') WHERE value->'value'=source->'identifier') THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
     ELSIF (SELECT pg_catalog.jsonb_agg(value ORDER BY value->>'scheme' COLLATE "C",value->>'value' COLLATE "C") FROM pg_catalog.jsonb_array_elements(source->'identifiers')) IS DISTINCT FROM
      (SELECT pg_catalog.jsonb_agg(value ORDER BY value->>'scheme' COLLATE "C",value->>'value' COLLATE "C") FROM pg_catalog.jsonb_array_elements(replacement->'identifiers')) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    END IF;
   END IF;
  END LOOP;
"""
    tail = r"""
  FOR key IN SELECT pg_catalog.jsonb_object_keys(materials) LOOP
   all_facts:=all_facts||(member.id::text||':'||key);
  END LOOP;
  seen:=ARRAY[]::text[];
  FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->>'member_id'=member.id::text LOOP
   key:=(effect->>'collection')||':'||(effect->>'local_id');
   IF key=ANY(seen) OR NOT materials ? key THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   seen:=seen||key;
   IF pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(materials->key)),'hex')<>effect->>'financial_digest' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END LOOP;
 END LOOP;
 IF pg_catalog.jsonb_array_length(payload->'facts')<>pg_catalog.cardinality(all_facts) OR
  EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE NOT
   (value->>'member_id'||':'||(value->>'collection')||':'||(value->>'local_id'))=ANY(all_facts)) OR
  EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE NOT (value->>'member_id')=ANY(all_members)) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'new_entities') LOOP
  key:=(proposal->>'kind')||':'||(proposal->>'id');
  target:=proposed->(proposal->>'member_id'||':'||(proposal->>'kind')||':'||(proposal->>'local_id'));
  IF key=ANY(declared) OR target IS NULL OR target->>'id'<>proposal->>'id' OR target->>'version'<>proposal->>'version' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  declared:=declared||key;
 END LOOP;
 IF pg_catalog.cardinality(declared)<>(SELECT count(*) FROM pg_catalog.jsonb_object_keys(entity_bodies)) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 RETURN payload;
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('import_invalid','import_limit','import_conflict','import_stale','import_mapping_required','import_evidence_unsupported') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN data_exception THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $plan$;
REVOKE ALL ON FUNCTION wl_ingestion._validate_plan_v1(uuid,uuid,uuid,bytea) FROM PUBLIC;
"""
    if scale:
        tenant_prefix = """
 IF p_tenant IS NULL OR p_portfolio IS NULL OR p_set IS NULL OR
  payload->>'tenant_id' IS DISTINCT FROM p_tenant::text OR
  payload->>'portfolio_id' IS DISTINCT FROM p_portfolio::text OR
  payload->>'set_id' IS DISTINCT FROM p_set::text THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
"""
        assert body.startswith(tenant_prefix)
        body = tenant_prefix + _plan_indexes_sql(
            mappings_by_member=True, mapping_index=True, facts_by_member=True,
            facts_by_key=True, facts_by_revision=True, parents_by_key=True) + body[len(tenant_prefix):]
        old_mapping = "FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=member.id::text LOOP"
        new_mapping = "FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(COALESCE(mappings_by_member->(member.id::text),'[]'::jsonb)) LOOP"
        assert body.count(old_mapping) == 2, body.count(old_mapping)
        body = body.replace(old_mapping, new_mapping)
        old_facts = "FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->>'member_id'=member.id::text LOOP"
        new_facts = "FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(COALESCE(facts_by_member->(member.id::text),'[]'::jsonb)) LOOP"
        assert tail.count(old_facts) == 1, tail.count(old_facts)
        tail = tail.replace(old_facts, new_facts)
        fact_digest_old = "   IF pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(materials->key)),'hex')<>effect->>'financial_digest' THEN\n"
        assert tail.count(fact_digest_old) == 1
        tail = tail.replace(fact_digest_old, "   IF material_digests->>key<>effect->>'financial_digest' THEN\n", 1)
    tail = tail.replace(' RETURN payload;', _plan_local_relations_sql(scale=scale) + '\n RETURN payload;')
    if closures:
        tail = tail.replace(' RETURN payload;', _CLOSURE_PLAN_MEMBERS + ' RETURN payload;')
    return header + _checked_bytes_sql(16777216) + checked + body + _plan_material_sql(scale=scale) + tail


def _stream_authority_sql(*, scale=False):
    """Require an explicit choice for overlapping mapped activity streams."""
    sql = r"""
 FOR input IN SELECT i.value FROM pg_catalog.jsonb_each(incoming) i WHERE i.value->'typed'->>'record_type'='activity'
  AND i.value->>'change'<>'historical' AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') c(value)
   WHERE c.value->'parent_revision_id'=i.value->'accepted_revision_id' AND c.value->>'action'<>'duplicate') LOOP
  item:=input.value;
  FOR candidate IN SELECT i.value FROM pg_catalog.jsonb_each(incoming) i
   UNION ALL SELECT a.value FROM pg_catalog.jsonb_each(accepted_basis) a WHERE EXISTS(
    SELECT 1 FROM wl_ingestion.activity_heads h WHERE h.tenant_id=p_tenant AND h.portfolio_id=p_portfolio
     AND h.active AND h.revision_id::text=a.key) LOOP
   entry:=candidate.value;
   IF entry->'typed'->>'record_type' IS DISTINCT FROM 'activity' OR entry->>'change'='historical' OR
    item->'source'->'connection_id'=entry->'source'->'connection_id' OR
    item->'material'->'source_account'->'id' IS DISTINCT FROM entry->'material'->'source_account'->'id' OR
    item->'material'->'kind' IS DISTINCT FROM entry->'material'->'kind' THEN CONTINUE; END IF;
   stream_overlap:=false;
   FOR lhs_window IN SELECT w.value FROM pg_catalog.jsonb_array_elements(item->'windows') w(value)
    WHERE w.value->'account'->'id'=item->'material'->'source_account'->'id' AND w.value->'kind'=item->'source'->'kind' LOOP
    FOR rhs_window IN SELECT w.value FROM pg_catalog.jsonb_array_elements(entry->'windows') w(value)
     WHERE w.value->'account'->'id'=entry->'material'->'source_account'->'id' AND w.value->'kind'=entry->'source'->'kind' LOOP
     left_item:=lhs_window->'instrument_scope';right_item:=rhs_window->'instrument_scope';
     IF left_item->>'tag'='category' AND right_item->>'tag'='category' AND left_item->'category'<>right_item->'category' THEN CONTINUE; END IF;
     IF left_item->>'tag'='instruments' AND right_item->>'tag'='instruments' AND NOT EXISTS(
      SELECT 1 FROM pg_catalog.jsonb_array_elements(left_item->'instruments') l(value)
       JOIN pg_catalog.jsonb_array_elements(right_item->'instruments') r(value) ON l.value->'id'=r.value->'id') THEN CONTINUE; END IF;
     lhs_start:=CASE WHEN lhs_window->'time'->>'tag'='point' THEN lhs_window->'time'->'at' ELSE lhs_window->'time'->'start' END;
     lhs_end:=CASE WHEN lhs_window->'time'->>'tag'='point' THEN lhs_window->'time'->'at' ELSE lhs_window->'time'->'end' END;
     rhs_start:=CASE WHEN rhs_window->'time'->>'tag'='point' THEN rhs_window->'time'->'at' ELSE rhs_window->'time'->'start' END;
     rhs_end:=CASE WHEN rhs_window->'time'->>'tag'='point' THEN rhs_window->'time'->'at' ELSE rhs_window->'time'->'end' END;
     order_value:=LEFT_END_RIGHT_START;
     IF order_value<0 OR (order_value=0 AND NOT (
      COALESCE((lhs_window->'time'->>'end_inclusive')::boolean,true) AND
      COALESCE((rhs_window->'time'->>'start_inclusive')::boolean,true))) THEN CONTINUE; END IF;
     order_value:=RIGHT_END_LEFT_START;
     IF order_value<0 OR (order_value=0 AND NOT (
      COALESCE((rhs_window->'time'->>'end_inclusive')::boolean,true) AND
      COALESCE((lhs_window->'time'->>'start_inclusive')::boolean,true))) THEN CONTINUE; END IF;
     -- Unknown comparison cannot prove disjoint streams.
     stream_overlap:=true;EXIT;
    END LOOP;
    EXIT WHEN stream_overlap;
   END LOOP;
   IF stream_overlap AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(authority_edges) a(value) WHERE
    ((a.value->'left'=item->'accepted_revision_id' AND a.value->'right'=entry->'accepted_revision_id') OR
     (a.value->'right'=item->'accepted_revision_id' AND a.value->'left'=entry->'accepted_revision_id'))
     AND a.value->>'kind' IN ('mirror','independent','authority')) AND NOT EXISTS(
    SELECT 1 FROM (SELECT DISTINCT ON(a.id) a.* FROM wl_ingestion.authority_links a
     WHERE a.tenant_id=p_tenant AND a.portfolio_id=p_portfolio ORDER BY a.id,a.revision DESC) latest
    WHERE latest.decision_kind IN ('mirror','independent','authority') AND
     ((latest.left_revision_id::text=item->>'accepted_revision_id' AND latest.right_revision_id::text=entry->>'accepted_revision_id') OR
      (latest.right_revision_id::text=item->>'accepted_revision_id' AND latest.left_revision_id::text=entry->>'accepted_revision_id')) AND NOT EXISTS(
      SELECT 1 FROM pg_catalog.jsonb_array_elements(authority_edges) n(value) WHERE
       LEAST(n.value->>'left',n.value->>'right')=LEAST(latest.left_revision_id::text,latest.right_revision_id::text) AND
       GREATEST(n.value->>'left',n.value->>'right')=GREATEST(latest.left_revision_id::text,latest.right_revision_id::text))) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END LOOP;
 END LOOP;
"""
    if scale:
        sql = sql.replace('  item:=input.value;', '  item:=input;')
        sql = sql.replace("  AND i.value->>'change'<>'historical' AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') c(value)\n   WHERE c.value->'parent_revision_id'=i.value->'accepted_revision_id' AND c.value->>'action'<>'duplicate') LOOP", "  AND i.value->>'change'<>'historical' AND NOT (facts_children ? (i.value->>'accepted_revision_id')) LOOP")
    return sql.replace('LEFT_END_RIGHT_START', _minimal_order_sql('lhs_end', 'rhs_start')).replace(
        'RIGHT_END_LEFT_START', _minimal_order_sql('rhs_end', 'lhs_start'))


_CURRENT_HOLDINGS_SQL = r"""
 WITH hp_heads AS MATERIALIZED (
  SELECT h.tenant_id,h.portfolio_id,h.key_digest,h.account_id,h.account_version,a.label,
   r.id,r.input_id,r.created_at,pg_catalog.convert_from(r.typed_bytes,'UTF8')::jsonb AS data,
   pg_catalog.convert_from(h.scope_bytes,'UTF8')::jsonb AS scope
  FROM wl_ingestion.snapshot_heads h
  JOIN wl_ingestion.source_revisions r ON (r.tenant_id,r.portfolio_id,r.id)=
   (h.tenant_id,h.portfolio_id,h.latest_revision_id)
  JOIN wl_pg.accounts a ON (a.tenant_id,a.portfolio_id,a.id,a.version)=
   (h.tenant_id,h.portfolio_id,h.account_id,h.account_version)
  WHERE h.tenant_id=HOLDINGS_TENANT AND h.portfolio_id=HOLDINGS_PORTFOLIO AND h.fact_kind='holdings'
 ), hp_booked AS MATERIALIZED (
  WITH plan_documents AS MATERIALIZED (
   SELECT ap.id,ap.created_at,pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb AS data
   FROM wl_ingestion.accepted_plans ap
   WHERE (ap.tenant_id,ap.portfolio_id)=(HOLDINGS_TENANT,HOLDINGS_PORTFOLIO)
  )
  SELECT DISTINCT ON (f.value->>'accepted_revision_id')
   f.value->>'accepted_revision_id' AS revision_id,f.value->'member_id' AS member_id,
   d.data->'mappings' AS mappings
  FROM plan_documents d
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(d.data->'facts') WITH ORDINALITY f(value,ordinality)
  WHERE f.value->>'action'<>'duplicate'
  ORDER BY f.value->>'accepted_revision_id',d.created_at,d.id,f.ordinality
 ), hp_lineage AS MATERIALIZED (
  SELECT l.input_id,l.local_id,l.source_revision_id
  FROM wl_ingestion.lineage l
  WHERE (l.tenant_id,l.portfolio_id,l.collection)=(HOLDINGS_TENANT,HOLDINGS_PORTFOLIO,'records')
 ), hp_positions AS MATERIALIZED (
  WITH head_positions AS MATERIALIZED (
   SELECT h.key_digest,h.account_id,h.scope,l.source_revision_id
   FROM hp_heads h
   CROSS JOIN LATERAL pg_catalog.jsonb_array_elements_text(h.data->'position_local_ids') p(local_id)
   JOIN hp_lineage l ON (l.input_id,l.local_id)=(h.input_id,p.local_id)
  ), position_documents AS MATERIALIZED (
   SELECT pr.id,pg_catalog.convert_from(pr.typed_bytes,'UTF8')::jsonb AS typed
   FROM wl_ingestion.source_revisions pr
   JOIN (SELECT DISTINCT source_revision_id FROM head_positions) needed ON needed.source_revision_id=pr.id
   WHERE (pr.tenant_id,pr.portfolio_id,pr.collection)=(HOLDINGS_TENANT,HOLDINGS_PORTFOLIO,'records')
  )
  SELECT h.key_digest,count(*) AS position_count
  FROM head_positions h
  JOIN position_documents pos ON pos.id=h.source_revision_id
  JOIN hp_booked booked ON booked.revision_id=pos.id::text
  CROSS JOIN LATERAL (
   SELECT pg_catalog.jsonb_object_agg(m.value->>'entity_kind',m.value->'target')->'account' AS account,
          pg_catalog.jsonb_object_agg(m.value->>'entity_kind',m.value->'target')->'instrument' AS instrument
   FROM pg_catalog.jsonb_array_elements(booked.mappings) m(value)
   WHERE m.value->'member_id'=booked.member_id AND (
    (m.value->>'entity_kind'='account' AND m.value->'local_id'=pos.typed->'source_account_local_id')
    OR (m.value->>'entity_kind'='instrument' AND m.value->'local_id'=pos.typed->'asset_local_id'))
  ) mapped
  JOIN wl_pg.instruments i ON (i.tenant_id,i.portfolio_id,i.id,i.version)=
    (HOLDINGS_TENANT,HOLDINGS_PORTFOLIO,(mapped.instrument->>'id')::uuid,mapped.instrument->>'version')
  WHERE pos.typed->>'record_type'='position' AND (mapped.account->>'id')::uuid=h.account_id AND (
   h.scope->>'tag'='all' OR (h.scope->>'tag'='category' AND h.scope->>'category'=i.kind)
   OR (h.scope->>'tag'='instruments' AND h.scope->'instrument_ids' ? i.id::text))
  GROUP BY h.key_digest
 )
 SELECT h.key_digest,h.account_id,h.account_version,h.label,h.id AS revision_id,
  h.data->'as_of' AS as_of,h.created_at AS accepted_at,
  CASE WHEN origin.connections=1 AND origin.all_pinned THEN origin.connection_id END AS connection_id,
  COALESCE(positions.position_count,0) AS position_count,active.id AS closure_id,active.closed_at,active.closing_time
 FROM hp_heads h
 LEFT JOIN hp_positions positions USING (key_digest)
 CROSS JOIN LATERAL (
  SELECT count(DISTINCT c.connection_id) AS connections,min(c.connection_id)::uuid AS connection_id,
   bool_and(c.connection_id IS NOT NULL) AS all_pinned
  FROM wl_ingestion.lineage l
  CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb
     #>>'{source,connection_id}' AS connection_id) c
  WHERE (l.tenant_id,l.portfolio_id,l.source_revision_id)=(h.tenant_id,h.portfolio_id,h.id)
 ) origin
 LEFT JOIN LATERAL (
  SELECT c.id,c.closed_at,pg_catalog.convert_from(c.closing_time_bytes,'UTF8')::jsonb AS closing_time
  FROM wl_ingestion.account_closures c
  WHERE (c.tenant_id,c.portfolio_id,c.account_id)=(h.tenant_id,h.portfolio_id,h.account_id)
   AND pg_catalog.convert_from(c.heads_bytes,'UTF8')::jsonb @>
    pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('key_digest',h.key_digest,'revision_id',h.id::text))
  ORDER BY c.created_at DESC,c.id DESC LIMIT 1
 ) active ON true
"""

# The same account grouping and selected-head order are used at prepare and confirmation.
_HOLDINGS_ACCOUNTS_SQL = r"""
 SELECT h.account_id,
  (pg_catalog.array_agg(h.account_version ORDER BY h.accepted_at DESC,h.revision_id DESC,h.key_digest DESC))[1]
    AS account_version,
  (pg_catalog.array_agg(h.label ORDER BY h.accepted_at DESC,h.revision_id DESC,h.key_digest DESC))[1] AS label,
  (pg_catalog.array_agg(h.as_of ORDER BY h.accepted_at DESC,h.revision_id DESC,h.key_digest DESC))[1] AS as_of,
  count(*) AS head_count,sum(h.position_count)::bigint AS position_count,
  min(h.connection_id::text)::uuid AS connection_id,count(DISTINCT h.connection_id) AS connection_count,
  bool_and(h.connection_id IS NOT NULL) AS all_pinned,bool_and(h.closure_id IS NOT NULL) AS closed,
  max(h.closed_at) AS closed_at,
  CASE WHEN count(*)<=64 THEN pg_catalog.jsonb_agg(
   pg_catalog.jsonb_build_object('key_digest',h.key_digest,'revision_id',h.revision_id::text)
   ORDER BY h.key_digest COLLATE "C") ELSE '[]'::jsonb END AS heads
 FROM holdings h GROUP BY h.account_id
"""


def _current_holdings_sql(tenant, portfolio):
    return _CURRENT_HOLDINGS_SQL.replace('HOLDINGS_TENANT', tenant).replace('HOLDINGS_PORTFOLIO', portfolio)


_HEAD_FACTS_SQL = r"""
 WITH head_inputs AS MATERIALIZED (HEAD_INPUTS),
 heads AS MATERIALIZED (
  SELECT hi.tenant_id,hi.portfolio_id,hi.key_digest,hi.next_revision_id,snap.input_id,
   sh.account_id,sh.scope_bytes,snap.typed_bytes AS snapshot_typed
  FROM head_inputs hi
  JOIN wl_ingestion.source_revisions snap ON snap.tenant_id=hi.tenant_id AND snap.portfolio_id=hi.portfolio_id
   AND snap.id=hi.next_revision_id
  JOIN wl_ingestion.snapshot_heads sh ON sh.tenant_id=snap.tenant_id AND sh.portfolio_id=snap.portfolio_id
   AND sh.key_digest=hi.key_digest AND sh.fact_kind='holdings'
 ),
 records AS MATERIALIZED (
  SELECT DISTINCT l.tenant_id,l.portfolio_id,l.input_id,l.local_id,l.source_revision_id
  FROM wl_ingestion.lineage l
  JOIN (SELECT DISTINCT hh.tenant_id,hh.portfolio_id,hh.input_id FROM heads hh) sc
   ON sc.tenant_id=l.tenant_id AND sc.portfolio_id=l.portfolio_id AND sc.input_id=l.input_id
  WHERE l.collection='records'
 ),
 expanded AS MATERIALIZED (
  SELECT h.tenant_id,h.portfolio_id,h.key_digest,h.next_revision_id,h.input_id,
   h.account_id,h.scope_bytes,r.source_revision_id
  FROM heads h
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements_text(
   pg_catalog.convert_from(h.snapshot_typed,'UTF8')::jsonb->'position_local_ids') p(local_id)
  JOIN records r ON r.tenant_id=h.tenant_id AND r.portfolio_id=h.portfolio_id
   AND r.input_id=h.input_id AND r.local_id=p.local_id
 ),
 position_counts AS MATERIALIZED (
  SELECT e.tenant_id,e.portfolio_id,e.key_digest,e.next_revision_id,count(*)::bigint AS position_count
  FROM expanded e
  JOIN wl_ingestion.source_revisions pos ON pos.tenant_id=e.tenant_id AND pos.portfolio_id=e.portfolio_id
   AND pos.id=e.source_revision_id AND pos.collection='records'
  JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=pos.tenant_id AND rb.portfolio_id=pos.portfolio_id
   AND rb.revision_id=pos.id
  CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb AS account_target,
    pg_catalog.convert_from(rb.instrument_target_bytes,'UTF8')::jsonb AS instrument_target) targets
  JOIN wl_pg.instruments i ON i.tenant_id=pos.tenant_id AND i.portfolio_id=pos.portfolio_id
   AND i.id=(targets.instrument_target->>'id')::uuid
   AND i.version=targets.instrument_target->>'version'
  WHERE pg_catalog.convert_from(pos.typed_bytes,'UTF8')::jsonb->>'record_type'='position'
   AND (targets.account_target->>'id')::uuid=e.account_id
   AND (pg_catalog.convert_from(e.scope_bytes,'UTF8')::jsonb->>'tag'='all'
    OR (pg_catalog.convert_from(e.scope_bytes,'UTF8')::jsonb->>'tag'='category'
     AND pg_catalog.convert_from(e.scope_bytes,'UTF8')::jsonb->>'category'=i.kind)
    OR (pg_catalog.convert_from(e.scope_bytes,'UTF8')::jsonb->>'tag'='instruments'
     AND pg_catalog.convert_from(e.scope_bytes,'UTF8')::jsonb->'instrument_ids' ? i.id::text))
  GROUP BY e.tenant_id,e.portfolio_id,e.key_digest,e.next_revision_id
 )
 SELECT hi.tenant_id,hi.portfolio_id,hi.key_digest,hi.next_revision_id,
  CASE WHEN origin.connections=1 AND origin.all_pinned THEN origin.connection_id END AS connection_id,
  COALESCE(pc.position_count,0)::bigint AS position_count
 FROM head_inputs hi
 LEFT JOIN position_counts pc ON pc.tenant_id=hi.tenant_id AND pc.portfolio_id=hi.portfolio_id
  AND pc.key_digest=hi.key_digest AND pc.next_revision_id=hi.next_revision_id
 LEFT JOIN LATERAL (
  SELECT min(c.connection_id)::uuid AS connection_id,count(DISTINCT c.connection_id) AS connections,
   bool_and(c.connection_id IS NOT NULL) AS all_pinned
  FROM wl_ingestion.lineage l
  CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb
    #>>'{source,connection_id}' AS connection_id) c
  WHERE l.tenant_id=hi.tenant_id AND l.portfolio_id=hi.portfolio_id AND l.source_revision_id=hi.next_revision_id
 ) origin ON true
"""


def _head_facts_sql(inputs):
    """Return the shared head connection and position-count query for input rows."""
    if 'HEAD_INPUTS' in inputs:
        raise ValueError('Invalid head input')
    return _HEAD_FACTS_SQL.replace('HEAD_INPUTS', inputs)


_HOLDINGS_SUMMARY_SQL = r"""
 SELECT a.account_id,a.account_version,a.label,a.as_of,a.head_count,a.position_count,
  CASE WHEN a.connection_count=1 AND a.all_pinned THEN a.connection_id ELSE NULL END AS connection_id,
  a.connection_count,a.all_pinned,a.closed,a.closed_at,a.heads,a.closing_time
 FROM (
  SELECT sh.account_id,
   (pg_catalog.array_agg(sh.account_version ORDER BY e.plan_created_at DESC,e.next_revision_id DESC,
     sh.key_digest DESC))[1] AS account_version,
   (pg_catalog.array_agg(acc.label ORDER BY e.plan_created_at DESC,e.next_revision_id DESC,
     sh.key_digest DESC))[1] AS label,
   (pg_catalog.array_agg(pg_catalog.convert_from(r.typed_bytes,'UTF8')::jsonb->'as_of'
     ORDER BY e.plan_created_at DESC,e.next_revision_id DESC,sh.key_digest DESC))[1] AS as_of,
   count(*)::bigint AS head_count,sum(e.position_count)::bigint AS position_count,
   min(e.connection_id::text)::uuid AS connection_id,count(DISTINCT e.connection_id)::bigint AS connection_count,
   bool_and(e.connection_id IS NOT NULL) AS all_pinned,bool_and(c.id IS NOT NULL) AS closed,
   max(c.closed_at) AS closed_at,
   (pg_catalog.array_agg(pg_catalog.convert_from(c.closing_time_bytes,'UTF8')::jsonb
     ORDER BY c.closed_at DESC NULLS LAST,c.created_at DESC,c.id DESC))[1] AS closing_time,
   CASE WHEN count(*)<=64 THEN pg_catalog.jsonb_agg(
    pg_catalog.jsonb_build_object('key_digest',sh.key_digest,'revision_id',e.next_revision_id::text)
    ORDER BY sh.key_digest COLLATE "C") ELSE '[]'::jsonb END AS heads
  FROM wl_ingestion.snapshot_heads sh
  JOIN wl_ingestion.head_effects e ON e.tenant_id=sh.tenant_id AND e.portfolio_id=sh.portfolio_id
   AND e.kind='snapshot' AND e.key_digest=sh.key_digest AND e.next_revision_id=sh.latest_revision_id
  JOIN wl_ingestion.source_revisions r ON r.tenant_id=sh.tenant_id AND r.portfolio_id=sh.portfolio_id
   AND r.id=sh.latest_revision_id
  JOIN wl_pg.accounts acc ON acc.tenant_id=sh.tenant_id AND acc.portfolio_id=sh.portfolio_id
   AND acc.id=sh.account_id AND acc.version=sh.account_version
  LEFT JOIN LATERAL (
   WITH closures AS MATERIALIZED (
    SELECT c.id,c.account_id,c.created_at,c.closed_at,c.closing_time_bytes,
     p.value->>'key_digest' AS key_digest,p.value->>'revision_id' AS revision_id
    FROM wl_ingestion.account_closures c
    CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
     pg_catalog.convert_from(c.heads_bytes,'UTF8')::jsonb) p(value)
    WHERE c.tenant_id=HOLDINGS_TENANT AND c.portfolio_id=HOLDINGS_PORTFOLIO
   ), ranked AS (
    SELECT c.*,row_number() OVER (PARTITION BY c.account_id,c.key_digest,c.revision_id
     ORDER BY c.created_at DESC,c.id DESC) AS rn FROM closures c
   )
   SELECT ranked.id,ranked.closed_at,ranked.closing_time_bytes,ranked.created_at
   FROM ranked WHERE ranked.account_id=sh.account_id AND ranked.key_digest=sh.key_digest
    AND ranked.revision_id=sh.latest_revision_id::text AND ranked.rn=1 LIMIT 1
  ) c ON true
  WHERE sh.tenant_id=HOLDINGS_TENANT AND sh.portfolio_id=HOLDINGS_PORTFOLIO AND sh.fact_kind='holdings'
  GROUP BY sh.account_id
 ) a
"""


def _holdings_summary_sql(tenant, portfolio):
    return _HOLDINGS_SUMMARY_SQL.replace('HOLDINGS_TENANT', tenant).replace('HOLDINGS_PORTFOLIO', portfolio)


def _holdings_head_check_sql(tenant, portfolio):
    return (""" IF EXISTS(SELECT 1 FROM wl_ingestion.snapshot_heads sh
  WHERE sh.tenant_id=""" + tenant + """ AND sh.portfolio_id=""" + portfolio + """
   AND sh.fact_kind='holdings' AND NOT EXISTS(SELECT 1 FROM wl_ingestion.head_effects e
    WHERE e.tenant_id=sh.tenant_id AND e.portfolio_id=sh.portfolio_id AND e.kind='snapshot'
     AND e.key_digest=sh.key_digest AND e.next_revision_id=sh.latest_revision_id)) THEN
  RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
""")


def _scale_references_closures_sql(tenant, portfolio):
    return (""" IF payload->>'version'='2' THEN
""" + _holdings_head_check_sql(tenant, portfolio) + """  IF EXISTS (
   WITH accounts AS (
""" + _holdings_summary_sql(tenant, portfolio) + """
   )
   SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'closures') c(value)
   LEFT JOIN accounts a ON a.account_id=(c.value->>'account_id')::uuid
   WHERE a.heads IS DISTINCT FROM c.value->'heads' OR a.closed OR NOT a.all_pinned OR a.connection_count<>1
    OR a.connection_id::text IS DISTINCT FROM c.value->>'connection_id'
    OR a.account_version IS DISTINCT FROM c.value->>'account_version'
  ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 END IF;
""")


def _scale_prepare_closures_sql(tenant, portfolio):
    text = _PREPARE_CLOSURES_SQL
    old = " IF review->>'state'='NEEDS_MAPPING' THEN\n"
    assert text.count(old) == 1
    text = text.replace(old, _holdings_head_check_sql(tenant, portfolio) + old, 1)
    old = "  WITH holdings AS MATERIALIZED (CURRENT_HOLDINGS),\n  accounts AS (HOLDINGS_ACCOUNTS),\n"
    assert text.count(old) == 1
    text = text.replace(old, "  WITH accounts AS MATERIALIZED (\n" + _holdings_summary_sql(tenant, portfolio) + "\n  ),\n", 1)
    old = "   EXISTS (SELECT 1 FROM holdings h WHERE h.connection_id IS NULL)"
    assert text.count(old) == 1
    text = text.replace(old, "   EXISTS (SELECT 1 FROM accounts a WHERE NOT a.all_pinned)", 1)
    assert 'CURRENT_HOLDINGS' not in text and 'HOLDINGS_ACCOUNTS' not in text
    return text


_REFERENCES_CLOSURES_SQL = r"""
 IF payload->>'version'='2' AND EXISTS (
  WITH holdings AS (CURRENT_HOLDINGS), accounts AS (HOLDINGS_ACCOUNTS)
  SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'closures') c(value)
  LEFT JOIN accounts a ON a.account_id=(c.value->>'account_id')::uuid
  WHERE a.heads IS DISTINCT FROM c.value->'heads' OR a.closed OR NOT a.all_pinned OR a.connection_count<>1
   OR a.connection_id::text IS DISTINCT FROM c.value->>'connection_id'
   OR a.account_version IS DISTINCT FROM c.value->>'account_version'
 ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
"""


_SCALE_MATERIAL_LOOP_OLD = "  FOR key IN SELECT pg_catalog.jsonb_object_keys(materials) LOOP\n   collection:=pg_catalog.split_part(key,':',1);local_id:=pg_catalog.split_part(key,':',2);\n   source:=CASE WHEN collection='membership' THEN evidence->'membership' ELSE evidence->collection->(local_id::integer) END;\n   SELECT f.value INTO target FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)\n    WHERE f.value->>'member_id'=input.member_id::text AND f.value->>'collection'=collection AND f.value->>'local_id'=local_id;\n   item:=pg_catalog.jsonb_build_object('economic_group_id',target->'economic_group_id','accepted_revision_id',target->'accepted_revision_id',\n    'change',target->'action','windows',(SELECT COALESCE(pg_catalog.jsonb_agg(cv.value),'[]'::jsonb) FROM pg_catalog.jsonb_each(materials) cv\n     WHERE cv.key LIKE 'coverage:%'),'source',source_keys->key,'material',materials->key,'typed',source,\n    'revision',CASE WHEN collection='records' THEN source->'identity'->'revision' ELSE source->'revision' END);\n   incoming:=pg_catalog.jsonb_set(incoming,ARRAY[input.member_id::text||':'||key],item);\n   IF source->>'record_type'='activity' THEN\n    claims:=claims||(source->'economic_references')||CASE WHEN source->'cash_flow'='null'::jsonb THEN '[]'::jsonb\n     ELSE (SELECT COALESCE(pg_catalog.jsonb_agg(x.value),'[]'::jsonb) FROM (VALUES(source->'cash_flow'->'counterpart'),(source->'cash_flow'->'cash_leg_of')) x(value) WHERE x.value<>'null'::jsonb) END;\n   END IF;\n   scope_keys:=scope_keys||pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source_keys->key)),'hex');\n  END LOOP;\n"
_SCALE_MATERIAL_LOOP_NEW = "  SELECT COALESCE(pg_catalog.jsonb_agg(cv.value),'[]'::jsonb) INTO coverage_windows\n   FROM pg_catalog.jsonb_each(materials) cv WHERE cv.key LIKE 'coverage:%';\n  WITH rows AS MATERIALIZED (\n   SELECT e.key AS key,e.value AS material,source_keys->e.key AS source_key,\n    pg_catalog.split_part(e.key,':',1) AS collection,pg_catalog.split_part(e.key,':',2) AS local_id,\n    CASE WHEN pg_catalog.split_part(e.key,':',1)='membership' THEN evidence->'membership'\n     ELSE evidence->pg_catalog.split_part(e.key,':',1)->((pg_catalog.split_part(e.key,':',2))::integer) END AS typed\n   FROM pg_catalog.jsonb_each(materials) e(key,value)\n  )\n  SELECT COALESCE(pg_catalog.jsonb_object_agg(input.member_id::text||':'||r.key,\n    pg_catalog.jsonb_build_object('economic_group_id',\n     (facts_by_key->(input.member_id::text||':'||r.key))->'economic_group_id',\n     'accepted_revision_id',(facts_by_key->(input.member_id::text||':'||r.key))->'accepted_revision_id',\n     'change',(facts_by_key->(input.member_id::text||':'||r.key))->'action',\n     'windows',CASE WHEN r.typed->>'record_type'='activity' THEN coverage_windows ELSE '[]'::jsonb END,'source',r.source_key,'material',r.material,'typed',r.typed,\n     'revision',CASE WHEN r.collection='records' THEN r.typed->'identity'->'revision' ELSE r.typed->'revision' END)),'{}'::jsonb),\n   COALESCE(pg_catalog.array_agg((source_key_digests->>r.key)),ARRAY[]::text[])\n   INTO input_incoming,input_scope_keys FROM rows r;\n  WITH rows AS MATERIALIZED (\n   SELECT CASE WHEN pg_catalog.split_part(e.key,':',1)='membership' THEN evidence->'membership'\n     ELSE evidence->pg_catalog.split_part(e.key,':',1)->((pg_catalog.split_part(e.key,':',2))::integer) END AS typed\n   FROM pg_catalog.jsonb_each(materials) e(key,value)\n  )\n  SELECT COALESCE(pg_catalog.jsonb_agg(c.value),'[]'::jsonb) INTO input_claims\n   FROM rows r CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(\n    CASE WHEN r.typed->>'record_type'='activity' THEN (r.typed->'economic_references')||\n      CASE WHEN r.typed->'cash_flow'='null'::jsonb THEN '[]'::jsonb\n       ELSE (SELECT COALESCE(pg_catalog.jsonb_agg(x.value),'[]'::jsonb)\n        FROM (VALUES(r.typed->'cash_flow'->'counterpart'),(r.typed->'cash_flow'->'cash_leg_of')) x(value)\n        WHERE x.value<>'null'::jsonb) END\n     ELSE '[]'::jsonb END) c(value);\n  incoming:=incoming||input_incoming;\n  claims:=claims||input_claims;\n  scope_keys:=scope_keys||input_scope_keys;\n"
_SCALE_IDENTITY_CHECK_SQL = r"""
 SELECT COALESCE(pg_catalog.jsonb_object_agg(g.claim_key,g.rows),'{}'::jsonb) INTO lineage_by_claim FROM (
  SELECT s.claim_key,pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('revision_id',s.revision_id,
   'canonical',s.source_claim_bytes=wl_ingestion._canonical_v1(s.claim))) AS rows
  FROM (
   SELECT l.source_revision_id::text AS revision_id,l.source_claim_bytes,c.claim,
    pg_catalog.jsonb_build_object('source',c.claim->'source','revision',c.claim->'revision')::text AS claim_key
   FROM (
    SELECT DISTINCT unnest(scope_keys) AS digest
   ) k
   CROSS JOIN LATERAL (
    SELECT sr.id
    FROM wl_ingestion.source_revisions sr
    WHERE sr.tenant_id=p_tenant AND sr.portfolio_id=p_portfolio AND sr.source_key=k.digest
   ) sr
   JOIN wl_ingestion.lineage l ON l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio
    AND l.source_revision_id=sr.id
   CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb AS claim) c
  ) s GROUP BY s.claim_key
 ) g;
 has_lineage:=lineage_by_claim<>'{}'::jsonb;
 SELECT COALESCE(pg_catalog.jsonb_object_agg(f.id::text,'true'::jsonb),'{}'::jsonb) INTO existing_revisions
 FROM (
  SELECT DISTINCT (value->>'accepted_revision_id')::uuid AS id
  FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
  WHERE value->>'action'<>'duplicate'
 ) f
 WHERE (SELECT s.id FROM wl_ingestion.source_revisions s
  WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.id=f.id) IS NOT NULL;
 SELECT COALESCE(pg_catalog.jsonb_object_agg(g.digest,g.entries),'{}'::jsonb) INTO accepted_source_index
 FROM (SELECT accepted_source_digests->>e.key AS digest,pg_catalog.jsonb_object_agg(e.key,e.value) AS entries
  FROM pg_catalog.jsonb_each(accepted_basis) e(key,value) GROUP BY accepted_source_digests->>e.key) g;
 SELECT EXISTS(
  SELECT 1 FROM (
   SELECT (incoming->((f.value->>'member_id')||':'||(f.value->>'collection')||':'||(f.value->>'local_id')))->'source' AS source,
          (incoming->((f.value->>'member_id')||':'||(f.value->>'collection')||':'||(f.value->>'local_id')))->'revision' AS revision,
          (incoming->((f.value->>'member_id')||':'||(f.value->>'collection')||':'||(f.value->>'local_id')))->'material' AS material,
          f.value->>'accepted_revision_id' AS rid
   FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
  ) s WHERE s.source IS NOT NULL
  GROUP BY s.source::text,s.revision::text HAVING count(DISTINCT (s.material::text,s.rid))>1
 ) INTO identity_conflict;
"""
_SCALE_IDENTITY_BLOCK_OLD = "  key:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(pg_catalog.jsonb_build_object('source',source_key,'revision',item->'revision'))),'hex');\n  IF identities ? key AND (identities->key->'source'<>source_key OR identities->key->'material'<>material OR\n   identities->key->'accepted_revision_id'<>effect->'accepted_revision_id') THEN\n   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n  identities:=pg_catalog.jsonb_set(identities,ARRAY[key],item||pg_catalog.jsonb_build_object('accepted_revision_id',effect->'accepted_revision_id'));\n"



_OLD_NEEDED_BLOCK = r''' -- Include active activity heads for same-account competing-stream checks.
 SELECT COALESCE(array_agg(DISTINCT wanted.id),ARRAY[]::uuid[]) INTO needed FROM (
  SELECT (f.value->>'accepted_revision_id')::uuid AS id FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->>'action'='duplicate'
   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') n(value) WHERE n.value->'accepted_revision_id'=f.value->'accepted_revision_id' AND n.value->>'action'<>'duplicate')
  UNION ALL SELECT (f.value->>'parent_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'parent_revision_id'<>'null'::jsonb
   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') n(value) WHERE n.value->'accepted_revision_id'=f.value->'parent_revision_id' AND n.value->>'action'<>'duplicate')
  UNION ALL SELECT (edge.value->>'accepted_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'authorities') a(value)
   CROSS JOIN LATERAL (VALUES(a.value->'left'),(a.value->'right')) edge(value) WHERE edge.value->>'form'='accepted'
  UNION ALL SELECT (value->>'prior_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') WHERE value->'prior_revision_id'<>'null'::jsonb
  UNION ALL SELECT (h.value->>'complete_base_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->'complete_base_id'<>'null'::jsonb
   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'accepted_revision_id'=h.value->'complete_base_id' AND f.value->>'action'<>'duplicate')
  UNION ALL SELECT l.source_revision_id FROM wl_ingestion.lineage l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio
   AND EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(claims) c(value) WHERE
    (pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection']=c.value-'revision'
    AND (c.value->'revision'='null'::jsonb OR c.value->'revision'=pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'revision'))
  UNION ALL SELECT h.revision_id FROM wl_ingestion.activity_heads h WHERE h.tenant_id=p_tenant AND h.portfolio_id=p_portfolio AND h.active
  UNION ALL SELECT s.id FROM wl_ingestion.source_revisions s WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.source_key=ANY(scope_keys)
 ) wanted;
'''

def _competing_heads_sql(tenant, portfolio):
    """Shared active-head metadata and competing-head CTEs for needed and basis."""
    sql = r""" active_heads AS MATERIALIZED (
   SELECT h.revision_id,
    (SELECT l.source_claim_bytes FROM wl_ingestion.lineage l
     WHERE l.tenant_id=TENANT_EXPR AND l.portfolio_id=PORTFOLIO_EXPR AND l.source_revision_id=h.revision_id
      AND l.collection='records' ORDER BY l.input_id,l.local_id LIMIT 1) AS claim
   FROM wl_ingestion.activity_heads h
   WHERE h.tenant_id=TENANT_EXPR AND h.portfolio_id=PORTFOLIO_EXPR AND h.active
    AND EXISTS(SELECT 1 FROM incoming_activities)
  ), head_meta AS MATERIALIZED (
   SELECT ah.revision_id,
    (SELECT (pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id')::uuid
     FROM wl_ingestion.revision_bookings rb
     WHERE rb.tenant_id=TENANT_EXPR AND rb.portfolio_id=PORTFOLIO_EXPR AND rb.revision_id=ah.revision_id) AS account_id,
    CASE WHEN ah.claim IS NULL THEN NULL ELSE
     pg_catalog.convert_from(ah.claim,'UTF8')::jsonb#>>'{source,connection_id}' END AS connection_id
   FROM active_heads ah
  ), competing_heads AS MATERIALIZED (
   SELECT DISTINCT ah.revision_id
   FROM head_meta ah
   JOIN incoming_activities ia ON ia.account_id=ah.account_id
   JOIN wl_ingestion.source_revisions sr ON sr.tenant_id=TENANT_EXPR AND sr.portfolio_id=PORTFOLIO_EXPR AND sr.id=ah.revision_id
   WHERE ah.connection_id IS DISTINCT FROM ia.connection_id
    AND (pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'kind')=ia.kind
  )"""
    return sql.replace('TENANT_EXPR', tenant).replace('PORTFOLIO_EXPR', portfolio)


_SCALE_NEEDED_SQL = r''' -- Include active activity heads for same-account competing-stream checks.
 IF EXISTS(SELECT 1 FROM pg_catalog.jsonb_each(incoming) i
   WHERE i.value->'typed'->>'record_type'='activity' AND i.value->>'change' NOT IN ('historical','duplicate')) THEN
  IF EXISTS(
   SELECT 1 FROM wl_ingestion.activity_heads h
   LEFT JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=h.tenant_id AND rb.portfolio_id=h.portfolio_id AND rb.revision_id=h.revision_id
   WHERE h.tenant_id=p_tenant AND h.portfolio_id=p_portfolio AND h.active AND (
    rb.revision_id IS NULL OR rb.account_target_bytes IS NULL
    OR (pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id') IS NULL
    OR NOT EXISTS(SELECT 1 FROM wl_ingestion.lineage l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio
      AND l.source_revision_id=h.revision_id AND l.collection='records'))) THEN
   RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 END IF;
 SELECT COALESCE(array_agg(DISTINCT wanted.id),ARRAY[]::uuid[]) INTO needed FROM (
  WITH incoming_keys AS MATERIALIZED (
   SELECT DISTINCT pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(i.value->'source')),'hex') AS source_key,
    i.value->>'revision' AS revision
   FROM pg_catalog.jsonb_each(incoming) i
  ), incoming_chain AS MATERIALIZED (
   SELECT s.id,s.source_key,s.parent_id
   FROM (SELECT DISTINCT incoming_keys.source_key FROM incoming_keys) k
   CROSS JOIN LATERAL (
    SELECT sr.id,sr.source_key,sr.parent_id
    FROM wl_ingestion.source_revisions sr
    WHERE sr.tenant_id=p_tenant AND sr.portfolio_id=p_portfolio AND sr.source_key=k.source_key
   ) s
  ), incoming_leaves AS MATERIALIZED (
   SELECT c.id,c.source_key
   FROM incoming_chain c
   WHERE NOT EXISTS(SELECT 1 FROM incoming_chain child WHERE child.parent_id=c.id)
  ), decided_parents AS MATERIALIZED (
   SELECT (p.value->>'parent_revision_id')::uuid AS id
   FROM pg_catalog.jsonb_array_elements(payload->'parents') p(value)
   WHERE p.value->'parent_revision_id'<>'null'::jsonb
   UNION
   SELECT (f.value->>'parent_revision_id')::uuid
   FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
   WHERE f.value->'parent_revision_id'<>'null'::jsonb
  ), incoming_activities AS MATERIALIZED (
   SELECT DISTINCT (i.value->'material'->'source_account'->>'id')::uuid AS account_id,
    i.value->'material'->>'kind' AS kind,
    i.value->'source'->>'connection_id' AS connection_id
   FROM pg_catalog.jsonb_each(incoming) i
   WHERE i.value->'typed'->>'record_type'='activity'
    AND i.value->>'change' NOT IN ('historical','duplicate')
    AND i.value->'material'->'source_account'->>'id' IS NOT NULL
  ),COMPETING_HEADS_CTES
  SELECT (f.value->>'accepted_revision_id')::uuid AS id FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->>'action'='duplicate'
   AND NOT (facts_by_revision ? (f.value->>'accepted_revision_id'))
  UNION ALL SELECT (f.value->>'parent_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'parent_revision_id'<>'null'::jsonb
   AND NOT (facts_by_revision ? (f.value->>'parent_revision_id'))
  UNION ALL SELECT (edge.value->>'accepted_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'authorities') a(value)
   CROSS JOIN LATERAL (VALUES(a.value->'left'),(a.value->'right')) edge(value) WHERE edge.value->>'form'='accepted'
  UNION ALL SELECT (value->>'prior_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') WHERE value->'prior_revision_id'<>'null'::jsonb
  UNION ALL SELECT (h.value->>'complete_base_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->'complete_base_id'<>'null'::jsonb
   AND NOT (facts_by_revision ? (h.value->>'complete_base_id'))
  UNION ALL SELECT id FROM incoming_leaves
  UNION ALL SELECT s.id FROM (SELECT DISTINCT incoming_keys.source_key,incoming_keys.revision FROM incoming_keys) k
   CROSS JOIN LATERAL (
    SELECT sr.id FROM wl_ingestion.source_revisions sr
    WHERE sr.tenant_id=p_tenant AND sr.portfolio_id=p_portfolio
     AND sr.source_key=k.source_key AND sr.source_revision=k.revision
   ) s
  UNION ALL SELECT id FROM decided_parents WHERE id IS NOT NULL
  UNION ALL SELECT s.id FROM decided_parents p
   CROSS JOIN LATERAL (
    SELECT sr.id FROM wl_ingestion.source_revisions sr
    WHERE sr.tenant_id=p_tenant AND sr.portfolio_id=p_portfolio AND sr.parent_id=p.id
   ) s
  UNION ALL SELECT s.id FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value)
   CROSS JOIN LATERAL (
    SELECT sr.id FROM wl_ingestion.source_revisions sr
    WHERE sr.tenant_id=p_tenant AND sr.portfolio_id=p_portfolio
     AND sr.id=(h.value->>'next_revision_id')::uuid
   ) s
  UNION ALL SELECT ah.revision_id FROM wl_ingestion.activity_heads ah
   WHERE ah.tenant_id=p_tenant AND ah.portfolio_id=p_portfolio AND ah.active
    AND ah.economic_group_id IN (
     SELECT DISTINCT (pg_catalog.convert_from(rb.fact_bytes,'UTF8')::jsonb->>'economic_group_id')::uuid
     FROM (SELECT DISTINCT unnest(scope_keys) AS digest) k
     CROSS JOIN LATERAL (
      SELECT sr.id FROM wl_ingestion.source_revisions sr
      WHERE sr.tenant_id=p_tenant AND sr.portfolio_id=p_portfolio
       AND sr.source_key=k.digest AND sr.collection='records'
     ) sr
     JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=p_tenant AND rb.portfolio_id=p_portfolio
      AND rb.revision_id=sr.id
     WHERE (pg_catalog.convert_from(rb.fact_bytes,'UTF8')::jsonb->>'economic_group_id') IS NOT NULL)
  UNION ALL SELECT revision_id FROM competing_heads
 ) wanted;
 IF pg_catalog.jsonb_array_length(claims)>0 THEN
  needed:=needed||ARRAY(SELECT DISTINCT l.source_revision_id FROM wl_ingestion.lineage l
   WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio
    AND EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(claims) c(value) WHERE CLAIM_MATCH_SQL));
 END IF;
'''.replace('COMPETING_HEADS_CTES', _competing_heads_sql('p_tenant', 'p_portfolio'))



_OLD_PLAN_SCAN_SQL = r'''  SELECT p.* INTO old_plan FROM wl_ingestion.accepted_plans p WHERE p.tenant_id=p_tenant AND p.portfolio_id=p_portfolio
   AND EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(pg_catalog.convert_from(p.canonical_bytes,'UTF8')::jsonb->'facts') f(value)
    WHERE f.value->>'accepted_revision_id'=wanted_id::text AND f.value->>'action'<>'duplicate')
   AND EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(pg_catalog.convert_from(p.canonical_bytes,'UTF8')::jsonb->'inputs') i(value)
    WHERE i.value->>'stage_digest'=old_input.digest)
   ORDER BY p.created_at,p.id LIMIT 1;
'''

_NEW_PLAN_SCAN_SQL = r'''  SELECT p.* INTO old_plan FROM wl_ingestion.accepted_plans p
   JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=p.tenant_id AND rb.portfolio_id=p.portfolio_id AND rb.plan_id=p.id
   WHERE p.tenant_id=p_tenant AND p.portfolio_id=p_portfolio AND rb.revision_id=wanted_id
   ORDER BY p.created_at,p.id LIMIT 1;
'''

def reference_validator_ddl(*, closures=False, scale=False):
    """Render scoped reference checks for a stored preview under caller locks.

    The operator must install the whole checked profile before granting access.
    This helper grants no session, source, lease or mutation authority.
    """
    header = r"""
CREATE FUNCTION wl_ingestion._references_v1(p_tenant uuid,p_portfolio uuid,p_preview uuid)
RETURNS void LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $references$
DECLARE preview wl_ingestion.previews%ROWTYPE;accepted wl_ingestion.source_revisions%ROWTYPE;
 old_input wl_ingestion.accepted_inputs%ROWTYPE;old_plan wl_ingestion.accepted_plans%ROWTYPE;
 payload jsonb;evidence jsonb;pin jsonb;refs jsonb;mapping jsonb;target jsonb;
 material jsonb;materials jsonb;source_key jsonb;source_keys jsonb;source jsonb;
 selector jsonb;children jsonb;ref jsonb;replacement jsonb;effect jsonb;proposal jsonb;
 old_payload jsonb;old_effect jsonb;item jsonb;entry jsonb;parent jsonb;claim jsonb;
 authority_edges jsonb:='[]'::jsonb;left_id text;right_id text;left_item jsonb;right_item jsonb;claims jsonb:='[]'::jsonb;incoming jsonb:='{}'::jsonb;accepted_basis jsonb:='{}'::jsonb;identities jsonb:='{}'::jsonb;
 expected_prior_id uuid;wanted_id uuid;needed uuid[];scope_keys text[]:=ARRAY[]::text[];
 key text;local_id text;collection text;kind text;name text;field text;path text[];
 candidate record;stream_overlap boolean;lhs_window jsonb;rhs_window jsonb;lhs_start jsonb;lhs_end jsonb;rhs_start jsonb;rhs_end jsonb;
 edit record;input record;prior_id uuid;complete_id uuid;active boolean;order_value integer;
BEGIN
 SELECT * INTO preview FROM wl_ingestion.previews WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND id=p_preview;
 IF preview.id IS NULL OR preview.plan_bytes IS NULL OR
  pg_catalog.encode(pg_catalog.sha256(preview.plan_bytes),'hex') IS DISTINCT FROM preview.plan_digest THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 payload:=wl_ingestion._validate_plan_v1(p_tenant,p_portfolio,preview.set_id,preview.plan_bytes);
 IF payload->>'preview_id'<>preview.id::text THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 FOR input IN SELECT s.member_id,s.minimal_bytes FROM wl_ingestion.stages s
  JOIN pg_catalog.jsonb_array_elements(payload->'inputs') i(value)
   ON s.member_id=(i.value->>'member_id')::uuid AND s.digest=i.value->>'stage_digest'
  WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.set_id=preview.set_id LOOP
  evidence:=wl_ingestion._validate_minimal_v1(input.minimal_bytes);
  SELECT value INTO pin FROM pg_catalog.jsonb_array_elements(payload->'pinned_sources') WHERE value->>'member_id'=input.member_id::text;
  SELECT COALESCE(pg_catalog.jsonb_object_agg((value->>'entity_kind')||':'||(value->>'local_id'),(value->'target')-'mode'),'{}'::jsonb)
   INTO refs FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=input.member_id::text;
"""
    middle = r"""
  FOR key IN SELECT pg_catalog.jsonb_object_keys(materials) LOOP
   collection:=pg_catalog.split_part(key,':',1);local_id:=pg_catalog.split_part(key,':',2);
   source:=CASE WHEN collection='membership' THEN evidence->'membership' ELSE evidence->collection->(local_id::integer) END;
   SELECT f.value INTO target FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
    WHERE f.value->>'member_id'=input.member_id::text AND f.value->>'collection'=collection AND f.value->>'local_id'=local_id;
   item:=pg_catalog.jsonb_build_object('economic_group_id',target->'economic_group_id','accepted_revision_id',target->'accepted_revision_id',
    'change',target->'action','windows',(SELECT COALESCE(pg_catalog.jsonb_agg(cv.value),'[]'::jsonb) FROM pg_catalog.jsonb_each(materials) cv
     WHERE cv.key LIKE 'coverage:%'),'source',source_keys->key,'material',materials->key,'typed',source,
    'revision',CASE WHEN collection='records' THEN source->'identity'->'revision' ELSE source->'revision' END);
   incoming:=pg_catalog.jsonb_set(incoming,ARRAY[input.member_id::text||':'||key],item);
   IF source->>'record_type'='activity' THEN
    claims:=claims||(source->'economic_references')||CASE WHEN source->'cash_flow'='null'::jsonb THEN '[]'::jsonb
     ELSE (SELECT COALESCE(pg_catalog.jsonb_agg(x.value),'[]'::jsonb) FROM (VALUES(source->'cash_flow'->'counterpart'),(source->'cash_flow'->'cash_leg_of')) x(value) WHERE x.value<>'null'::jsonb) END;
   END IF;
   scope_keys:=scope_keys||pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source_keys->key)),'hex');
  END LOOP;
 END LOOP;
 -- Include active activity heads for same-account competing-stream checks.
 SELECT COALESCE(array_agg(DISTINCT wanted.id),ARRAY[]::uuid[]) INTO needed FROM (
  SELECT (f.value->>'accepted_revision_id')::uuid AS id FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->>'action'='duplicate'
   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') n(value) WHERE n.value->'accepted_revision_id'=f.value->'accepted_revision_id' AND n.value->>'action'<>'duplicate')
  UNION ALL SELECT (f.value->>'parent_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'parent_revision_id'<>'null'::jsonb
   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') n(value) WHERE n.value->'accepted_revision_id'=f.value->'parent_revision_id' AND n.value->>'action'<>'duplicate')
  UNION ALL SELECT (edge.value->>'accepted_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'authorities') a(value)
   CROSS JOIN LATERAL (VALUES(a.value->'left'),(a.value->'right')) edge(value) WHERE edge.value->>'form'='accepted'
  UNION ALL SELECT (value->>'prior_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') WHERE value->'prior_revision_id'<>'null'::jsonb
  UNION ALL SELECT (h.value->>'complete_base_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->'complete_base_id'<>'null'::jsonb
   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'accepted_revision_id'=h.value->'complete_base_id' AND f.value->>'action'<>'duplicate')
  UNION ALL SELECT l.source_revision_id FROM wl_ingestion.lineage l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio
   AND EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(claims) c(value) WHERE
    (pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection']=c.value-'revision'
    AND (c.value->'revision'='null'::jsonb OR c.value->'revision'=pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'revision'))
  UNION ALL SELECT h.revision_id FROM wl_ingestion.activity_heads h WHERE h.tenant_id=p_tenant AND h.portfolio_id=p_portfolio AND h.active
  UNION ALL SELECT s.id FROM wl_ingestion.source_revisions s WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.source_key=ANY(scope_keys)
 ) wanted;
 FOREACH wanted_id IN ARRAY needed LOOP
  SELECT * INTO accepted FROM wl_ingestion.source_revisions s WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.id=wanted_id;
  IF accepted.id IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  SELECT * INTO old_input FROM wl_ingestion.accepted_inputs a WHERE a.tenant_id=p_tenant AND a.portfolio_id=p_portfolio AND a.id=accepted.input_id;
  IF old_input.id IS NULL OR pg_catalog.encode(pg_catalog.sha256(old_input.canonical_bytes),'hex')<>old_input.digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  SELECT p.* INTO old_plan FROM wl_ingestion.accepted_plans p WHERE p.tenant_id=p_tenant AND p.portfolio_id=p_portfolio
   AND EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(pg_catalog.convert_from(p.canonical_bytes,'UTF8')::jsonb->'facts') f(value)
    WHERE f.value->>'accepted_revision_id'=wanted_id::text AND f.value->>'action'<>'duplicate')
   AND EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(pg_catalog.convert_from(p.canonical_bytes,'UTF8')::jsonb->'inputs') i(value)
    WHERE i.value->>'stage_digest'=old_input.digest)
   ORDER BY p.created_at,p.id LIMIT 1;
  IF old_plan.id IS NULL OR pg_catalog.encode(pg_catalog.sha256(old_plan.canonical_bytes),'hex')<>old_plan.digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  old_payload:=pg_catalog.convert_from(old_plan.canonical_bytes,'UTF8')::jsonb;
  IF old_plan.canonical_bytes<>wl_ingestion._canonical_v1(old_payload) OR
   old_payload->>'tenant_id'<>p_tenant::text OR old_payload->>'portfolio_id'<>p_portfolio::text THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  SELECT value INTO old_effect FROM pg_catalog.jsonb_array_elements(old_payload->'facts') WHERE value->>'accepted_revision_id'=wanted_id::text AND value->>'action'<>'duplicate';
  SELECT value INTO pin FROM pg_catalog.jsonb_array_elements(old_payload->'pinned_sources') WHERE value->'member_id'=old_effect->'member_id';
  IF NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(old_payload->'inputs') WHERE value->'member_id'=old_effect->'member_id' AND value->>'stage_digest'=old_input.digest) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  evidence:=wl_ingestion._validate_minimal_v1(old_input.canonical_bytes);
  SELECT COALESCE(pg_catalog.jsonb_object_agg((value->>'entity_kind')||':'||(value->>'local_id'),(value->'target')-'mode'),'{}'::jsonb)
   INTO refs FROM pg_catalog.jsonb_array_elements(old_payload->'mappings') WHERE value->'member_id'=old_effect->'member_id';
"""
    tail = r"""
  key:=accepted.collection||':'||accepted.local_id;
  source:=CASE WHEN accepted.collection='membership' THEN evidence->'membership' ELSE evidence->accepted.collection->(accepted.local_id::integer) END;
  IF source IS NULL OR source='null'::jsonb OR accepted.typed_bytes<>wl_ingestion._canonical_v1(source) OR
   accepted.typed_digest<>pg_catalog.encode(pg_catalog.sha256(accepted.typed_bytes),'hex') OR
   accepted.source_key<>pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source_keys->key)),'hex') OR
   accepted.financial_digest<>pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(materials->key)),'hex') OR
   accepted.source_revision IS DISTINCT FROM (CASE WHEN accepted.collection='records' THEN source->'identity'->>'revision' ELSE source->>'revision' END) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  item:=pg_catalog.jsonb_build_object('source',source_keys->key,'material',materials->key,'typed',source,
   'revision',accepted.source_revision,'parent',accepted.parent_id,'change',accepted.accepted_change,
   'economic_group_id',old_effect->'economic_group_id','accepted_revision_id',accepted.id::text,
   'windows',(SELECT COALESCE(pg_catalog.jsonb_agg(cv.value),'[]'::jsonb) FROM pg_catalog.jsonb_each(materials) cv WHERE cv.key LIKE 'coverage:%'));
  accepted_basis:=pg_catalog.jsonb_set(accepted_basis,ARRAY[wanted_id::text],item);
 END LOOP;
 FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') LOOP
  key:=(effect->>'member_id')||':'||(effect->>'collection')||':'||(effect->>'local_id');
  item:=incoming->key;source_key:=item->'source';material:=item->'material';
  IF effect->>'action'='duplicate' THEN
   entry:=accepted_basis->(effect->>'accepted_revision_id');
   IF entry IS NULL THEN
    SELECT incoming->((f.value->>'member_id')||':'||(f.value->>'collection')||':'||(f.value->>'local_id')) INTO entry
     FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'accepted_revision_id'=effect->'accepted_revision_id' AND f.value->>'action'<>'duplicate';
   END IF;
   IF entry IS NULL OR entry->'source'<>source_key OR entry->'material'<>material OR
    entry->'economic_group_id' IS DISTINCT FROM effect->'economic_group_id' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  ELSE
   IF EXISTS(SELECT 1 FROM wl_ingestion.source_revisions s WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.id=(effect->>'accepted_revision_id')::uuid) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END IF;
  key:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(pg_catalog.jsonb_build_object('source',source_key,'revision',item->'revision'))),'hex');
  IF identities ? key AND (identities->key->'source'<>source_key OR identities->key->'material'<>material OR
   identities->key->'accepted_revision_id'<>effect->'accepted_revision_id') THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  identities:=pg_catalog.jsonb_set(identities,ARRAY[key],item||pg_catalog.jsonb_build_object('accepted_revision_id',effect->'accepted_revision_id'));
  FOR edit IN SELECT l.source_revision_id,l.source_claim_bytes FROM wl_ingestion.lineage l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio AND
   pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'source'=source_key AND pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'revision'=item->'revision' LOOP
   IF edit.source_claim_bytes<>wl_ingestion._canonical_v1(pg_catalog.convert_from(edit.source_claim_bytes,'UTF8')::jsonb) OR
    (accepted_basis->(edit.source_revision_id::text)->'material') IS DISTINCT FROM material OR effect->>'action'<>'duplicate' OR edit.source_revision_id::text<>effect->>'accepted_revision_id' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END LOOP;
  -- Full selector bytes accompany the index hash, and exact revisions cannot change meaning.
  FOR edit IN SELECT * FROM pg_catalog.jsonb_each(accepted_basis) LOOP
   entry:=edit.value;
   IF pg_catalog.sha256(wl_ingestion._canonical_v1(entry->'source'))=pg_catalog.sha256(wl_ingestion._canonical_v1(source_key)) THEN
    IF entry->'source'<>source_key OR (entry->'revision'=item->'revision' AND
     (entry->'material'<>material OR effect->>'action'<>'duplicate' OR edit.key<>effect->>'accepted_revision_id')) THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   END IF;
  END LOOP;
  IF effect->>'action' IN ('append','mirror') AND effect->>'collection'<>'snapshots' AND
   EXISTS(SELECT 1 FROM pg_catalog.jsonb_each(accepted_basis) a WHERE a.value->'source'=source_key) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  IF effect->'parent_revision_id'<>'null'::jsonb THEN
   parent:=accepted_basis->(effect->>'parent_revision_id');
   IF parent IS NULL THEN
    SELECT incoming->((value->>'member_id')||':'||(value->>'collection')||':'||(value->>'local_id')) INTO parent
     FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->'accepted_revision_id'=effect->'parent_revision_id' AND value->>'action'<>'duplicate';
   END IF;
   IF parent IS NULL OR parent->'source'<>source_key OR parent->'revision'=item->'revision' OR
    parent->'economic_group_id' IS DISTINCT FROM effect->'economic_group_id' OR parent->>'change'='void' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   IF effect->>'action'<>'duplicate' AND EXISTS(SELECT 1 FROM wl_ingestion.source_revisions s
    WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.parent_id=(effect->>'parent_revision_id')::uuid) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   claim:=COALESCE(item->'typed'->'identity'->'parent',item->'typed'->'parent','null'::jsonb);
   IF claim<>'null'::jsonb AND (claim-'revision' IS DISTINCT FROM
    (parent->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection'] OR
    claim->'revision' IS DISTINCT FROM parent->'revision') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END IF;
  IF effect->>'collection'='snapshots' AND effect->>'action' IN ('append','correction') THEN
   source:=item->'typed';
   SELECT count(DISTINCT pg_catalog.jsonb_build_object('account',a.value->'target'->'id',
    'scope', (c.value->'instrument_scope')-'asset_local_ids'||pg_catalog.jsonb_build_object('instrument_ids',
     (SELECT COALESCE(pg_catalog.jsonb_agg(m.value->'target'->'id' ORDER BY m.value->'target'->>'id' COLLATE "C"),'[]'::jsonb)
      FROM pg_catalog.jsonb_array_elements(payload->'mappings') m(value) WHERE m.value->'member_id'=effect->'member_id' AND m.value->>'entity_kind'='instrument'
       AND c.value->'instrument_scope'->'asset_local_ids' ? (m.value->>'local_id'))))) INTO order_value
    FROM pg_catalog.jsonb_array_elements(source->'coverage_local_ids') cv(value)
    JOIN pg_catalog.jsonb_each(incoming) i ON i.key=(effect->>'member_id')||':coverage:'||(cv.value#>>'{}')
    CROSS JOIN LATERAL (SELECT i.value->'typed' AS value) c
    JOIN pg_catalog.jsonb_array_elements(payload->'mappings') a(value) ON a.value->'member_id'=effect->'member_id' AND a.value->>'entity_kind'='account' AND a.value->'local_id'=c.value->'account_local_id'
    WHERE c.value->>'kind'='holdings';
   IF order_value<>(SELECT count(*) FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->>'kind'='snapshot' AND h.value->'next_revision_id'=effect->'accepted_revision_id') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END IF;
  IF item->'typed'->>'record_type'='activity' AND effect->>'action' IN ('append','correction','void') AND
   NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') child(value) WHERE child.value->'parent_revision_id'=effect->'accepted_revision_id' AND child.value->>'action'<>'duplicate') AND
   NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->>'kind'='activity' AND h.value->'next_revision_id'=effect->'accepted_revision_id') THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  IF effect->>'action'='historical' AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'authorities') a(value)
   WHERE a.value->>'kind'='historical_only' AND a.value->'left'=pg_catalog.jsonb_build_object('form','incoming',
    'member_id',effect->'member_id','collection',effect->'collection','local_id',effect->'local_id')) AND NOT EXISTS(
    SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'authorities') a(value)
    JOIN pg_catalog.jsonb_array_elements(payload->'facts') sf(value) ON sf.value->'member_id'=a.value->'left'->'member_id'
     AND sf.value->'collection'=a.value->'left'->'collection' AND sf.value->'local_id'=a.value->'left'->'local_id'
    JOIN pg_catalog.jsonb_each(incoming) si ON si.key=(sf.value->>'member_id')||':snapshots:'||(sf.value->>'local_id')
    WHERE a.value->>'kind'='historical_only' AND a.value->'left'->>'form'='incoming'
     AND a.value->'left'->>'collection'='snapshots' AND sf.value->>'action'='historical'
     AND sf.value->'member_id'=effect->'member_id' AND
      ((effect->>'collection'='records' AND si.value->'typed'->'position_local_ids' ? (effect->>'local_id')) OR
       (effect->>'collection'='coverage' AND si.value->'typed'->'coverage_local_ids' ? (effect->>'local_id')))) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 END LOOP;
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'authorities') LOOP
  left_id:=NULL;right_id:=NULL;left_item:=NULL;right_item:=NULL;
  FOREACH field IN ARRAY ARRAY['left','right'] LOOP
   ref:=proposal->field;
   IF ref='null'::jsonb THEN CONTINUE; END IF;
   IF ref->>'form'='accepted' THEN key:=ref->>'accepted_revision_id';
   ELSE SELECT f.value->>'accepted_revision_id' INTO key FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
    WHERE f.value->'member_id'=ref->'member_id' AND f.value->'collection'=ref->'collection' AND f.value->'local_id'=ref->'local_id'; END IF;
   IF key IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   item:=CASE WHEN ref->>'form'='accepted' THEN accepted_basis->key ELSE
    incoming->((ref->>'member_id')||':'||(ref->>'collection')||':'||(ref->>'local_id')) END;
   IF item IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   IF field='left' THEN left_id:=key;left_item:=item; ELSE right_id:=key;right_item:=item; END IF;
  END LOOP;
  IF right_item IS NOT NULL AND (left_item->'source'->'collection'<>right_item->'source'->'collection' OR
   left_item->'typed'->'record_type' IS DISTINCT FROM right_item->'typed'->'record_type' OR
   left_item->'material'->'source_account'->'id' IS DISTINCT FROM right_item->'material'->'source_account'->'id' OR
   left_item->'material'->'account'->'id' IS DISTINCT FROM right_item->'material'->'account'->'id' OR
   (left_item->'source'->>'collection'='coverage' AND left_item->'typed'->'kind'<>right_item->'typed'->'kind')) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  IF left_id=right_id THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  authority_edges:=authority_edges||pg_catalog.jsonb_build_array(pg_catalog.jsonb_build_object('left',left_id,'right',right_id,'kind',proposal->'kind'));
 END LOOP;
 IF EXISTS(WITH RECURSIVE latest AS (
  SELECT DISTINCT ON(a.id) a.id,a.left_revision_id::text AS lhs,a.right_revision_id::text AS rhs,a.decision_kind
   FROM wl_ingestion.authority_links a WHERE a.tenant_id=p_tenant AND a.portfolio_id=p_portfolio ORDER BY a.id,a.revision DESC
 ), edges(lhs,rhs) AS (
  SELECT a.lhs,a.rhs FROM latest a WHERE a.decision_kind='mirror' AND NOT EXISTS(
   SELECT 1 FROM pg_catalog.jsonb_array_elements(authority_edges) n(value) WHERE
    LEAST(n.value->>'left',n.value->>'right')=LEAST(a.lhs,a.rhs) AND GREATEST(n.value->>'left',n.value->>'right')=GREATEST(a.lhs,a.rhs))
  UNION SELECT n.value->>'left',n.value->>'right' FROM pg_catalog.jsonb_array_elements(authority_edges) n(value) WHERE n.value->>'kind'='mirror'
 ), walk(lhs,rhs,path,cycle) AS (
  SELECT e.lhs,e.rhs,ARRAY[e.lhs],e.lhs=e.rhs FROM edges e UNION ALL
  SELECT w.lhs,e.rhs,w.path||e.lhs,e.rhs=ANY(w.path) FROM walk w JOIN edges e ON e.lhs=w.rhs WHERE NOT w.cycle
 ) SELECT 1 FROM walk w WHERE w.cycle) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->>'action'='mirror' LOOP
  IF NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(authority_edges) e(value) WHERE e.value->>'kind'='mirror' AND e.value->'left'=effect->'accepted_revision_id') THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 END LOOP;
 FOR claim IN SELECT value FROM pg_catalog.jsonb_array_elements(claims) LOOP
  IF (SELECT count(DISTINCT matches.id) FROM (
   SELECT f.value->>'accepted_revision_id' AS id FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
    JOIN pg_catalog.jsonb_each(incoming) i ON i.key=(f.value->>'member_id')||':'||(f.value->>'collection')||':'||(f.value->>'local_id')
    WHERE (i.value->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection']=claim-'revision'
     AND (claim->'revision'='null'::jsonb OR claim->'revision'=i.value->'revision')
   UNION ALL SELECT a.key FROM pg_catalog.jsonb_each(accepted_basis) a WHERE
    (a.value->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection']=claim-'revision'
     AND (claim->'revision'='null'::jsonb OR claim->'revision'=a.value->'revision')
  ) matches)<>1 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 END LOOP;
 -- A single new parent cannot fork; no cycle can be introduced by incoming edges.
 IF EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'parent_revision_id'<>'null'::jsonb
  AND f.value->>'action'<>'duplicate' GROUP BY f.value->'parent_revision_id' HAVING count(*)>1) OR
  EXISTS(WITH RECURSIVE edges(id,parent) AS (SELECT value->>'accepted_revision_id',value->>'parent_revision_id'
   FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->>'action'<>'duplicate'),
   walk(id,parent,path,cycle) AS (SELECT e.id,e.parent,ARRAY[e.id],false FROM edges e UNION ALL
    SELECT w.id,e.parent,w.path||e.id,e.id=ANY(w.path) FROM walk w JOIN edges e ON e.id=w.parent WHERE NOT w.cycle)
   SELECT 1 FROM walk WHERE cycle) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'heads') LOOP
  SELECT value INTO effect FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->'accepted_revision_id'=proposal->'next_revision_id' AND value->>'action'<>'duplicate';
  IF proposal->>'kind'='activity' THEN
   SELECT h.revision_id,h.active INTO prior_id,active FROM wl_ingestion.activity_heads h
    WHERE h.tenant_id=p_tenant AND h.portfolio_id=p_portfolio AND h.economic_group_id=(effect->>'economic_group_id')::uuid;
   expected_prior_id:=(effect->>'parent_revision_id')::uuid;
   FOR order_value IN 1..pg_catalog.jsonb_array_length(payload->'facts')+1 LOOP
    EXIT WHEN expected_prior_id IS NULL;
    SELECT f.value INTO parent FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
     WHERE f.value->>'accepted_revision_id'=expected_prior_id::text AND f.value->>'action'<>'duplicate';
    EXIT WHEN parent IS NULL;
    IF parent->'economic_group_id' IS DISTINCT FROM effect->'economic_group_id' OR parent->>'action'='void' THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    expected_prior_id:=(parent->>'parent_revision_id')::uuid;
   END LOOP;
   IF prior_id IS DISTINCT FROM (proposal->>'prior_revision_id')::uuid OR
    expected_prior_id IS DISTINCT FROM prior_id OR (prior_id IS NOT NULL AND NOT active) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  ELSE
   SELECT h.latest_revision_id,h.complete_base_revision_id INTO prior_id,complete_id FROM wl_ingestion.snapshot_heads h
    WHERE h.tenant_id=p_tenant AND h.portfolio_id=p_portfolio AND h.key_digest=proposal->>'key_digest';
   IF prior_id IS DISTINCT FROM (proposal->>'prior_revision_id')::uuid THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   item:=incoming->((effect->>'member_id')||':'||(effect->>'collection')||':'||(effect->>'local_id'));
   ref:=item->'material'->'as_of';
   IF ref->>'tag'='legacy_unspecified' OR (ref->>'tag'='date_only' AND ref->'zone'='null'::jsonb) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   IF prior_id IS NOT NULL THEN
    replacement:=accepted_basis->(prior_id::text)->'material'->'as_of';
    IF replacement IS NULL OR replacement->>'tag'='legacy_unspecified' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    order_value:=ORDER_EXPRESSION;
    IF order_value IS NULL OR order_value<0 OR (order_value=0 AND effect->'parent_revision_id' IS DISTINCT FROM proposal->'prior_revision_id') THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   END IF;
   IF proposal->'complete_base_id'<>proposal->'next_revision_id' AND (proposal->>'complete_base_id')::uuid IS DISTINCT FROM complete_id THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  END IF;
 END LOOP;
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('import_invalid','import_limit','import_conflict','import_stale','import_mapping_required','import_evidence_unsupported') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN data_exception THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $references$;
REVOKE ALL ON FUNCTION wl_ingestion._references_v1(uuid,uuid,uuid) FROM PUBLIC;
""".replace('ORDER_EXPRESSION', _minimal_order_sql('ref', 'replacement'))
    if scale:
        DECL_OLD = ' edit record;input record;prior_id uuid;complete_id uuid;active boolean;order_value integer;\nBEGIN\n'
        CALL_OLD = ' payload:=wl_ingestion._validate_plan_v1(p_tenant,p_portfolio,preview.set_id,preview.plan_bytes);\n'
        INPUT_OLD = " FOR input IN SELECT s.member_id,s.minimal_bytes FROM wl_ingestion.stages s\n  JOIN pg_catalog.jsonb_array_elements(payload->'inputs') i(value)\n   ON s.member_id=(i.value->>'member_id')::uuid AND s.digest=i.value->>'stage_digest'\n  WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.set_id=preview.set_id LOOP\n  evidence:=wl_ingestion._validate_minimal_v1(input.minimal_bytes);\n  SELECT value INTO pin FROM pg_catalog.jsonb_array_elements(payload->'pinned_sources') WHERE value->>'member_id'=input.member_id::text;\n  SELECT COALESCE(pg_catalog.jsonb_object_agg((value->>'entity_kind')||':'||(value->>'local_id'),(value->'target')-'mode'),'{}'::jsonb)\n   INTO refs FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=input.member_id::text;\n"
        MID_TARGET_OLD = "   SELECT f.value INTO target FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)\n    WHERE f.value->>'member_id'=input.member_id::text AND f.value->>'collection'=collection AND f.value->>'local_id'=local_id;\n"
        MID_DUP_OLD = "  SELECT (f.value->>'accepted_revision_id')::uuid AS id FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->>'action'='duplicate'\n   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') n(value) WHERE n.value->'accepted_revision_id'=f.value->'accepted_revision_id' AND n.value->>'action'<>'duplicate')"
        MID_PARENT_OLD = "  UNION ALL SELECT (f.value->>'parent_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'parent_revision_id'<>'null'::jsonb\n   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') n(value) WHERE n.value->'accepted_revision_id'=f.value->'parent_revision_id' AND n.value->>'action'<>'duplicate')"
        MID_COMPLETE_OLD = "  UNION ALL SELECT (h.value->>'complete_base_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->'complete_base_id'<>'null'::jsonb\n   AND NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'accepted_revision_id'=h.value->'complete_base_id' AND f.value->>'action'<>'duplicate')"
        OLD_INPUT_OLD = '  evidence:=wl_ingestion._validate_minimal_v1(old_input.canonical_bytes);\n'
        TAIL_DUP_OLD = "   IF entry IS NULL THEN\n    SELECT incoming->((f.value->>'member_id')||':'||(f.value->>'collection')||':'||(f.value->>'local_id')) INTO entry\n     FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'accepted_revision_id'=effect->'accepted_revision_id' AND f.value->>'action'<>'duplicate';\n   END IF;"
        TAIL_PARENT_OLD = "   IF parent IS NULL THEN\n    SELECT incoming->((value->>'member_id')||':'||(value->>'collection')||':'||(value->>'local_id')) INTO parent\n     FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->'accepted_revision_id'=effect->'parent_revision_id' AND value->>'action'<>'duplicate';\n   END IF;"
        TAIL_ORDER_OLD = '   SELECT count(DISTINCT pg_catalog.jsonb_build_object(\'account\',a.value->\'target\'->\'id\',\n    \'scope\', (c.value->\'instrument_scope\')-\'asset_local_ids\'||pg_catalog.jsonb_build_object(\'instrument_ids\',\n     (SELECT COALESCE(pg_catalog.jsonb_agg(m.value->\'target\'->\'id\' ORDER BY m.value->\'target\'->>\'id\' COLLATE "C"),\'[]\'::jsonb)\n      FROM pg_catalog.jsonb_array_elements(payload->\'mappings\') m(value) WHERE m.value->\'member_id\'=effect->\'member_id\' AND m.value->>\'entity_kind\'=\'instrument\'\n       AND c.value->\'instrument_scope\'->\'asset_local_ids\' ? (m.value->>\'local_id\'))))) INTO order_value\n    FROM pg_catalog.jsonb_array_elements(source->\'coverage_local_ids\') cv(value)\n    JOIN pg_catalog.jsonb_each(incoming) i ON i.key=(effect->>\'member_id\')||\':coverage:\'||(cv.value#>>\'{}\')\n    CROSS JOIN LATERAL (SELECT i.value->\'typed\' AS value) c\n    JOIN pg_catalog.jsonb_array_elements(payload->\'mappings\') a(value) ON a.value->\'member_id\'=effect->\'member_id\' AND a.value->>\'entity_kind\'=\'account\' AND a.value->\'local_id\'=c.value->\'account_local_id\'\n    WHERE c.value->>\'kind\'=\'holdings\';'
        TAIL_HEADS_OLD = "   IF order_value<>(SELECT count(*) FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->>'kind'='snapshot' AND h.value->'next_revision_id'=effect->'accepted_revision_id') THEN"
        TAIL_CHILD_OLD = "   NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') child(value) WHERE child.value->'parent_revision_id'=effect->'accepted_revision_id' AND child.value->>'action'<>'duplicate') AND\n   NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->>'kind'='activity' AND h.value->'next_revision_id'=effect->'accepted_revision_id') THEN"
        TAIL_AUTH_OLD = "   ELSE SELECT f.value->>'accepted_revision_id' INTO key FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)\n    WHERE f.value->'member_id'=ref->'member_id' AND f.value->'collection'=ref->'collection' AND f.value->'local_id'=ref->'local_id'; END IF;"
        TAIL_HEAD_FACT_OLD = "  SELECT value INTO effect FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->'accepted_revision_id'=proposal->'next_revision_id' AND value->>'action'<>'duplicate';"
        TAIL_CHAIN_OLD = "    SELECT f.value INTO parent FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)\n     WHERE f.value->>'accepted_revision_id'=expected_prior_id::text AND f.value->>'action'<>'duplicate';\n    EXIT WHEN parent IS NULL;"
        TAIL_ORDER_NEW = '   SELECT count(DISTINCT pg_catalog.jsonb_build_object(\'account\',mapping_index->((effect->>\'member_id\')||\':account:\'||(c.value->>\'account_local_id\'))->>\'id\',\n    \'scope\', (c.value->\'instrument_scope\')-\'asset_local_ids\'||pg_catalog.jsonb_build_object(\'instrument_ids\',\n     (SELECT COALESCE(pg_catalog.jsonb_agg(mapping_index->((effect->>\'member_id\')||\':instrument:\'||v)->\'id\'\n       ORDER BY mapping_index->((effect->>\'member_id\')||\':instrument:\'||v)->>\'id\' COLLATE "C"),\'[]\'::jsonb)\n      FROM pg_catalog.jsonb_array_elements_text(c.value->\'instrument_scope\'->\'asset_local_ids\') v\n      WHERE mapping_index ? ((effect->>\'member_id\')||\':instrument:\'||v))))) INTO order_value\n    FROM pg_catalog.jsonb_array_elements(source->\'coverage_local_ids\') cv(value)\n    JOIN pg_catalog.jsonb_each(incoming) i ON i.key=(effect->>\'member_id\')||\':coverage:\'||(cv.value#>>\'{}\')\n    CROSS JOIN LATERAL (SELECT i.value->\'typed\' AS value) c\n    WHERE c.value->>\'kind\'=\'holdings\'\n     AND mapping_index ? ((effect->>\'member_id\')||\':account:\'||(c.value->>\'account_local_id\'));'
        SCALE_DECLS = " selected wl_ingestion.sets%ROWTYPE;root wl_ingestion.roots%ROWTYPE;member wl_ingestion.members%ROWTYPE;stage wl_ingestion.stages%ROWTYPE;decision wl_ingestion.decisions%ROWTYPE;staged jsonb:='{}'::jsonb;all_members text[];identity jsonb;lookup jsonb;mappings_by_member jsonb;mapping_index jsonb;facts_by_key jsonb;facts_by_revision jsonb;snapshot_head_counts jsonb;facts_children jsonb;heads_by_rev_kind jsonb;coverage_windows jsonb;input_incoming jsonb;input_claims jsonb;input_scope_keys text[];identity_conflict boolean;has_lineage boolean;existing_revisions jsonb;material_digests jsonb:='{}'::jsonb;source_key_order jsonb:='{}'::jsonb;source_key_digests jsonb:='{}'::jsonb;material_digest_bytes bytea;source_key_bytes bytea;material_cache_key text;accepted_source_digests jsonb:='{}'::jsonb;source_hash text;lineage_by_claim jsonb:='{}'::jsonb;material_keys text[]:=ARRAY[]::text[];material_entries jsonb[]:=ARRAY[]::jsonb[];previous_material_count integer;plan_cache_id uuid;evidence_cache_digest text;accepted_source_index jsonb:='{}'::jsonb;\n"
        INDEX_SQL = _plan_indexes_sql(mappings_by_member=True, mapping_index=True, facts_by_key=True, facts_by_revision=True, snapshot_head_counts=True, facts_children=True, heads_by_rev_kind=True)
        assert DECL_OLD in header
        header = header.replace(DECL_OLD, DECL_OLD.replace(';input record;', ';input jsonb;')[:-len('BEGIN\n')] + SCALE_DECLS + 'BEGIN\n', 1)
        assert CALL_OLD in header
        header = header.replace(CALL_OLD, " payload:=pg_catalog.convert_from(preview.plan_bytes,'UTF8')::jsonb;\n" + INDEX_SQL, 1)
        assert INPUT_OLD in header
        header = header.replace(INPUT_OLD,
            _plan_state_checks_sql('preview.set_id') +
            "  SELECT COALESCE(pg_catalog.jsonb_object_agg((value->>'entity_kind')||':'||(value->>'local_id'),(value->'target')-'mode'),'{}'::jsonb)\n"
            "   INTO refs FROM pg_catalog.jsonb_array_elements(COALESCE(mappings_by_member->((input->>'member_id')),'[]'::jsonb)) value;\n"
            "  FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(COALESCE(mappings_by_member->((input->>'member_id')),'[]'::jsonb)) LOOP\n"
            "   IF mapping->'target'->>'mode'='existing' THEN\n"
            "    kind:=mapping->>'entity_kind';local_id:=mapping->>'local_id';target:=mapping->'target';\n"
            "    identity:=pg_catalog.jsonb_build_object('tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,'kind',kind,'value',target->>'id');\n"
            + _existing_target_check_sql() +
            "   END IF;\n  END LOOP;\n", 1)
        assert MID_TARGET_OLD in middle
        middle = middle.replace(_SCALE_MATERIAL_LOOP_OLD, _SCALE_MATERIAL_LOOP_NEW, 1)
        for old in (MID_DUP_OLD, MID_PARENT_OLD, MID_COMPLETE_OLD, OLD_INPUT_OLD):
            assert old in middle, old[:80]
        middle = middle.replace("input.member_id::text", "(input->>'member_id')")
        middle = middle.replace(MID_DUP_OLD, "  SELECT (f.value->>'accepted_revision_id')::uuid AS id FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->>'action'='duplicate'\n   AND NOT (facts_by_revision ? (f.value->>'accepted_revision_id'))", 1)
        middle = middle.replace(MID_PARENT_OLD, "  UNION ALL SELECT (f.value->>'parent_revision_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value) WHERE f.value->'parent_revision_id'<>'null'::jsonb\n   AND NOT (facts_by_revision ? (f.value->>'parent_revision_id'))", 1)
        middle = middle.replace(MID_COMPLETE_OLD, "  UNION ALL SELECT (h.value->>'complete_base_id')::uuid FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->'complete_base_id'<>'null'::jsonb\n   AND NOT (facts_by_revision ? (h.value->>'complete_base_id'))", 1)
        middle = middle.replace(OLD_INPUT_OLD, "  evidence:=pg_catalog.convert_from(old_input.canonical_bytes,'UTF8')::jsonb;\n", 1)
        old_plan_payload = (
            "  old_payload:=pg_catalog.convert_from(old_plan.canonical_bytes,'UTF8')::jsonb;\n"
            "  IF old_plan.canonical_bytes<>wl_ingestion._canonical_v1(old_payload) OR\n"
            "   old_payload->>'tenant_id'<>p_tenant::text OR old_payload->>'portfolio_id'<>p_portfolio::text THEN\n"
            "   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n")
        assert middle.count(old_plan_payload) == 1
        middle = middle.replace(old_plan_payload,
            "  IF plan_cache_id IS DISTINCT FROM old_plan.id THEN\n"
            "   old_payload:=pg_catalog.convert_from(old_plan.canonical_bytes,'UTF8')::jsonb;\n"
            "   IF old_plan.canonical_bytes<>wl_ingestion._canonical_v1(old_payload) OR\n"
            "    old_payload->>'tenant_id'<>p_tenant::text OR old_payload->>'portfolio_id'<>p_portfolio::text THEN\n"
            "    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n"
            "   plan_cache_id:=old_plan.id;\n"
            "  END IF;\n", 1)
        old_evidence = "  evidence:=pg_catalog.convert_from(old_input.canonical_bytes,'UTF8')::jsonb;\n"
        assert middle.count(old_evidence) == 1
        middle = middle.replace(old_evidence,
            "  IF evidence_cache_digest IS DISTINCT FROM old_input.digest THEN\n"
            "   evidence:=pg_catalog.convert_from(old_input.canonical_bytes,'UTF8')::jsonb;\n"
            "   evidence_cache_digest:=old_input.digest;\n"
            "  END IF;\n", 1)
        assert _SCALE_IDENTITY_BLOCK_OLD in tail
        tail = tail.replace(_SCALE_IDENTITY_BLOCK_OLD, "  IF identity_conflict THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n", 1)
        ACCEPTED_OLD = (
            "   accepted.source_key<>pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source_keys->key)),'hex') OR\n"
            "   accepted.financial_digest<>pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(materials->key)),'hex') OR\n")
        assert tail.count(ACCEPTED_OLD) == 1, tail.count(ACCEPTED_OLD)
        tail = tail.replace(ACCEPTED_OLD,
            "   accepted.source_key<>(source_key_digests->>key) OR\n"
            "   accepted.financial_digest<>(material_digests->>key) OR\n", 1)
        effect_marker=" FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') LOOP\n"
        assert tail.count(effect_marker) == 1, tail.count(effect_marker)
        tail = tail.replace(effect_marker, _SCALE_IDENTITY_CHECK_SQL + effect_marker, 1)
        scale_windows_old = "'windows',(SELECT COALESCE(pg_catalog.jsonb_agg(cv.value),'[]'::jsonb) FROM pg_catalog.jsonb_each(materials) cv WHERE cv.key LIKE 'coverage:%'));"
        assert tail.count(scale_windows_old) == 1
        tail = tail.replace(scale_windows_old,
            "'windows',CASE WHEN source->>'record_type'='activity' THEN (SELECT COALESCE(pg_catalog.jsonb_agg(cv.value),'[]'::jsonb) FROM pg_catalog.jsonb_each(materials) cv WHERE cv.key LIKE 'coverage:%') ELSE '[]'::jsonb END);", 1)
        old_exists = "   IF EXISTS(SELECT 1 FROM wl_ingestion.source_revisions s WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.id=(effect->>'accepted_revision_id')::uuid) THEN\n"
        new_exists = "   IF existing_revisions ? (effect->>'accepted_revision_id') THEN\n"
        assert old_exists in tail
        tail = tail.replace(old_exists, new_exists, 1)
        tail = tail.replace(
            "  FOR edit IN SELECT l.source_revision_id,l.source_claim_bytes FROM wl_ingestion.lineage l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio AND\n",
            "  IF has_lineage THEN\n  FOR edit IN SELECT l.source_revision_id,l.source_claim_bytes FROM wl_ingestion.lineage l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio AND\n", 1)
        old_lineage_check = (
            "  IF has_lineage THEN\n"
            "  FOR edit IN SELECT l.source_revision_id,l.source_claim_bytes FROM wl_ingestion.lineage l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio AND\n"
            "   pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'source'=source_key AND pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'revision'=item->'revision' LOOP\n"
            "   IF edit.source_claim_bytes<>wl_ingestion._canonical_v1(pg_catalog.convert_from(edit.source_claim_bytes,'UTF8')::jsonb) OR\n"
            "    (accepted_basis->(edit.source_revision_id::text)->'material') IS DISTINCT FROM material OR effect->>'action'<>'duplicate' OR edit.source_revision_id::text<>effect->>'accepted_revision_id' THEN\n"
            "    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n"
            "  END LOOP;\n")
        assert tail.count(old_lineage_check) == 1, tail.count(old_lineage_check)
        tail = tail.replace(old_lineage_check,
            "  IF has_lineage THEN\n"
            "  FOR edit IN SELECT value FROM pg_catalog.jsonb_array_elements(lineage_by_claim->\n"
            "   (pg_catalog.jsonb_build_object('source',source_key,'revision',item->'revision')::text)) LOOP\n"
            "   IF NOT (edit.value->>'canonical')::boolean OR\n"
            "    (accepted_basis->(edit.value->>'revision_id')->'material') IS DISTINCT FROM material OR effect->>'action'<>'duplicate' OR edit.value->>'revision_id'<>effect->>'accepted_revision_id' THEN\n"
            "    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n"
            "  END LOOP;\n", 1)
        assert "  END LOOP;\n  -- Full selector bytes" in tail
        tail = tail.replace("  END LOOP;\n  -- Full selector bytes",
            "  END LOOP;\n  END IF;\n  -- Full selector bytes", 1)
        assert "  FOR edit IN SELECT * FROM pg_catalog.jsonb_each(accepted_basis) LOOP" in tail
        tail = tail.replace("  FOR edit IN SELECT * FROM pg_catalog.jsonb_each(accepted_basis) LOOP",
            "  IF accepted_basis<>'{}'::jsonb THEN\n  FOR edit IN SELECT * FROM pg_catalog.jsonb_each(accepted_basis) LOOP", 1)
        old_selector_check = "  FOR edit IN SELECT * FROM pg_catalog.jsonb_each(accepted_basis) LOOP\n   entry:=edit.value;\n   IF pg_catalog.sha256(wl_ingestion._canonical_v1(entry->'source'))=pg_catalog.sha256(wl_ingestion._canonical_v1(source_key)) THEN\n"
        assert tail.count(old_selector_check) == 1
        tail = tail.replace(old_selector_check,
            "  source_hash:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source_key)),'hex');\n"
            "  FOR edit IN SELECT * FROM pg_catalog.jsonb_each(COALESCE(accepted_source_index->source_hash,'{}'::jsonb)) LOOP\n"
            "   entry:=edit.value;\n"
            "   IF TRUE THEN\n", 1)
        assert tail.count("  accepted_basis:=pg_catalog.jsonb_set(accepted_basis,ARRAY[wanted_id::text],item);\n") == 1
        tail = tail.replace("  accepted_basis:=pg_catalog.jsonb_set(accepted_basis,ARRAY[wanted_id::text],item);\n",
            "  accepted_basis:=pg_catalog.jsonb_set(accepted_basis,ARRAY[wanted_id::text],item);\n"
            "  accepted_source_digests:=pg_catalog.jsonb_set(accepted_source_digests,ARRAY[wanted_id::text],"
            "pg_catalog.to_jsonb(pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(item->'source')),'hex')));\n", 1)
        assert "  END LOOP;\n  IF effect->>'action' IN ('append','mirror')" in tail
        tail = tail.replace("  END LOOP;\n  IF effect->>'action' IN ('append','mirror')",
            "  END LOOP;\n  END IF;\n  IF effect->>'action' IN ('append','mirror')", 1)
        tail = tail.replace("  IF effect->>'action' IN ('append','mirror') AND effect->>'collection'<>'snapshots' AND\n   EXISTS(SELECT 1 FROM pg_catalog.jsonb_each(accepted_basis) a WHERE a.value->'source'=source_key) THEN",
            "  IF accepted_basis<>'{}'::jsonb AND effect->>'action' IN ('append','mirror') AND effect->>'collection'<>'snapshots' AND\n   (accepted_source_index ? source_hash) THEN", 1)
        for old in (TAIL_DUP_OLD, TAIL_PARENT_OLD, TAIL_ORDER_OLD, TAIL_HEADS_OLD, TAIL_CHILD_OLD, TAIL_AUTH_OLD, TAIL_HEAD_FACT_OLD, TAIL_CHAIN_OLD):
            assert old in tail, old[:80]
        tail = tail.replace(TAIL_DUP_OLD, "   IF entry IS NULL AND facts_by_revision ? (effect->>'accepted_revision_id') THEN\n    lookup:=facts_by_revision->(effect->>'accepted_revision_id');\n    entry:=incoming->((lookup->>'member_id')||':'||(lookup->>'collection')||':'||(lookup->>'local_id'));\n   END IF;", 1)
        tail = tail.replace(TAIL_PARENT_OLD, "   IF parent IS NULL AND facts_by_revision ? (effect->>'parent_revision_id') THEN\n    lookup:=facts_by_revision->(effect->>'parent_revision_id');\n    parent:=incoming->((lookup->>'member_id')||':'||(lookup->>'collection')||':'||(lookup->>'local_id'));\n   END IF;", 1)
        tail = tail.replace(TAIL_ORDER_OLD, TAIL_ORDER_NEW, 1)
        tail = tail.replace(TAIL_HEADS_OLD, "   IF order_value<>COALESCE((snapshot_head_counts->>(effect->>'accepted_revision_id'))::integer,0) THEN", 1)
        tail = tail.replace(TAIL_CHILD_OLD, "   NOT (facts_children ? (effect->>'accepted_revision_id')) AND\n   NOT (heads_by_rev_kind ? ('activity:'||(effect->>'accepted_revision_id'))) THEN", 1)
        tail = tail.replace(TAIL_AUTH_OLD, "   ELSE lookup:=facts_by_key->((ref->>'member_id')||':'||(ref->>'collection')||':'||(ref->>'local_id')); key:=lookup->>'accepted_revision_id'; END IF;", 1)
        tail = tail.replace(TAIL_HEAD_FACT_OLD, "  effect:=facts_by_revision->(proposal->>'next_revision_id');", 1)
        tail = tail.replace(TAIL_CHAIN_OLD, "    lookup:=facts_by_revision->(expected_prior_id::text); parent:=lookup;\n    EXIT WHEN parent IS NULL;", 1)
        loop_marker = " END LOOP;\n -- Include active activity heads for same-account competing-stream checks."
        new_needed_sql = _SCALE_NEEDED_SQL.replace('CLAIM_MATCH_SQL', _CLAIM_LINEAGE_MATCH_SQL.replace('CLAIM', 'c.value'))
        assert _OLD_PLAN_SCAN_SQL in middle
        middle = middle.replace(_OLD_PLAN_SCAN_SQL, _NEW_PLAN_SCAN_SQL, 1)
        needed_start = middle.index(" -- Include active activity heads for same-account competing-stream checks.\n")
        needed_end = middle.index(" ) wanted;\n", needed_start) + len(" ) wanted;\n")
        assert middle.count(" -- Include active activity heads for same-account competing-stream checks.\n") == 1
        middle = middle[:needed_start] + new_needed_sql + middle[needed_end:]
        old_hist = ("    JOIN pg_catalog.jsonb_array_elements(payload->'facts') sf(value) ON sf.value->'member_id'=a.value->'left'->'member_id'\n"
                    "     AND sf.value->'collection'=a.value->'left'->'collection' AND sf.value->'local_id'=a.value->'left'->'local_id'\n"
                    "    JOIN pg_catalog.jsonb_each(incoming) si ON si.key=(sf.value->>'member_id')||':snapshots:'||(sf.value->>'local_id')\n")
        new_hist = ("    CROSS JOIN LATERAL (SELECT facts_by_key->((a.value->'left'->>'member_id')||':'||(a.value->'left'->>'collection')||':'||(a.value->'left'->>'local_id')) AS value) sf\n"
                    "    JOIN pg_catalog.jsonb_each(incoming) si ON si.key=(sf.value->>'member_id')||':snapshots:'||(sf.value->>'local_id')\n")
        assert old_hist in tail
        tail = tail.replace(old_hist, new_hist, 1)
        old_claim = ("   SELECT f.value->>'accepted_revision_id' AS id FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)\n"
                     "    JOIN pg_catalog.jsonb_each(incoming) i ON i.key=(f.value->>'member_id')||':'||(f.value->>'collection')||':'||(f.value->>'local_id')\n"
                     "    WHERE (i.value->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection']=claim-'revision'\n"
                     "     AND (claim->'revision'='null'::jsonb OR claim->'revision'=i.value->'revision')\n")
        new_claim = ("   SELECT i.value->>'accepted_revision_id' AS id FROM pg_catalog.jsonb_each(incoming) i\n"
                     "    WHERE (i.value->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection']=claim-'revision'\n"
                     "     AND (claim->'revision'='null'::jsonb OR claim->'revision'=i.value->'revision')\n")
        assert old_claim in tail
        tail = tail.replace(old_claim, new_claim, 1)
        assert middle.count(loop_marker) == 1
        middle = middle.replace(loop_marker, " END LOOP;\n -- Include active activity heads for same-account competing-stream checks.", 1)
    tail = tail.replace(" FOR claim IN SELECT value FROM pg_catalog.jsonb_array_elements(claims) LOOP", _stream_authority_sql(scale=scale) + "\n FOR claim IN SELECT value FROM pg_catalog.jsonb_array_elements(claims) LOOP")
    if closures:
        closure_sql = (_scale_references_closures_sql('p_tenant', 'p_portfolio') if scale else
                       _REFERENCES_CLOSURES_SQL.replace(
                           'CURRENT_HOLDINGS', _current_holdings_sql('p_tenant', 'p_portfolio')).replace(
                           'HOLDINGS_ACCOUNTS', _HOLDINGS_ACCOUNTS_SQL))
        header = header.replace(' FOR input IN SELECT', closure_sql + ' FOR input IN SELECT', 1)
    if scale:
        material_sql = _plan_material_sql(scale=True)
        cache_key = "(old_plan.id::text||':'||(old_effect->>'member_id')||':'||old_input.digest)"
        cached_material_sql = (
            " IF material_cache_key IS DISTINCT FROM (" + cache_key + ") THEN\n"
            + material_sql
            + "   material_cache_key:=(" + cache_key + ");\n END IF;\n")
        return header + material_sql + middle + cached_material_sql + tail
    return header + _plan_material_sql(scale=scale) + middle + _plan_material_sql(scale=scale) + tail


_CLOSURE_EFFECTS_SQL = r"""
 FOR closure IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'closures') LOOP
  FOR head_pin IN SELECT value FROM pg_catalog.jsonb_array_elements(closure->'heads') LOOP
   PERFORM 1 FROM wl_ingestion.snapshot_heads h
   WHERE h.tenant_id=p_tenant AND h.portfolio_id=p_portfolio AND h.fact_kind='holdings'
    AND h.account_id=(closure->>'account_id')::uuid AND h.key_digest=head_pin->>'key_digest'
    AND h.latest_revision_id=(head_pin->>'revision_id')::uuid FOR UPDATE;
   IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   head_keys:=head_keys||(head_pin->>'key_digest');
  END LOOP;
  closure_heads:=wl_ingestion._canonical_v1(closure->'heads');
  INSERT INTO wl_ingestion.account_closures(
   tenant_id,portfolio_id,id,plan_id,connection_id,account_id,account_version,heads_bytes,heads_digest,
   closing_time_bytes,closed_at,created_at)
  VALUES(p_tenant,p_portfolio,pg_catalog.gen_random_uuid(),plan_id,(closure->>'connection_id')::uuid,
   (closure->>'account_id')::uuid,closure->>'account_version',closure_heads,
   pg_catalog.encode(pg_catalog.sha256(closure_heads),'hex'),wl_ingestion._canonical_v1(closure->'closing_time'),
   (closure#>>'{closing_time,token}')::timestamptz,n);
  accepted_changed:=true;
 END LOOP;
"""


def _effects_source_keys_sql():
    """Derive source keys for the accepted effects without material preimages."""
    return r"""
 source_keys:='{}'::jsonb;
 WITH collections AS (
  SELECT 'records' AS cname, value AS src FROM pg_catalog.jsonb_array_elements(evidence->'records')
  UNION ALL SELECT 'coverage', value FROM pg_catalog.jsonb_array_elements(evidence->'coverage')
  UNION ALL SELECT 'snapshots', value FROM pg_catalog.jsonb_array_elements(evidence->'snapshots')
  UNION ALL SELECT 'membership', evidence->'membership' WHERE evidence->'membership'<>'null'::jsonb
 )
 SELECT COALESCE(pg_catalog.jsonb_object_agg(k, sk),'{}'::jsonb) INTO source_keys FROM (
  SELECT g.cname||':'||CASE WHEN g.cname='membership' THEN '0' ELSE g.src->>'local_id' END AS k,
   pg_catalog.jsonb_build_object('version',1,'tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,
    'connection_id',pin->>'connection_id','collection',g.cname,
    'provider',evidence->'provenance'->>'provider_id','source_account_key',
     CASE WHEN g.cname IN ('records','coverage') THEN
      evidence->'accounts'->((CASE WHEN g.cname='records' THEN g.src->>'source_account_local_id'
       ELSE g.src->>'account_local_id' END)::integer)->'source_account_key' END,
    'kind',CASE g.cname WHEN 'records' THEN g.src->>'source_kind' WHEN 'coverage' THEN 'coverage'
      WHEN 'snapshots' THEN 'snapshot' ELSE 'membership' END,
    'record_kind',CASE WHEN g.cname='coverage' THEN g.src->>'kind' END,
    'source_id',CASE g.cname WHEN 'records' THEN g.src->'identity'->>'source_id'
      WHEN 'snapshots' THEN g.src->>'source_id' ELSE g.src->>'scope_id' END,
    'observation_id',CASE g.cname WHEN 'records' THEN g.src->'identity'->>'observation_id'
      WHEN 'coverage' THEN g.src->>'observation_id' ELSE '' END) AS sk
  FROM collections g) g;
"""


def effects_ddl(*, closures=False, scale=False):
    """Render the sole accepted mutation for a checked READY preview.

    The caller authenticates, takes the declared locks, recovers an exact
    receipt first and runs _references_v1 in the same transaction. It then
    inserts the receipt with the returned result; set and member state are
    control changes outside this function.
    """
    header = r"""
CREATE FUNCTION wl_ingestion._effects_v1(p_tenant uuid,p_portfolio uuid,p_preview uuid,p_receipt uuid)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $effects$
DECLARE preview wl_ingestion.previews%ROWTYPE;root wl_ingestion.roots%ROWTYPE;
 payload jsonb;evidence jsonb;pin jsonb;refs jsonb;mapping jsonb;target jsonb;source jsonb;body jsonb;
 identity jsonb;issuer jsonb;material jsonb;materials jsonb;source_key jsonb;source_keys jsonb;
 selector jsonb;children jsonb;ref jsonb;replacement jsonb;effect jsonb;proposal jsonb;item jsonb;event jsonb;
 staged jsonb:='{}'::jsonb;member_refs jsonb:='{}'::jsonb;inputs jsonb:='{}'::jsonb;inserted jsonb:='{}'::jsonb;
 mapped jsonb:='{}'::jsonb;
 key text;local_id text;collection text;kind text;name text;field text;path text[];token text;revision text;
 edit record;input record;n timestamptz;plan_id uuid;input_id uuid;
 prior_id uuid;prior_revision bigint;prior_entity uuid;prior_version text;prior_kind text;prior_reference text;
 prior_left uuid;prior_right uuid;
 left_id uuid;right_id uuid;head_account uuid;head_version text;
 new_ids text[]:=ARRAY[]::text[];head_keys text[]:=ARRAY[]::text[];
 new_facts bigint:=0;historical_facts bigint:=0;duplicates bigint:=0;
 accepted_changed boolean:=false;mapping_changed boolean:=false;after_accepted bigint;after_mapping bigint;
BEGIN
 -- Accepted times are whole seconds so the event token keeps exact precision.
 n:=pg_catalog.date_trunc('second',wl_identity._clock_timestamp_v1());
 IF p_tenant IS NULL OR p_portfolio IS NULL OR p_preview IS NULL OR p_receipt IS NULL OR NOT pg_catalog.isfinite(n) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 SELECT * INTO preview FROM wl_ingestion.previews WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND id=p_preview;
 IF preview.id IS NULL OR preview.plan_bytes IS NULL OR
  pg_catalog.encode(pg_catalog.sha256(preview.plan_bytes),'hex') IS DISTINCT FROM preview.plan_digest THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 payload:=wl_ingestion._validate_plan_v1(p_tenant,p_portfolio,preview.set_id,preview.plan_bytes);
 SELECT * INTO root FROM wl_ingestion.roots WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio FOR UPDATE;
 -- _validate_plan_v1 also admits a RECONCILING basis; only a READY set is accepted.
 IF NOT EXISTS(SELECT 1 FROM wl_ingestion.sets s WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio
   AND s.id=preview.set_id AND s.state='READY' AND s.revision=preview.set_revision) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 IF payload->>'preview_id'<>preview.id::text OR root.tenant_id IS NULL OR
  payload->>'expected_accepted_generation'<>root.accepted_generation::text OR
  payload->>'expected_mapping_generation'<>root.mapping_generation::text THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 -- An accepted Plan or receipt is recovered by the caller, never applied twice.
 IF EXISTS(SELECT 1 FROM wl_ingestion.accepted_plans a WHERE a.tenant_id=p_tenant AND a.portfolio_id=p_portfolio
   AND (a.digest=preview.plan_digest OR a.receipt_id=p_receipt)) OR
  EXISTS(SELECT 1 FROM wl_ingestion.receipts r WHERE r.tenant_id=p_tenant AND r.portfolio_id=p_portfolio AND r.id=p_receipt) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 plan_id:=pg_catalog.gen_random_uuid();
 INSERT INTO wl_ingestion.accepted_plans(tenant_id,portfolio_id,id,preview_id,codec,canonical_bytes,digest,receipt_id,created_at)
  VALUES(p_tenant,p_portfolio,plan_id,preview.id,'acceptance-plan-v1',preview.plan_bytes,preview.plan_digest,p_receipt,n);
 FOR input IN SELECT s.member_id,s.minimal_bytes,s.digest,i.value AS planned FROM wl_ingestion.stages s
  JOIN pg_catalog.jsonb_array_elements(payload->'inputs') i(value)
   ON s.member_id=(i.value->>'member_id')::uuid AND s.digest=i.value->>'stage_digest'
  WHERE s.tenant_id=p_tenant AND s.portfolio_id=p_portfolio AND s.set_id=preview.set_id ORDER BY s.member_id LOOP
  evidence:=wl_ingestion._validate_minimal_v1(input.minimal_bytes);
  staged:=pg_catalog.jsonb_set(staged,ARRAY[input.member_id::text],evidence);
  SELECT value INTO pin FROM pg_catalog.jsonb_array_elements(payload->'pinned_sources') WHERE value->>'member_id'=input.member_id::text;
  SELECT COALESCE(pg_catalog.jsonb_object_agg((value->>'entity_kind')||':'||(value->>'local_id'),(value->'target')-'mode'),'{}'::jsonb)
   INTO refs FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=input.member_id::text;
  member_refs:=pg_catalog.jsonb_set(member_refs,ARRAY[input.member_id::text],refs);
  -- Identical canonical input bytes are retained once per scope.
  input_id:=NULL;
  SELECT a.id INTO input_id FROM wl_ingestion.accepted_inputs a WHERE a.tenant_id=p_tenant AND a.portfolio_id=p_portfolio AND a.digest=input.digest;
  IF input_id IS NULL THEN
   input_id:=pg_catalog.gen_random_uuid();
   INSERT INTO wl_ingestion.accepted_inputs(tenant_id,portfolio_id,id,codec,canonical_bytes,digest,raw_digest,
    discovery_digest,installation_id,created_at) VALUES(p_tenant,p_portfolio,input_id,'minimal-evidence-v1',
    input.minimal_bytes,input.digest,input.planned->>'raw_digest',input.planned->>'discovery_digest',pin->>'installation_id',n);
  END IF;
  inputs:=pg_catalog.jsonb_set(inputs,ARRAY[input.member_id::text],pg_catalog.to_jsonb(input_id::text));
  FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=input.member_id::text
   ORDER BY value->>'entity_kind',(value->>'local_id')::integer LOOP
   kind:=mapping->>'entity_kind';local_id:=mapping->>'local_id';target:=mapping->'target';
   source:=evidence->CASE kind WHEN 'account' THEN 'accounts' WHEN 'instrument' THEN 'assets' ELSE 'issuers' END->(local_id::integer);
""" + _ENTITY_BODY_SQL + r"""   key:=kind||':'||(target->>'id');
   -- Proposed bodies are the exact bodies _validate_plan_v1 hashed.
   IF target->>'mode'='proposed' AND NOT inserted ? key THEN
    inserted:=pg_catalog.jsonb_set(inserted,ARRAY[key],body);
    IF kind='account' THEN
     INSERT INTO wl_pg.accounts(tenant_id,portfolio_id,id,version,body,category,role,label)
      VALUES(p_tenant,p_portfolio,(target->>'id')::uuid,target->>'version',body,body->>'category',body->>'role',body->>'label');
    ELSIF kind='issuer' THEN
     INSERT INTO wl_pg.issuers(tenant_id,portfolio_id,id,version,body,label)
      VALUES(p_tenant,p_portfolio,(target->>'id')::uuid,target->>'version',body,body->>'label');
    ELSE
     INSERT INTO wl_pg.instruments(tenant_id,portfolio_id,id,version,body,kind,currency,ticker,mic,symbol,network,
      settlement_identity,issuer_id,issuer_version,identifiers) VALUES(p_tenant,p_portfolio,(target->>'id')::uuid,
      target->>'version',body,body->>'kind',body->>'currency',body->>'ticker',body->>'mic',body->>'symbol',
      body->>'network',body->>'settlement_identity',(body->'issuer'->>'value')::uuid,
      CASE WHEN body->'issuer'='null'::jsonb THEN NULL ELSE refs->('issuer:'||(source->>'issuer_local_id'))->>'version' END,
      body->'identifiers');
    END IF;
   END IF;
   -- A mapping is identified by its connection and closed source identity; a
   -- free-text instrument descriptor is evidence, not identity (owner decision).
   -- An unchanged target appends nothing; a changed target appends a revision.
   source_key:=pg_catalog.jsonb_build_object('version',1,'tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,
    'connection_id',pin->>'connection_id','entity_kind',kind,'source_identity',CASE WHEN kind='account'
     THEN pg_catalog.jsonb_build_object('source_account_key',source->'source_account_key')
     ELSE source-ARRAY['local_id','identifier','issuer_local_id','source_descriptor'] END);
   token:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source_key)),'hex');
   -- Sources sharing one mapping identity must share one target in a Plan;
   -- otherwise the mapping history would flip between them.
   IF mapped ? token AND mapped->token<>(target-'mode') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   mapped:=pg_catalog.jsonb_set(mapped,ARRAY[token],target-'mode');
   prior_id:=NULL;prior_revision:=0;prior_entity:=NULL;prior_version:=NULL;
   SELECT m.id,m.revision,m.entity_id,m.entity_version INTO prior_id,prior_revision,prior_entity,prior_version
    FROM wl_ingestion.mappings m WHERE m.tenant_id=p_tenant AND m.portfolio_id=p_portfolio AND
     m.connection_id=(pin->>'connection_id')::uuid AND m.entity_kind=kind AND m.source_key=token
    ORDER BY m.revision DESC LIMIT 1;
   IF prior_id IS NULL OR prior_entity<>(target->>'id')::uuid OR prior_version<>target->>'version' THEN
    INSERT INTO wl_ingestion.mappings(tenant_id,portfolio_id,id,revision,connection_id,source_key,entity_kind,
     evidence_digest,plan_id,account_id,account_version,instrument_id,instrument_version,issuer_id,issuer_version)
     VALUES(p_tenant,p_portfolio,COALESCE(prior_id,pg_catalog.gen_random_uuid()),COALESCE(prior_revision,0)+1,
      (pin->>'connection_id')::uuid,token,kind,
      pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source)),'hex'),plan_id,
      CASE WHEN kind='account' THEN (target->>'id')::uuid END,CASE WHEN kind='account' THEN target->>'version' END,
      CASE WHEN kind='instrument' THEN (target->>'id')::uuid END,CASE WHEN kind='instrument' THEN target->>'version' END,
      CASE WHEN kind='issuer' THEN (target->>'id')::uuid END,CASE WHEN kind='issuer' THEN target->>'version' END);
    mapping_changed:=true;
   END IF;
  END LOOP;
"""
    facts = r"""
  FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->>'member_id'=input.member_id::text
   ORDER BY value->>'collection',(value->>'local_id')::integer LOOP
   collection:=effect->>'collection';local_id:=effect->>'local_id';key:=collection||':'||local_id;
   source:=CASE WHEN collection='membership' THEN evidence->'membership' ELSE evidence->collection->(local_id::integer) END;
   source_key:=source_keys->key;material:=materials->key;
   revision:=CASE WHEN collection='records' THEN source->'identity'->>'revision' ELSE source->>'revision' END;
   IF source IS NULL OR source='null'::jsonb OR source_key IS NULL OR
    pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(material)),'hex')<>effect->>'financial_digest' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   IF effect->>'action'='duplicate' THEN
    duplicates:=duplicates+1;
   ELSE
    -- Source metadata keeps the reported change; accepted_change records lineage.
    INSERT INTO wl_ingestion.source_revisions(tenant_id,portfolio_id,id,source_key,source_revision,financial_digest,
     source_change,accepted_change,parent_id,input_id,collection,local_id,typed_bytes,typed_digest,created_at)
     VALUES(p_tenant,p_portfolio,(effect->>'accepted_revision_id')::uuid,
      pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source_key)),'hex'),revision,effect->>'financial_digest',
      CASE WHEN collection='records' THEN source->'identity'->>'change'
       WHEN source->'parent'<>'null'::jsonb THEN 'correction' ELSE 'original' END,
      CASE WHEN effect->>'action'='append' THEN 'original' ELSE effect->>'action' END,
      (effect->>'parent_revision_id')::uuid,(inputs->>input.member_id::text)::uuid,collection,local_id,
      wl_ingestion._canonical_v1(source),pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source)),'hex'),n);
    new_facts:=new_facts+1;new_ids:=new_ids||(effect->>'accepted_revision_id');accepted_changed:=true;
    IF effect->>'action'='historical' THEN historical_facts:=historical_facts+1; END IF;
   END IF;
   -- Every planned fact keeps its exact source claim against its target revision.
   INSERT INTO wl_ingestion.lineage(tenant_id,portfolio_id,source_revision_id,raw_digest,installation_id,
    evidence_digest,input_id,collection,local_id,source_claim_bytes) VALUES(p_tenant,p_portfolio,
    (effect->>'accepted_revision_id')::uuid,input.planned->>'raw_digest',pin->>'installation_id',
    pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source)),'hex'),(inputs->>input.member_id::text)::uuid,
    collection,local_id,wl_ingestion._canonical_v1(pg_catalog.jsonb_build_object('version',1,'source',source_key,
     'revision',revision))) ON CONFLICT DO NOTHING;
  END LOOP;
 END LOOP;
 IF (SELECT count(*) FROM pg_catalog.jsonb_object_keys(inputs))<>pg_catalog.jsonb_array_length(payload->'inputs') THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 -- Head writes are compare-and-set against the prior target named in the Plan.
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'heads') LOOP
  SELECT value INTO effect FROM pg_catalog.jsonb_array_elements(payload->'facts')
   WHERE value->'accepted_revision_id'=proposal->'next_revision_id' AND value->>'action'<>'duplicate';
  IF proposal->>'kind'='activity' THEN
   IF proposal->'prior_revision_id'='null'::jsonb THEN
    INSERT INTO wl_ingestion.activity_heads(tenant_id,portfolio_id,economic_group_id,revision_id,active)
     VALUES(p_tenant,p_portfolio,(effect->>'economic_group_id')::uuid,(proposal->>'next_revision_id')::uuid,(proposal->>'active')::boolean);
   ELSE
    UPDATE wl_ingestion.activity_heads SET revision_id=(proposal->>'next_revision_id')::uuid,active=(proposal->>'active')::boolean
     WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND economic_group_id=(effect->>'economic_group_id')::uuid
      AND revision_id=(proposal->>'prior_revision_id')::uuid;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   END IF;
  ELSE
   -- Recover the covered account and canonical scope whose key the Plan names.
   evidence:=staged->(effect->>'member_id');refs:=member_refs->(effect->>'member_id');
   source:=evidence->'snapshots'->((effect->>'local_id')::integer);
   head_account:=NULL;replacement:=NULL;
   FOR selector IN SELECT evidence->'coverage'->((value#>>'{}')::integer)
    FROM pg_catalog.jsonb_array_elements(source->'coverage_local_ids') LOOP
    IF selector->>'kind'<>'holdings' THEN CONTINUE; END IF;
    SELECT COALESCE(pg_catalog.jsonb_agg(refs->('instrument:'||(value#>>'{}'))->'id' ORDER BY
     refs->('instrument:'||(value#>>'{}'))->>'id' COLLATE "C"),'[]'::jsonb) INTO children
     FROM pg_catalog.jsonb_array_elements(selector->'instrument_scope'->'asset_local_ids');
    item:=(selector->'instrument_scope')-'asset_local_ids'||pg_catalog.jsonb_build_object('instrument_ids',children);
    IF pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(pg_catalog.jsonb_build_object('version',1,
      'tenant_id',p_tenant::text,'portfolio_id',p_portfolio::text,'account_id',refs->('account:'||(selector->>'account_local_id'))->'id',
      'record_kind','holdings','instrument_scope',item))),'hex')=proposal->>'key_digest' THEN
     head_account:=(refs->('account:'||(selector->>'account_local_id'))->>'id')::uuid;
     head_version:=refs->('account:'||(selector->>'account_local_id'))->>'version';replacement:=item;
    END IF;
   END LOOP;
   IF head_account IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   IF proposal->'prior_revision_id'='null'::jsonb THEN
    INSERT INTO wl_ingestion.snapshot_heads(tenant_id,portfolio_id,key_digest,account_id,account_version,fact_kind,
     scope_bytes,latest_revision_id,complete_base_revision_id) VALUES(p_tenant,p_portfolio,proposal->>'key_digest',
     head_account,head_version,'holdings',wl_ingestion._canonical_v1(replacement),
     (proposal->>'next_revision_id')::uuid,(proposal->>'complete_base_id')::uuid);
   ELSE
    UPDATE wl_ingestion.snapshot_heads SET latest_revision_id=(proposal->>'next_revision_id')::uuid,
     complete_base_revision_id=(proposal->>'complete_base_id')::uuid,account_version=head_version
     WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND key_digest=proposal->>'key_digest'
      AND latest_revision_id=(proposal->>'prior_revision_id')::uuid;
    IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   END IF;
  END IF;
  head_keys:=head_keys||(proposal->>'key_digest');accepted_changed:=true;
 END LOOP;
 -- Authority links append a revision to the latest link for the same pair.
 FOR proposal IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'authorities') LOOP
  left_id:=NULL;right_id:=NULL;
  FOREACH field IN ARRAY ARRAY['left','right'] LOOP
   ref:=proposal->field;token:=NULL;
   IF ref='null'::jsonb THEN CONTINUE; END IF;
   IF ref->>'form'='accepted' THEN token:=ref->>'accepted_revision_id';
   ELSE SELECT f.value->>'accepted_revision_id' INTO token FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)
    WHERE f.value->'member_id'=ref->'member_id' AND f.value->'collection'=ref->'collection' AND f.value->'local_id'=ref->'local_id'; END IF;
   IF token IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   IF field='left' THEN left_id:=token::uuid; ELSE right_id:=token::uuid; END IF;
  END LOOP;
  prior_id:=NULL;prior_revision:=0;prior_kind:=NULL;prior_reference:=NULL;prior_left:=NULL;prior_right:=NULL;
  SELECT a.id,a.revision,a.decision_kind,a.evidence_reference,a.left_revision_id,a.right_revision_id
   INTO prior_id,prior_revision,prior_kind,prior_reference,prior_left,prior_right
   FROM wl_ingestion.authority_links a WHERE a.tenant_id=p_tenant AND a.portfolio_id=p_portfolio AND
    ((a.left_revision_id=left_id AND a.right_revision_id IS NOT DISTINCT FROM right_id) OR
     (right_id IS NOT NULL AND a.left_revision_id=right_id AND a.right_revision_id=left_id))
   ORDER BY a.revision DESC LIMIT 1;
  IF prior_id IS NULL OR prior_kind<>proposal->>'kind' OR prior_reference<>proposal->>'evidence_reference' OR
   prior_left<>left_id OR prior_right IS DISTINCT FROM right_id THEN
   INSERT INTO wl_ingestion.authority_links(tenant_id,portfolio_id,id,revision,left_revision_id,right_revision_id,
    decision_kind,evidence_reference,evidence_digest,plan_id) VALUES(p_tenant,p_portfolio,
    COALESCE(prior_id,pg_catalog.gen_random_uuid()),COALESCE(prior_revision,0)+1,left_id,right_id,proposal->>'kind',
    proposal->>'evidence_reference',pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(proposal)),'hex'),plan_id);
   mapping_changed:=true;
  END IF;
 END LOOP;
 -- Generations advance once per accepted set, never once per member or row.
 after_accepted:=root.accepted_generation+CASE WHEN accepted_changed THEN 1 ELSE 0 END;
 after_mapping:=root.mapping_generation+CASE WHEN mapping_changed THEN 1 ELSE 0 END;
 UPDATE wl_ingestion.roots SET accepted_generation=after_accepted,mapping_generation=after_mapping
  WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio;
 INSERT INTO wl_ingestion.audit(tenant_id,portfolio_id,id,receipt_id,action,before_accepted_generation,
  after_accepted_generation,before_mapping_generation,after_mapping_generation,created_at)
  VALUES(p_tenant,p_portfolio,pg_catalog.gen_random_uuid(),p_receipt,
   CASE WHEN accepted_changed OR mapping_changed THEN 'ACCEPTED' ELSE 'NO_CHANGE' END,
   root.accepted_generation,after_accepted,root.mapping_generation,after_mapping,n);
 IF accepted_changed OR mapping_changed THEN
  event:=pg_catalog.jsonb_build_object('version',1,'type','facts.accepted.v1','tenant_id',p_tenant::text,
   'portfolio_id',p_portfolio::text,'receipt_id',p_receipt::text,'accepted_generation',after_accepted::text,
   'mapping_generation',after_mapping::text,'plan_digest',preview.plan_digest,
   'changed_revision_ids',(SELECT COALESCE(pg_catalog.jsonb_agg(x ORDER BY x COLLATE "C"),'[]'::jsonb) FROM pg_catalog.unnest(new_ids) x),
   'changed_head_keys',(SELECT COALESCE(pg_catalog.jsonb_agg(x ORDER BY x COLLATE "C"),'[]'::jsonb)
    FROM (SELECT DISTINCT x FROM pg_catalog.unnest(head_keys) x) keys),
   'accepted_at',pg_catalog.jsonb_build_object('tag','instant','token',
    pg_catalog.to_char(n AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS')||'+00:00','zone',null,'fractional_digits',0));
  INSERT INTO wl_ingestion.outbox(tenant_id,portfolio_id,id,receipt_id,version,type,accepted_generation,plan_digest,
   payload_bytes,payload_digest,created_at,dispatched_at) VALUES(p_tenant,p_portfolio,pg_catalog.gen_random_uuid(),
   p_receipt,1,'facts.accepted.v1',after_accepted,preview.plan_digest,wl_ingestion._canonical_v1(event),
   pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(event)),'hex'),n,NULL);
 END IF;
 RETURN pg_catalog.jsonb_build_object('accepted_generation',after_accepted::text,'mapping_generation',after_mapping::text,
  'new_facts',new_facts::text,'historical_facts',historical_facts::text,'duplicates',duplicates::text,
  'no_change',NOT (accepted_changed OR mapping_changed),'plan_digest',preview.plan_digest,'preview_id',preview.id::text);
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('import_invalid','import_limit','import_conflict','import_stale','import_mapping_required','import_evidence_unsupported') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN unique_violation OR foreign_key_violation THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict';
WHEN data_exception THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $effects$;
REVOKE ALL ON FUNCTION wl_ingestion._effects_v1(uuid,uuid,uuid,uuid) FROM PUBLIC;
"""
    if scale:
        DECL_OLD = ' accepted_changed boolean:=false;mapping_changed boolean:=false;after_accepted bigint;after_mapping bigint;\nBEGIN\n'
        CALL_OLD = ' payload:=wl_ingestion._validate_plan_v1(p_tenant,p_portfolio,preview.set_id,preview.plan_bytes);\n'
        STAGE_OLD = '  evidence:=wl_ingestion._validate_minimal_v1(input.minimal_bytes);\n'
        REFS_OLD = "  SELECT COALESCE(pg_catalog.jsonb_object_agg((value->>'entity_kind')||':'||(value->>'local_id'),(value->'target')-'mode'),'{}'::jsonb)\n   INTO refs FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=input.member_id::text;\n"
        MAP_OLD = "  FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'mappings') WHERE value->>'member_id'=input.member_id::text\n   ORDER BY value->>'entity_kind',(value->>'local_id')::integer LOOP\n"
        FAC_OLD = "  FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->'facts') WHERE value->>'member_id'=input.member_id::text\n   ORDER BY value->>'collection',(value->>'local_id')::integer LOOP\n"
        HEAD_OLD = "  SELECT value INTO effect FROM pg_catalog.jsonb_array_elements(payload->'facts')\n   WHERE value->'accepted_revision_id'=proposal->'next_revision_id' AND value->>'action'<>'duplicate';\n"
        AUTH_OLD = "   ELSE SELECT f.value->>'accepted_revision_id' INTO token FROM pg_catalog.jsonb_array_elements(payload->'facts') f(value)\n    WHERE f.value->'member_id'=ref->'member_id' AND f.value->'collection'=ref->'collection' AND f.value->'local_id'=ref->'local_id'; END IF;\n"
        SCALE_DECLS = ' mappings_by_member_sorted jsonb;facts_by_member_sorted jsonb;facts_by_key jsonb;facts_by_revision jsonb;lookup jsonb;typed_canonical bytea;typed_hash text;mapping_index jsonb;head_facts jsonb;fact_bytes bytea;booking_account_target jsonb;booking_instrument_target jsonb;\n'
        INDEX_SQL = _plan_indexes_sql(sorted_members=True, facts_by_key=True, facts_by_revision=True, mapping_index=True)
        for old in (DECL_OLD, CALL_OLD, STAGE_OLD, REFS_OLD, MAP_OLD):
            assert old in header, old[:80]
        for old in (FAC_OLD, HEAD_OLD, AUTH_OLD):
            assert old in facts, old[:80]
        header = header.replace(DECL_OLD, DECL_OLD[:-len('BEGIN\n')] + SCALE_DECLS + 'BEGIN\n', 1)
        header = header.replace(CALL_OLD, " payload:=pg_catalog.convert_from(preview.plan_bytes,'UTF8')::jsonb;\n" + INDEX_SQL, 1)
        header = header.replace(STAGE_OLD, "  IF pg_catalog.encode(pg_catalog.sha256(input.minimal_bytes),'hex') IS DISTINCT FROM input.digest THEN\n   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;\n  evidence:=pg_catalog.convert_from(input.minimal_bytes,'UTF8')::jsonb;\n", 1)
        header = header.replace(REFS_OLD, "  SELECT COALESCE(pg_catalog.jsonb_object_agg((value->>'entity_kind')||':'||(value->>'local_id'),(value->'target')-'mode'),'{}'::jsonb)\n   INTO refs FROM pg_catalog.jsonb_array_elements(COALESCE(mappings_by_member_sorted->(input.member_id::text),'[]'::jsonb)) value;\n", 1)
        header = header.replace(MAP_OLD, "  FOR mapping IN SELECT value FROM pg_catalog.jsonb_array_elements(COALESCE(mappings_by_member_sorted->(input.member_id::text),'[]'::jsonb)) LOOP\n", 1)
        facts = facts.replace(FAC_OLD, "  FOR effect IN SELECT value FROM pg_catalog.jsonb_array_elements(COALESCE(facts_by_member_sorted->(input.member_id::text),'[]'::jsonb)) LOOP\n", 1)
        facts = facts.replace(HEAD_OLD, "  effect:=facts_by_revision->(proposal->>'next_revision_id');\n", 1)
        facts = facts.replace(AUTH_OLD, "   ELSE lookup:=facts_by_key->((ref->>'member_id')||':'||(ref->>'collection')||':'||(ref->>'local_id')); token:=lookup->>'accepted_revision_id'; END IF;\n", 1)
        old_source = "   source_key:=source_keys->key;material:=materials->key;\n"
        new_source = "   source_key:=source_keys->key;\n"
        old_digest = "   IF source IS NULL OR source='null'::jsonb OR source_key IS NULL OR\n    pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(material)),'hex')<>effect->>'financial_digest' THEN\n    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n"
        new_digest = "   IF source IS NULL OR source='null'::jsonb OR source_key IS NULL THEN\n    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n"
        assert old_source in facts and old_digest in facts
        facts = facts.replace(old_source, new_source, 1).replace(old_digest, new_digest, 1)
        guard = "   IF source IS NULL OR source='null'::jsonb OR source_key IS NULL THEN\n    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;\n"
        assert facts.count(guard) == 1
        facts = facts.replace(guard, guard.replace(" END IF;\n", " END IF;\n   typed_canonical:=wl_ingestion._canonical_v1(source);\n   typed_hash:=pg_catalog.encode(pg_catalog.sha256(typed_canonical),'hex');\n"), 1)
        typed_old = "wl_ingestion._canonical_v1(source),pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source)),'hex'),n);"
        assert facts.count(typed_old) == 1
        facts = facts.replace(typed_old, "typed_canonical,typed_hash,n);", 1)
        digest_old = "pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(source)),'hex'),(inputs->>input.member_id::text)::uuid,"
        assert facts.count(digest_old) == 1
        facts = facts.replace(digest_old, "typed_hash,(inputs->>input.member_id::text)::uuid,", 1)
        bulk_booking_marker = "  END LOOP;\n END LOOP;\n IF (SELECT count(*) FROM pg_catalog.jsonb_object_keys(inputs))"
        assert facts.count(bulk_booking_marker) == 1
        bulk_booking_sql = """  IF EXISTS(
   SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'facts') j(value)
   CROSS JOIN LATERAL (SELECT staged->(j.value->>'member_id') AS evidence) e
   CROSS JOIN LATERAL (SELECT e.evidence->'records'->((j.value->>'local_id')::integer) AS source) t
   WHERE j.value->>'action'<>'duplicate' AND j.value->>'collection'='records' AND (
    mapping_index->((j.value->>'member_id')||':account:'||(t.source->>'source_account_local_id')) IS NULL
    OR (t.source->>'record_type'='position' AND
     mapping_index->((j.value->>'member_id')||':instrument:'||(t.source->>'asset_local_id')) IS NULL))) THEN
   RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
  WITH target_bytes AS MATERIALIZED (
   SELECT e.key,wl_ingestion._canonical_v1(e.value) AS bytes
   FROM pg_catalog.jsonb_each(mapping_index) e(key,value)
  ), booking_facts AS MATERIALIZED (
   SELECT j.value,pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb AS source,
    wl_ingestion._canonical_v1(j.value) AS fact_bytes
   FROM pg_catalog.jsonb_array_elements(payload->'facts') WITH ORDINALITY j(value,ordinal)
   JOIN wl_ingestion.source_revisions sr ON sr.tenant_id=p_tenant AND sr.portfolio_id=p_portfolio
    AND sr.id=(j.value->>'accepted_revision_id')::uuid
   WHERE j.value->>'action'<>'duplicate' ORDER BY j.ordinal
  )
  INSERT INTO wl_ingestion.revision_bookings(tenant_id,portfolio_id,revision_id,plan_id,plan_created_at,
   member_id,fact_bytes,fact_digest,account_target_bytes,instrument_target_bytes,created_at)
  SELECT p_tenant,p_portfolio,(f.value->>'accepted_revision_id')::uuid,plan_id,n,
   (f.value->>'member_id')::uuid,f.fact_bytes,pg_catalog.encode(pg_catalog.sha256(f.fact_bytes),'hex'),
   CASE WHEN f.value->>'collection'='records' THEN tb_account.bytes END,
   CASE WHEN f.value->>'collection'='records' AND f.source->>'record_type'='position' THEN
    tb_instrument.bytes END,n
  FROM booking_facts f
  LEFT JOIN target_bytes tb_account ON tb_account.key=
   (f.value->>'member_id')||':account:'||(f.source->>'source_account_local_id')
  LEFT JOIN target_bytes tb_instrument ON tb_instrument.key=
   (f.value->>'member_id')||':instrument:'||(f.source->>'asset_local_id');
"""
        facts = facts.replace(bulk_booking_marker, "  END LOOP;\n END LOOP;\n" + bulk_booking_sql +
                              " IF (SELECT count(*) FROM pg_catalog.jsonb_object_keys(inputs))", 1)
        head_marker = "  head_keys:=head_keys||(proposal->>'key_digest');accepted_changed:=true;\n END LOOP;\n -- Authority links append"
        assert facts.count(head_marker) == 1
        head_inputs = ("SELECT p_tenant AS tenant_id,p_portfolio AS portfolio_id,"
                       "h.value->>'key_digest' AS key_digest,(h.value->>'next_revision_id')::uuid AS next_revision_id "
                       "FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value) WHERE h.value->>'kind'='snapshot'")
        head_facts_sql = _head_facts_sql(head_inputs)
        head_sql = ("  SELECT COALESCE(pg_catalog.jsonb_object_agg(f.key_digest,pg_catalog.jsonb_build_object("
                    "'connection_id',f.connection_id,'position_count',f.position_count)),'{}'::jsonb) INTO head_facts\n"
                    "  FROM (" + head_facts_sql + ") f;\n"
                    "  IF EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(payload->'heads') h(value)\n"
                    "   WHERE h.value->>'kind'='snapshot' AND (head_facts->(h.value->>'key_digest')->>'connection_id') IS NULL) THEN\n"
                    "   RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;\n"
                    "  INSERT INTO wl_ingestion.head_effects(tenant_id,portfolio_id,kind,key_digest,plan_id,plan_created_at,\n"
                    "   next_revision_id,complete_base_id,active,connection_id,position_count,effect_bytes,effect_digest,created_at)\n"
                    "  SELECT p_tenant,p_portfolio,h.head->>'kind',h.head->>'key_digest',plan_id,n,\n"
                    "   (h.head->>'next_revision_id')::uuid,\n"
                    "   CASE WHEN h.head->>'complete_base_id' IS NULL THEN NULL ELSE (h.head->>'complete_base_id')::uuid END,\n"
                    "   (h.head->>'active')::boolean,\n"
                    "   CASE WHEN h.head->>'kind'='snapshot' THEN (head_facts->(h.head->>'key_digest')->>'connection_id')::uuid END,\n"
                    "   CASE WHEN h.head->>'kind'='snapshot' THEN (head_facts->(h.head->>'key_digest')->>'position_count')::bigint END,\n"
                    "   h.effect_bytes,pg_catalog.encode(pg_catalog.sha256(h.effect_bytes),'hex'),n\n"
                    "  FROM (SELECT value AS head,ordinal,wl_ingestion._canonical_v1(value) AS effect_bytes\n"
                    "   FROM pg_catalog.jsonb_array_elements(payload->'heads') WITH ORDINALITY j(value,ordinal)) h\n"
                    "  ORDER BY h.ordinal;\n")
        facts = facts.replace(head_marker, "  head_keys:=head_keys||(proposal->>'key_digest');accepted_changed:=true;\n END LOOP;\n"
                              + head_sql + " -- Authority links append", 1)
    if closures:
        header = header.replace('\nBEGIN\n', '\n closure jsonb;head_pin jsonb;closure_heads bytea;\nBEGIN\n', 1)
        facts = facts.replace(' -- Authority links append', _CLOSURE_EFFECTS_SQL + ' -- Authority links append', 1)
    return header + (_effects_source_keys_sql() if scale else _plan_material_sql()) + facts


ACCEPT_DDL = r'''
CREATE FUNCTION wl_ingestion.accept_preview_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $accept$
DECLARE guard jsonb;st wl_pg.instance_state%ROWTYPE;cs wl_sources.catalog_state%ROWTYPE;
 ingestion_state wl_ingestion.instance_state%ROWTYPE;preview wl_ingestion.previews%ROWTYPE;
 selected wl_ingestion.sets%ROWTYPE;member wl_ingestion.members%ROWTYPE;
 cl wl_sources.connection_lifecycle%ROWTYPE;em wl_sources.enablements%ROWTYPE;
 tenant uuid;portfolio uuid;receipt uuid;plan_id uuid;preview_id uuid;n timestamptz;
 ss wl_identity.sessions%ROWTYPE;
 request_digest text;code text;result jsonb;catalog jsonb;wrappers jsonb;generation bigint;
BEGIN
 -- The browser sends only these three opaque fields; finance comes from stored bytes.
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>ARRAY['operation_id','preview_digest','preview_id']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'operation_id')<>'string' OR pg_catalog.jsonb_typeof(p_payload->'preview_id')<>'string' OR
  pg_catalog.jsonb_typeof(p_payload->'preview_digest')<>'string' OR
  (p_payload->>'operation_id') COLLATE "C" !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR
  (p_payload->>'preview_id') COLLATE "C" !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR
  p_payload->>'operation_id'='00000000-0000-0000-0000-000000000000' OR
  p_payload->>'preview_id'='00000000-0000-0000-0000-000000000000' OR
  (p_payload->>'preview_digest') COLLATE "C" !~ '^[0-9a-f]{64}$' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 preview_id:=(p_payload->>'preview_id')::uuid;
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_payload)),'hex');
 -- An exact receipt is recovered before any mutable preview, source or expiry check.
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,
   (p_payload->>'operation_id')::uuid,'ACCEPT',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  -- The same operation ID with a different request is never a new acceptance.
  IF SQLERRM='import_conflict' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict'); END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
 -- Source lifecycle rows, then ingestion root, set and preview, in the declared order.
 PERFORM 1 FROM wl_sources.lifecycle_roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR SHARE;
 PERFORM 1 FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY plugin_id,capability FOR SHARE;
 PERFORM 1 FROM wl_pg.connections WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id,version FOR SHARE;
 PERFORM 1 FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id FOR SHARE;
 SELECT * INTO preview FROM wl_ingestion.previews WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=preview_id;
 IF preview.id IS NULL THEN
  -- After cleanup purges a committed preview, its permanent receipt still answers.
  SELECT pg_catalog.convert_from(r.result_bytes,'UTF8')::jsonb INTO result FROM wl_ingestion.receipts r
   WHERE r.tenant_id=tenant AND r.portfolio_id=portfolio AND r.preview_id=(p_payload->>'preview_id')::uuid AND r.operation_kind='ACCEPT'
    AND r.plan_digest=p_payload->>'preview_digest';
  IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found');
 END IF;
 PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE;
 SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=preview.set_id FOR UPDATE;
 -- Members, then leases and the preview by ID, before any source, entity or head row.
 PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=preview.set_id ORDER BY id FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=preview.set_id ORDER BY id FOR UPDATE;
 SELECT * INTO preview FROM wl_ingestion.previews WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=preview_id FOR SHARE;
 -- A concurrent attempt may have committed this operation while we waited, even
 -- if cleanup purged its preview meanwhile; recover that receipt first.
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,
   (p_payload->>'operation_id')::uuid,'ACCEPT',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  IF SQLERRM='import_conflict' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict'); END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
 IF preview.id IS NULL OR selected.id IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 n:=wl_identity._clock_timestamp_v1();
 -- The session must still be live at the DB clock after every lock wait.
 SELECT * INTO ss FROM wl_identity.sessions WHERE token_digest=p_digest;
SESSION_RECHECK
 -- A committed set is never accepted again; any confirmation reads its original
 -- receipt (owner decision on the COMMITTED transition).
 IF selected.state='COMMITTED' THEN
  SELECT pg_catalog.convert_from(r.result_bytes,'UTF8')::jsonb INTO result FROM wl_ingestion.receipts r
   WHERE r.tenant_id=tenant AND r.portfolio_id=portfolio AND r.id=selected.receipt_id AND r.operation_kind='ACCEPT';
  IF result IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_conflict'); END IF;
  -- Only a confirmation of the committed Plan reads its receipt.
  IF result->>'plan_digest' IS DISTINCT FROM p_payload->>'preview_digest' THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
 END IF;
 IF selected.state IN ('RECEIVING','NORMALIZING','RECONCILING','NEEDS_MAPPING','CONFLICT','READY') AND
  (n>=selected.expires_at OR n>=preview.expires_at) THEN
  -- Expiry wins under the set lock; it fences work and accepts nothing.
  IF n>=selected.expires_at THEN
   UPDATE wl_ingestion.sets SET state='EXPIRED',cleanup_state='pending',
    prepare_session_digest=NULL,prepare_credential_version=NULL
    WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
   UPDATE wl_ingestion.members SET state='expired',fence=fence+1 WHERE tenant_id=tenant AND portfolio_id=portfolio
    AND set_id=selected.id AND state NOT IN ('rejected','cancelled','expired','committed');
   UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=tenant AND portfolio_id=portfolio
    AND set_id=selected.id AND state IN ('offered','active');
  END IF;
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_expired');
 END IF;
 IF selected.state='EXPIRED' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_expired'); END IF;
 IF selected.state='NEEDS_MAPPING' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_mapping_required'); END IF;
 IF selected.state='CONFLICT' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_conflict'); END IF;
 IF selected.state<>'READY' OR preview.plan_bytes IS NULL OR preview.set_revision<>selected.revision OR
  preview.plan_digest<>p_payload->>'preview_digest' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 -- Every member's pinned connection, enablement, availability and wrapper must still be current.
 SELECT * INTO cs FROM wl_sources.catalog_state WHERE id=1;
 SELECT * INTO ingestion_state FROM wl_ingestion.instance_state WHERE id=1;
 catalog:=pg_catalog.convert_from(cs.bundle_bytes,'UTF8')::jsonb;
 wrappers:=pg_catalog.convert_from(ingestion_state.wrapper_catalog_bytes,'UTF8')::jsonb;
 FOR member IN SELECT * FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id LOOP
  SELECT * INTO cl FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=member.connection_id;
  em:=NULL;
  IF cl.id IS NOT NULL THEN
   SELECT * INTO em FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio
    AND plugin_id=cl.plugin_id AND capability=cl.capability;
  END IF;
  IF cl.id IS NULL OR NOT cl.enabled OR em.plugin_id IS NULL OR NOT em.enabled OR NOT EXISTS(
    SELECT 1 FROM pg_catalog.jsonb_array_elements(CASE WHEN pg_catalog.jsonb_typeof(catalog->'availability')='array'
     THEN catalog->'availability' ELSE '[]'::jsonb END) a(value)
    WHERE a.value->>'installation_id'=member.installation_id AND a.value->>'status'='ACTIVE') OR
   -- The wrapper catalog is a top-level array of active profiles (owner decision);
   -- a profile anywhere else, such as a revoked list, does not count.
   NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(CASE WHEN pg_catalog.jsonb_typeof(wrappers)='array'
     THEN wrappers ELSE '[]'::jsonb END) w(value) WHERE pg_catalog.jsonb_typeof(w.value)='object' AND
    w.value->>'profile_digest'=member.wrapper_profile_digest AND w.value->>'installation_id'=member.installation_id) THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','source_unavailable'); END IF;
  SELECT c.generation INTO generation FROM wl_pg.connections c WHERE c.tenant_id=tenant AND c.portfolio_id=portfolio
   AND c.id=member.connection_id AND c.version=member.connection_version;
  IF cl.connection_version<>member.connection_version OR cl.installation_id<>member.installation_id OR
   em.installation_id<>member.installation_id OR em.generation<>member.enablement_generation OR
   generation IS DISTINCT FROM member.connection_generation OR NOT EXISTS(
    SELECT 1 FROM pg_catalog.jsonb_array_elements(catalog->'availability') a(value)
    WHERE a.value->>'installation_id'=member.installation_id AND a.value->>'status'='ACTIVE' AND
     a.value->>'availability_generation'=member.availability_generation::text) THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 END LOOP;
 PERFORM wl_ingestion._references_v1(tenant,portfolio,preview.id);
 receipt:=pg_catalog.gen_random_uuid();
 result:=wl_ingestion._effects_v1(tenant,portfolio,preview.id,receipt);
 SELECT a.id INTO plan_id FROM wl_ingestion.accepted_plans a WHERE a.tenant_id=tenant AND a.portfolio_id=portfolio AND a.receipt_id=receipt;
 SELECT a.created_at INTO n FROM wl_ingestion.audit a WHERE a.tenant_id=tenant AND a.portfolio_id=portfolio AND a.receipt_id=receipt;
 result:=result||pg_catalog.jsonb_build_object('id',receipt::text,'kind','ACCEPT','operation_id',p_payload->>'operation_id',
  'origin_incarnation',st.incarnation::text,'origin_restore_epoch',st.restore_epoch::text,
  'created_at',pg_catalog.jsonb_build_object('tag','instant','token',
   pg_catalog.to_char(n AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS')||'+00:00','zone',null,'fractional_digits',0));
 INSERT INTO wl_ingestion.receipts(tenant_id,portfolio_id,id,incarnation,restore_epoch,operation_id,operation_kind,
  request_digest,preview_id,accepted_plan_id,plan_digest,result_bytes,created_at) VALUES(tenant,portfolio,receipt,
  st.incarnation,st.restore_epoch,(p_payload->>'operation_id')::uuid,'ACCEPT',request_digest,preview.id,plan_id,
  preview.plan_digest,wl_ingestion._canonical_v1(result),n);
 -- Commit is the financial linearization point; it fences any remaining work.
 UPDATE wl_ingestion.sets SET state='COMMITTED',revision=revision+1,receipt_id=receipt,cleanup_state='pending'
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
 UPDATE wl_ingestion.members SET state='committed' WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id;
 UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND set_id=selected.id AND state IN ('offered','active');
 -- Deferred references are proven here, so a broken acceptance never reports ok:true.
 SET CONSTRAINTS ACCEPTED_FOREIGN_KEYS IMMEDIATE;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
EXCEPTION WHEN SQLSTATE '22023' THEN
 -- The failed block rolls back every effect; only a fixed code leaves the database.
 code:=SQLERRM;
 IF code NOT IN ('import_invalid','import_limit','import_conflict','import_stale','import_mapping_required',
  'import_evidence_unsupported','import_operation_conflict','import_expired','instance_not_ready') THEN code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN unique_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict');
WHEN foreign_key_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_conflict');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $accept$;
REVOKE ALL ON FUNCTION wl_ingestion.accept_preview_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
'''.replace('SESSION_RECHECK', _identity.check_session()).replace('ACCEPTED_FOREIGN_KEYS', ','.join(
    'wl_ingestion.' + json.loads(x)['name'] for x in _FOREIGN_KEYS if json.loads(x)['table'] in (
        'accepted_inputs', 'accepted_plans', 'source_revisions', 'activity_heads', 'snapshot_heads', 'mappings',
        'authority_links', 'lineage', 'receipts', 'audit', 'outbox')))


REPLAY_DDL = r'''
CREATE FUNCTION wl_ingestion._replay_v1(p_tenant uuid,p_portfolio uuid,p_incarnation uuid,
 p_epoch bigint,p_operation uuid,p_kind text,p_request_digest text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $replay$
DECLARE st wl_pg.instance_state%ROWTYPE;saved wl_ingestion.receipts%ROWTYPE;result jsonb;
BEGIN
 -- Call only after live authentication has derived scope and locked the realm.
 -- A receipt is an outcome, never authentication or authority for a new write.
 IF p_tenant IS NULL OR p_portfolio IS NULL OR p_incarnation IS NULL OR p_operation IS NULL OR
  p_tenant='00000000-0000-0000-0000-000000000000'::uuid OR
  p_portfolio='00000000-0000-0000-0000-000000000000'::uuid OR
  p_incarnation='00000000-0000-0000-0000-000000000000'::uuid OR
  p_operation='00000000-0000-0000-0000-000000000000'::uuid OR p_epoch IS NULL OR p_epoch<0 OR
  p_kind IS NULL OR p_kind NOT IN ('CREATE','DECISIONS','CANCEL','ACCEPT') OR p_request_digest IS NULL OR
  p_request_digest COLLATE "C" !~ '^[0-9a-f]{64}$' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 IF st.id IS NULL OR NOT st.ready OR st.incarnation IS DISTINCT FROM p_incarnation OR
  st.restore_epoch IS DISTINCT FROM p_epoch THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='instance_not_ready'; END IF;
 SELECT * INTO saved FROM wl_ingestion.receipts r WHERE r.tenant_id=p_tenant AND r.portfolio_id=p_portfolio
  AND r.incarnation=p_incarnation AND r.restore_epoch=p_epoch AND r.operation_id=p_operation;
 IF saved.id IS NULL THEN RETURN NULL; END IF;
 IF saved.operation_kind IS DISTINCT FROM p_kind OR saved.request_digest IS DISTINCT FROM p_request_digest THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 IF pg_catalog.octet_length(saved.result_bytes) NOT BETWEEN 1 AND 16384 THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 result:=pg_catalog.convert_from(saved.result_bytes,'UTF8')::jsonb;
 IF saved.result_bytes<>wl_ingestion._canonical_v1(result) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 RETURN result;
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('import_invalid','import_limit','import_conflict','instance_not_ready') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN data_exception THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $replay$;
REVOKE ALL ON FUNCTION wl_ingestion._replay_v1(uuid,uuid,uuid,bigint,uuid,text,text) FROM PUBLIC;
'''


# Selected shared bounds per bucket: (user rate, instance rate) per 300s window,
# (user, instance) concurrent raw slots and storage sets/bytes. The table checks
# repeat the held limits; rate limits exist only here.
QUOTA_LIMITS = {
    'read': {'rate': (60, 600)},
    'control': {'rate': (30, 300)},
    'raw': {'rate': (10, 60), 'leases': (1, 4)},
    'storage': {'sets': (8, 64), 'bytes': (134217728, 1073741824)},
}
SET_RESERVATION_BYTES = 16777216

QUOTA_DDL = r'''
CREATE FUNCTION wl_ingestion._quota_v1(p_tenant uuid,p_portfolio uuid,p_bucket text,
 p_count bigint,p_bytes bigint) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $quota$
DECLARE n timestamptz;ub wl_ingestion.quotas%ROWTYPE;ib wl_ingestion.instance_budgets%ROWTYPE;
 v_rate bigint:=0;v_leases bigint:=0;v_sets bigint:=0;v_bytes bigint:=0;
 user_rate bigint;instance_rate bigint;
BEGIN
 -- Call only after live authentication has derived scope. A rate unit is one
 -- admitted attempt; raw +1/-1 also takes/releases one concurrent slot; storage
 -- +1/-1 reserves/releases one outstanding set with its byte reservation.
 IF p_tenant IS NULL OR p_portfolio IS NULL OR
  p_tenant='00000000-0000-0000-0000-000000000000'::uuid OR
  p_portfolio='00000000-0000-0000-0000-000000000000'::uuid OR p_bucket IS NULL OR
  p_count IS NULL OR p_bytes IS NULL THEN INVALID; END IF;
 IF p_bucket IN ('read','control') THEN
  IF p_count<>1 OR p_bytes<>0 THEN INVALID; END IF;
  v_rate:=1;
  user_rate:=CASE p_bucket WHEN 'read' THEN READ_USER ELSE CONTROL_USER END;
  instance_rate:=CASE p_bucket WHEN 'read' THEN READ_INSTANCE ELSE CONTROL_INSTANCE END;
 ELSIF p_bucket='raw' THEN
  IF p_count NOT IN (1,-1) OR p_bytes<>0 THEN INVALID; END IF;
  v_leases:=p_count; v_rate:=CASE WHEN p_count=1 THEN 1 ELSE 0 END;
  user_rate:=RAW_USER; instance_rate:=RAW_INSTANCE;
 ELSIF p_bucket='storage' THEN
  IF p_count NOT IN (-1,0,1) OR p_bytes NOT BETWEEN -SET_BYTES AND SET_BYTES OR
   (p_count=0 AND p_bytes=0) OR (p_count=1 AND p_bytes<0) OR (p_count=-1 AND p_bytes>0) THEN INVALID; END IF;
  v_sets:=p_count; v_bytes:=p_bytes;
 ELSE INVALID; END IF;
 n:=wl_identity._clock_timestamp_v1();
 IF n IS NULL OR NOT pg_catalog.isfinite(n) THEN INVALID; END IF;
 -- Declared lock order: the instance bucket row precedes the scoped user row.
 INSERT INTO wl_ingestion.instance_budgets(bucket,window_start,used_count,reserved_bytes,lease_count,
  outstanding_sets) VALUES(p_bucket,n,0,0,0,0) ON CONFLICT DO NOTHING;
 SELECT * INTO ib FROM wl_ingestion.instance_budgets b WHERE b.bucket=p_bucket FOR UPDATE;
 INSERT INTO wl_ingestion.quotas(tenant_id,portfolio_id,bucket,window_start,used_count,reserved_bytes,
  lease_count,outstanding_sets) VALUES(p_tenant,p_portfolio,p_bucket,n,0,0,0,0) ON CONFLICT DO NOTHING;
 SELECT * INTO ub FROM wl_ingestion.quotas q WHERE q.tenant_id=p_tenant AND q.portfolio_id=p_portfolio
  AND q.bucket=p_bucket FOR UPDATE;
 IF ib.bucket IS NULL OR ub.bucket IS NULL THEN INVALID; END IF;
 IF v_rate>0 THEN
  -- Only the attempt count resets; held slots, sets and bytes never do.
  IF n>=ib.window_start+interval '300 seconds' THEN
   UPDATE wl_ingestion.instance_budgets SET window_start=n,used_count=0 WHERE bucket=p_bucket
    RETURNING * INTO ib;
  END IF;
  IF n>=ub.window_start+interval '300 seconds' THEN
   UPDATE wl_ingestion.quotas SET window_start=n,used_count=0 WHERE tenant_id=p_tenant AND
    portfolio_id=p_portfolio AND bucket=p_bucket RETURNING * INTO ub;
  END IF;
  IF ub.used_count+v_rate>user_rate OR ib.used_count+v_rate>instance_rate THEN BUSY; END IF;
 END IF;
 -- A release must match an earlier reservation; nothing is released twice.
 IF ub.lease_count+v_leases<0 OR ib.lease_count+v_leases<0 OR
  ub.outstanding_sets+v_sets<0 OR ib.outstanding_sets+v_sets<0 OR
  ub.reserved_bytes+v_bytes<0 OR ib.reserved_bytes+v_bytes<0 THEN INVALID; END IF;
 IF v_leases>0 AND (ub.lease_count+v_leases>RAW_SLOTS_USER OR ib.lease_count+v_leases>RAW_SLOTS_INSTANCE) THEN
  BUSY; END IF;
 IF (v_sets>0 OR v_bytes>0) AND (ub.outstanding_sets+v_sets>SETS_USER OR ib.outstanding_sets+v_sets>SETS_INSTANCE OR
  ub.reserved_bytes+v_bytes>BYTES_USER OR ib.reserved_bytes+v_bytes>BYTES_INSTANCE) THEN LIMIT; END IF;
 UPDATE wl_ingestion.instance_budgets SET used_count=used_count+v_rate,lease_count=lease_count+v_leases,
  outstanding_sets=outstanding_sets+v_sets,reserved_bytes=reserved_bytes+v_bytes WHERE bucket=p_bucket;
 UPDATE wl_ingestion.quotas SET used_count=used_count+v_rate,lease_count=lease_count+v_leases,
  outstanding_sets=outstanding_sets+v_sets,reserved_bytes=reserved_bytes+v_bytes
  WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND bucket=p_bucket;
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('import_invalid','import_limit','import_busy') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN data_exception THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $quota$;
REVOKE ALL ON FUNCTION wl_ingestion._quota_v1(uuid,uuid,text,bigint,bigint) FROM PUBLIC;
'''
for _name, _value in (
        ('READ_USER', QUOTA_LIMITS['read']['rate'][0]), ('READ_INSTANCE', QUOTA_LIMITS['read']['rate'][1]),
        ('CONTROL_USER', QUOTA_LIMITS['control']['rate'][0]),
        ('CONTROL_INSTANCE', QUOTA_LIMITS['control']['rate'][1]),
        ('RAW_USER', QUOTA_LIMITS['raw']['rate'][0]), ('RAW_INSTANCE', QUOTA_LIMITS['raw']['rate'][1]),
        ('RAW_SLOTS_USER', QUOTA_LIMITS['raw']['leases'][0]),
        ('RAW_SLOTS_INSTANCE', QUOTA_LIMITS['raw']['leases'][1]),
        ('SETS_USER', QUOTA_LIMITS['storage']['sets'][0]), ('SETS_INSTANCE', QUOTA_LIMITS['storage']['sets'][1]),
        ('BYTES_USER', QUOTA_LIMITS['storage']['bytes'][0]),
        ('BYTES_INSTANCE', QUOTA_LIMITS['storage']['bytes'][1]), ('SET_BYTES', SET_RESERVATION_BYTES)):
    QUOTA_DDL = re.sub(r'\b' + _name + r'\b', str(_value), QUOTA_DDL)
QUOTA_DDL = (QUOTA_DDL.replace('INVALID;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';")
    .replace('BUSY;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_busy';")
    .replace('LIMIT;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit';"))


# The gateway commits admission before validating or executing the main request.
ADMIT_RATE_DDL = r'''
CREATE FUNCTION wl_ingestion.admit_rate_v1(p_digest text,p_user uuid,p_version bigint,
 p_realm jsonb,p_catalog_digest text,p_bucket text) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $admit_rate$
DECLARE guard jsonb;
BEGIN
 IF p_bucket IS NULL OR p_bucket COLLATE "C" NOT IN ('read','control') THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 PERFORM wl_ingestion._quota_v1((guard#>>'{value,tenant_id}')::uuid,
  (guard#>>'{value,portfolio_id}')::uuid,p_bucket,1,0);
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',NULL::jsonb);
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('import_busy','import_invalid') THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code',SQLERRM);
 END IF;
 RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $admit_rate$;
REVOKE ALL ON FUNCTION wl_ingestion.admit_rate_v1(text,uuid,bigint,jsonb,text,text) FROM PUBLIC;
'''


# Transient-only cleanup for one terminal set. Accepted inputs, Plans, source
# revisions, receipts and history are never touched. The caller proves the
# terminal fence and child absence; live work leases make this fail closed.
PURGE_DDL = r'''
CREATE FUNCTION wl_ingestion._purge_v1(p_tenant uuid,p_portfolio uuid,p_set uuid) RETURNS void
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $purge$
DECLARE s wl_ingestion.sets%ROWTYPE;
BEGIN
 IF p_tenant IS NULL OR p_portfolio IS NULL OR p_set IS NULL OR
  p_tenant='00000000-0000-0000-0000-000000000000'::uuid OR
  p_portfolio='00000000-0000-0000-0000-000000000000'::uuid OR
  p_set='00000000-0000-0000-0000-000000000000'::uuid THEN INVALID; END IF;
 -- Quota rows precede the set in the declared lock order.
 PERFORM 1 FROM wl_ingestion.instance_budgets b WHERE b.bucket='storage' FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.quotas q WHERE q.tenant_id=p_tenant AND q.portfolio_id=p_portfolio
  AND q.bucket='storage' FOR UPDATE;
 SELECT * INTO s FROM wl_ingestion.sets x WHERE x.tenant_id=p_tenant AND x.portfolio_id=p_portfolio
  AND x.id=p_set FOR UPDATE;
 IF s.id IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='not_found'; END IF;
 IF s.state NOT IN ('COMMITTED','REJECTED','CANCELLED','EXPIRED') THEN INVALID; END IF;
 -- Completed cleanup already released the reservation exactly once.
 IF s.cleanup_state='complete' THEN RETURN; END IF;
 IF EXISTS(SELECT 1 FROM wl_ingestion.leases l WHERE l.tenant_id=p_tenant AND l.portfolio_id=p_portfolio
  AND l.set_id=p_set AND l.work_kind<>'cleanup' AND l.state IN ('offered','active')) THEN BUSY; END IF;
 IF s.cleanup_state<>'pending' THEN
  UPDATE wl_ingestion.sets SET cleanup_state='pending' WHERE tenant_id=p_tenant AND
   portfolio_id=p_portfolio AND id=p_set;
 END IF;
 DELETE FROM wl_ingestion.previews WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND set_id=p_set;
 DELETE FROM wl_ingestion.decisions WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND set_id=p_set;
 DELETE FROM wl_ingestion.stages WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio AND set_id=p_set;
 UPDATE wl_ingestion.members SET context_bytes=NULL WHERE tenant_id=p_tenant AND portfolio_id=p_portfolio
  AND set_id=p_set AND context_bytes IS NOT NULL;
 -- Release only after the transient rows are proven absent.
 IF EXISTS(SELECT 1 FROM wl_ingestion.previews v WHERE v.tenant_id=p_tenant AND v.portfolio_id=p_portfolio
   AND v.set_id=p_set) OR
  EXISTS(SELECT 1 FROM wl_ingestion.decisions d WHERE d.tenant_id=p_tenant AND d.portfolio_id=p_portfolio
   AND d.set_id=p_set) OR
  EXISTS(SELECT 1 FROM wl_ingestion.stages g WHERE g.tenant_id=p_tenant AND g.portfolio_id=p_portfolio
   AND g.set_id=p_set) OR
  EXISTS(SELECT 1 FROM wl_ingestion.members m WHERE m.tenant_id=p_tenant AND m.portfolio_id=p_portfolio
   AND m.set_id=p_set AND m.context_bytes IS NOT NULL) THEN
  RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 PERFORM wl_ingestion._quota_v1(p_tenant,p_portfolio,'storage',-1,-s.reserved_bytes);
 UPDATE wl_ingestion.sets SET cleanup_state='complete' WHERE tenant_id=p_tenant AND
  portfolio_id=p_portfolio AND id=p_set;
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('import_invalid','import_busy','not_found') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN data_exception THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $purge$;
REVOKE ALL ON FUNCTION wl_ingestion._purge_v1(uuid,uuid,uuid) FROM PUBLIC;
'''.replace('INVALID;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';").replace(
    'BUSY;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_busy';")


def _instant_sql(expression):
    """A closed Instant for a DB timestamp, keeping its exact microseconds."""
    return ("pg_catalog.jsonb_build_object('tag','instant','token',pg_catalog.to_char((" + expression +
            ") AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS.US')||'+00:00','zone',null,'fractional_digits',6)")


_MEMBER_RESULT_SQL = ("pg_catalog.jsonb_build_object('id',m.id::text,'ordinal',m.ordinal,"
    "'connection_id',m.connection_id::text,'installation_id',m.installation_id,"
    "'format_version',m.format_version,'state',m.state,'error_code',m.error_code,'cleanup_state',SET_CLEANUP_STATE)")

# Public SetResult for one locked set; members follow their ordinal.
_SET_RESULT_SQL = ("pg_catalog.jsonb_build_object('id',x.id::text,'state',x.state,'revision',x.revision::text,"
    "'created_at'," + _instant_sql('x.created_at') + ",'expires_at'," + _instant_sql('x.expires_at') + ","
    "'members',COALESCE((SELECT pg_catalog.jsonb_agg("
    + _MEMBER_RESULT_SQL.replace('SET_CLEANUP_STATE', 'x.cleanup_state') +
    " ORDER BY m.ordinal) FROM wl_ingestion.members m WHERE m.tenant_id=x.tenant_id AND "
    "m.portfolio_id=x.portfolio_id AND m.set_id=x.id),'[]'::jsonb),"
    "'preview_id',(SELECT v.id::text FROM wl_ingestion.previews v WHERE v.tenant_id=x.tenant_id AND "
    "v.portfolio_id=x.portfolio_id AND v.set_id=x.id ORDER BY v.set_revision DESC,v.created_at DESC,v.id LIMIT 1),"
    "'receipt_id',x.receipt_id::text,'cleanup_state',x.cleanup_state)")

CANCEL_DDL = r"""
CREATE FUNCTION wl_ingestion.cancel_set_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $cancel$
DECLARE guard jsonb;st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;
 selected wl_ingestion.sets%ROWTYPE;root wl_ingestion.roots%ROWTYPE;
 tenant uuid;portfolio uuid;wanted uuid;receipt uuid;n timestamptz;
 request_digest text;code text;result jsonb;
BEGIN
 -- The route supplies the set ID; the body adds only the operation and revision.
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>
   ARRAY['expected_set_revision','operation_id','set_id']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'operation_id')<>'string' OR pg_catalog.jsonb_typeof(p_payload->'set_id')<>'string' OR
  pg_catalog.jsonb_typeof(p_payload->'expected_set_revision')<>'string' OR
  (p_payload->>'operation_id') COLLATE "C" !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR
  (p_payload->>'set_id') COLLATE "C" !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR
  p_payload->>'operation_id'='00000000-0000-0000-0000-000000000000' OR
  p_payload->>'set_id'='00000000-0000-0000-0000-000000000000' OR
  (p_payload->>'expected_set_revision') COLLATE "C" !~ '^[1-9][0-9]{0,17}$' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 wanted:=(p_payload->>'set_id')::uuid;
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_payload)),'hex');
 -- An exact earlier cancellation answers before any mutable check.
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,
   (p_payload->>'operation_id')::uuid,'CANCEL',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  IF SQLERRM='import_conflict' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict'); END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
 -- Root, set, members and leases in the declared order, the same rows ACCEPT locks.
 SELECT * INTO root FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE;
 SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=wanted FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 -- The same operation may have committed while this call waited for the set.
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,
   (p_payload->>'operation_id')::uuid,'CANCEL',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  IF SQLERRM='import_conflict' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict'); END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
 IF selected.id IS NULL OR root.tenant_id IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 n:=wl_identity._clock_timestamp_v1();
 SELECT * INTO ss FROM wl_identity.sessions WHERE token_digest=p_digest;
SESSION_RECHECK
 -- Acceptance that won first stays authoritative; cancel reverses nothing.
 IF selected.state='COMMITTED' THEN
  SELECT SET_RESULT INTO result FROM wl_ingestion.sets x WHERE x.tenant_id=tenant AND x.portfolio_id=portfolio AND x.id=wanted;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
 END IF;
 IF selected.state='EXPIRED' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_expired'); END IF;
 IF selected.state IN ('CANCELLED','REJECTED') THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 IF n>=selected.expires_at THEN
  -- Expiry wins under the set lock; it fences work and records no cancellation.
  UPDATE wl_ingestion.sets SET state='EXPIRED',cleanup_state='pending',
   prepare_session_digest=NULL,prepare_credential_version=NULL
   WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
  UPDATE wl_ingestion.members SET state='expired',fence=fence+1 WHERE tenant_id=tenant AND portfolio_id=portfolio
   AND set_id=selected.id AND state NOT IN ('rejected','cancelled','expired','committed');
  UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=tenant AND portfolio_id=portfolio
   AND set_id=selected.id AND state IN ('offered','active');
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_expired');
 END IF;
 IF selected.revision<>(p_payload->>'expected_set_revision')::bigint THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 -- A winning cancellation advances the set revision and control generation once,
 -- fences every member attempt and live lease, and leaves cleanup to the worker.
 UPDATE wl_ingestion.sets SET state='CANCELLED',revision=revision+1,cleanup_state='pending',
  prepare_session_digest=NULL,prepare_credential_version=NULL
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
 UPDATE wl_ingestion.members SET state='cancelled',fence=fence+1 WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND set_id=selected.id AND state NOT IN ('rejected','cancelled','expired','committed');
 UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND set_id=selected.id AND state IN ('offered','active');
 UPDATE wl_ingestion.roots SET control_generation=control_generation+1 WHERE tenant_id=tenant AND portfolio_id=portfolio;
 SELECT SET_RESULT INTO result FROM wl_ingestion.sets x WHERE x.tenant_id=tenant AND x.portfolio_id=portfolio AND x.id=wanted;
 receipt:=pg_catalog.gen_random_uuid();
 INSERT INTO wl_ingestion.receipts(tenant_id,portfolio_id,id,incarnation,restore_epoch,operation_id,operation_kind,
  request_digest,preview_id,accepted_plan_id,plan_digest,result_bytes,created_at) VALUES(tenant,portfolio,receipt,
  st.incarnation,st.restore_epoch,(p_payload->>'operation_id')::uuid,'CANCEL',request_digest,NULL,NULL,NULL,
  wl_ingestion._canonical_v1(result),n);
 INSERT INTO wl_ingestion.audit(tenant_id,portfolio_id,id,receipt_id,action,before_accepted_generation,
  after_accepted_generation,before_mapping_generation,after_mapping_generation,created_at)
  VALUES(tenant,portfolio,pg_catalog.gen_random_uuid(),receipt,'CANCELLED',root.accepted_generation,
   root.accepted_generation,root.mapping_generation,root.mapping_generation,n);
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
EXCEPTION WHEN SQLSTATE '22023' THEN
 -- The failed block rolls back every change; only a fixed code leaves the database.
 code:=SQLERRM;
 IF code NOT IN ('import_invalid','import_conflict','import_stale','import_expired','instance_not_ready') THEN
  code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN unique_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $cancel$;
REVOKE ALL ON FUNCTION wl_ingestion.cancel_set_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('SESSION_RECHECK', _identity.check_session()).replace('SET_RESULT', _SET_RESULT_SQL)


_UUID_RE = '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$'


def _decisions_predicate(*, closures=False):
    """Closed Decisions shape and scalars; references are checked at preparation."""
    from ..ingestion.contracts import definition
    profile = 'closures' if closures else 'r7'
    value = "(p_payload->'decisions')"
    shape = _MinimalScalarPredicate(profile=profile).compile(value, definition('Decisions', profile=profile))
    if not closures:
        return shape
    return f"""({shape} AND CASE WHEN {value}->'version'='2'::jsonb
     AND pg_catalog.jsonb_typeof({value}->'closures')='array' THEN (
      SELECT count(*)=count(DISTINCT j.value->>'account_id')
      FROM pg_catalog.jsonb_array_elements({value}->'closures') j(value))
     ELSE true END)"""


# Live transient bytes held against a set's fixed reservation.
_HELD_BYTES_SQL = ("(COALESCE((SELECT pg_catalog.sum(pg_catalog.octet_length(m.context_bytes)) FROM wl_ingestion.members m "
    "WHERE m.tenant_id=tenant AND m.portfolio_id=portfolio AND m.set_id=selected.id),0)+"
    "COALESCE((SELECT pg_catalog.sum(pg_catalog.octet_length(g.minimal_bytes)) FROM wl_ingestion.stages g "
    "WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio AND g.set_id=selected.id),0)+"
    "COALESCE((SELECT pg_catalog.sum(pg_catalog.octet_length(d.canonical_bytes)) FROM wl_ingestion.decisions d "
    "WHERE d.tenant_id=tenant AND d.portfolio_id=portfolio AND d.set_id=selected.id),0)+"
    "COALESCE((SELECT pg_catalog.sum(pg_catalog.octet_length(v.review_bytes)+COALESCE(pg_catalog.octet_length(v.plan_bytes),0)) "
    "FROM wl_ingestion.previews v WHERE v.tenant_id=tenant AND v.portfolio_id=portfolio AND v.set_id=selected.id),0))")

_DECIDE_SQL = r"""
CREATE FUNCTION wl_ingestion.decide_set_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $decide$
DECLARE guard jsonb;st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;
 selected wl_ingestion.sets%ROWTYPE;root wl_ingestion.roots%ROWTYPE;
 tenant uuid;portfolio uuid;wanted uuid;operation uuid;receipt uuid;n timestamptz;
 request_digest text;code text;result jsonb;document bytea;latest bigint;
BEGIN
 -- The route supplies the set ID; the body is one complete closed Decisions object.
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>ARRAY['decisions','set_id']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'set_id')<>'string' OR
  (p_payload->>'set_id') COLLATE "C" !~ 'UUID_RE' OR
  p_payload->>'set_id'='00000000-0000-0000-0000-000000000000' OR NOT DECISIONS_SHAPE OR
  p_payload#>>'{decisions,operation_id}'='00000000-0000-0000-0000-000000000000' OR
  (p_payload#>>'{decisions,expected_set_revision}') COLLATE "C" !~ '^[1-9][0-9]{0,17}$' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 wanted:=(p_payload->>'set_id')::uuid;operation:=(p_payload#>>'{decisions,operation_id}')::uuid;
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_payload)),'hex');
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,operation,'DECISIONS',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  IF SQLERRM='import_conflict' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict'); END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
 SELECT * INTO root FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE;
 SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=wanted FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,operation,'DECISIONS',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  IF SQLERRM='import_conflict' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict'); END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
 IF selected.id IS NULL OR root.tenant_id IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 n:=wl_identity._clock_timestamp_v1();
 SELECT * INTO ss FROM wl_identity.sessions WHERE token_digest=p_digest;
SESSION_RECHECK
 IF selected.state='EXPIRED' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_expired'); END IF;
 IF selected.state IN ('COMMITTED','CANCELLED','REJECTED') THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 IF n>=selected.expires_at THEN
  UPDATE wl_ingestion.sets SET state='EXPIRED',cleanup_state='pending',
   prepare_session_digest=NULL,prepare_credential_version=NULL
   WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
  UPDATE wl_ingestion.members SET state='expired',fence=fence+1 WHERE tenant_id=tenant AND portfolio_id=portfolio
   AND set_id=selected.id AND state NOT IN ('rejected','cancelled','expired','committed');
  UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=tenant AND portfolio_id=portfolio
   AND set_id=selected.id AND state IN ('offered','active');
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_expired');
 END IF;
 -- Decisions apply only to a reviewed set at the exact revision the owner saw.
 IF selected.state NOT IN ('NEEDS_MAPPING','CONFLICT','READY') OR
  selected.revision<>(p_payload#>>'{decisions,expected_set_revision}')::bigint THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 document:=wl_ingestion._canonical_v1(p_payload->'decisions');
 -- Retained decisions share the fixed transient reservation of the set; never overcommit.
 IF HELD_BYTES+pg_catalog.octet_length(document)>selected.reserved_bytes THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_limit'); END IF;
 SELECT pg_catalog.max(d.revision) INTO latest FROM wl_ingestion.decisions d
  WHERE d.tenant_id=tenant AND d.portfolio_id=portfolio AND d.set_id=selected.id;
 UPDATE wl_ingestion.sets SET state='RECONCILING',revision=revision+1,
  prepare_session_digest=ss.token_digest,prepare_credential_version=ss.credential_version
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
 INSERT INTO wl_ingestion.decisions(tenant_id,portfolio_id,set_id,revision,request_digest,canonical_bytes,digest,created_at,purge_at)
  VALUES(tenant,portfolio,selected.id,COALESCE(latest,0)+1,request_digest,document,
   pg_catalog.encode(pg_catalog.sha256(document),'hex'),n,selected.expires_at);
 -- Earlier preparation work is fenced; the worker prepares the new revision.
 UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND set_id=selected.id AND work_kind='prepare' AND state IN ('offered','active');
 UPDATE wl_ingestion.roots SET control_generation=control_generation+1 WHERE tenant_id=tenant AND portfolio_id=portfolio;
 SELECT SET_RESULT INTO result FROM wl_ingestion.sets x WHERE x.tenant_id=tenant AND x.portfolio_id=portfolio AND x.id=wanted;
 receipt:=pg_catalog.gen_random_uuid();
 INSERT INTO wl_ingestion.receipts(tenant_id,portfolio_id,id,incarnation,restore_epoch,operation_id,operation_kind,
  request_digest,preview_id,accepted_plan_id,plan_digest,result_bytes,created_at) VALUES(tenant,portfolio,receipt,
  st.incarnation,st.restore_epoch,operation,'DECISIONS',request_digest,NULL,NULL,NULL,wl_ingestion._canonical_v1(result),n);
 INSERT INTO wl_ingestion.audit(tenant_id,portfolio_id,id,receipt_id,action,before_accepted_generation,
  after_accepted_generation,before_mapping_generation,after_mapping_generation,created_at)
  VALUES(tenant,portfolio,pg_catalog.gen_random_uuid(),receipt,'DECIDED',root.accepted_generation,
   root.accepted_generation,root.mapping_generation,root.mapping_generation,n);
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
EXCEPTION WHEN SQLSTATE '22023' THEN
 code:=SQLERRM;
 IF code NOT IN ('import_invalid','import_limit','import_conflict','import_stale','import_expired','instance_not_ready') THEN
  code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN unique_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $decide$;
REVOKE ALL ON FUNCTION wl_ingestion.decide_set_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('SESSION_RECHECK', _identity.check_session()).replace('SET_RESULT', _SET_RESULT_SQL).replace(
    'HELD_BYTES', _HELD_BYTES_SQL).replace('UUID_RE', _UUID_RE)

DECIDE_DDL = _DECIDE_SQL.replace('DECISIONS_SHAPE', _decisions_predicate())


def decide_ddl(*, closures=False):
    if not closures:
        return DECIDE_DDL
    return _DECIDE_SQL.replace('DECISIONS_SHAPE', _decisions_predicate(closures=True))


# Owner decision (Option A): the database builds each member's exact child
# context at creation from stored source state and the operator-reviewed wrapper
# profile. The context fence is the creation fence 1; later raw attempts advance
# only the member/lease fence. job_id and the evidence reference are fresh per
# member, evidence time is the DB clock to whole seconds, and native discovery
# gets a fresh ephemeral namespace, never real tenant or portfolio IDs.
CREATE_DDL = r"""
CREATE FUNCTION wl_ingestion.create_set_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $create$
DECLARE guard jsonb;st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;
 cs wl_sources.catalog_state%ROWTYPE;ingestion_state wl_ingestion.instance_state%ROWTYPE;
 cl wl_sources.connection_lifecycle%ROWTYPE;em wl_sources.enablements%ROWTYPE;
 tenant uuid;portfolio uuid;realm text;n timestamptz;new_set uuid;receipt uuid;new_member uuid;
 request_digest text;code text;result jsonb;catalog jsonb;wrappers jsonb;profile jsonb;pick jsonb;
 context jsonb;context_raw bytea;evidence text;generation bigint;availability bigint;profiles integer;
 position integer:=0;
BEGIN
 -- Only the operation ID and up to four member selections; no financial values.
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>ARRAY['members','operation_id']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'operation_id')<>'string' OR
  (p_payload->>'operation_id') COLLATE "C" !~ 'UUID_RE' OR
  p_payload->>'operation_id'='00000000-0000-0000-0000-000000000000' OR
  pg_catalog.jsonb_typeof(p_payload->'members')<>'array' OR
  pg_catalog.jsonb_array_length(p_payload->'members') NOT BETWEEN 1 AND 4 OR EXISTS(
   SELECT 1 FROM pg_catalog.jsonb_array_elements(p_payload->'members') m(value) WHERE
    pg_catalog.jsonb_typeof(m.value)<>'object' OR
    ARRAY(SELECT pg_catalog.jsonb_object_keys(m.value) ORDER BY 1)<>
     ARRAY['connection_id','declared_bytes','format_version','installation_id']::text[] OR
    pg_catalog.jsonb_typeof(m.value->'connection_id')<>'string' OR
    (m.value->>'connection_id') COLLATE "C" !~ 'UUID_RE' OR
    m.value->>'connection_id'='00000000-0000-0000-0000-000000000000' OR
    pg_catalog.jsonb_typeof(m.value->'installation_id')<>'string' OR
    (m.value->>'installation_id') COLLATE "C" !~ '^[0-9a-f]{64}$' OR
    pg_catalog.jsonb_typeof(m.value->'format_version')<>'string' OR
    pg_catalog.length(m.value->>'format_version') NOT BETWEEN 1 AND 128 OR
    pg_catalog.translate(m.value->>'format_version',CONTROLS,'')<>m.value->>'format_version' OR
    (m.value->'declared_bytes'<>'null'::jsonb AND (pg_catalog.jsonb_typeof(m.value->'declared_bytes')<>'number' OR
     (m.value->>'declared_bytes') COLLATE "C" !~ '^[1-9][0-9]{0,7}$' OR
     (m.value->>'declared_bytes')::bigint>10485760))) THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 realm:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(guard#>'{value,realm}')),'hex');
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_payload)),'hex');
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,
   (p_payload->>'operation_id')::uuid,'CREATE',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  IF SQLERRM='import_conflict' THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict'); END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RETURN pg_catalog.jsonb_build_object('ok',true,'value',result); END IF;
 -- Source lifecycle rows in the declared order; the selection is pinned under them.
 PERFORM 1 FROM wl_sources.lifecycle_roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR SHARE;
 PERFORM 1 FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY plugin_id,capability FOR SHARE;
 PERFORM 1 FROM wl_pg.connections WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id,version FOR SHARE;
 PERFORM 1 FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id FOR SHARE;
 -- Reserve the worst-case set capacity once; instance and user storage rows come next.
 PERFORM wl_ingestion._quota_v1(tenant,portfolio,'storage',1,SET_BYTES);
 INSERT INTO wl_ingestion.roots(tenant_id,portfolio_id,accepted_generation,mapping_generation,control_generation)
  VALUES(tenant,portfolio,0,0,0) ON CONFLICT DO NOTHING;
 PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE;
 -- The same operation may have committed while this call waited.
 BEGIN
  result:=wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,st.restore_epoch,
   (p_payload->>'operation_id')::uuid,'CREATE',request_digest);
 EXCEPTION WHEN SQLSTATE '22023' THEN
  IF SQLERRM='import_conflict' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_operation_conflict'; END IF;
  RAISE;
 END;
 IF result IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='replay_after_wait'; END IF;
 n:=wl_identity._clock_timestamp_v1();
 SELECT * INTO ss FROM wl_identity.sessions WHERE token_digest=p_digest;
SESSION_RECHECK
 SELECT * INTO cs FROM wl_sources.catalog_state WHERE id=1;
 SELECT * INTO ingestion_state FROM wl_ingestion.instance_state WHERE id=1;
 catalog:=pg_catalog.convert_from(cs.bundle_bytes,'UTF8')::jsonb;
 wrappers:=pg_catalog.convert_from(ingestion_state.wrapper_catalog_bytes,'UTF8')::jsonb;
 IF pg_catalog.jsonb_typeof(wrappers)<>'array' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='source_unavailable'; END IF;
 evidence:=pg_catalog.to_char(n AT TIME ZONE 'UTC','YYYY-MM-DD"T"HH24:MI:SS')||'+00:00';
 new_set:=pg_catalog.gen_random_uuid();
 INSERT INTO wl_ingestion.sets(tenant_id,portfolio_id,id,actor_user_id,creation_operation_id,request_digest,incarnation,
  restore_epoch,realm_digest,state,revision,created_at,expires_at,member_count,reserved_bytes,receipt_id,cleanup_state)
  VALUES(tenant,portfolio,new_set,tenant,(p_payload->>'operation_id')::uuid,request_digest,st.incarnation,st.restore_epoch,
   realm,'RECEIVING',1,n,n+interval '86400 seconds',pg_catalog.jsonb_array_length(p_payload->'members'),SET_BYTES,NULL,'not_needed');
 FOR pick IN SELECT value FROM pg_catalog.jsonb_array_elements(p_payload->'members') LOOP
  SELECT * INTO cl FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio
   AND id=(pick->>'connection_id')::uuid;
  em:=NULL;
  IF cl.id IS NOT NULL THEN
   SELECT * INTO em FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio
    AND plugin_id=cl.plugin_id AND capability=cl.capability;
  END IF;
  SELECT c.generation INTO generation FROM wl_pg.connections c WHERE c.tenant_id=tenant AND c.portfolio_id=portfolio
   AND c.id=cl.id AND c.version=cl.connection_version;
  SELECT (a.value->>'availability_generation')::bigint INTO availability FROM pg_catalog.jsonb_array_elements(
   CASE WHEN pg_catalog.jsonb_typeof(catalog->'availability')='array' THEN catalog->'availability' ELSE '[]'::jsonb END) a(value)
   WHERE a.value->>'installation_id'=pick->>'installation_id' AND a.value->>'status'='ACTIVE' AND
    (a.value->>'availability_generation') COLLATE "C" ~ '^[0-9]{1,18}$' LIMIT 1;
  -- Exactly one reviewed profile must accept this installation and format.
  SELECT pg_catalog.count(*),(pg_catalog.array_agg(w.value))[1] INTO profiles,profile
   FROM pg_catalog.jsonb_array_elements(wrappers) w(value) WHERE pg_catalog.jsonb_typeof(w.value)='object' AND
    w.value->>'installation_id'=pick->>'installation_id' AND
    pg_catalog.jsonb_typeof(w.value->'format_versions')='array' AND w.value->'format_versions' ? (pick->>'format_version') AND
    w.value->>'projection' IN ('parser2-minimal-v1','domain1-minimal-v1') AND
    (w.value->>'profile_digest') COLLATE "C" ~ '^[0-9a-f]{64}$' AND (w.value->>'image_digest') COLLATE "C" ~ '^[0-9a-f]{64}$';
  IF cl.id IS NULL OR NOT cl.enabled OR cl.capability<>'FILE_IMPORT' OR cl.installation_id<>pick->>'installation_id' OR
   em.plugin_id IS NULL OR NOT em.enabled OR em.installation_id<>pick->>'installation_id' OR generation IS NULL OR
   availability IS NULL OR profiles<>1 THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='source_unavailable'; END IF;
  new_member:=pg_catalog.gen_random_uuid();
  context:=pg_catalog.jsonb_build_object('version',1,'job_id',pg_catalog.gen_random_uuid()::text,'member_id',new_member::text,
   'fence','1','installation_id',pick->>'installation_id','wrapper_profile_digest',profile->>'profile_digest',
   'format_version',pick->>'format_version','image_digest',profile->>'image_digest');
  IF profile->>'projection'='parser2-minimal-v1' THEN
   context:=context||pg_catalog.jsonb_build_object('payload_kind','parser_v2','parser_context',
    pg_catalog.jsonb_build_object('evidence_at',evidence,'source_reference',pg_catalog.gen_random_uuid()::text,
     'account_alias',cl.parser_source_alias,'source_timezone',NULL,'format_selection',pick->>'format_version',
     'revisions','[]'::jsonb,'scope_revisions','[]'::jsonb));
  ELSE
   context:=context||pg_catalog.jsonb_build_object('payload_kind','native_discovery_v1','provider_id',cl.provider_id,
    'evidence_reference',pg_catalog.gen_random_uuid()::text,
    'evidence_at',pg_catalog.jsonb_build_object('tag','instant','token',evidence,'zone',NULL,'fractional_digits',0),
    'namespace',pg_catalog.jsonb_build_object('tenant_id',pg_catalog.gen_random_uuid()::text,
     'portfolio_id',pg_catalog.gen_random_uuid()::text,'connection_id',pg_catalog.gen_random_uuid()::text));
  END IF;
  context_raw:=wl_ingestion._canonical_v1(context);
  INSERT INTO wl_ingestion.members(tenant_id,portfolio_id,set_id,id,ordinal,connection_id,connection_version,installation_id,
   format_version,context_digest,context_bytes,raw_digest,raw_bytes,state,error_code,stage_digest,fence,connection_generation,
   enablement_generation,availability_generation,wrapper_profile_digest,raw_deadline)
   VALUES(tenant,portfolio,new_set,new_member,position,cl.id,cl.connection_version,cl.installation_id,pick->>'format_version',
    pg_catalog.encode(pg_catalog.sha256(context_raw),'hex'),context_raw,NULL,NULL,'waiting',NULL,NULL,1,generation,
    em.generation,availability,profile->>'profile_digest',NULL);
  position:=position+1;
 END LOOP;
 SELECT SET_RESULT INTO result FROM wl_ingestion.sets x WHERE x.tenant_id=tenant AND x.portfolio_id=portfolio AND x.id=new_set;
 receipt:=pg_catalog.gen_random_uuid();
 INSERT INTO wl_ingestion.receipts(tenant_id,portfolio_id,id,incarnation,restore_epoch,operation_id,operation_kind,
  request_digest,preview_id,accepted_plan_id,plan_digest,result_bytes,created_at) VALUES(tenant,portfolio,receipt,
  st.incarnation,st.restore_epoch,(p_payload->>'operation_id')::uuid,'CREATE',request_digest,NULL,NULL,NULL,
  wl_ingestion._canonical_v1(result),n);
 INSERT INTO wl_ingestion.audit(tenant_id,portfolio_id,id,receipt_id,action,before_accepted_generation,
  after_accepted_generation,before_mapping_generation,after_mapping_generation,created_at)
  SELECT tenant,portfolio,pg_catalog.gen_random_uuid(),receipt,'CREATED',r.accepted_generation,r.accepted_generation,
   r.mapping_generation,r.mapping_generation,n FROM wl_ingestion.roots r WHERE r.tenant_id=tenant AND r.portfolio_id=portfolio;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
EXCEPTION WHEN SQLSTATE '22023' THEN
 -- Every reservation and row above rolls back with this block.
 code:=SQLERRM;
 IF code='replay_after_wait' THEN
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',wl_ingestion._replay_v1(tenant,portfolio,st.incarnation,
   st.restore_epoch,(p_payload->>'operation_id')::uuid,'CREATE',request_digest));
 END IF;
 IF code NOT IN ('import_invalid','import_limit','import_busy','import_operation_conflict','source_unavailable',
  'session_changed','instance_not_ready') THEN code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN unique_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_operation_conflict');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $create$;
REVOKE ALL ON FUNCTION wl_ingestion.create_set_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('SESSION_RECHECK', _identity.check_session().replace(
    "RETURN pg_catalog.jsonb_build_object('ok',false,'code','", "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='")
    .replace("');", "';")).replace('SET_RESULT', _SET_RESULT_SQL).replace(
    'UUID_RE', _UUID_RE).replace('SET_BYTES', str(SET_RESERVATION_BYTES)).replace(
    'CONTROLS', '||'.join('pg_catalog.chr(' + str(c) + ')' for c in range(1, 32)))

# Live recheck of one member's pins captured at creation (raising, so a failed
# reserve or bind keeps no slot). Same rules as acceptance.
_MEMBER_PIN_SQL = r"""
 SELECT * INTO cl FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=mem.connection_id;
 em:=NULL;
 IF cl.id IS NOT NULL THEN
  SELECT * INTO em FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio
   AND plugin_id=cl.plugin_id AND capability=cl.capability;
 END IF;
 SELECT * INTO cs FROM wl_sources.catalog_state WHERE id=1;
 SELECT * INTO ingestion_state FROM wl_ingestion.instance_state WHERE id=1;
 catalog:=pg_catalog.convert_from(cs.bundle_bytes,'UTF8')::jsonb;
 wrappers:=pg_catalog.convert_from(ingestion_state.wrapper_catalog_bytes,'UTF8')::jsonb;
 IF cl.id IS NULL OR NOT cl.enabled OR em.plugin_id IS NULL OR NOT em.enabled OR NOT EXISTS(
   SELECT 1 FROM pg_catalog.jsonb_array_elements(CASE WHEN pg_catalog.jsonb_typeof(catalog->'availability')='array'
    THEN catalog->'availability' ELSE '[]'::jsonb END) a(value)
   WHERE a.value->>'installation_id'=mem.installation_id AND a.value->>'status'='ACTIVE') OR
  NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(CASE WHEN pg_catalog.jsonb_typeof(wrappers)='array'
    THEN wrappers ELSE '[]'::jsonb END) w(value) WHERE pg_catalog.jsonb_typeof(w.value)='object' AND
   w.value->>'profile_digest'=mem.wrapper_profile_digest AND w.value->>'installation_id'=mem.installation_id) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='source_unavailable'; END IF;
 SELECT c.generation INTO generation FROM wl_pg.connections c WHERE c.tenant_id=tenant AND c.portfolio_id=portfolio
  AND c.id=mem.connection_id AND c.version=mem.connection_version;
 IF cl.connection_version<>mem.connection_version OR cl.installation_id<>mem.installation_id OR
  em.installation_id<>mem.installation_id OR em.generation<>mem.enablement_generation OR
  generation IS DISTINCT FROM mem.connection_generation OR NOT EXISTS(
   SELECT 1 FROM pg_catalog.jsonb_array_elements(catalog->'availability') a(value)
   WHERE a.value->>'installation_id'=mem.installation_id AND a.value->>'status'='ACTIVE' AND
    a.value->>'availability_generation'=mem.availability_generation::text) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
"""

# reserve opens one raw attempt; bind fixes its exact bytes once. Neither ever
# receives raw content: only a hash, a length and the API's handoff-token digest.
# bind also returns the stored context bytes (unpadded base64) for the trusted API's worker frame.
RESERVE_DDL = r"""
CREATE FUNCTION wl_ingestion.reserve_member_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $reserve$
DECLARE guard jsonb;st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;
 cs wl_sources.catalog_state%ROWTYPE;ingestion_state wl_ingestion.instance_state%ROWTYPE;
 cl wl_sources.connection_lifecycle%ROWTYPE;em wl_sources.enablements%ROWTYPE;
 selected wl_ingestion.sets%ROWTYPE;mem wl_ingestion.members%ROWTYPE;offer wl_ingestion.leases%ROWTYPE;
 tenant uuid;portfolio uuid;n timestamptz;worker uuid;workers_enabled integer;next_fence bigint;
 attempts bigint;lease uuid;code text;catalog jsonb;wrappers jsonb;generation bigint;deadline timestamptz;
 offer_until timestamptz;bind boolean;
BEGIN
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR pg_catalog.jsonb_typeof(p_payload->'action')<>'string' OR
  p_payload->>'action' NOT IN ('reserve','bind') THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid'); END IF;
 bind:=p_payload->>'action'='bind';
 IF ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>(CASE WHEN bind THEN
   ARRAY['action','fence','handoff_token_digest','member_id','raw_bytes','raw_sha256','set_id']::text[] ELSE
   ARRAY['action','expected_set_revision','member_id','set_id']::text[] END) OR
  pg_catalog.jsonb_typeof(p_payload->'set_id')<>'string' OR (p_payload->>'set_id') COLLATE "C" !~ 'UUID_RE' OR
  pg_catalog.jsonb_typeof(p_payload->'member_id')<>'string' OR (p_payload->>'member_id') COLLATE "C" !~ 'UUID_RE' OR
  p_payload->>'set_id'='00000000-0000-0000-0000-000000000000' OR
  p_payload->>'member_id'='00000000-0000-0000-0000-000000000000' OR
  (NOT bind AND (pg_catalog.jsonb_typeof(p_payload->'expected_set_revision')<>'string' OR
   (p_payload->>'expected_set_revision') COLLATE "C" !~ '^[1-9][0-9]{0,17}$')) OR
  (bind AND (pg_catalog.jsonb_typeof(p_payload->'fence')<>'string' OR (p_payload->>'fence') COLLATE "C" !~ '^[1-9][0-9]{0,17}$' OR
   pg_catalog.jsonb_typeof(p_payload->'raw_sha256')<>'string' OR (p_payload->>'raw_sha256') COLLATE "C" !~ '^[0-9a-f]{64}$' OR
   pg_catalog.jsonb_typeof(p_payload->'handoff_token_digest')<>'string' OR
   (p_payload->>'handoff_token_digest') COLLATE "C" !~ '^[0-9a-f]{64}$' OR
   pg_catalog.jsonb_typeof(p_payload->'raw_bytes')<>'number' OR (p_payload->>'raw_bytes') COLLATE "C" !~ '^[1-9][0-9]{0,7}$' OR
   (p_payload->>'raw_bytes')::bigint>10485760)) THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 PERFORM 1 FROM wl_sources.lifecycle_roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR SHARE;
 PERFORM 1 FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY plugin_id,capability FOR SHARE;
 PERFORM 1 FROM wl_pg.connections WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id,version FOR SHARE;
 PERFORM 1 FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id FOR SHARE;
 -- A new attempt counts against the raw rate and takes one shared concurrent slot.
 IF NOT bind THEN PERFORM wl_ingestion._quota_v1(tenant,portfolio,'raw',1,0); END IF;
 PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE;
 SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND id=(p_payload->>'set_id')::uuid FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 n:=wl_identity._clock_timestamp_v1();
 SELECT * INTO ss FROM wl_identity.sessions WHERE token_digest=p_digest;
SESSION_RECHECK
 IF selected.id IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='not_found'; END IF;
 SELECT * INTO mem FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id
  AND id=(p_payload->>'member_id')::uuid;
 IF mem.id IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='not_found'; END IF;
 IF selected.state='EXPIRED' OR (selected.state NOT IN ('COMMITTED','REJECTED','CANCELLED') AND n>=selected.expires_at) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_expired'; END IF;
 IF selected.state<>'RECEIVING' OR (NOT bind AND selected.revision<>(p_payload->>'expected_set_revision')::bigint) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
MEMBER_PINS
 IF NOT bind THEN
  -- One live attempt per member; a re-upload starts a new fence with empty raw fields.
  IF mem.state NOT IN ('waiting','reupload_required') THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  SELECT pg_catalog.count(*),(pg_catalog.array_agg(w.id))[1] INTO workers_enabled,worker FROM wl_ingestion.workers w WHERE w.enabled;
  IF workers_enabled<>1 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_runner_unavailable'; END IF;
  next_fence:=mem.fence+CASE WHEN mem.state='reupload_required' THEN 1 ELSE 0 END;
  deadline:=n+interval '120 seconds';
  UPDATE wl_ingestion.members SET state='receiving',fence=next_fence,raw_deadline=deadline,
   error_code=CASE WHEN next_fence<>fence THEN NULL ELSE error_code END,
   raw_digest=CASE WHEN next_fence<>fence THEN NULL ELSE raw_digest END,
   raw_bytes=CASE WHEN next_fence<>fence THEN NULL ELSE raw_bytes END
   WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id AND id=mem.id;
  SELECT pg_catalog.count(*) INTO attempts FROM wl_ingestion.leases l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio
   AND l.set_id=selected.id AND l.member_id=mem.id AND l.work_kind='normalize';
  lease:=pg_catalog.gen_random_uuid();
  -- Unbound offer: no worker can claim it until bind adds the token digest.
  INSERT INTO wl_ingestion.leases(tenant_id,portfolio_id,id,set_id,member_id,work_kind,attempt,fence,worker_id,token_digest,
   session_digest,credential_version,incarnation,restore_epoch,created_at,expires_at,state,claim_request_id,
   claim_request_digest,last_request_id,last_request_digest,last_result_bytes,raw_slot,cleanup_proof_bytes)
   VALUES(tenant,portfolio,lease,selected.id,mem.id,'normalize',attempts+1,next_fence,worker,NULL,p_digest,
    ss.credential_version,st.incarnation,st.restore_epoch,n,n+interval '30 seconds','offered',NULL,NULL,NULL,NULL,NULL,
    'held',NULL);
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('action','reserve',
   'set_id',selected.id::text,'member_id',mem.id::text,'lease_id',lease::text,'fence',next_fence::text,
   'raw_deadline',INSTANT_DEADLINE,'offer_expires_at',INSTANT_OFFER));
 END IF;
 -- bind: the exact attempt reserved by this same session, before its deadline.
 IF mem.state<>'receiving' OR mem.fence::text<>p_payload->>'fence' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 IF mem.raw_deadline IS NULL OR n>=mem.raw_deadline THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_reupload_required'; END IF;
 IF mem.raw_digest IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 SELECT * INTO offer FROM wl_ingestion.leases l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.set_id=selected.id
  AND l.member_id=mem.id AND l.work_kind='normalize' AND l.fence=mem.fence AND l.state='offered' AND l.token_digest IS NULL;
 IF offer.id IS NULL OR offer.session_digest<>p_digest OR n>=offer.expires_at OR
  NOT EXISTS(SELECT 1 FROM wl_ingestion.workers w WHERE w.id=offer.worker_id AND w.enabled) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_reupload_required'; END IF;
 offer_until:=LEAST(n+interval '60 seconds',mem.raw_deadline);
 UPDATE wl_ingestion.members SET raw_digest=p_payload->>'raw_sha256',raw_bytes=(p_payload->>'raw_bytes')::bigint
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id AND id=mem.id;
 UPDATE wl_ingestion.leases SET token_digest=p_payload->>'handoff_token_digest',expires_at=offer_until
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=offer.id;
 -- Handoff metadata for the trusted API only; it adds its own plaintext token.
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('version',1,
  'job_id',pg_catalog.convert_from(mem.context_bytes,'UTF8')::jsonb->>'job_id','set_id',selected.id::text,
  'member_id',mem.id::text,'fence',mem.fence::text,'raw_sha256',p_payload->>'raw_sha256',
  'raw_bytes',(p_payload->>'raw_bytes')::bigint,'context_sha256',mem.context_digest,
  'context_bytes',pg_catalog.octet_length(mem.context_bytes),
  'context_unpadded_base64',pg_catalog.translate(pg_catalog.encode(mem.context_bytes,'base64'),pg_catalog.chr(10)||'=',''),'realm_digest',selected.realm_digest,
  'expires_at',INSTANT_UNTIL,'raw_deadline',INSTANT_RAW));
EXCEPTION WHEN SQLSTATE '22023' THEN
 -- Every reservation and change above rolls back with this block.
 code:=SQLERRM;
 IF code NOT IN ('import_invalid','import_busy','import_conflict','import_stale','import_expired','import_reupload_required',
  'import_runner_unavailable','source_unavailable','not_found','session_changed','instance_not_ready') THEN
  code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $reserve$;
REVOKE ALL ON FUNCTION wl_ingestion.reserve_member_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('MEMBER_PINS', _MEMBER_PIN_SQL).replace('SESSION_RECHECK', _identity.check_session().replace(
    "RETURN pg_catalog.jsonb_build_object('ok',false,'code','", "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='")
    .replace("');", "';")).replace('UUID_RE', _UUID_RE).replace('INSTANT_DEADLINE', _instant_sql('deadline')).replace(
    'INSTANT_OFFER', _instant_sql("n+interval '30 seconds'")).replace('INSTANT_UNTIL', _instant_sql('offer_until')).replace(
    'INSTANT_RAW', _instant_sql('mem.raw_deadline'))


# A whole-second Instant; lease deadlines are truncated to seconds when set.
def _second_sql(expression):
    return ("pg_catalog.jsonb_build_object('tag','instant','token',pg_catalog.to_char((" + expression +
            ") AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS')||'+00:00','zone',null,'fractional_digits',0)")


# The set's pins as a Plan's pinned_sources entries, in member-ID order (the
# order acceptance uses). The claim fingerprint and context page use the
# same pins so the worker can verify the context before constructing a Plan.
_PINNED_SOURCES_SQL = ("COALESCE((SELECT "
    "pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object('member_id',p.id::text,'connection_id',p.connection_id::text,"
    "'connection_version',p.connection_version,'connection_generation',p.connection_generation::text,"
    "'enablement_generation',p.enablement_generation::text,'availability_generation',p.availability_generation::text,"
    "'installation_id',p.installation_id,'wrapper_profile_digest',p.wrapper_profile_digest,'format_version',"
    "p.format_version,'context_digest',p.context_digest) ORDER BY p.id::text COLLATE \"C\") FROM wl_ingestion.members p "
    "WHERE p.tenant_id=tenant AND p.portfolio_id=portfolio AND p.set_id=selected.id),'[]'::jsonb)")
_FINGERPRINT_SQL = ("pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1("
    + _PINNED_SOURCES_SQL + ")),'hex')")


def _raising(fragment):
    return fragment.replace("RETURN pg_catalog.jsonb_build_object('ok',false,'code','",
                            "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='").replace("');", "';")


# r7: normalization keeps the originating user's live authority. The session
# that reserved the attempt, its user and credential version must still hold.
_ORIGIN_SQL = (r"""
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 SELECT * INTO ss FROM wl_identity.sessions WHERE token_digest=held.session_digest;
 SELECT * INTO u FROM wl_identity.users WHERE id=ss.user_id;
""" + _raising(_identity.check_user(code='session_changed') + _identity.check_session()) + r"""
 IF ss.user_id<>selected.actor_user_id OR ss.credential_version<>held.credential_version OR
  u.credential_version<>ss.credential_version THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='session_changed'; END IF;
""")


def _finish_codes():
    """Member error codes a worker may record: exactly the public MemberResult enum."""
    from ..ingestion.contracts import definition
    return definition('MemberResult', 'wire')['properties']['error_code']['anyOf'][0]['enum']


def _proofs_shape_sql(maximum, *, same_job):
    """Closed CleanupProof array shape for p_request->'cleanup_proofs'.

    Finish proofs describe the finishing attempt itself, so they must repeat its
    job and fence. Cleanup proofs name other (normalize) attempts; each function
    matches them to its own rows after this shape check.
    """
    job = ("\n   q.value->'job_id' IS DISTINCT FROM p_request->'job_id' OR q.value->'fence' IS DISTINCT FROM p_request->'fence' OR"
           if same_job else
           "\n   pg_catalog.jsonb_typeof(q.value->'job_id')<>'string' OR (q.value->>'job_id') COLLATE \"C\" !~ 'UUID_RE' OR"
           "\n   pg_catalog.jsonb_typeof(q.value->'fence')<>'string' OR (q.value->>'fence') COLLATE \"C\" !~ '^[1-9][0-9]{0,17}$' OR")
    return (r"""
  pg_catalog.jsonb_typeof(p_request->'cleanup_proofs')<>'array' OR pg_catalog.jsonb_array_length(p_request->'cleanup_proofs')>MAXIMUM OR
  EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(p_request->'cleanup_proofs') q(value) WHERE
   pg_catalog.jsonb_typeof(q.value)<>'object' OR ARRAY(SELECT pg_catalog.jsonb_object_keys(q.value) ORDER BY 1)<>
    ARRAY['checked_at','fence','job_id','launcher_instance_id','proof_digest','state']::text[] OR""".replace(
        'MAXIMUM', str(maximum)) + job + r"""
   pg_catalog.jsonb_typeof(q.value->'state')<>'string' OR q.value->>'state' NOT IN ('absent','not_created','pending','failed') OR
   pg_catalog.jsonb_typeof(q.value->'launcher_instance_id')<>'string' OR
   (q.value->>'launcher_instance_id') COLLATE "C" !~ 'UUID_RE' OR
   pg_catalog.jsonb_typeof(q.value->'proof_digest')<>'string' OR (q.value->>'proof_digest') COLLATE "C" !~ '^[0-9a-f]{64}$' OR
   pg_catalog.jsonb_typeof(q.value->'checked_at')<>'object' OR
   ARRAY(SELECT pg_catalog.jsonb_object_keys(q.value->'checked_at') ORDER BY 1)<>
    ARRAY['fractional_digits','tag','token','zone']::text[] OR q.value#>'{checked_at,tag}' IS DISTINCT FROM '"instant"'::jsonb OR
   pg_catalog.jsonb_typeof(q.value#>'{checked_at,token}')<>'string' OR q.value#>'{checked_at,zone}'<>'null'::jsonb OR
   pg_catalog.jsonb_typeof(q.value#>'{checked_at,fractional_digits}')<>'number' OR
   (q.value#>>'{checked_at,fractional_digits}') COLLATE "C" !~ '^[0-9]$' OR
   (q.value#>>'{checked_at,token}') COLLATE "C" !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}(\.[0-9]{1,9})?\+00:00$' OR
   (q.value#>>'{checked_at,fractional_digits}')::integer<>COALESCE(pg_catalog.length(pg_catalog.substring(
    q.value#>>'{checked_at,token}','\.([0-9]+)\+')),0))""")


def _lease_ddl(name, mode, *, scale=False):
    """Render a normalize-lease worker function: claim, renew, admit or finish.

    All start with the worker guard, take scope only from the set row, lock in
    the same order as reserve and recheck the member's creation-time pins. Prepare
    and cleanup leases are refused until their claim functions exist.
    """
    claim, admit, finish = mode == 'claim', mode == 'admit', mode == 'finish'
    extra = {'claim': ['context_digest', 'raw_digest'], 'renew': [],
             'admit': ['discovery_digest', 'payload_bytes', 'raw_digest', 'stage_digest'],
             'finish': ['cleanup_proofs', 'error_code', 'outcome']}[mode]
    keys = ['credential_epoch', 'fence', 'job_id', 'member_id', 'realm_digest', 'request_id', 'set_id', 'version',
            'work_kind'] + extra
    hashes = [k for k in extra if k in ('context_digest', 'raw_digest', 'discovery_digest', 'stage_digest')]
    shape = ''.join(
        " OR pg_catalog.jsonb_typeof(p_request->'" + k + "')<>'string' OR (p_request->>'" + k + "') COLLATE \"C\" !~ 'UUID_RE'"
        " OR p_request->>'" + k + "'='00000000-0000-0000-0000-000000000000'" for k in ('job_id', 'set_id', 'member_id', 'request_id'))
    shape += ''.join(" OR pg_catalog.jsonb_typeof(p_request->'" + k + "')<>'string' OR (p_request->>'" + k +
                     "') COLLATE \"C\" !~ '^[0-9a-f]{64}$'" for k in hashes)
    if admit:
        shape += (" OR pg_catalog.jsonb_typeof(p_request->'payload_bytes')<>'number' OR (p_request->>'payload_bytes')"
                  " COLLATE \"C\" !~ '^[1-9][0-9]{0,6}$' OR (p_request->>'payload_bytes')::bigint>4194304")
    if finish:
        codes = ','.join("'" + c + "'" for c in _finish_codes())
        shape += (r"""
  OR pg_catalog.jsonb_typeof(p_request->'outcome')<>'string' OR
  p_request->>'outcome' NOT IN ('stage_admitted','reupload_required','rejected') OR
  (p_request->>'outcome'='stage_admitted' AND p_request->'error_code'<>'null'::jsonb) OR
  (p_request->>'outcome'<>'stage_admitted' AND (pg_catalog.jsonb_typeof(p_request->'error_code')<>'string' OR
   p_request->>'error_code' NOT IN (CODES))) OR
  """ + _proofs_shape_sql(3, same_job=True).lstrip()).replace('CODES', codes)
        step = r"""
 IF held.state<>'active' OR mem.state<>'normalizing' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 IF p_request->>'outcome'='stage_admitted' THEN
  -- Admission needs the user's authority and source pins still valid and exactly
  -- this attempt's stage; a re-upload or rejection needs neither.
ORIGIN
MEMBER_PINS
  SELECT pg_catalog.count(*),(pg_catalog.array_agg(g.digest))[1] INTO staged_count,staged FROM wl_ingestion.stages g
   WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio AND g.set_id=selected.id AND g.member_id=mem.id AND
    g.created_at>=held.created_at;
  IF staged_count<>1 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  ack:=FINISH_ACK_ADMITTED;
 ELSIF p_request->>'outcome'='reupload_required' THEN ack:=FINISH_ACK_REUPLOAD;
 ELSE ack:=FINISH_ACK_REJECTED; END IF;
 -- The lease finishes first: a terminal set no longer accepts lease changes.
 -- Its proofs are kept; a proven attempt gives its own raw slot back here, once.
 UPDATE wl_ingestion.leases SET state='finished',last_request_id=(p_request->>'request_id')::uuid,
  last_request_digest=request_digest,last_result_bytes=wl_ingestion._canonical_v1(ack),
  raw_slot=CASE WHEN cleaned THEN 'released' ELSE raw_slot END,
  cleanup_proof_bytes=CASE WHEN pg_catalog.jsonb_array_length(p_request->'cleanup_proofs')>0 THEN
   wl_ingestion._canonical_v1(p_request->'cleanup_proofs') ELSE cleanup_proof_bytes END
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=held.id AND raw_slot='held';
 IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 IF p_request->>'outcome'='stage_admitted' THEN
  UPDATE wl_ingestion.members SET state='admitted',stage_digest=staged
   WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id AND id=mem.id;
  -- The last admitted member hands the set to preparation.
  IF NOT EXISTS(SELECT 1 FROM wl_ingestion.members m WHERE m.tenant_id=tenant AND m.portfolio_id=portfolio AND
    m.set_id=selected.id AND m.state<>'admitted') THEN
   UPDATE wl_ingestion.sets SET state='NORMALIZING',
    prepare_session_digest=held.session_digest,prepare_credential_version=held.credential_version
    WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
  END IF;
 ELSIF p_request->>'outcome'='reupload_required' THEN
  UPDATE wl_ingestion.members SET state='reupload_required',error_code=p_request->>'error_code'
   WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id AND id=mem.id;
 ELSE
  -- Owner decision: one rejected file rejects the set; a new set starts over.
  UPDATE wl_ingestion.sets SET state='REJECTED',cleanup_state='pending'
   WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
  UPDATE wl_ingestion.members SET state='rejected',
   error_code=CASE WHEN id=mem.id THEN p_request->>'error_code' ELSE error_code END
   WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id;
  UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=tenant AND portfolio_id=portfolio AND
   set_id=selected.id AND state IN ('offered','active');
 END IF;
 -- Owner decision: the raw slot returns only with proven child cleanup;
 -- otherwise the lease records it as held until cleanup_set_v1 proves it.
 IF cleaned THEN PERFORM wl_ingestion._quota_v1(tenant,portfolio,'raw',-1,0); END IF;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',ack);"""
        replay = r"""
 -- A lost acknowledgement: the finished lease returns its exact stored result.
 IF held.state='finished' THEN
  IF held.last_request_id IS DISTINCT FROM (p_request->>'request_id')::uuid OR
   held.last_request_digest IS DISTINCT FROM request_digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.convert_from(held.last_result_bytes,'UTF8')::jsonb);
 END IF;"""
    elif admit:
        step = r"""
 IF held.state<>'active' OR mem.state<>'normalizing' OR mem.raw_digest IS DISTINCT FROM p_request->>'raw_digest' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 IF pg_catalog.octet_length(p_bytes)<>(p_request->>'payload_bytes')::bigint OR
  pg_catalog.encode(pg_catalog.sha256(p_bytes),'hex')<>p_request->>'stage_digest' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 -- A proven identical stage is never parsed or stored twice.
 IF EXISTS(SELECT 1 FROM wl_ingestion.stages g WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio AND
   g.set_id=selected.id AND g.member_id=mem.id AND g.digest=p_request->>'stage_digest') THEN
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',STAGE_ACK_AGAIN);
 END IF;
 -- One stage per raw attempt: any stage stored since this attempt's offer.
 IF EXISTS(SELECT 1 FROM wl_ingestion.stages g WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio AND
   g.set_id=selected.id AND g.member_id=mem.id AND g.created_at>=held.created_at) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 evidence:=wl_ingestion._validate_minimal_v1(p_bytes);
 -- The evidence must describe exactly this attempt's bytes, context and pins.
 context:=pg_catalog.convert_from(mem.context_bytes,'UTF8')::jsonb;
 IF evidence->'provenance'->>'raw_sha256' IS DISTINCT FROM mem.raw_digest OR
  evidence->'provenance'->>'discovery_sha256' IS DISTINCT FROM p_request->>'discovery_digest' OR
  evidence->'provenance'->>'installation_id' IS DISTINCT FROM mem.installation_id OR
  evidence->'provenance'->>'wrapper_profile_digest' IS DISTINCT FROM mem.wrapper_profile_digest OR
  evidence->'provenance'->>'format_selection' IS DISTINCT FROM mem.format_version OR
  evidence->'provenance'->>'image_digest' IS DISTINCT FROM context->>'image_digest' OR
  -- CASE stays parenthesised: PL/pgSQL ends an IF condition at a bare THEN.
  evidence->'provenance'->'evidence_reference' IS DISTINCT FROM (CASE context->>'payload_kind'
   WHEN 'parser_v2' THEN context#>'{parser_context,source_reference}' ELSE context->'evidence_reference' END) OR
  evidence->'provenance'->'evidence_at' IS DISTINCT FROM (CASE context->>'payload_kind'
   WHEN 'parser_v2' THEN pg_catalog.jsonb_build_object('tag','instant','token',context#>'{parser_context,evidence_at}',
    'zone',NULL,'fractional_digits',0) ELSE context->'evidence_at' END) OR
  evidence->'provenance'->'parser_api' IS DISTINCT FROM (CASE context->>'payload_kind'
   WHEN 'parser_v2' THEN '2'::jsonb ELSE 'null'::jsonb END) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 -- Retained transient bytes stay within the set's fixed reservation.
 IF HELD_BYTES+pg_catalog.octet_length(p_bytes)>selected.reserved_bytes THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
 INSERT INTO wl_ingestion.stages(tenant_id,portfolio_id,set_id,member_id,digest,codec,minimal_bytes,created_at,purge_at)
  VALUES(tenant,portfolio,selected.id,mem.id,p_request->>'stage_digest','minimal-evidence-v1',p_bytes,n,selected.expires_at);
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',STAGE_ACK_NEW);"""
    elif claim:
        step = r"""
 IF held.state='active' THEN
  -- A lost acknowledgement: only the same claim request is recognised.
  IF held.claim_request_id IS DISTINCT FROM (p_request->>'request_id')::uuid OR
   held.claim_request_digest IS DISTINCT FROM request_digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  IF mem.state<>'normalizing' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',ACK_HELD);
 END IF;
 -- The bound offer: exact raw bytes and child context from reserve/bind.
 IF mem.state<>'receiving' OR mem.raw_digest IS DISTINCT FROM p_request->>'raw_digest' OR
  mem.context_digest<>p_request->>'context_digest' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 UPDATE wl_ingestion.members SET state='normalizing'
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id AND id=mem.id;
 UPDATE wl_ingestion.leases SET state='active',claim_request_id=(p_request->>'request_id')::uuid,
  claim_request_digest=request_digest,expires_at=until WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=held.id;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',ACK_CLAIMED);"""
    else:
        step = r"""
 IF held.state<>'active' OR mem.state<>'normalizing' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 -- A lost acknowledgement: the last request gets its exact stored result.
 IF held.last_request_id=(p_request->>'request_id')::uuid THEN
  IF held.last_request_digest IS DISTINCT FROM request_digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.convert_from(held.last_result_bytes,'UTF8')::jsonb);
 END IF;
 -- Never shorten a lease; the trigger keeps it within 60 seconds of now.
 until:=GREATEST(until,held.expires_at);
 ack:=ACK_RENEWED;
 UPDATE wl_ingestion.leases SET expires_at=until,last_request_id=(p_request->>'request_id')::uuid,
  last_request_digest=request_digest,last_result_bytes=wl_ingestion._canonical_v1(ack)
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=held.id;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',ack);"""

    def ack(outcome, expiry):
        return ("pg_catalog.jsonb_build_object('version',1,'job_id',p_request->>'job_id','set_id',selected.id::text,"
                "'member_id',mem.id::text,'work_kind','normalize','fence',held.fence::text,'credential_epoch',"
                "guard#>>'{value,credential_epoch}','expires_at'," + _second_sql(expiry) + ",'outcome','" + outcome +
                "','source_fingerprint'," + _FINGERPRINT_SQL + ")")
    def finish_ack(state):
        return ("pg_catalog.jsonb_build_object('version',1,'job_id',p_request->>'job_id','fence',held.fence::text,"
                "'member_id',mem.id::text,'state','" + state + "','cleanup_complete',cleaned)")

    def stage_ack(outcome):
        return ("pg_catalog.jsonb_build_object('version',1,'job_id',p_request->>'job_id','fence',held.fence::text,"
                "'member_id',mem.id::text,'stage_digest',p_request->>'stage_digest','outcome','" + outcome + "')")
    if admit and scale:
        from ..ingestion.contracts import SUPPORTED_SET_ROWS, SUPPORTED_SET_SNAPSHOTS
        scale_check = (
            " -- Supported-size bound over this stage and the set's other stored stages.\n"
            " IF (pg_catalog.jsonb_array_length(evidence->'records')+pg_catalog.jsonb_array_length(evidence->'coverage')"
            "+pg_catalog.jsonb_array_length(evidence->'snapshots')"
             "+(CASE WHEN evidence->'membership'='null'::jsonb THEN 0 ELSE 1 END)"
            "+COALESCE((SELECT sum(pg_catalog.jsonb_array_length(pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb->'records')"
            "+pg_catalog.jsonb_array_length(pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb->'coverage')"
            "+pg_catalog.jsonb_array_length(pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb->'snapshots')"
             "+(CASE WHEN pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb->'membership'='null'::jsonb THEN 0 ELSE 1 END))"
            " FROM wl_ingestion.stages g WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio"
            " AND g.set_id=selected.id AND g.member_id<>mem.id),0)"
            f" > {SUPPORTED_SET_ROWS} OR (pg_catalog.jsonb_array_length(evidence->'snapshots')"
            "+COALESCE((SELECT sum(pg_catalog.jsonb_array_length(pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb->'snapshots'))"
            " FROM wl_ingestion.stages g WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio"
            " AND g.set_id=selected.id AND g.member_id<>mem.id),0)"
            f" > {SUPPORTED_SET_SNAPSHOTS})) THEN\n"
            "  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;\n"
        )
        step = step.replace(" -- Retained transient bytes stay within the set's fixed reservation.\n",
                            scale_check + " -- Retained transient bytes stay within the set's fixed reservation.\n", 1)
    step = (step.replace('FINISH_ACK_ADMITTED', finish_ack('admitted')).replace('FINISH_ACK_REUPLOAD',
            finish_ack('reupload_required')).replace('FINISH_ACK_REJECTED', finish_ack('rejected'))
            .replace('STAGE_ACK_AGAIN', stage_ack('already_admitted')).replace('STAGE_ACK_NEW', stage_ack('admitted'))
            .replace('HELD_BYTES', _HELD_BYTES_SQL).replace('ACK_HELD', ack('already_claimed', 'held.expires_at'))
            .replace('ACK_CLAIMED', ack('claimed', 'until')).replace('ACK_RENEWED', ack('renewed', 'until')))
    return (r"""
CREATE FUNCTION wl_ingestion.NAME(p_worker uuid,p_token text,p_request jsonb,p_bytes bytea) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $lease$
DECLARE guard jsonb;cs wl_sources.catalog_state%ROWTYPE;ingestion_state wl_ingestion.instance_state%ROWTYPE;
 cl wl_sources.connection_lifecycle%ROWTYPE;em wl_sources.enablements%ROWTYPE;
 selected wl_ingestion.sets%ROWTYPE;mem wl_ingestion.members%ROWTYPE;held wl_ingestion.leases%ROWTYPE;
 tenant uuid;portfolio uuid;scopes integer;n timestamptz;until timestamptz;code text;catalog jsonb;wrappers jsonb;
 generation bigint;request_digest text;ack jsonb;evidence jsonb;context jsonb;cleaned boolean;staged text;
 staged_count integer;st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;u wl_identity.users%ROWTYPE;
BEGIN
 -- Only stage admission carries bytes; only normalize leases exist so far.
 IF (p_bytes IS NULL)=BYTES_EXPECTED OR pg_catalog.jsonb_typeof(p_request) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_request) ORDER BY 1)<>ARRAY[KEYS]::text[] OR
  p_request->'version' IS DISTINCT FROM '1'::jsonb OR p_request->'work_kind' IS DISTINCT FROM '"normalize"'::jsonb OR
  pg_catalog.jsonb_typeof(p_request->'fence')<>'string' OR (p_request->>'fence') COLLATE "C" !~ '^[1-9][0-9]{0,17}$'SHAPE THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_worker_v1(p_worker,p_token,p_request);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_request)),'hex');
CLEANED
 -- Scope comes from the stored set, never from the worker.
 SELECT pg_catalog.count(*),(pg_catalog.array_agg(x.tenant_id))[1],(pg_catalog.array_agg(x.portfolio_id))[1]
  INTO scopes,tenant,portfolio FROM wl_ingestion.sets x WHERE x.id=(p_request->>'set_id')::uuid;
 IF scopes<>1 THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 PERFORM 1 FROM wl_sources.lifecycle_roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR SHARE;
 PERFORM 1 FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY plugin_id,capability FOR SHARE;
 PERFORM 1 FROM wl_pg.connections WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id,version FOR SHARE;
 PERFORM 1 FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id FOR SHARE;
QUOTA_LOCKS
 PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE;
 SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND id=(p_request->>'set_id')::uuid FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 n:=wl_identity._clock_timestamp_v1();
 SELECT * INTO mem FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id
  AND id=(p_request->>'member_id')::uuid;
 IF mem.id IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='not_found'; END IF;
 -- The newest normalize lease at the requested fence.
 SELECT * INTO held FROM wl_ingestion.leases l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.set_id=selected.id
  AND l.member_id=mem.id AND l.work_kind='normalize' AND l.fence=(p_request->>'fence')::bigint AND l.state IN (LIVE_STATES)
  ORDER BY l.attempt DESC LIMIT 1;
 IF held.id IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 -- Only the worker the lease names, holding the API's handoff token.
 IF held.worker_id<>p_worker OR held.token_digest IS NULL OR held.token_digest<>guard#>>'{value,token_digest}' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='authentication_required'; END IF;
REPLAY
 IF selected.state='EXPIRED' OR (selected.state NOT IN ('COMMITTED','REJECTED','CANCELLED') AND n>=selected.expires_at) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_expired'; END IF;
 IF selected.state<>'RECEIVING' OR n>=held.expires_at OR mem.fence<>held.fence OR mem.context_bytes IS NULL OR
  pg_catalog.convert_from(mem.context_bytes,'UTF8')::jsonb->>'job_id' IS DISTINCT FROM p_request->>'job_id' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
SESSION_PINS
 -- r7: the 120s raw deadline dominates every phase; leases never extend it.
 IF mem.raw_deadline IS NULL OR n>=pg_catalog.date_trunc('second',mem.raw_deadline) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_reupload_required'; END IF;
 until:=LEAST(pg_catalog.date_trunc('second',n+interval '30 seconds'),pg_catalog.date_trunc('second',selected.expires_at),
  pg_catalog.date_trunc('second',mem.raw_deadline));
 IF until<=n THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_expired'; END IF;
STEP
EXCEPTION WHEN SQLSTATE '22023' THEN
 -- Every change above rolls back with this block.
 code:=SQLERRM;
 IF code NOT IN ('import_invalid','import_conflict','import_stale','import_expired','source_unavailable','not_found',
  'authentication_required','import_limit','import_evidence_unsupported','import_reupload_required','session_changed',
  'credentials_changed','instance_not_ready') THEN code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $lease$;
REVOKE ALL ON FUNCTION wl_ingestion.NAME(uuid,text,jsonb,bytea) FROM PUBLIC;
""".replace('SESSION_PINS', '' if finish else 'ORIGIN\nMEMBER_PINS').replace('STEP', step)
            .replace('ORIGIN', _ORIGIN_SQL).replace('MEMBER_PINS', _MEMBER_PIN_SQL)
            .replace('SHAPE', shape).replace('BYTES_EXPECTED', 'true' if admit else 'false')
            .replace('REPLAY', replay if finish else '')
            .replace('LIVE_STATES', "'offered','active','finished'" if finish else "'offered','active'")
            .replace('CLEANED', " cleaned:=COALESCE(pg_catalog.jsonb_array_length(p_request->'cleanup_proofs')>0 AND NOT EXISTS("
                     "SELECT 1 FROM pg_catalog.jsonb_array_elements(p_request->'cleanup_proofs') q(value) WHERE "
                     "q.value->>'state' NOT IN ('absent','not_created')),false);" if finish else '')
            .replace('QUOTA_LOCKS', r""" -- The raw quota rows come before the ingestion root, as in reserve.
 IF cleaned THEN
  PERFORM 1 FROM wl_ingestion.instance_budgets WHERE bucket='raw' FOR UPDATE;
  PERFORM 1 FROM wl_ingestion.quotas WHERE tenant_id=tenant AND portfolio_id=portfolio AND bucket='raw' FOR UPDATE;
 END IF;""" if finish else '')
            .replace('KEYS', ','.join("'" + k + "'" for k in sorted(keys))).replace('UUID_RE', _UUID_RE)
            .replace('NAME', name))


# claim turns the bound offer into the active normalize lease; renew extends it;
# admit stores the child's validated minimal evidence for that attempt.
CLAIM_DDL = _lease_ddl('claim_member_v1', 'claim')
RENEW_DDL = _lease_ddl('renew_member_v1', 'renew')
ADMIT_DDL = _lease_ddl('admit_stage_v1', 'admit')
FINISH_DDL = _lease_ddl('finish_member_v1', 'finish')


def admit_stage_ddl(*, scale=False):
    return _lease_ddl('admit_stage_v1', 'admit', scale=scale)


# Owner decisions 2026-11-10 for cleanup leases. A cleanup lease has no user
# session: it stores this fixed marker digest and credential version 0. Its
# LeaseAck fingerprint is the set's creation request digest, and its fence is 1
# plus the number of earlier cleanup leases for that set.
CLEANUP_SESSION_DIGEST = hashlib.sha256(b'kurafolio.ingestion.cleanup-lease.v1').hexdigest()

_TERMINAL_SQL = "('COMMITTED','REJECTED','CANCELLED','EXPIRED')"


def _cleanup_backoff_sql(count, latest):
    """True while earlier cleanup leases keep a set in backoff on database clock n.

    Owner decision 2026-11-12 (IMP-007N): wait LEAST(30 s x 2^(count-1), 15 min)
    after the latest cleanup lease's created_at. Clamp the exponent to 0..5
    before shifting so no bigint count can overflow or wrap the shift.
    """
    return ("(" + count + ">0 AND n<" + latest + "+LEAST(interval '30 seconds'*(1<<(GREATEST(LEAST(" + count +
            ",6),1)-1)::integer),interval '15 minutes'))")


_WORKER_CODES_SQL = ("('import_invalid','import_conflict','import_stale','import_expired','import_busy','not_found',"
                     "'authentication_required','credentials_changed','instance_not_ready','session_changed','source_unavailable')")

_PREPARE_AUTH_STATE_LOCK = r"""
 PERFORM 1 FROM wl_identity.instance_auth_state WHERE id=1 AND bootstrap_closed FOR UPDATE;
 IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='instance_not_ready'; END IF;
"""

_PREPARE_SCOPED_AUTHORITY_LOCKS = (
    _identity.user_lock('tenant') + _identity.session_lock('origin_digest') + r"""
 PERFORM 1 FROM wl_sources.catalog_state WHERE id=1 FOR SHARE;
 PERFORM 1 FROM wl_pg.portfolios WHERE tenant_id=tenant AND portfolio_id=portfolio FOR KEY SHARE;
 IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='session_changed'; END IF;
 PERFORM 1 FROM wl_sources.lifecycle_roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR SHARE;
 PERFORM 1 FROM wl_sources.enablements WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY plugin_id,capability FOR SHARE;
 PERFORM 1 FROM wl_pg.connections WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id,version FOR SHARE;
 PERFORM 1 FROM wl_sources.connection_lifecycle WHERE tenant_id=tenant AND portfolio_id=portfolio ORDER BY id FOR SHARE;
""")

_PREPARE_ORIGIN_CHECK = (
    ' SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;\n'
    + _raising(_identity.check_user(version='origin_version', code='session_changed') + _identity.check_session())
    + r"""
 IF u.portfolio_id IS DISTINCT FROM portfolio OR ss.user_id IS DISTINCT FROM selected.actor_user_id OR
  ss.credential_version IS DISTINCT FROM origin_version THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='session_changed'; END IF;
""")

_PREPARE_CLAIM_SQL = r"""
 -- Candidate reads identify which authority to lock. They do not grant scope.
 -- A skipped candidate rolls back its subtransaction, releasing the locks it took.
 FOR candidate IN SELECT x.* FROM wl_ingestion.sets x WHERE
  (replay AND (x.tenant_id,x.portfolio_id,x.id)=(held.tenant_id,held.portfolio_id,held.set_id)) OR
  (NOT replay AND x.state IN ('NORMALIZING','RECONCILING') AND x.expires_at>n AND
   x.realm_digest=guard#>>'{value,realm_digest}' AND NOT EXISTS(
    SELECT 1 FROM wl_ingestion.leases l WHERE (l.tenant_id,l.portfolio_id,l.set_id)=(x.tenant_id,x.portfolio_id,x.id)
     AND l.work_kind='prepare' AND l.state IN ('offered','active') AND l.expires_at>n))
  ORDER BY x.created_at,x.id::text COLLATE "C" LOOP
  BEGIN
   tenant:=candidate.tenant_id;portfolio:=candidate.portfolio_id;
   origin_digest:=candidate.prepare_session_digest;origin_version:=candidate.prepare_credential_version;
   IF origin_digest IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   PREPARE_AUTHORITY_LOCKS
   SELECT * INTO root FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE SKIP LOCKED;
   IF NOT FOUND THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_busy'; END IF;
   SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio
    AND id=candidate.id FOR UPDATE;
   PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id
    ORDER BY id FOR UPDATE;
   PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id
    ORDER BY id FOR UPDATE;
   n:=wl_identity._clock_timestamp_v1();
   IF selected.id IS NULL OR selected.state NOT IN ('NORMALIZING','RECONCILING') OR n>=selected.expires_at OR
    selected.realm_digest IS DISTINCT FROM guard#>>'{value,realm_digest}' OR
    selected.incarnation::text IS DISTINCT FROM guard#>>'{value,incarnation}' OR
    selected.restore_epoch::text IS DISTINCT FROM guard#>>'{value,restore_epoch}' OR
    (selected.prepare_session_digest,selected.prepare_credential_version) IS DISTINCT FROM
     (origin_digest,origin_version) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   PREPARE_ORIGIN_CHECK
   admitted:=0;
   FOR mem IN SELECT * FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio
    AND set_id=selected.id ORDER BY id LOOP
    IF mem.state<>'admitted' OR NOT EXISTS(SELECT 1 FROM wl_ingestion.stages g
     WHERE (g.tenant_id,g.portfolio_id,g.set_id,g.member_id,g.digest)=
      (tenant,portfolio,selected.id,mem.id,mem.stage_digest)) THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
    MEMBER_PINS
    admitted:=admitted+1;
   END LOOP;
   IF admitted<>selected.member_count THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   IF replay THEN
    SELECT * INTO held FROM wl_ingestion.leases l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.id=held.id;
    IF held.id IS NULL OR held.state<>'active' OR n>=held.expires_at OR
     (held.session_digest,held.credential_version) IS DISTINCT FROM (origin_digest,origin_version) OR
     (held.prepare_set_revision,held.prepare_accepted_generation,held.prepare_mapping_generation,
      held.prepare_control_generation) IS DISTINCT FROM
      (selected.revision,root.accepted_generation,root.mapping_generation,root.control_generation) THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
    RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('version',1,
     'outcome','already_claimed','lease',PREPARE_ACK_HELD));
   END IF;
   UPDATE wl_ingestion.leases SET state='expired' WHERE tenant_id=tenant AND portfolio_id=portfolio
    AND set_id=selected.id AND work_kind='prepare' AND state IN ('offered','active') AND expires_at<=n;
   IF EXISTS(SELECT 1 FROM wl_ingestion.leases l WHERE (l.tenant_id,l.portfolio_id,l.set_id)=(tenant,portfolio,selected.id)
    AND l.work_kind='prepare' AND l.state IN ('offered','active')) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_busy'; END IF;
   SELECT COALESCE(pg_catalog.max(l.fence),0)+1 INTO next_fence FROM wl_ingestion.leases l
    WHERE (l.tenant_id,l.portfolio_id,l.set_id)=(tenant,portfolio,selected.id) AND l.work_kind='prepare';
   until:=pg_catalog.date_trunc('second',LEAST(n+interval '60 seconds',selected.expires_at,ss.expires_at,
    ss.last_activity+interval '1800 seconds'));
   IF until<=n THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_expired'; END IF;
   INSERT INTO wl_ingestion.leases(tenant_id,portfolio_id,id,set_id,member_id,work_kind,attempt,fence,worker_id,
    token_digest,session_digest,credential_version,incarnation,restore_epoch,created_at,expires_at,state,
    claim_request_id,claim_request_digest,prepare_set_revision,prepare_accepted_generation,prepare_mapping_generation,
    prepare_control_generation)
   VALUES(tenant,portfolio,pg_catalog.gen_random_uuid(),selected.id,NULL,'prepare',next_fence,next_fence,p_worker,
    guard#>>'{value,token_digest}',origin_digest,origin_version,selected.incarnation,selected.restore_epoch,n,until,'active',
    (p_request->>'claim_request_id')::uuid,request_digest,selected.revision,root.accepted_generation,
    root.mapping_generation,root.control_generation) RETURNING * INTO held;
   RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('version',1,
    'outcome','claimed','lease',PREPARE_ACK_CLAIMED));
  EXCEPTION WHEN SQLSTATE '22023' THEN
   IF replay OR SQLERRM NOT IN ('import_busy','import_stale','import_expired','session_changed',
    'credentials_changed','source_unavailable') THEN RAISE; END IF;
  END;
 END LOOP;
 IF replay THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('version',1,
  'outcome','no_work','lease',NULL));
"""

NORMALIZE_SWEEP_LIMIT = 8

_NORMALIZE_SWEEP_DECLARATIONS = ' sweep_hints wl_ingestion.leases[];sweep_hint wl_ingestion.leases%ROWTYPE;sweep_lease wl_ingestion.leases%ROWTYPE;sweep_member wl_ingestion.members%ROWTYPE;sweep_set wl_ingestion.sets%ROWTYPE;sweep_now timestamptz;sweep_release boolean;sweep_changed integer;\n'

_NORMALIZE_SWEEP_PRELUDE = r"""
 IF p_request->>'work_kind'='prepare' THEN
  PERFORM 1 FROM wl_identity.instance_auth_state WHERE id=1 FOR UPDATE;
 END IF;
 -- IMP-007R (owner answers Q23, Q24): close normalize attempts whose lease and raw deadline
 -- have both lapsed, oldest lease deadline first, at most SWEEP_LIMIT per call. The list is a
 -- hint; every condition is rechecked under the set lock.
 sweep_now:=wl_identity._clock_timestamp_v1();
 sweep_hints:=ARRAY(SELECT l FROM wl_ingestion.leases l
  JOIN wl_ingestion.members m ON m.tenant_id=l.tenant_id AND m.portfolio_id=l.portfolio_id AND m.set_id=l.set_id AND m.id=l.member_id
  JOIN wl_ingestion.sets x ON x.tenant_id=l.tenant_id AND x.portfolio_id=l.portfolio_id AND x.id=l.set_id
  WHERE l.work_kind='normalize' AND l.state IN ('offered','active') AND l.expires_at<=sweep_now
   AND m.state IN ('receiving','normalizing') AND m.fence=l.fence AND m.raw_deadline<=sweep_now
   AND x.state NOT IN TERMINAL AND sweep_now<x.expires_at
  ORDER BY l.expires_at,l.id::text COLLATE "C" LIMIT SWEEP_LIMIT);
 -- Raw quota rows precede the roots, as in reserve, finish and cleanup_set_v1.
 IF EXISTS(SELECT 1 FROM pg_catalog.unnest(sweep_hints) h WHERE h.token_digest IS NULL) THEN
  PERFORM 1 FROM wl_ingestion.instance_budgets WHERE bucket='raw' FOR UPDATE;
  PERFORM 1 FROM wl_ingestion.quotas q WHERE q.bucket='raw' AND (q.tenant_id,q.portfolio_id) IN (
   SELECT h.tenant_id,h.portfolio_id FROM pg_catalog.unnest(sweep_hints) h WHERE h.token_digest IS NULL)
   ORDER BY q.tenant_id,q.portfolio_id FOR UPDATE;
 END IF;
 FOREACH sweep_hint IN ARRAY sweep_hints LOOP
  BEGIN
   -- A root another call holds is skipped, never waited for; a later call retries.
   PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=sweep_hint.tenant_id AND portfolio_id=sweep_hint.portfolio_id
    FOR UPDATE SKIP LOCKED;
   IF FOUND THEN
    SELECT * INTO sweep_set FROM wl_ingestion.sets WHERE tenant_id=sweep_hint.tenant_id AND
     portfolio_id=sweep_hint.portfolio_id AND id=sweep_hint.set_id FOR UPDATE;
    PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=sweep_set.tenant_id AND portfolio_id=sweep_set.portfolio_id
     AND set_id=sweep_set.id ORDER BY id FOR UPDATE;
    PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=sweep_set.tenant_id AND portfolio_id=sweep_set.portfolio_id
     AND set_id=sweep_set.id ORDER BY id FOR UPDATE;
    sweep_now:=wl_identity._clock_timestamp_v1();
    SELECT * INTO sweep_lease FROM wl_ingestion.leases WHERE tenant_id=sweep_hint.tenant_id AND
     portfolio_id=sweep_hint.portfolio_id AND id=sweep_hint.id;
    SELECT * INTO sweep_member FROM wl_ingestion.members WHERE tenant_id=sweep_lease.tenant_id AND
     portfolio_id=sweep_lease.portfolio_id AND set_id=sweep_lease.set_id AND id=sweep_lease.member_id;
    -- A set at or past its expiry belongs to the expiry step, which cancels the lease.
    IF sweep_set.state NOT IN TERMINAL AND sweep_now<sweep_set.expires_at AND sweep_lease.work_kind='normalize' AND
     sweep_lease.state IN ('offered','active') AND sweep_now>=sweep_lease.expires_at AND
     sweep_member.state IN ('receiving','normalizing') AND sweep_member.fence=sweep_lease.fence AND
     sweep_now>=sweep_member.raw_deadline THEN
     -- The trigger's own release rule: never bound and 120 s past reserve. Any other
     -- swept attempt has no proof, so its slot stays held.
     sweep_release:=sweep_hint.token_digest IS NULL AND sweep_lease.token_digest IS NULL AND
      sweep_now>=sweep_lease.created_at+interval '120 seconds';
     UPDATE wl_ingestion.leases SET state='expired',
      raw_slot=CASE WHEN sweep_release THEN 'released' ELSE raw_slot END
      WHERE tenant_id=sweep_lease.tenant_id AND portfolio_id=sweep_lease.portfolio_id AND id=sweep_lease.id
       AND state IN ('offered','active') AND raw_slot='held';
     GET DIAGNOSTICS sweep_changed=ROW_COUNT;
     IF sweep_changed<>1 THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
     UPDATE wl_ingestion.members SET state='reupload_required',error_code='import_reupload_required'
      WHERE tenant_id=sweep_member.tenant_id AND portfolio_id=sweep_member.portfolio_id AND
       set_id=sweep_member.set_id AND id=sweep_member.id;
     -- This attempt's transient stage, so a re-upload of the same file can store it again.
     DELETE FROM wl_ingestion.stages WHERE tenant_id=sweep_member.tenant_id AND portfolio_id=sweep_member.portfolio_id
      AND set_id=sweep_member.set_id AND member_id=sweep_member.id AND created_at>=sweep_lease.created_at;
     IF sweep_release THEN
      PERFORM wl_ingestion._quota_v1(sweep_lease.tenant_id,sweep_lease.portfolio_id,'raw',-1,0);
     END IF;
    END IF;
   END IF;
  -- An attempt a trigger or _quota_v1 refuses (its set reached expiry between the checks,
  -- for example) is left as it was, and the loop goes on to the next one.
  EXCEPTION WHEN data_exception THEN NULL;
  END;
 END LOOP;
 BEGIN
"""

_NORMALIZE_SWEEP_REFUSALS = r""" -- IMP-007R: a refusal rolls back only this block; the sweep above stands.
 EXCEPTION WHEN SQLSTATE '22023' THEN
  code:=SQLERRM;
  IF code NOT IN CODES THEN code:='import_invalid'; END IF;
  RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
 WHEN unique_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_conflict');
 WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END;
"""

CLAIM_PLAN_DDL = r"""
CREATE FUNCTION wl_ingestion.claim_plan_v1(p_worker uuid,p_token text,p_request jsonb,p_bytes bytea) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $claim_plan$
DECLARE guard jsonb;selected wl_ingestion.sets%ROWTYPE;held wl_ingestion.leases%ROWTYPE;candidate record;
 n timestamptz;until timestamptz;request_digest text;code text;next_fence bigint;lease uuid;
 earlier bigint;latest_cleanup timestamptz;
 replay boolean;tenant uuid;portfolio uuid;origin_digest text;origin_version bigint;admitted integer;generation bigint;
 root wl_ingestion.roots%ROWTYPE;mem wl_ingestion.members%ROWTYPE;
 st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;u wl_identity.users%ROWTYPE;
 cs wl_sources.catalog_state%ROWTYPE;ingestion_state wl_ingestion.instance_state%ROWTYPE;
 cl wl_sources.connection_lifecycle%ROWTYPE;em wl_sources.enablements%ROWTYPE;catalog jsonb;wrappers jsonb;
SWEEP_DECLARATIONSBEGIN
 IF p_bytes IS NOT NULL OR pg_catalog.jsonb_typeof(p_request) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_request) ORDER BY 1)<>
   ARRAY['claim_request_id','credential_epoch','realm_digest','version','work_kind']::text[] OR
  p_request->'version' IS DISTINCT FROM '1'::jsonb OR pg_catalog.jsonb_typeof(p_request->'work_kind')<>'string' OR
  p_request->>'work_kind' NOT IN ('prepare','cleanup') OR pg_catalog.jsonb_typeof(p_request->'claim_request_id')<>'string' OR
  (p_request->>'claim_request_id') COLLATE "C" !~ 'UUID_RE' OR
  p_request->>'claim_request_id'='00000000-0000-0000-0000-000000000000' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_worker_v1(p_worker,p_token,p_request);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 -- The live-lease and selection rechecks rely on READ COMMITTED snapshots.
 IF pg_catalog.current_setting('transaction_isolation')<>'read committed' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_request)),'hex');
SWEEP_PRELUDE -- Take the existing authority lock before looking up a prepare request so
 -- a concurrent retry can see the lease committed by the first claimant.
 IF p_request->>'work_kind'='prepare' THEN
  PREPARE_AUTH_STATE_LOCK
 END IF;
 -- A lost acknowledgement: the same claim request finds its own lease again. A
 -- claim request ID this worker already used for other work is a conflict.
 SELECT * INTO held FROM wl_ingestion.leases l WHERE l.worker_id=p_worker AND
  l.claim_request_id=(p_request->>'claim_request_id')::uuid;
 IF held.id IS NOT NULL AND held.work_kind<>p_request->>'work_kind' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
 IF p_request->>'work_kind'='prepare' THEN
  replay:=held.id IS NOT NULL;
  IF replay THEN
   IF held.token_digest IS DISTINCT FROM guard#>>'{value,token_digest}' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='authentication_required'; END IF;
   IF held.claim_request_digest IS DISTINCT FROM request_digest THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  END IF;
  n:=wl_identity._clock_timestamp_v1();
  PREPARE_CLAIM
 END IF;
 IF held.id IS NOT NULL THEN
  PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=held.tenant_id AND portfolio_id=held.portfolio_id FOR UPDATE;
  SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=held.tenant_id AND portfolio_id=held.portfolio_id
   AND id=held.set_id FOR UPDATE;
  SELECT * INTO held FROM wl_ingestion.leases WHERE tenant_id=held.tenant_id AND portfolio_id=held.portfolio_id
   AND id=held.id FOR UPDATE;
  n:=wl_identity._clock_timestamp_v1();
  IF held.worker_id<>p_worker OR held.token_digest IS DISTINCT FROM guard#>>'{value,token_digest}' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='authentication_required'; END IF;
  IF held.claim_request_digest IS DISTINCT FROM request_digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  IF held.state<>'active' OR n>=held.expires_at THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('version',1,'outcome',
   'already_claimed','lease',ACK_HELD));
 END IF;
 n:=wl_identity._clock_timestamp_v1();
 -- Owner decision: the oldest terminal set whose cleanup is pending or failed and
 -- has no live cleanup lease. An overdue set is expired first, as any caller would.
 FOR candidate IN SELECT x.tenant_id,x.portfolio_id,x.id FROM wl_ingestion.sets x WHERE
   ((x.state IN TERMINAL AND x.cleanup_state IN ('pending','failed')) OR (x.state NOT IN TERMINAL AND n>=x.expires_at)) AND
   NOT EXISTS(SELECT 1 FROM wl_ingestion.leases l WHERE l.tenant_id=x.tenant_id AND l.portfolio_id=x.portfolio_id AND
    l.set_id=x.id AND l.work_kind='cleanup' AND l.state IN ('offered','active') AND l.expires_at>n)
   AND NOT BACKOFF_CANDIDATE
   ORDER BY x.created_at,x.id::text COLLATE "C" LIMIT 8 LOOP
  -- Root, set, members and leases in the declared order; then recheck under the
  -- locks. A root another call holds is skipped, never waited for, so claims
  -- holding several roots cannot deadlock each other or a user call.
  PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=candidate.tenant_id AND portfolio_id=candidate.portfolio_id
   FOR UPDATE SKIP LOCKED;
  CONTINUE WHEN NOT FOUND;
  SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=candidate.tenant_id AND portfolio_id=candidate.portfolio_id
   AND id=candidate.id FOR UPDATE;
  PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=selected.tenant_id AND portfolio_id=selected.portfolio_id
   AND set_id=selected.id ORDER BY id FOR UPDATE;
  PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=selected.tenant_id AND portfolio_id=selected.portfolio_id
   AND set_id=selected.id ORDER BY id FOR UPDATE;
  n:=wl_identity._clock_timestamp_v1();
  IF selected.state NOT IN TERMINAL AND n>=selected.expires_at THEN
   -- Expiry wins under the set lock; it fences work and accepts nothing.
   UPDATE wl_ingestion.sets SET state='EXPIRED',cleanup_state='pending',
    prepare_session_digest=NULL,prepare_credential_version=NULL WHERE tenant_id=selected.tenant_id AND
    portfolio_id=selected.portfolio_id AND id=selected.id;
   UPDATE wl_ingestion.members SET state='expired',fence=fence+1 WHERE tenant_id=selected.tenant_id AND
    portfolio_id=selected.portfolio_id AND set_id=selected.id AND state NOT IN ('rejected','cancelled','expired','committed');
   UPDATE wl_ingestion.leases SET state='cancelled' WHERE tenant_id=selected.tenant_id AND
    portfolio_id=selected.portfolio_id AND set_id=selected.id AND state IN ('offered','active');
   SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=candidate.tenant_id AND
    portfolio_id=candidate.portfolio_id AND id=candidate.id;
  END IF;
  CONTINUE WHEN selected.state NOT IN TERMINAL OR selected.cleanup_state NOT IN ('pending','failed');
  SELECT pg_catalog.count(*),pg_catalog.max(l.created_at) INTO earlier,latest_cleanup FROM wl_ingestion.leases l
   WHERE l.tenant_id=selected.tenant_id AND l.portfolio_id=selected.portfolio_id AND l.set_id=selected.id
    AND l.work_kind='cleanup';
  -- Owner decision 2026-11-12: a set whose cleanup keeps failing waits, and newer sets go first.
  CONTINUE WHEN BACKOFF_LOCKED;
  -- A lapsed cleanup lease is closed before another one starts.
  UPDATE wl_ingestion.leases SET state='expired' WHERE tenant_id=selected.tenant_id AND portfolio_id=selected.portfolio_id
   AND set_id=selected.id AND work_kind='cleanup' AND state IN ('offered','active') AND expires_at<=n;
  CONTINUE WHEN EXISTS(SELECT 1 FROM wl_ingestion.leases l WHERE l.tenant_id=selected.tenant_id AND
   l.portfolio_id=selected.portfolio_id AND l.set_id=selected.id AND l.work_kind='cleanup' AND l.state IN ('offered','active'));
  next_fence:=earlier+1;
  until:=pg_catalog.date_trunc('second',n+interval '30 seconds');
  lease:=pg_catalog.gen_random_uuid();
  INSERT INTO wl_ingestion.leases(tenant_id,portfolio_id,id,set_id,member_id,work_kind,attempt,fence,worker_id,token_digest,
   session_digest,credential_version,incarnation,restore_epoch,created_at,expires_at,state,claim_request_id,
   claim_request_digest,last_request_id,last_request_digest,last_result_bytes,raw_slot,cleanup_proof_bytes)
   VALUES(selected.tenant_id,selected.portfolio_id,lease,selected.id,NULL,'cleanup',next_fence,next_fence,p_worker,
    guard#>>'{value,token_digest}','CLEANUP_SESSION',0,(guard#>>'{value,incarnation}')::uuid,
    (guard#>>'{value,restore_epoch}')::bigint,n,until,'active',(p_request->>'claim_request_id')::uuid,request_digest,
    NULL,NULL,NULL,NULL,NULL);
  SELECT * INTO held FROM wl_ingestion.leases WHERE tenant_id=selected.tenant_id AND portfolio_id=selected.portfolio_id
   AND id=lease;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('version',1,'outcome','claimed',
   'lease',ACK_CLAIMED));
 END LOOP;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('version',1,'outcome','no_work',
  'lease',NULL));
SWEEP_REFUSALSEXCEPTION WHEN SQLSTATE '22023' THEN
 -- Every change above rolls back with this block.
 code:=SQLERRM;
 IF code NOT IN CODES THEN code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN unique_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_conflict');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $claim_plan$;
REVOKE ALL ON FUNCTION wl_ingestion.claim_plan_v1(uuid,text,jsonb,bytea) FROM PUBLIC;
"""


def _plan_lease_ack_sql(outcome, fingerprint):
    return ("pg_catalog.jsonb_build_object('version',1,'job_id',held.id::text,'set_id',held.set_id::text,'member_id',NULL,"
            "'work_kind',held.work_kind,'fence',held.fence::text,'credential_epoch',guard#>>'{value,credential_epoch}',"
            "'expires_at'," + _second_sql('held.expires_at') + ",'outcome','" + outcome +
            "','source_fingerprint'," + fingerprint + ")")


CLAIM_PLAN_DDL = (CLAIM_PLAN_DDL.replace('SWEEP_DECLARATIONS', _NORMALIZE_SWEEP_DECLARATIONS)
                  .replace('SWEEP_PRELUDE', _NORMALIZE_SWEEP_PRELUDE.replace('SWEEP_LIMIT', str(NORMALIZE_SWEEP_LIMIT)))
                  .replace('SWEEP_REFUSALS', _NORMALIZE_SWEEP_REFUSALS)
                  .replace('ACK_HELD', _plan_lease_ack_sql('already_claimed', 'selected.request_digest'))
                  .replace('ACK_CLAIMED', _plan_lease_ack_sql('claimed', 'selected.request_digest'))
                  .replace('PREPARE_AUTH_STATE_LOCK', _PREPARE_AUTH_STATE_LOCK)
                  .replace('PREPARE_CLAIM', _PREPARE_CLAIM_SQL
                           .replace('PREPARE_AUTHORITY_LOCKS', _PREPARE_SCOPED_AUTHORITY_LOCKS)
                           .replace('PREPARE_ORIGIN_CHECK', _PREPARE_ORIGIN_CHECK)
                           .replace('MEMBER_PINS', _MEMBER_PIN_SQL)
                           .replace('PREPARE_ACK_HELD', _plan_lease_ack_sql('already_claimed', _FINGERPRINT_SQL))
                           .replace('PREPARE_ACK_CLAIMED', _plan_lease_ack_sql('claimed', _FINGERPRINT_SQL)))
                  .replace('BACKOFF_CANDIDATE',
                           "EXISTS(SELECT 1 FROM (SELECT pg_catalog.count(*) AS lease_count,"
                           "pg_catalog.max(l.created_at) AS last_created FROM wl_ingestion.leases l WHERE "
                           "l.tenant_id=x.tenant_id AND l.portfolio_id=x.portfolio_id AND l.set_id=x.id "
                           "AND l.work_kind='cleanup') b WHERE " +
                           _cleanup_backoff_sql('b.lease_count', 'b.last_created') + ")")
                  .replace('BACKOFF_LOCKED', _cleanup_backoff_sql('earlier', 'latest_cleanup'))
                  .replace('TERMINAL', _TERMINAL_SQL)
                  .replace('CLEANUP_SESSION', CLEANUP_SESSION_DIGEST).replace('CODES', _WORKER_CODES_SQL)
                  .replace('UUID_RE', _UUID_RE))

# Preparation calls derive scope from a stored lease before locking the origin.
# The unlocked lookup is a hint. All authority is checked under the locks.
_PREPARE_LEASE_LOCKS = r"""
 SELECT count(*),(pg_catalog.array_agg(l.tenant_id))[1],(pg_catalog.array_agg(l.portfolio_id))[1]
  INTO scopes,tenant,portfolio FROM wl_ingestion.leases l WHERE l.id=(p_request->>'job_id')::uuid
  AND l.set_id=(p_request->>'set_id')::uuid AND l.work_kind='prepare' AND l.worker_id=p_worker;
 IF scopes<>1 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 SELECT * INTO held FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND id=(p_request->>'job_id')::uuid;
 IF held.token_digest IS DISTINCT FROM guard#>>'{value,token_digest}' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='authentication_required'; END IF;
 origin_digest:=held.session_digest;origin_version:=held.credential_version;
 AUTHORITY_LOCKS
 SELECT * INTO root FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio ROW_LOCK;
 SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND id=(p_request->>'set_id')::uuid ROW_LOCK;
 PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id
  ORDER BY id ROW_LOCK;
 SELECT * INTO held FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND id=(p_request->>'job_id')::uuid ROW_LOCK;
 n:=wl_identity._clock_timestamp_v1();
 IF root.tenant_id IS NULL OR selected.id IS NULL OR held.id IS NULL OR n IS NULL OR NOT pg_catalog.isfinite(n) OR
  held.fence::text IS DISTINCT FROM p_request->>'fence' OR held.worker_id IS DISTINCT FROM p_worker OR
  held.token_digest IS DISTINCT FROM guard#>>'{value,token_digest}' OR held.work_kind<>'prepare' OR
  held.set_id<>selected.id OR selected.realm_digest IS DISTINCT FROM guard#>>'{value,realm_digest}' OR
  selected.incarnation::text IS DISTINCT FROM guard#>>'{value,incarnation}' OR
  selected.restore_epoch::text IS DISTINCT FROM guard#>>'{value,restore_epoch}' OR
  held.incarnation<>selected.incarnation OR held.restore_epoch<>selected.restore_epoch OR
  (held.session_digest,held.credential_version) IS DISTINCT FROM (origin_digest,origin_version) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 ORIGIN_CHECK
""".replace('AUTHORITY_LOCKS', _PREPARE_AUTH_STATE_LOCK + _PREPARE_SCOPED_AUTHORITY_LOCKS).replace('ORIGIN_CHECK', _PREPARE_ORIGIN_CHECK)

_PREPARE_ACTIVE_CHECK = r"""
 IF n IS NULL OR NOT pg_catalog.isfinite(n) OR held.state<>'active' OR selected.state NOT IN ('NORMALIZING','RECONCILING') OR
  n>=held.expires_at OR n>=selected.expires_at OR
  (selected.prepare_session_digest,selected.prepare_credential_version) IS DISTINCT FROM (origin_digest,origin_version) OR
  (held.prepare_set_revision,held.prepare_accepted_generation,held.prepare_mapping_generation,
   held.prepare_control_generation) IS DISTINCT FROM
  (selected.revision,root.accepted_generation,root.mapping_generation,root.control_generation) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
"""

# Admitted stages are immutable and admission validates the original bytes.
# Bind those bytes to the locked member digest before projecting the evidence.
_PREPARE_STAGE_CHECK = r"""
 admitted:=0;
 FOR mem IN SELECT * FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND set_id=selected.id ORDER BY id LOOP
  IF mem.state<>'admitted' OR NOT EXISTS(SELECT 1 FROM wl_ingestion.stages g
   WHERE (g.tenant_id,g.portfolio_id,g.set_id,g.member_id,g.digest)=
    (tenant,portfolio,selected.id,mem.id,mem.stage_digest)
    AND pg_catalog.encode(pg_catalog.sha256(g.minimal_bytes),'hex')=g.digest) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  MEMBER_PINS
  admitted:=admitted+1;
 END LOOP;
 IF admitted<>selected.member_count THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
""".replace('MEMBER_PINS', _MEMBER_PIN_SQL)


def _stored_decisions_sql(*, closures=False):
    from ..ingestion.contracts import definition
    profile = 'closures' if closures else 'r7'
    shape = _MinimalScalarPredicate(profile=profile).compile('decisions', definition('Decisions', profile=profile))
    return r"""
 SELECT * INTO decision FROM wl_ingestion.decisions d WHERE d.tenant_id=tenant AND d.portfolio_id=portfolio
  AND d.set_id=selected.id ORDER BY d.revision DESC LIMIT 1;
 IF selected.state='NORMALIZING' THEN
  IF decision.revision IS NOT NULL THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 ELSE
  IF decision.revision IS NULL OR decision.purge_at<>selected.expires_at THEN
   RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
  BEGIN
   decisions:=pg_catalog.convert_from(decision.canonical_bytes,'UTF8')::jsonb;
   IF NOT DECISIONS_SHAPE OR decision.canonical_bytes<>wl_ingestion._canonical_v1(decisions) OR
    decision.digest<>pg_catalog.encode(pg_catalog.sha256(decision.canonical_bytes),'hex') OR
    (decisions->>'expected_set_revision')::numeric+1<>held.prepare_set_revision THEN
    RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
  EXCEPTION WHEN data_exception THEN
   RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
  END;
 END IF;
""".replace('DECISIONS_SHAPE', shape)


_PREPARE_SCOPE_DECLARATIONS = """
 guard jsonb;tenant uuid;portfolio uuid;origin_digest text;origin_version bigint;n timestamptz;
 scopes integer;admitted integer;generation bigint;
 selected wl_ingestion.sets%ROWTYPE;held wl_ingestion.leases%ROWTYPE;root wl_ingestion.roots%ROWTYPE;
 st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;u wl_identity.users%ROWTYPE;
 mem wl_ingestion.members%ROWTYPE;cs wl_sources.catalog_state%ROWTYPE;ingestion_state wl_ingestion.instance_state%ROWTYPE;
 cl wl_sources.connection_lifecycle%ROWTYPE;em wl_sources.enablements%ROWTYPE;catalog jsonb;wrappers jsonb;
 decision wl_ingestion.decisions%ROWTYPE;decisions jsonb;
"""

_BASIS_INPUT_ROWS = r"""
 SELECT m.id::text AS key,pg_catalog.jsonb_build_object('kind','input','id',m.id::text,'digest',g.digest,
  'minimal',pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb) AS data
 FROM wl_ingestion.members m JOIN wl_ingestion.stages g
  ON (g.tenant_id,g.portfolio_id,g.set_id,g.member_id,g.digest)=(m.tenant_id,m.portfolio_id,m.set_id,m.id,m.stage_digest)
 WHERE resource='inputs' AND m.tenant_id=tenant AND m.portfolio_id=portfolio AND m.set_id=selected.id
"""

_BASIS_DECISION_ROWS = r"""
 SELECT '0',pg_catalog.jsonb_build_object('kind','decisions_header','decision_revision',decision.revision::text,
  'digest',decision.digest,'version',decisions->'version','operation_id',decisions->'operation_id',
  'expected_set_revision',decisions->'expected_set_revision','counts',(
   SELECT pg_catalog.jsonb_object_agg(c.name,pg_catalog.jsonb_array_length(decisions->c.name))
   FROM (VALUES ('authorities'),('mappings'),('new_entities'),('parents')) c(name)))
 WHERE resource='decisions' AND decisions IS NOT NULL
 UNION ALL
 SELECT c.prefix||pg_catalog.lpad((j.ordinal-1)::text,3,'0'),pg_catalog.jsonb_build_object('kind','decision_item',
  'collection',c.name,'ordinal',j.ordinal-1,'value',j.value)
 FROM (VALUES ('authorities','1:'),('mappings','2:'),('new_entities','3:'),('parents','4:')) c(name,prefix)
 CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(decisions->c.name) WITH ORDINALITY j(value,ordinal)
 WHERE resource='decisions'
"""


_BASIS_ENTITY_CTES = r"""
 scoped_stages AS MATERIALIZED (
  SELECT m.id,m.connection_id,STAGED_EVIDENCE AS evidence
  FROM wl_ingestion.members m JOIN wl_ingestion.stages g
   ON (g.tenant_id,g.portfolio_id,g.set_id,g.member_id,g.digest)=(m.tenant_id,m.portfolio_id,m.set_id,m.id,m.stage_digest)
  WHERE STAGED_FILTER m.tenant_id=tenant AND m.portfolio_id=portfolio AND m.set_id=selected.id
 ),
 source_entities AS (
  SELECT m.id AS member_id,m.connection_id,k.kind,m.evidence,src.value AS body,
   m.id::text||':'||k.kind||':'||pg_catalog.lpad(src.value->>'local_id',8,'0') AS key
  FROM scoped_stages m
  CROSS JOIN (VALUES ('account','accounts'),('instrument','assets'),('issuer','issuers')) k(kind,collection)
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.evidence->k.collection) src(value)
 ),
 scoped_targets AS (
  SELECT 'account' AS kind,e.id,e.version,e.body FROM wl_pg.accounts e WHERE e.tenant_id=tenant AND e.portfolio_id=portfolio
  UNION ALL
  SELECT 'instrument',e.id,e.version,e.body FROM wl_pg.instruments e WHERE e.tenant_id=tenant AND e.portfolio_id=portfolio
  UNION ALL
  SELECT 'issuer',e.id,e.version,e.body FROM wl_pg.issuers e WHERE e.tenant_id=tenant AND e.portfolio_id=portfolio
 ),
"""

_BASIS_ENTITIES = _BASIS_ENTITY_CTES.replace('STAGED_EVIDENCE',
    "pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb").replace(
    'STAGED_FILTER', "resource IN ('entities','mappings') AND") + r"""
 plan_documents AS (
  SELECT pg_catalog.convert_from(p.canonical_bytes,'UTF8')::jsonb AS document,p.created_at,p.id
   FROM wl_ingestion.accepted_plans p WHERE resource IN ('revisions','heads')
   AND p.tenant_id=tenant AND p.portfolio_id=portfolio
 ),
 current_heads AS (
  SELECT 'activity' AS kind,h.revision_id AS target,NULL::uuid AS complete_base,h.active,
   pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(pg_catalog.jsonb_build_object(
    'version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,'economic_group_id',h.economic_group_id::text))),'hex') AS digest
   FROM wl_ingestion.activity_heads h WHERE resource='heads' AND h.tenant_id=tenant AND h.portfolio_id=portfolio
  UNION ALL
  SELECT 'snapshot',h.latest_revision_id,h.complete_base_revision_id,true,h.key_digest
   FROM wl_ingestion.snapshot_heads h WHERE resource='heads' AND h.tenant_id=tenant AND h.portfolio_id=portfolio
 ),
"""

_BASIS_ENTITY_ROWS = r"""
 SELECT s.key||':'||e.id::text||':'||e.version AS key,
  pg_catalog.jsonb_build_object('kind','entity','candidate',pg_catalog.jsonb_build_object(
   'member_id',s.member_id::text,'entity_kind',s.kind,'local_id',s.body->'local_id',
   'target',pg_catalog.jsonb_build_object('mode','existing','id',e.id::text,'version',e.version),'body',e.body)) AS data FROM source_entities s JOIN scoped_targets e ON e.kind=s.kind
 WHERE ENTITY_FILTER CASE s.kind
 WHEN 'account' THEN (e.body->'category',e.body->'role')=(s.body->'category',s.body->'role')
 WHEN 'issuer' THEN e.body->'label'=s.body->'label'
 ELSE
  (e.body->'kind',e.body->'currency',e.body->'ticker',e.body->'mic',e.body->'symbol',e.body->'network',
   e.body->'settlement_identity')=(s.body->'kind',s.body->'currency',s.body->'ticker',s.body->'mic',
   CASE WHEN s.body->>'kind' IN ('CASH','SECURITY') THEN 'null'::jsonb ELSE s.body->'symbol' END,
   s.body->'network',CASE WHEN s.body->>'kind'='CRYPTO' AND s.body->'settlement_identity'='null'::jsonb
     THEN s.body->'network' ELSE s.body->'settlement_identity' END)
  AND (CASE WHEN s.body->'issuer_local_id'='null'::jsonb THEN e.body->'issuer'='null'::jsonb
   ELSE EXISTS(SELECT 1 FROM wl_pg.issuers i WHERE i.tenant_id=tenant AND i.portfolio_id=portfolio
     AND i.id=(e.body#>>'{issuer,value}')::uuid AND i.body->'label'=
      s.evidence->'issuers'->((s.body->>'issuer_local_id')::integer)->'label') END)
  AND (CASE WHEN s.body->'identifier'<>'null'::jsonb THEN EXISTS(
    SELECT 1 FROM pg_catalog.jsonb_array_elements(e.body->'identifiers') i(value) WHERE i.value->'value'=s.body->'identifier')
   ELSE (SELECT pg_catalog.jsonb_agg(i.value ORDER BY i.value->>'scheme' COLLATE "C",i.value->>'value' COLLATE "C")
     FROM pg_catalog.jsonb_array_elements(e.body->'identifiers') i(value)) IS NOT DISTINCT FROM
    (SELECT pg_catalog.jsonb_agg(i.value ORDER BY i.value->>'scheme' COLLATE "C",i.value->>'value' COLLATE "C")
     FROM pg_catalog.jsonb_array_elements(s.body->'identifiers') i(value)) END)
 END
"""

_BASIS_ACCEPTED_ROWS = _BASIS_ENTITY_ROWS.replace('ENTITY_FILTER', "resource='entities' AND") + r"""
 UNION ALL
 SELECT s.key,pg_catalog.jsonb_build_object('kind','mapping','mapping',pg_catalog.jsonb_build_object(
  'member_id',s.member_id::text,'entity_kind',s.kind,'local_id',s.body->'local_id',
  'target',pg_catalog.jsonb_build_object('mode','existing','id',m.entity_id::text,'version',m.entity_version)))
 FROM source_entities s JOIN LATERAL (
  SELECT m.entity_id,m.entity_version FROM wl_ingestion.mappings m
  WHERE m.tenant_id=tenant AND m.portfolio_id=portfolio AND m.connection_id=s.connection_id AND m.entity_kind=s.kind
   AND m.source_key=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(pg_catalog.jsonb_build_object(
    'version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,'connection_id',s.connection_id::text,'entity_kind',s.kind,
    'source_identity',CASE WHEN s.kind='account' THEN pg_catalog.jsonb_build_object('source_account_key',s.body->'source_account_key')
     ELSE s.body-ARRAY['local_id','identifier','issuer_local_id','source_descriptor'] END))),'hex')
  ORDER BY m.revision DESC LIMIT 1
 ) m ON true WHERE resource='mappings'
 UNION ALL
 SELECT r.id::text,CASE WHEN l.source_claim_bytes IS NOT NULL AND effect.value IS NOT NULL
  THEN pg_catalog.jsonb_build_object('kind','revision','revision',pg_catalog.jsonb_build_object(
   'id',r.id::text,'input_id',r.input_id::text,'collection',r.collection,'local_id',r.local_id,
   'source',((claim.data->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection'])
    ||pg_catalog.jsonb_build_object('revision',claim.data->'revision'),
   'source_key_digest',r.source_key,'financial_digest',r.financial_digest,'economic_group_id',effect.value->'economic_group_id',
   'parent_revision_id',r.parent_id::text,'accepted_change',r.accepted_change,
   'typed',pg_catalog.convert_from(r.typed_bytes,'UTF8')::jsonb)) END
 FROM wl_ingestion.source_revisions r
 LEFT JOIN wl_ingestion.lineage l ON (l.tenant_id,l.portfolio_id,l.source_revision_id,l.input_id,l.collection,l.local_id)=
  (r.tenant_id,r.portfolio_id,r.id,r.input_id,r.collection,r.local_id)
 CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb AS data) claim
 LEFT JOIN LATERAL (
  SELECT f.value FROM plan_documents p CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(p.document->'facts') f(value)
  WHERE f.value->>'accepted_revision_id'=r.id::text AND f.value->>'action'<>'duplicate'
  ORDER BY p.created_at,p.id LIMIT 1
 ) effect ON true
 WHERE resource='revisions' AND r.tenant_id=tenant AND r.portfolio_id=portfolio
 UNION ALL
 SELECT h.kind||':'||h.digest,CASE WHEN effect.value IS NOT NULL
  THEN pg_catalog.jsonb_build_object('kind','head','head',effect.value) END
 FROM current_heads h LEFT JOIN LATERAL (
  SELECT f.value FROM plan_documents p CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(p.document->'heads') f(value)
  WHERE f.value->>'next_revision_id'=h.target::text AND f.value->>'key_digest'=h.digest AND f.value->>'kind'=h.kind
   AND f.value->>'complete_base_id' IS NOT DISTINCT FROM h.complete_base::text
   AND (f.value->>'active')::boolean=h.active ORDER BY p.created_at DESC,p.id DESC LIMIT 1
 ) effect ON true WHERE resource='heads'
 UNION ALL
 SELECT a.id::text,pg_catalog.jsonb_build_object('kind','authority','link_id',a.id::text,
  'link_revision',a.revision::text,'authority',pg_catalog.jsonb_build_object(
  'kind',a.decision_kind,'evidence_reference',a.evidence_reference,
  'left',pg_catalog.jsonb_build_object('form','accepted','accepted_revision_id',a.left_revision_id::text),
  'right',CASE WHEN a.right_revision_id IS NOT NULL THEN
   pg_catalog.jsonb_build_object('form','accepted','accepted_revision_id',a.right_revision_id::text) END))
 FROM wl_ingestion.authority_links a WHERE resource='authorities' AND a.tenant_id=tenant AND a.portfolio_id=portfolio
  AND NOT EXISTS(SELECT 1 FROM wl_ingestion.authority_links newer
   WHERE (newer.tenant_id,newer.portfolio_id,newer.id)=(a.tenant_id,a.portfolio_id,a.id) AND newer.revision>a.revision)
"""


_BASIS_CONTEXT_ROW = r"""
 SELECT '0',pg_catalog.jsonb_build_object('kind','prepare_context','tenant_id',tenant::text,
  'portfolio_id',portfolio::text,'set_id',selected.id::text,'realm_digest',selected.realm_digest,
  'incarnation',selected.incarnation::text,'restore_epoch',selected.restore_epoch::text,
  'set_expires_at',SET_EXPIRY,'pinned_sources',PINNED_SOURCES)
 WHERE resource='context'
""".replace('SET_EXPIRY', _instant_sql('selected.expires_at')).replace('PINNED_SOURCES', _PINNED_SOURCES_SQL)


_BASIS_HOLDINGS_ROWS = r"""
 UNION ALL
 SELECT 'holdings:'||h.key_digest,CASE WHEN h.connection_id IS NOT NULL THEN
  pg_catalog.jsonb_build_object('kind','holdings_head','key_digest',h.key_digest,'account_id',h.account_id::text,
   'account_version',h.account_version,'label',h.label,'connection_id',h.connection_id::text,
   'revision_id',h.revision_id::text,'as_of',h.as_of,'accepted_at',ACCEPTED_AT,'position_count',h.position_count,
   'closure',CASE WHEN h.closure_id IS NOT NULL THEN
    pg_catalog.jsonb_build_object('closure_id',h.closure_id::text,'closing_time',h.closing_time) END)
 END
 FROM (CURRENT_HOLDINGS) h WHERE resource='heads'
""".replace('ACCEPTED_AT', _instant_sql('h.accepted_at'))


_BASIS_SCALE_CTES = _BASIS_ENTITY_CTES.replace('STAGED_EVIDENCE',
    "pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb").replace(
    'STAGED_FILTER', "resource IN ('entities','mappings','revisions','heads') AND") + r"""
 incoming_sources AS MATERIALIZED (
  SELECT m.id AS member_id,m.connection_id,'records'::text AS collection,
   src.value->>'local_id' AS local_id,src.value->'identity'->>'revision' AS incoming_revision,
   src.value AS source_row,
   pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
    'connection_id',m.connection_id::text,'collection','records',
    'provider',m.evidence->'provenance'->>'provider_id','source_account_key',
    m.evidence->'accounts'->((src.value->>'source_account_local_id')::integer)->'source_account_key',
    'kind',src.value->>'source_kind','record_kind',NULL::text,
    'source_id',src.value->'identity'->>'source_id',
    'observation_id',src.value->'identity'->>'observation_id') AS source_key
  FROM scoped_stages m CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.evidence->'records') src(value)
  UNION ALL
  SELECT m.id,m.connection_id,'coverage'::text,
   src.value->>'local_id',src.value->>'revision',src.value,
   pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
    'connection_id',m.connection_id::text,'collection','coverage',
    'provider',m.evidence->'provenance'->>'provider_id','source_account_key',
    m.evidence->'accounts'->((src.value->>'account_local_id')::integer)->'source_account_key',
    'kind','coverage','record_kind',src.value->>'kind',
    'source_id',src.value->>'scope_id','observation_id',src.value->>'observation_id')
  FROM scoped_stages m CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.evidence->'coverage') src(value)
  UNION ALL
  SELECT m.id,m.connection_id,'snapshots'::text,
   src.value->>'local_id',src.value->>'revision',src.value,
   pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
    'connection_id',m.connection_id::text,'collection','snapshots',
    'provider',m.evidence->'provenance'->>'provider_id','source_account_key',NULL::jsonb,
    'kind','snapshot','record_kind',NULL::text,
    'source_id',src.value->>'source_id','observation_id','')
  FROM scoped_stages m CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.evidence->'snapshots') src(value)
  UNION ALL
  SELECT m.id,m.connection_id,'membership'::text,'0',src.value->>'revision',src.value,
   pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
    'connection_id',m.connection_id::text,'collection','membership',
    'provider',m.evidence->'provenance'->>'provider_id','source_account_key',NULL::jsonb,
    'kind','membership','record_kind',NULL::text,
    'source_id',src.value->>'scope_id','observation_id','')
  FROM scoped_stages m CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
   CASE WHEN m.evidence->'membership'='null'::jsonb THEN '[]'::jsonb
    ELSE pg_catalog.jsonb_build_array(m.evidence->'membership') END) src(value)
 ),
 incoming_keys AS MATERIALIZED (
  SELECT ik.member_id,ik.connection_id,ik.collection,ik.local_id,ik.incoming_revision,ik.source_row,ik.source_key,
   pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(ik.source_key)),'hex') AS source_digest
  FROM incoming_sources ik
 ),
 incoming_claims AS MATERIALIZED (
  SELECT c.value AS claim FROM incoming_keys ik
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
   CASE WHEN ik.collection='records' AND ik.source_row->>'record_type'='activity'
    THEN COALESCE(ik.source_row->'economic_references','[]'::jsonb)||
     CASE WHEN ik.source_row->'cash_flow'='null'::jsonb THEN '[]'::jsonb
      ELSE (SELECT COALESCE(pg_catalog.jsonb_agg(x.value),'[]'::jsonb)
       FROM (VALUES(ik.source_row->'cash_flow'->'counterpart'),(ik.source_row->'cash_flow'->'cash_leg_of')) x(value)
       WHERE x.value<>'null'::jsonb) END
    ELSE '[]'::jsonb END) c(value)
 ),
 incoming_groups AS MATERIALIZED (
  SELECT DISTINCT (pg_catalog.convert_from(rb.fact_bytes,'UTF8')::jsonb->>'economic_group_id')::uuid AS economic_group_id
  FROM (SELECT DISTINCT source_digest FROM incoming_keys) ik
  CROSS JOIN LATERAL (
   SELECT sr.id,sr.tenant_id,sr.portfolio_id
   FROM wl_ingestion.source_revisions sr
   WHERE sr.tenant_id=tenant AND sr.portfolio_id=portfolio
    AND sr.source_key=ik.source_digest AND sr.collection='records'
  ) sr
  JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=sr.tenant_id AND rb.portfolio_id=sr.portfolio_id
   AND rb.revision_id=sr.id
  WHERE (pg_catalog.convert_from(rb.fact_bytes,'UTF8')::jsonb->>'economic_group_id') IS NOT NULL
 ),
 incoming_snapshot_heads AS MATERIALIZED (
  SELECT DISTINCT pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(
    pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
     'account_id',targets.account_target,'record_kind','holdings','instrument_scope',
     pg_catalog.jsonb_build_object('tag',sel.value->>'tag','category',sel.value->'category',
      'instrument_ids',targets.instrument_ids)))),'hex') AS key_digest
  FROM scoped_stages m
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.evidence->'snapshots') sn(value)
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(sn.value->'coverage_local_ids') cid(value)
  JOIN LATERAL (SELECT m.evidence->'coverage'->((cid.value#>>'{}')::integer) AS coverage) cov ON true
  CROSS JOIN LATERAL (SELECT cov.coverage->'instrument_scope' AS value) sel
  CROSS JOIN LATERAL (
   SELECT (SELECT mm.value->'target'->>'id' FROM pg_catalog.jsonb_array_elements(
      COALESCE(decisions->'mappings','[]'::jsonb)) mm(value)
     WHERE mm.value->>'member_id'=m.id::text AND mm.value->>'entity_kind'='account'
      AND mm.value->>'local_id'=cov.coverage->>'account_local_id' LIMIT 1) AS account_target,
    (SELECT COALESCE(pg_catalog.jsonb_agg(t.value ORDER BY t.value COLLATE "C"),'[]'::jsonb)
     FROM pg_catalog.jsonb_array_elements_text(COALESCE(sel.value->'asset_local_ids','[]'::jsonb)) aid(value)
     JOIN pg_catalog.jsonb_array_elements(COALESCE(decisions->'mappings','[]'::jsonb)) mm(value)
      ON mm.value->>'member_id'=m.id::text AND mm.value->>'entity_kind'='instrument'
       AND mm.value->>'local_id'=aid.value
     CROSS JOIN LATERAL (SELECT mm.value->'target'->>'id' AS value) t
     WHERE t.value IS NOT NULL) AS instrument_ids
  ) targets
  WHERE cov.coverage->>'kind'='holdings' AND decisions IS NOT NULL AND targets.account_target IS NOT NULL
 ),
 returned_heads AS MATERIALIZED (
  SELECT 'snapshot'::text AS kind,sh.key_digest,sh.latest_revision_id AS next_revision_id,e.effect_bytes
  FROM wl_ingestion.snapshot_heads sh
  JOIN incoming_snapshot_heads ik ON ik.key_digest=sh.key_digest
  JOIN wl_ingestion.head_effects e ON e.tenant_id=sh.tenant_id AND e.portfolio_id=sh.portfolio_id
   AND e.kind='snapshot' AND e.key_digest=sh.key_digest AND e.next_revision_id=sh.latest_revision_id
  WHERE sh.tenant_id=tenant AND sh.portfolio_id=portfolio AND sh.fact_kind='holdings'
  UNION ALL
  SELECT 'activity',pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(
    pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
     'economic_group_id',ah.economic_group_id::text))),'hex') AS key_digest,
   ah.revision_id,e.effect_bytes
  FROM wl_ingestion.activity_heads ah
  JOIN incoming_groups ig ON ig.economic_group_id=ah.economic_group_id
  JOIN wl_ingestion.head_effects e ON e.tenant_id=ah.tenant_id AND e.portfolio_id=ah.portfolio_id
   AND e.kind='activity' AND e.key_digest=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(
    pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
     'economic_group_id',ah.economic_group_id::text))),'hex')
   AND e.next_revision_id=ah.revision_id
  WHERE ah.tenant_id=tenant AND ah.portfolio_id=portfolio
 ),
 incoming_chain AS MATERIALIZED (
  SELECT sr.id,sr.source_key,sr.parent_id
  FROM (SELECT DISTINCT source_digest FROM incoming_keys) ik
  CROSS JOIN LATERAL (
   SELECT s.id,s.source_key,s.parent_id
   FROM wl_ingestion.source_revisions s
   WHERE s.tenant_id=tenant AND s.portfolio_id=portfolio AND s.source_key=ik.source_digest
  ) sr
 ),
 incoming_leaves AS MATERIALIZED (
  SELECT c.source_key,c.id,count(*) OVER (PARTITION BY c.source_key) AS leaf_count
  FROM incoming_chain c
  WHERE NOT EXISTS(SELECT 1 FROM incoming_chain child WHERE child.parent_id=c.id)
 ),
 decided_parents AS MATERIALIZED (
  SELECT (p.value->>'parent_revision_id')::uuid AS revision_id
  FROM pg_catalog.jsonb_array_elements(COALESCE(decisions->'parents','[]'::jsonb)) p(value)
  WHERE decisions IS NOT NULL
 ),
 named_revisions AS MATERIALIZED (
  SELECT revision_id FROM decided_parents
  UNION
  SELECT (side.value->>'accepted_revision_id')::uuid
  FROM pg_catalog.jsonb_array_elements(COALESCE(decisions->'authorities','[]'::jsonb)) a(value)
  CROSS JOIN LATERAL (VALUES(a.value->'left'),(a.value->'right')) side(value)
  WHERE decisions IS NOT NULL AND side.value->>'form'='accepted'
 ),
 child_revisions AS MATERIALIZED (
  SELECT sr.id AS revision_id
  FROM (SELECT DISTINCT revision_id FROM decided_parents) p
  CROSS JOIN LATERAL (
   SELECT s.id
   FROM wl_ingestion.source_revisions s
   WHERE s.tenant_id=tenant AND s.portfolio_id=portfolio AND s.parent_id=p.revision_id
  ) sr
 ),
 seed_revisions AS MATERIALIZED (
  SELECT revision_id FROM named_revisions
  UNION SELECT revision_id FROM child_revisions
  UNION SELECT next_revision_id AS revision_id FROM returned_heads
 ),
 reachable_revisions AS (
  SELECT revision_id FROM seed_revisions
  UNION
  SELECT CASE WHEN a.left_revision_id=r.revision_id THEN a.right_revision_id
   ELSE a.left_revision_id END AS revision_id
  FROM wl_ingestion.authority_links a
  JOIN reachable_revisions r ON r.revision_id IN (a.left_revision_id,a.right_revision_id)
  WHERE a.tenant_id=tenant AND a.portfolio_id=portfolio
   AND CASE WHEN a.left_revision_id=r.revision_id THEN a.right_revision_id
    ELSE a.left_revision_id END IS NOT NULL
 ),
 revisions AS MATERIALIZED (
  SELECT r.* FROM (
   SELECT revision_id AS id FROM reachable_revisions
   UNION SELECT unnest(claim_revision_ids)
   UNION SELECT id FROM incoming_leaves
  ) wanted
  CROSS JOIN LATERAL (
   SELECT s.* FROM wl_ingestion.source_revisions s
   WHERE s.tenant_id=tenant AND s.portfolio_id=portfolio AND s.id=wanted.id
  ) r
  UNION
  SELECT r.* FROM (SELECT DISTINCT source_digest,incoming_revision FROM incoming_keys) ik
  CROSS JOIN LATERAL (
   SELECT s.*
   FROM wl_ingestion.source_revisions s
   WHERE s.tenant_id=tenant AND s.portfolio_id=portfolio
    AND s.source_key=ik.source_digest AND s.source_revision=ik.incoming_revision
  ) r
 ),
 tip_revision_ids AS MATERIALIZED (
  SELECT id AS revision_id FROM incoming_leaves WHERE leaf_count=1
 ),
"""


_BASIS_STREAMS_STAGED_SQL = r""" staged_activities AS MATERIALIZED (
  SELECT DISTINCT map.id AS account_id,rec.value->>'kind' AS kind,m.connection_id::text AS connection_id,
   (known.id IS NULL) AS is_new
  FROM scoped_stages m
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(COALESCE(m.evidence->'records','[]'::jsonb)) rec(value)
  JOIN LATERAL (
   SELECT (mm.value->'target'->>'id')::uuid AS id
   FROM pg_catalog.jsonb_array_elements(COALESCE(decisions->'mappings','[]'::jsonb)) mm(value)
   WHERE mm.value->>'member_id'=m.id::text AND mm.value->>'entity_kind'='account'
    AND mm.value->>'local_id'=rec.value->>'source_account_local_id'
   LIMIT 1
  ) map ON true
  LEFT JOIN incoming_keys ik ON ik.member_id=m.id AND ik.collection='records'
   AND ik.local_id=rec.value->>'local_id'
  LEFT JOIN wl_ingestion.source_revisions known ON known.tenant_id=tenant AND known.portfolio_id=portfolio
   AND known.collection='records' AND known.source_key=ik.source_digest
   AND known.source_revision=ik.incoming_revision
  WHERE decisions IS NOT NULL AND resource='heads' AND rec.value->>'record_type'='activity'
   AND map.id IS NOT NULL
 ),
 incoming_activities AS MATERIALIZED (
  SELECT DISTINCT account_id,kind,connection_id
  FROM staged_activities WHERE is_new
 )"""

_BASIS_STREAMS_NAMED_SQL = r""" named_head_revisions AS MATERIALIZED (
  SELECT r.revision_id FROM pg_catalog.unnest(named_revision_ids) AS r(revision_id)
 ),
 named_heads AS MATERIALIZED (
  SELECT DISTINCT ah.revision_id,acct.account_id,conn.connection_id
  FROM named_head_revisions nh
  JOIN wl_ingestion.activity_heads ah ON ah.tenant_id=tenant AND ah.portfolio_id=portfolio
   AND ah.revision_id=nh.revision_id AND ah.active
  JOIN wl_ingestion.source_revisions sr ON sr.tenant_id=tenant AND sr.portfolio_id=portfolio
   AND sr.id=ah.revision_id
  JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=tenant AND rb.portfolio_id=portfolio
   AND rb.revision_id=ah.revision_id
  CROSS JOIN LATERAL (
   SELECT (pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id')::uuid AS account_id
  ) acct
  CROSS JOIN LATERAL (
   SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb#>>'{source,connection_id}' AS connection_id
   FROM wl_ingestion.lineage l
   WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.source_revision_id=ah.revision_id
    AND l.collection='records'
   ORDER BY l.input_id,l.local_id LIMIT 1
  ) conn
  WHERE decisions IS NOT NULL AND resource='heads'
   AND EXISTS(SELECT 1 FROM staged_activities sa
    WHERE sa.account_id=acct.account_id
     AND sa.kind=(pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'kind')
     AND sa.connection_id IS DISTINCT FROM conn.connection_id)
 )"""

_BASIS_STREAMS_HEAD_SQL = r""" stream_heads AS MATERIALIZED (
  SELECT sh.revision_id,conn.connection_id::uuid AS connection_id,
   (pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id')::uuid AS account_id,
   pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'kind' AS activity_kind,
   pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'source_kind' AS source_kind,
   rb.plan_id,rb.member_id,sr.input_id,
   pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(pg_catalog.jsonb_build_object(
    'version',1,'plan_id',rb.plan_id::text,'member_id',rb.member_id::text))),'hex') AS window_group
  FROM pg_catalog.unnest(stream_revision_ids) AS sh(revision_id)
  JOIN wl_ingestion.source_revisions sr ON sr.tenant_id=tenant AND sr.portfolio_id=portfolio AND sr.id=sh.revision_id
  JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=tenant AND rb.portfolio_id=portfolio AND rb.revision_id=sh.revision_id
  CROSS JOIN LATERAL (
   SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb#>>'{source,connection_id}' AS connection_id
   FROM wl_ingestion.lineage l
   WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.source_revision_id=sh.revision_id
    AND l.collection='records'
   ORDER BY l.input_id,l.local_id LIMIT 1
  ) conn
  WHERE decisions IS NOT NULL AND resource='heads' AND sr.accepted_change<>'historical'
 )"""

_BASIS_STREAMS_CTES = (
    _BASIS_STREAMS_HEAD_SQL + r""",
 stream_groups AS MATERIALIZED (
  SELECT DISTINCT ON (plan_id,member_id) plan_id,member_id,input_id,window_group
  FROM stream_heads ORDER BY plan_id,member_id,input_id,window_group
 ),
 stream_plans AS MATERIALIZED (
  SELECT g.plan_id,pg_catalog.convert_from(ap.canonical_bytes,'UTF8')::jsonb->'mappings' AS mappings
  FROM (SELECT DISTINCT plan_id FROM stream_groups) g
  JOIN wl_ingestion.accepted_plans ap ON ap.tenant_id=tenant AND ap.portfolio_id=portfolio AND ap.id=g.plan_id
 ),
 stream_inputs AS MATERIALIZED (
  SELECT g.input_id,pg_catalog.convert_from(ai.canonical_bytes,'UTF8')::jsonb AS document
  FROM (SELECT DISTINCT input_id FROM stream_groups) g
  JOIN wl_ingestion.accepted_inputs ai ON ai.tenant_id=tenant AND ai.portfolio_id=portfolio AND ai.id=g.input_id
 ),
 stream_windows AS MATERIALIZED (
  SELECT sg.window_group,cov.value->>'local_id' AS local_id,
   account_map.id::uuid AS account_id,cov.value->>'kind' AS coverage_kind,
   pg_catalog.jsonb_build_object('tag',cov.value->'instrument_scope'->'tag',
    'category',cov.value->'instrument_scope'->'category',
    'instrument_ids',COALESCE((
     SELECT pg_catalog.jsonb_agg((im.value->'target'->>'id')
      ORDER BY (im.value->'target'->>'id') COLLATE "C")
     FROM pg_catalog.jsonb_array_elements_text(COALESCE(cov.value->'instrument_scope'->'asset_local_ids','[]'::jsonb)) a(local)
     JOIN pg_catalog.jsonb_array_elements(COALESCE(plan.mappings,'[]'::jsonb)) im(value)
      ON im.value->>'member_id'=sg.member_id::text AND im.value->>'entity_kind'='instrument'
       AND im.value->>'local_id'=a.local
    ),'[]'::jsonb)) AS instrument_scope,
   cov.value->'time' AS time
  FROM stream_groups sg
  JOIN stream_inputs inp ON inp.input_id=sg.input_id
  JOIN stream_plans plan ON plan.plan_id=sg.plan_id
  CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(COALESCE(inp.document->'coverage','[]'::jsonb)) cov(value)
  CROSS JOIN LATERAL (
   SELECT m.value->'target'->>'id' AS id
   FROM pg_catalog.jsonb_array_elements(COALESCE(plan.mappings,'[]'::jsonb)) m(value)
   WHERE m.value->>'member_id'=sg.member_id::text AND m.value->>'entity_kind'='account'
    AND m.value->>'local_id'=cov.value->>'account_local_id'
   LIMIT 1
  ) account_map
  WHERE decisions IS NOT NULL AND resource='heads' AND account_map.id IS NOT NULL
   AND EXISTS(SELECT 1 FROM stream_heads sh WHERE sh.window_group=sg.window_group
    AND sh.account_id=(account_map.id)::uuid AND sh.source_kind=cov.value->>'kind')
 ),
"""
)

_BASIS_STREAMS_ROWS = r"""
 UNION ALL
 SELECT 'stream:'||sh.revision_id::text,pg_catalog.jsonb_build_object('kind','accepted_stream',
  'revision_id',sh.revision_id::text,'connection_id',sh.connection_id::text,
  'account_id',sh.account_id::text,'activity_kind',sh.activity_kind,
  'source_kind',sh.source_kind,'window_group',sh.window_group)
 FROM stream_heads sh WHERE resource='heads'
 UNION ALL
 SELECT 'window:'||sw.window_group||':'||pg_catalog.lpad(sw.local_id,8,'0'),
  pg_catalog.jsonb_build_object('kind','accepted_window','window_group',sw.window_group,
   'local_id',sw.local_id,'account_id',sw.account_id::text,'coverage_kind',sw.coverage_kind,
   'instrument_scope',sw.instrument_scope,'time',sw.time)
 FROM stream_windows sw WHERE resource='heads'
"""

_BASIS_GUARD_RECORD_CTES = r"""scoped_stages AS MATERIALIZED (
 SELECT m.id,m.connection_id,pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb AS evidence
 FROM wl_ingestion.members m JOIN wl_ingestion.stages g
  ON (g.tenant_id,g.portfolio_id,g.set_id,g.member_id,g.digest)=(m.tenant_id,m.portfolio_id,m.set_id,m.id,m.stage_digest)
 WHERE m.tenant_id=tenant AND m.portfolio_id=portfolio AND m.set_id=selected.id
),
incoming_sources AS MATERIALIZED (
 SELECT m.id AS member_id,m.connection_id,'records'::text AS collection,
  src.value->>'local_id' AS local_id,src.value->'identity'->>'revision' AS incoming_revision,
  src.value AS source_row,
  pg_catalog.jsonb_build_object('version',1,'tenant_id',tenant::text,'portfolio_id',portfolio::text,
   'connection_id',m.connection_id::text,'collection','records',
   'provider',m.evidence->'provenance'->>'provider_id','source_account_key',
   m.evidence->'accounts'->((src.value->>'source_account_local_id')::integer)->'source_account_key',
   'kind',src.value->>'source_kind','record_kind',NULL::text,
   'source_id',src.value->'identity'->>'source_id',
   'observation_id',src.value->'identity'->>'observation_id') AS source_key
 FROM scoped_stages m CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.evidence->'records') src(value)
),
incoming_keys AS MATERIALIZED (
 SELECT ik.member_id,ik.connection_id,ik.collection,ik.local_id,ik.incoming_revision,ik.source_row,ik.source_key,
  pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(ik.source_key)),'hex') AS source_digest
 FROM incoming_sources ik
)"""

_BASIS_GUARD_INCOMING_GROUPS_SQL = r"""incoming_groups AS MATERIALIZED (
 SELECT DISTINCT (pg_catalog.convert_from(rb.fact_bytes,'UTF8')::jsonb->>'economic_group_id')::uuid AS economic_group_id
 FROM (SELECT DISTINCT source_digest FROM incoming_keys) ik
 CROSS JOIN LATERAL (
  SELECT sr.id,sr.tenant_id,sr.portfolio_id
  FROM wl_ingestion.source_revisions sr
  WHERE sr.tenant_id=tenant AND sr.portfolio_id=portfolio
   AND sr.source_key=ik.source_digest AND sr.collection='records'
 ) sr
 JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=sr.tenant_id AND rb.portfolio_id=sr.portfolio_id
  AND rb.revision_id=sr.id
 WHERE (pg_catalog.convert_from(rb.fact_bytes,'UTF8')::jsonb->>'economic_group_id') IS NOT NULL
)"""

_BASIS_STREAMS_GUARD = (
    r"""  IF decisions IS NOT NULL THEN
   has_new_activity:=EXISTS(
    WITH """ + _BASIS_GUARD_RECORD_CTES + r"""
    SELECT 1 FROM incoming_keys k
    WHERE k.source_row->>'record_type'='activity' AND NOT EXISTS(
     SELECT 1 FROM wl_ingestion.source_revisions sr
     WHERE sr.tenant_id=tenant AND sr.portfolio_id=portfolio AND sr.collection='records'
      AND sr.source_key=k.source_digest AND sr.source_revision=k.incoming_revision)
   );
   IF has_new_activity THEN
    IF EXISTS(
     SELECT 1 FROM wl_ingestion.activity_heads h
     LEFT JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=h.tenant_id AND rb.portfolio_id=h.portfolio_id AND rb.revision_id=h.revision_id
     WHERE h.tenant_id=tenant AND h.portfolio_id=portfolio AND h.active AND (
      rb.revision_id IS NULL OR rb.account_target_bytes IS NULL
      OR (pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id') IS NULL
      OR NOT EXISTS(SELECT 1 FROM wl_ingestion.lineage l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio
        AND l.source_revision_id=h.revision_id AND l.collection='records'))) THEN
     RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
   END IF;
   WITH """ + _BASIS_GUARD_RECORD_CTES + r""",
""" + _BASIS_GUARD_INCOMING_GROUPS_SQL + r"""
   SELECT COALESCE(pg_catalog.array_agg(named.revision_id),ARRAY[]::uuid[]) INTO named_revision_ids FROM (
    SELECT ah.revision_id FROM wl_ingestion.activity_heads ah
    WHERE ah.tenant_id=tenant AND ah.portfolio_id=portfolio AND ah.active AND ah.revision_id IN (
     SELECT (side.value->>'accepted_revision_id')::uuid
     FROM pg_catalog.jsonb_array_elements(COALESCE(decisions->'authorities','[]'::jsonb)) a(value)
     CROSS JOIN LATERAL (VALUES(a.value->'left'),(a.value->'right')) side(value)
     WHERE side.value->>'form'='accepted')
    UNION
    SELECT ah.revision_id FROM wl_ingestion.activity_heads ah
    WHERE ah.tenant_id=tenant AND ah.portfolio_id=portfolio AND ah.active
     AND ah.revision_id=ANY(claim_revision_ids)
    UNION
    SELECT ah.revision_id FROM wl_ingestion.activity_heads ah
    JOIN incoming_groups ig ON ig.economic_group_id=ah.economic_group_id
    WHERE ah.tenant_id=tenant AND ah.portfolio_id=portfolio AND ah.active
   ) named;
   IF EXISTS(
    SELECT 1 FROM pg_catalog.unnest(named_revision_ids) AS named(revision_id)
    LEFT JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=tenant AND rb.portfolio_id=portfolio AND rb.revision_id=named.revision_id
    WHERE rb.revision_id IS NULL OR rb.account_target_bytes IS NULL
     OR (pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id') IS NULL
     OR NOT EXISTS(SELECT 1 FROM wl_ingestion.lineage l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio
       AND l.source_revision_id=named.revision_id AND l.collection='records')
   ) THEN
    RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
   WITH """ + _BASIS_GUARD_RECORD_CTES + r""",
""" + _BASIS_STREAMS_STAGED_SQL + r""",
""" + _BASIS_STREAMS_NAMED_SQL + r"""
   SELECT COALESCE(pg_catalog.array_agg(DISTINCT nh.revision_id),ARRAY[]::uuid[])
    INTO stream_revision_ids FROM named_heads nh;
   IF has_new_activity THEN
    WITH """ + _BASIS_GUARD_RECORD_CTES + r""",
""" + _BASIS_STREAMS_STAGED_SQL + r""",
 COMPETING_HEADS
    SELECT COALESCE(pg_catalog.array_agg(DISTINCT ids.revision_id),ARRAY[]::uuid[]) INTO stream_revision_ids
    FROM (SELECT ch.revision_id FROM competing_heads ch
     UNION SELECT r.revision_id FROM pg_catalog.unnest(stream_revision_ids) AS r(revision_id)) ids;
   END IF;
   IF EXISTS(
    WITH """ + _BASIS_STREAMS_HEAD_SQL + r""",
    stream_groups AS MATERIALIZED (
     SELECT DISTINCT sh.revision_id,sh.plan_id,sh.member_id,sh.input_id
     FROM stream_heads sh
    ), plans AS MATERIALIZED (
     SELECT DISTINCT plan_id FROM stream_groups
    ), inputs AS MATERIALIZED (
     SELECT DISTINCT input_id FROM stream_groups
    )
    SELECT 1 FROM inputs i LEFT JOIN wl_ingestion.accepted_inputs ai
     ON ai.tenant_id=tenant AND ai.portfolio_id=portfolio AND ai.id=i.input_id
     WHERE ai.id IS NULL OR pg_catalog.encode(pg_catalog.sha256(ai.canonical_bytes),'hex') IS DISTINCT FROM ai.digest
    UNION ALL
    SELECT 1 FROM plans p LEFT JOIN wl_ingestion.accepted_plans ap
     ON ap.tenant_id=tenant AND ap.portfolio_id=portfolio AND ap.id=p.plan_id
     WHERE ap.id IS NULL OR pg_catalog.encode(pg_catalog.sha256(ap.canonical_bytes),'hex') IS DISTINCT FROM ap.digest
   ) THEN
    RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
  END IF;
"""
).replace('COMPETING_HEADS', _competing_heads_sql('tenant', 'portfolio'))

_BASIS_SCALE_ACCEPTED_ROWS = _BASIS_ACCEPTED_ROWS.split("\n UNION ALL\n SELECT r.id::text", 1)[0] + r"""
 UNION ALL
 SELECT r.id::text,pg_catalog.jsonb_build_object('kind','revision','revision',pg_catalog.jsonb_build_object(
  'id',r.id::text,'input_id',r.input_id::text,'collection',r.collection,'local_id',r.local_id,
  'source',((claim.data->'source')-ARRAY['version','tenant_id','portfolio_id','connection_id','collection'])
   ||pg_catalog.jsonb_build_object('revision',claim.data->'revision'),
  'source_key_digest',r.source_key,'financial_digest',r.financial_digest,
  'economic_group_id',pg_catalog.convert_from(rb.fact_bytes,'UTF8')::jsonb->'economic_group_id',
  'parent_revision_id',r.parent_id::text,'accepted_change',r.accepted_change,
  'typed',pg_catalog.convert_from(r.typed_bytes,'UTF8')::jsonb,
  'tip',(r.id IN (SELECT revision_id FROM tip_revision_ids))))
 FROM revisions r
 JOIN wl_ingestion.lineage l ON (l.tenant_id,l.portfolio_id,l.source_revision_id,l.input_id,l.collection,l.local_id)=
  (r.tenant_id,r.portfolio_id,r.id,r.input_id,r.collection,r.local_id)
 CROSS JOIN LATERAL (SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb AS data) claim
 JOIN wl_ingestion.revision_bookings rb ON rb.tenant_id=r.tenant_id AND rb.portfolio_id=r.portfolio_id
  AND rb.revision_id=r.id
 WHERE resource='revisions'
 UNION ALL
 SELECT h.kind||':'||h.key_digest,pg_catalog.jsonb_build_object('kind','head','head',
   pg_catalog.convert_from(h.effect_bytes,'UTF8')::jsonb)
 FROM returned_heads h WHERE resource='heads'
 UNION ALL
 SELECT 'holdings:'||a.account_id::text,pg_catalog.jsonb_build_object('kind','holdings_account',
  'account_id',a.account_id::text,'account_version',a.account_version,'label',a.label,
  'connection_id',a.connection_id,'as_of',a.as_of,'head_count',a.head_count,
  'position_count',a.position_count,'heads',a.heads,'closed',a.closed,'closing_time',a.closing_time)
 FROM (HOLDINGS_SUMMARY) a
 WHERE resource='heads' AND (
  EXISTS(SELECT 1 FROM wl_ingestion.snapshot_heads sh
    JOIN wl_ingestion.head_effects e ON e.tenant_id=sh.tenant_id AND e.portfolio_id=sh.portfolio_id
     AND e.kind='snapshot' AND e.key_digest=sh.key_digest AND e.next_revision_id=sh.latest_revision_id
   WHERE sh.tenant_id=tenant AND sh.portfolio_id=portfolio AND sh.fact_kind='holdings'
    AND sh.account_id=a.account_id AND e.connection_id IN (
     SELECT m.connection_id FROM wl_ingestion.members m WHERE m.tenant_id=tenant
      AND m.portfolio_id=portfolio AND m.set_id=selected.id))
  OR EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(COALESCE(decisions->'mappings','[]'::jsonb)) m(value)
   WHERE decisions IS NOT NULL AND m.value->>'entity_kind'='account'
    AND (m.value->'target'->>'id')::uuid=a.account_id))
 UNION ALL
 SELECT a.id::text,pg_catalog.jsonb_build_object('kind','authority','link_id',a.id::text,
  'link_revision',a.revision::text,'authority',pg_catalog.jsonb_build_object(
   'kind',a.decision_kind,'evidence_reference',a.evidence_reference,
   'left',pg_catalog.jsonb_build_object('form','accepted','accepted_revision_id',a.left_revision_id::text),
   'right',CASE WHEN a.right_revision_id IS NOT NULL THEN
    pg_catalog.jsonb_build_object('form','accepted','accepted_revision_id',a.right_revision_id::text) END))
 FROM wl_ingestion.authority_links a
 WHERE resource='authorities' AND a.tenant_id=tenant AND a.portfolio_id=portfolio
  AND NOT EXISTS(SELECT 1 FROM wl_ingestion.authority_links newer
   WHERE (newer.tenant_id,newer.portfolio_id,newer.id)=(a.tenant_id,a.portfolio_id,a.id) AND newer.revision>a.revision)
  AND (a.left_revision_id IN (SELECT id FROM revisions) OR a.right_revision_id IN (SELECT id FROM revisions))
"""

_CLAIM_LINEAGE_MATCH_SQL = (
    "(pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'source')"
    "-ARRAY['version','tenant_id','portfolio_id','connection_id','collection']=CLAIM-'revision'\n"
    "    AND (CLAIM->'revision'='null'::jsonb OR CLAIM->'revision'="
    "pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb->'revision')"
)

_BASIS_SCALE_CLAIM_CTE = r"""claims AS MATERIALIZED (
 SELECT c.value AS claim
 FROM wl_ingestion.members m
 JOIN wl_ingestion.stages g ON (g.tenant_id,g.portfolio_id,g.set_id,g.member_id,g.digest)=
  (m.tenant_id,m.portfolio_id,m.set_id,m.id,m.stage_digest)
 CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
  pg_catalog.convert_from(g.minimal_bytes,'UTF8')::jsonb->'records') r(value)
 CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(
  CASE WHEN r.value->>'record_type'='activity'
   THEN COALESCE(r.value->'economic_references','[]'::jsonb)||
    CASE WHEN r.value->'cash_flow'='null'::jsonb THEN '[]'::jsonb
     ELSE (SELECT COALESCE(pg_catalog.jsonb_agg(x.value),'[]'::jsonb)
      FROM (VALUES(r.value->'cash_flow'->'counterpart'),(r.value->'cash_flow'->'cash_leg_of')) x(value)
      WHERE x.value<>'null'::jsonb) END
   ELSE '[]'::jsonb END) c(value)
 WHERE m.tenant_id=tenant AND m.portfolio_id=portfolio AND m.set_id=selected.id
)"""

_BASIS_SCALE_PREQUERY = r"""
 IF resource='revisions' THEN
  IF EXISTS(WITH CLAIMS_CTE SELECT 1 FROM claims) THEN
   WITH CLAIMS_CTE
   SELECT COALESCE(pg_catalog.array_agg(DISTINCT l.source_revision_id),ARRAY[]::uuid[])
    INTO claim_revision_ids
   FROM claims c
   JOIN wl_ingestion.lineage l ON l.tenant_id=tenant AND l.portfolio_id=portfolio
    AND CLAIM_MATCH_SQL;
  END IF;
 END IF;
 IF resource='heads' THEN
  HOLDINGS_HEAD_CHECK
 END IF;
""".replace('CLAIMS_CTE', _BASIS_SCALE_CLAIM_CTE)


def read_plan_basis_ddl(*, closures=False, scale=False, streams=False):
    """Render the checked, uncached basis reader for the prepared scope."""
    from ..ingestion.contracts import MAX_PAGE, definition
    if streams and not (closures and scale):
        raise ValueError("streams requires closures and scale")
    profile = 'live' if streams else 'scale' if scale else 'closures' if closures else 'r7'
    request_shape = _MinimalScalarPredicate(profile=profile).compile(
        'p_request', definition('ReadBasisRequest', 'wire', profile=profile), 'wire')
    row_shape = _MinimalScalarPredicate(profile=profile).compile(
        'next_row.data', definition('BasisRow', 'wire', profile=profile), 'wire')
    decision_rows, accepted_rows = _BASIS_DECISION_ROWS, _BASIS_ACCEPTED_ROWS
    entity_ctes = _BASIS_ENTITIES
    if closures:
        decision_rows = decision_rows.replace(
            "('new_entities'),('parents')) c(name)))",
            "('new_entities'),('parents'),('closures')) c(name) WHERE decisions ? c.name))",
        ).replace("('parents','4:'))", "('parents','4:'),('closures','5:'))")
        if not scale:
            accepted_rows += _BASIS_HOLDINGS_ROWS.replace(
                'CURRENT_HOLDINGS', _current_holdings_sql('tenant', 'portfolio'))
    if scale:
        entity_ctes = _BASIS_SCALE_CTES
        accepted_rows = _BASIS_SCALE_ACCEPTED_ROWS.replace(
            'HOLDINGS_SUMMARY', _holdings_summary_sql('tenant', 'portfolio'))
        scale_prequery = _BASIS_SCALE_PREQUERY
        if streams:
            entity_ctes += _BASIS_STREAMS_CTES
            accepted_rows += _BASIS_STREAMS_ROWS
            scale_prequery = scale_prequery.replace(
                " IF resource='revisions' THEN", " IF resource IN ('revisions','heads') THEN", 1)
            scale_prequery = scale_prequery.replace(
                "  HOLDINGS_HEAD_CHECK\n END IF;\n",
                "  HOLDINGS_HEAD_CHECK\n" + _BASIS_STREAMS_GUARD + " END IF;\n", 1)
        scale_prequery = scale_prequery.replace(
            'HOLDINGS_HEAD_CHECK', _holdings_head_check_sql('tenant', 'portfolio')).replace(
            'CLAIM_MATCH_SQL', _CLAIM_LINEAGE_MATCH_SQL.replace('CLAIM', 'c.claim'))
        scale_with = 'WITH RECURSIVE'
        declarations_sql = _PREPARE_SCOPE_DECLARATIONS + " claim_revision_ids uuid[]:=ARRAY[]::uuid[];\n"
        if streams:
            declarations_sql += (" named_revision_ids uuid[]:=ARRAY[]::uuid[];stream_revision_ids uuid[]:=ARRAY[]::uuid[];"
                                 "has_new_activity boolean:=false;\n")
    else:
        scale_prequery = ''
        declarations_sql = _PREPARE_SCOPE_DECLARATIONS
    sql = r"""
CREATE FUNCTION wl_ingestion.read_plan_basis_v1(p_worker uuid,p_token text,p_request jsonb,p_bytes bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $basis$
DECLARE
 SCOPE_DECLARATIONS
 resource text;row_limit integer;after_key text;position_found boolean;next_row record;
 rows_bytes bigint:=0;empty_page_bytes bigint;
 rows jsonb:='[]'::jsonb;cursor_fields jsonb;page_fields jsonb;next_cursor jsonb;
 candidate jsonb;result jsonb;code text;
BEGIN
 IF p_bytes IS NOT NULL OR NOT REQUEST_SHAPE OR p_request->>'work_kind'<>'prepare' OR
  p_request->'member_id'<>'null'::jsonb THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid'); END IF;
 guard:=wl_ingestion._guard_worker_v1(p_worker,p_token,p_request);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 LEASE_LOCKS
 ACTIVE_CHECK
 STAGE_CHECK
 resource:=p_request->>'resource';
 row_limit:=(p_request->>'limit')::integer;
 cursor_fields:=pg_catalog.jsonb_build_object('job_id',held.id::text,'fence',held.fence::text,'resource',resource,
  'set_revision',held.prepare_set_revision::text,'accepted_generation',held.prepare_accepted_generation::text,
  'mapping_generation',held.prepare_mapping_generation::text,'control_generation',held.prepare_control_generation::text,
  'expires_at',EXPIRY_INSTANT);
 IF p_request->'cursor'<>'null'::jsonb THEN
  IF (p_request->'cursor')-'after_key' IS DISTINCT FROM cursor_fields THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  after_key:=p_request#>>'{cursor,after_key}';
 END IF;
 position_found:=after_key IS NULL;
 DECISION_LOAD
 page_fields:=(cursor_fields-'expires_at')||pg_catalog.jsonb_build_object('version',1);
 empty_page_bytes:=pg_catalog.octet_length(wl_ingestion._canonical_v1(
  page_fields||pg_catalog.jsonb_build_object('rows',rows,'next_cursor',NULL)));
 SCALE_PREQUERY
 FOR next_row IN WITH_CLAUSE ENTITY_CTES basis_rows AS (
   INPUT_ROWS
   UNION ALL
   DECISION_ROWS
   UNION ALL
   ACCEPTED_ROWS
   UNION ALL
   CONTEXT_ROW
  )
  SELECT key,data,pg_catalog.lead(key) OVER(ORDER BY key COLLATE "C") AS following,
   CASE WHEN resource='inputs' THEN (SELECT pg_catalog.octet_length(g.minimal_bytes)-2
    FROM wl_ingestion.stages g WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio AND g.set_id=selected.id
     AND g.member_id=page_rows.key::uuid AND g.digest=page_rows.data->>'digest') END AS input_bytes
   FROM (SELECT key,data FROM basis_rows WHERE after_key IS NULL OR key COLLATE "C">=after_key COLLATE "C"
     ORDER BY key COLLATE "C" LIMIT row_limit+2) page_rows ORDER BY key COLLATE "C"
 LOOP
  IF NOT position_found THEN
   position_found:=next_row.key=after_key AND next_row.following IS NOT NULL;
   CONTINUE;
  END IF;
  IF next_row.data IS NULL OR (resource<>'inputs' AND NOT ROW_SHAPE) THEN
   RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
  -- For inputs, the locked digest binds the fully validated admitted Minimal.
  -- Its canonical bytes also give its exact size without re-encoding. Encode the
  -- small row envelope with an empty object and add the stored payload size.
  IF next_row.input_bytes IS NOT NULL THEN
   rows_bytes:=rows_bytes+next_row.input_bytes+pg_catalog.octet_length(wl_ingestion._canonical_v1(
    pg_catalog.jsonb_set(next_row.data,'{minimal}','{}'::jsonb)));
  ELSE
   rows_bytes:=rows_bytes+pg_catalog.octet_length(wl_ingestion._canonical_v1(next_row.data));
  END IF;
  IF pg_catalog.jsonb_array_length(rows)>0 THEN rows_bytes:=rows_bytes+1; END IF;
  IF empty_page_bytes+rows_bytes>PAGE_MAX THEN
   IF result IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
   EXIT;
  END IF;
  rows:=rows||pg_catalog.jsonb_build_array(next_row.data);
  next_cursor:=NULL;
  IF next_row.following IS NOT NULL THEN
   next_cursor:=cursor_fields||pg_catalog.jsonb_build_object('after_key',next_row.key);
  END IF;
  candidate:=page_fields||pg_catalog.jsonb_build_object('rows',rows,'next_cursor',next_cursor);
  IF empty_page_bytes+rows_bytes+(CASE WHEN next_cursor IS NULL THEN 0
    ELSE pg_catalog.octet_length(wl_ingestion._canonical_v1(next_cursor))-4 END)<=PAGE_MAX THEN
   result:=candidate;
  END IF;
  EXIT WHEN pg_catalog.jsonb_array_length(rows)>=row_limit;
 END LOOP;
 IF NOT position_found THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 IF result IS NULL THEN
  IF pg_catalog.jsonb_array_length(rows)>0 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
  result:=page_fields||pg_catalog.jsonb_build_object('rows',rows,'next_cursor',NULL);
 END IF;
 n:=wl_identity._clock_timestamp_v1();
 ORIGIN_CHECK
 ACTIVE_CHECK
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
EXCEPTION WHEN SQLSTATE '22023' THEN
 code:=SQLERRM;
 IF code NOT IN ('import_invalid','import_limit','import_stale','import_evidence_unsupported','import_conflict',
  'authentication_required','credentials_changed','instance_not_ready','session_changed','source_unavailable') THEN
  RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $basis$;
REVOKE ALL ON FUNCTION wl_ingestion.read_plan_basis_v1(uuid,text,jsonb,bytea) FROM PUBLIC;
""".replace('DECISION_LOAD', (
        "IF resource IN ('decisions','revisions','heads','authorities') THEN\n  STORED_DECISIONS\n END IF;"
        if scale else "IF resource='decisions' THEN\n  STORED_DECISIONS\n END IF;")).replace(
        ' SCALE_PREQUERY\n', scale_prequery).replace('WITH_CLAUSE', 'WITH RECURSIVE' if scale else 'WITH').replace('SCOPE_DECLARATIONS', declarations_sql).replace('REQUEST_SHAPE', request_shape).replace(
        'LEASE_LOCKS', _PREPARE_LEASE_LOCKS.replace('ROW_LOCK', 'FOR SHARE')).replace(
        'ACTIVE_CHECK', _PREPARE_ACTIVE_CHECK).replace('STAGE_CHECK', _PREPARE_STAGE_CHECK).replace(
        'EXPIRY_INSTANT', _second_sql('held.expires_at')).replace('STORED_DECISIONS', _stored_decisions_sql(closures=closures)).replace(
        'INPUT_ROWS', _BASIS_INPUT_ROWS).replace('DECISION_ROWS', decision_rows).replace(
        'ENTITY_CTES', entity_ctes).replace('ACCEPTED_ROWS', accepted_rows).replace(
        'CONTEXT_ROW', _BASIS_CONTEXT_ROW).replace('PAGE_MAX', str(MAX_PAGE)).replace(
        'ROW_SHAPE', row_shape).replace('ORIGIN_CHECK', _PREPARE_ORIGIN_CHECK)
    return sql


_INITIAL_REVIEW_CANDIDATES = r"""
 IF selected.state='NORMALIZING' AND plan IS NULL THEN
  IF (SELECT pg_catalog.count(DISTINCT (j.value#>>'{candidate,member_id}',
       j.value#>>'{candidate,entity_kind}',j.value#>>'{candidate,local_id}'))
      FROM pg_catalog.jsonb_array_elements(rows) j(value) WHERE j.value->>'type'='target_candidate')<>entity_count
   OR EXISTS (
    WITH ENTITY_CTES eligible AS (
     ENTITY_ROWS
    ), disclosed AS (
     SELECT j.value->'candidate' AS candidate
     FROM pg_catalog.jsonb_array_elements(rows) j(value)
     WHERE j.value->>'type'='target_candidate' AND j.value#>>'{candidate,target,mode}'='existing'
    )
    SELECT 1 FROM eligible e FULL JOIN disclosed d ON e.data->'candidate'=d.candidate
    WHERE e.data IS NULL OR d.candidate IS NULL
   ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 END IF;
""".replace('ENTITY_CTES', _BASIS_ENTITY_CTES.replace('STAGED_FILTER', '').replace(
    'STAGED_EVIDENCE', 'staged->(m.id::text)')).replace(
    'ENTITY_ROWS', _BASIS_ENTITY_ROWS.replace('ENTITY_FILTER', ''))


# Validate the disclosed review against the staged evidence and immutable
# candidate bodies. The READY Plan goes through the existing full validators.
_PREPARE_STREAMS_CASE = r"""  WHEN 'competing_streams' THEN
   competing_count:=competing_count+1;
   IF competing_count=1 THEN competing_row:=row_data; END IF;
"""

_PREPARE_STREAMS_AFTER_LOOP = r"""
 IF competing_count>1 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 IF competing_count=1 THEN
  IF review->>'state'<>'CONFLICT' THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  competing_pairs:=competing_row->'pairs';
  competing_pair_count:=(competing_row->>'pair_count')::bigint;
  IF competing_pair_count<pg_catalog.jsonb_array_length(competing_pairs)
   OR (pg_catalog.jsonb_array_length(competing_pairs)<128
    AND competing_pair_count<>pg_catalog.jsonb_array_length(competing_pairs)) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  IF EXISTS(
   SELECT 1 FROM (
    SELECT j.ordinal,
     ROW(j.value->>'member_id',(j.value->>'local_id')::integer,j.value->>'accepted_revision_id') AS pair_key
    FROM pg_catalog.jsonb_array_elements(competing_pairs) WITH ORDINALITY j(value,ordinal)
   ) cur JOIN (
    SELECT j.ordinal,
     ROW(j.value->>'member_id',(j.value->>'local_id')::integer,j.value->>'accepted_revision_id') AS pair_key
    FROM pg_catalog.jsonb_array_elements(competing_pairs) WITH ORDINALITY j(value,ordinal)
   ) prev ON prev.ordinal=cur.ordinal-1
   WHERE cur.pair_key<=prev.pair_key
  ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  SELECT COALESCE(pg_catalog.jsonb_object_agg(r.revision_id::text,pg_catalog.jsonb_build_object(
    'active',(ah.revision_id IS NOT NULL),'connection_id',conn.connection_id,
    'account_id',rb.claim_id,'kind',sr.kind)),'{}'::jsonb) INTO competing_accepted
  FROM (
   SELECT DISTINCT (p.value->>'accepted_revision_id')::uuid AS revision_id
   FROM pg_catalog.jsonb_array_elements(competing_pairs) p(value)
  ) r
  LEFT JOIN LATERAL (
   SELECT true AS revision_id FROM wl_ingestion.activity_heads h
   WHERE h.tenant_id=tenant AND h.portfolio_id=portfolio AND h.revision_id=r.revision_id AND h.active
   LIMIT 1
  ) ah ON true
  LEFT JOIN LATERAL (
   SELECT pg_catalog.convert_from(l.source_claim_bytes,'UTF8')::jsonb#>>'{source,connection_id}' AS connection_id
   FROM wl_ingestion.lineage l
   WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.source_revision_id=r.revision_id
    AND l.collection='records' ORDER BY l.input_id,l.local_id LIMIT 1
  ) conn ON true
  LEFT JOIN LATERAL (
   SELECT (pg_catalog.convert_from(rb.account_target_bytes,'UTF8')::jsonb->>'id')::uuid AS claim_id
   FROM wl_ingestion.revision_bookings rb
   WHERE rb.tenant_id=tenant AND rb.portfolio_id=portfolio AND rb.revision_id=r.revision_id LIMIT 1
  ) rb ON true
  LEFT JOIN LATERAL (
   SELECT pg_catalog.convert_from(sr.typed_bytes,'UTF8')::jsonb->>'kind' AS kind
   FROM wl_ingestion.source_revisions sr
   WHERE sr.tenant_id=tenant AND sr.portfolio_id=portfolio AND sr.id=r.revision_id
  ) sr ON true;
  FOR competing_pair IN SELECT p.value FROM pg_catalog.jsonb_array_elements(competing_pairs) p(value) LOOP
   SELECT j.value INTO incoming_fact
   FROM pg_catalog.jsonb_array_elements(rows) j(value)
   WHERE j.value->>'type'='fact' AND j.value->>'member_id'=competing_pair->>'member_id'
    AND j.value->>'collection'='records' AND j.value->>'local_id'=competing_pair->>'local_id' LIMIT 1;
   IF incoming_fact IS NULL OR incoming_fact->'required_decision'='null'::jsonb THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   incoming_record:=staged->(competing_pair->>'member_id')->'records'->((competing_pair->>'local_id')::integer);
   IF incoming_record IS NULL OR incoming_record->>'record_type'<>'activity' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   SELECT m.connection_id INTO competing_member_connection FROM wl_ingestion.members m
   WHERE m.tenant_id=tenant AND m.portfolio_id=portfolio AND m.set_id=selected.id
    AND m.id=(competing_pair->>'member_id')::uuid;
   SELECT (mm.value->'target'->>'id')::uuid INTO competing_incoming_account
   FROM pg_catalog.jsonb_array_elements(COALESCE(decisions->'mappings','[]'::jsonb)) mm(value)
   WHERE mm.value->>'member_id'=competing_pair->>'member_id' AND mm.value->>'entity_kind'='account'
    AND mm.value->>'local_id'=incoming_record->>'source_account_local_id' LIMIT 1;
   competing_entry:=competing_accepted->(competing_pair->>'accepted_revision_id');
   IF competing_entry IS NULL OR NOT COALESCE((competing_entry->>'active')::boolean,false)
    OR competing_entry->>'connection_id' IS NULL OR competing_entry->>'account_id' IS NULL
    OR competing_entry->>'kind' IS NULL
    OR competing_entry->>'connection_id' IS DISTINCT FROM competing_pair->>'connection_id'
    OR competing_member_connection::text IS NOT DISTINCT FROM competing_pair->>'connection_id'
    OR competing_entry->>'connection_id'=competing_member_connection::text
    OR competing_incoming_account::text IS DISTINCT FROM competing_pair->>'account_id'
    OR competing_entry->>'account_id' IS DISTINCT FROM competing_pair->>'account_id'
    OR incoming_record->>'kind' IS DISTINCT FROM competing_entry->>'kind' THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  END LOOP;
 END IF;
"""

_PREPARE_STREAMS_DECLARATIONS = (" competing_count integer:=0;competing_row jsonb;competing_pairs jsonb;"
    "competing_pair jsonb;competing_accepted jsonb;competing_entry jsonb;"
    "competing_member_connection uuid;competing_incoming_account uuid;incoming_fact jsonb;"
    "incoming_record jsonb;competing_pair_count bigint;\n")

_PREPARE_REVIEW_ROWS = r"""
 FOR stage IN SELECT g.member_id,g.minimal_bytes,g.digest FROM wl_ingestion.stages g
  JOIN wl_ingestion.members m ON (m.tenant_id,m.portfolio_id,m.set_id,m.id,m.stage_digest)=
   (g.tenant_id,g.portfolio_id,g.set_id,g.member_id,g.digest)
  WHERE g.tenant_id=tenant AND g.portfolio_id=portfolio AND g.set_id=selected.id LOOP
  evidence:=pg_catalog.convert_from(stage.minimal_bytes,'UTF8')::jsonb;
  staged:=pg_catalog.jsonb_set(staged,ARRAY[stage.member_id::text],evidence);
  entity_count:=entity_count+pg_catalog.jsonb_array_length(evidence->'accounts')
   +pg_catalog.jsonb_array_length(evidence->'assets')+pg_catalog.jsonb_array_length(evidence->'issuers');
  fact_count:=fact_count+pg_catalog.jsonb_array_length(evidence->'records')
   +pg_catalog.jsonb_array_length(evidence->'coverage')+pg_catalog.jsonb_array_length(evidence->'snapshots')
   +CASE WHEN evidence->'membership'='null'::jsonb THEN 0 ELSE 1 END;
 END LOOP;
 FOR item IN SELECT j.value,j.ordinal FROM pg_catalog.jsonb_array_elements(rows) WITH ORDINALITY j(value,ordinal) LOOP
  row_data:=item.value;
  IF row_data->>'ordinal'<>(item.ordinal-1)::text THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  CASE row_data->>'type'
  WHEN 'member' THEN
   key:=row_data#>>'{member,id}';
   IF seen_members ? key OR NOT EXISTS (
    SELECT 1 FROM wl_ingestion.members m WHERE m.tenant_id=tenant AND m.portfolio_id=portfolio
     AND m.set_id=selected.id AND m.id=key::uuid AND row_data->'member'=MEMBER_RESULT
   ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   seen_members:=pg_catalog.jsonb_set(seen_members,ARRAY[key],'true'::jsonb);
  WHEN 'source_entity' THEN
   collection:=CASE row_data->>'entity_kind' WHEN 'account' THEN 'accounts' WHEN 'instrument' THEN 'assets' ELSE 'issuers' END;
   source:=staged->(row_data->>'member_id')->collection->((row_data->>'local_id')::integer);
   key:=(row_data->>'member_id')||':'||(row_data->>'entity_kind')||':'||(row_data->>'local_id');
   IF source IS DISTINCT FROM row_data->'source' OR seen_entities ? key THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   seen_entities:=pg_catalog.jsonb_set(seen_entities,ARRAY[key],'true'::jsonb);
   disclosed_entities:=disclosed_entities+1;
  WHEN 'fact' THEN
   evidence:=staged->(row_data->>'member_id');
   collection:=row_data->>'collection';
   source:=CASE WHEN collection='membership' AND row_data->>'local_id'='0' THEN evidence->'membership'
    WHEN collection<>'membership' THEN evidence->collection->((row_data->>'local_id')::integer) END;
   key:=(row_data->>'member_id')||':'||collection||':'||(row_data->>'local_id');
   IF source IS NULL OR source='null'::jsonb OR seen_facts ? key OR
    (CASE WHEN collection='records' THEN pg_catalog.jsonb_build_array(row_data->'record',row_data->'scope')
      IS DISTINCT FROM pg_catalog.jsonb_build_array(source,NULL)
     ELSE pg_catalog.jsonb_build_array(row_data->'record',row_data->'scope')
      IS DISTINCT FROM pg_catalog.jsonb_build_array(NULL,source) END) OR
    (review->>'state'='READY' AND (row_data->>'action'='conflict' OR row_data->'required_decision'<>'null'::jsonb)) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   seen_facts:=pg_catalog.jsonb_set(seen_facts,ARRAY[key],'true'::jsonb);
   disclosed_facts:=disclosed_facts+1;
  WHEN 'target_candidate' THEN
   candidate:=row_data->'candidate';target:=candidate->'target';kind:=candidate->>'entity_kind';
   local_id:=candidate->>'local_id';
   evidence:=staged->(candidate->>'member_id');
   source:=evidence->CASE kind WHEN 'account' THEN 'accounts' WHEN 'instrument' THEN 'assets' ELSE 'issuers' END
    ->(local_id::integer);
   key:=(candidate->>'member_id')||':'||kind||':'||local_id||':'||(target->>'mode')||':'||
    (target->>'id')||':'||(target->>'version');
   IF source IS NULL OR seen_candidates ? key OR target->>'version' IS DISTINCT FROM
    pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(candidate->'body')),'hex') THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   seen_candidates:=pg_catalog.jsonb_set(seen_candidates,ARRAY[key],'true'::jsonb);
   identity:=pg_catalog.jsonb_build_object('tenant_id',tenant::text,'portfolio_id',portfolio::text,'kind',kind,'value',target->>'id');
   IF candidate->'body'->'id' IS DISTINCT FROM identity THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
   IF target->>'mode'='proposed' THEN
    SELECT COALESCE(pg_catalog.jsonb_object_agg((j.value->>'entity_kind')||':'||(j.value->>'local_id'),j.value->'target'),
     '{}'::jsonb) INTO refs FROM pg_catalog.jsonb_array_elements(COALESCE(plan->'mappings','[]'::jsonb)) j(value)
     WHERE j.value->'member_id'=candidate->'member_id';
    IF kind='instrument' AND source->'issuer_local_id'<>'null'::jsonb THEN
     key:='issuer:'||(source->>'issuer_local_id');
     IF NOT refs ? key THEN
      SELECT count(*),(pg_catalog.array_agg(j.value->'candidate'->'target'))[1] INTO matches,issuer_target
       FROM pg_catalog.jsonb_array_elements(rows) j(value)
       WHERE j.value->>'type'='target_candidate' AND j.value#>'{candidate,member_id}'=candidate->'member_id'
       AND j.value#>>'{candidate,entity_kind}'='issuer' AND j.value#>'{candidate,local_id}'=source->'issuer_local_id'
       AND j.value#>'{candidate,target,id}'=candidate#>'{body,issuer,value}';
      IF matches<>1 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_mapping_required'; END IF;
      refs:=pg_catalog.jsonb_set(refs,ARRAY[key],issuer_target);
     END IF;
    END IF;
    PROPOSED_BODY
    IF body IS DISTINCT FROM candidate->'body' THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   ELSE
    CASE kind
    WHEN 'account' THEN
     SELECT e.body INTO body FROM wl_pg.accounts e WHERE e.tenant_id=tenant AND e.portfolio_id=portfolio
      AND e.id=(target->>'id')::uuid AND e.version=target->>'version';
    WHEN 'issuer' THEN
     SELECT e.body INTO body FROM wl_pg.issuers e WHERE e.tenant_id=tenant AND e.portfolio_id=portfolio
      AND e.id=(target->>'id')::uuid AND e.version=target->>'version';
    ELSE
     SELECT e.body INTO body FROM wl_pg.instruments e WHERE e.tenant_id=tenant AND e.portfolio_id=portfolio
      AND e.id=(target->>'id')::uuid AND e.version=target->>'version';
    END CASE;
    IF body IS DISTINCT FROM candidate->'body' THEN
     RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
   END IF;
   IF kind='account' AND (body->'category',body->'role') IS DISTINCT FROM (source->'category',source->'role') OR
    kind='issuer' AND body->'label' IS DISTINCT FROM source->'label' OR
    kind='instrument' AND (
     (body->'kind',body->'currency',body->'ticker',body->'mic',body->'symbol',body->'network',
      body->'settlement_identity') IS DISTINCT FROM (source->'kind',source->'currency',source->'ticker',source->'mic',
      CASE WHEN source->>'kind' IN ('CASH','SECURITY') THEN 'null'::jsonb ELSE source->'symbol' END,
      source->'network',CASE WHEN source->>'kind'='CRYPTO' AND source->'settlement_identity'='null'::jsonb
       THEN source->'network' ELSE source->'settlement_identity' END) OR
     CASE WHEN source->'identifier'<>'null'::jsonb THEN NOT EXISTS(
      SELECT 1 FROM pg_catalog.jsonb_array_elements(body->'identifiers') j(value) WHERE j.value->'value'=source->'identifier')
     ELSE (SELECT pg_catalog.jsonb_agg(j.value ORDER BY j.value->>'scheme' COLLATE "C",j.value->>'value' COLLATE "C")
      FROM pg_catalog.jsonb_array_elements(body->'identifiers') j(value)) IS DISTINCT FROM
      (SELECT pg_catalog.jsonb_agg(j.value ORDER BY j.value->>'scheme' COLLATE "C",j.value->>'value' COLLATE "C")
      FROM pg_catalog.jsonb_array_elements(source->'identifiers') j(value)) END) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  WHEN 'authority' THEN
   authority:=row_data->'authority';
   IF NOT COALESCE((decisions->'authorities') @> pg_catalog.jsonb_build_array(authority),false) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
   authority_left:=NULL;authority_right:=NULL;
   FOREACH side IN ARRAY ARRAY['left','right'] LOOP
    reference:=authority->side;resolved:=NULL;
    IF reference->>'form'='accepted' THEN
     resolved:=(reference->>'accepted_revision_id')::uuid;
     IF NOT EXISTS(SELECT 1 FROM wl_ingestion.source_revisions r
      WHERE r.tenant_id=tenant AND r.portfolio_id=portfolio AND r.id=resolved) THEN
      RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    ELSIF reference->>'form'='incoming' AND plan IS NOT NULL THEN
     SELECT (j.value->>'accepted_revision_id')::uuid INTO resolved
     FROM pg_catalog.jsonb_array_elements(plan->'facts') j(value)
     WHERE (j.value->'member_id',j.value->'collection',j.value->'local_id')=
      (reference->'member_id',reference->'collection',reference->'local_id');
     IF resolved IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
    END IF;
    IF side='left' THEN authority_left:=resolved; ELSE authority_right:=resolved; END IF;
   END LOOP;
   prior_link:=NULL;
   IF authority_left IS NOT NULL AND (authority_right IS NOT NULL OR authority->'right'='null'::jsonb) THEN
    SELECT a.* INTO prior_link FROM wl_ingestion.authority_links a
    WHERE a.tenant_id=tenant AND a.portfolio_id=portfolio AND
     ((a.left_revision_id=authority_left AND a.right_revision_id IS NOT DISTINCT FROM authority_right)
      OR (authority_right IS NOT NULL AND a.left_revision_id=authority_right AND a.right_revision_id=authority_left))
    ORDER BY a.revision DESC LIMIT 1;
   END IF;
   IF (row_data->>'prior_link_id',row_data->>'prior_link_revision',row_data->>'prior_choice') IS DISTINCT FROM
    (prior_link.id::text,prior_link.revision::text,prior_link.decision_kind) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  ELSE NULL;
  END CASE;
 END LOOP;
 IF disclosed_entities<>entity_count OR (plan IS NOT NULL AND disclosed_facts<>fact_count) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 -- Diagnostics are a multiset of the exact admitted, member-scoped values.
 IF EXISTS (
  WITH disclosed AS (
   SELECT j.value->>'member_id' AS member_id,j.value->'diagnostic' AS diagnostic,pg_catalog.count(*) AS copies
   FROM pg_catalog.jsonb_array_elements(rows) j(value) WHERE j.value->>'type'='diagnostic'
   GROUP BY 1,2
  ), admitted AS (
   SELECT m.key AS member_id,d.value AS diagnostic,pg_catalog.count(*) AS copies
   FROM pg_catalog.jsonb_each(staged) m(key,value)
   CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.value#>'{provenance,diagnostics}') d(value)
   GROUP BY 1,2
  )
  SELECT 1 FROM admitted a FULL JOIN disclosed d USING (member_id,diagnostic)
  WHERE a.copies IS DISTINCT FROM d.copies
 ) THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 INITIAL_REVIEW_CANDIDATES
 IF plan IS NOT NULL THEN
  -- Bind the visible action and revision to the executable effect for each fact.
  IF (SELECT pg_catalog.jsonb_agg(j.value-ARRAY['type','ordinal','record','scope','required_decision']
       ORDER BY j.value->>'member_id',j.value->>'collection',j.value->>'local_id')
      FROM pg_catalog.jsonb_array_elements(rows) j(value) WHERE j.value->>'type'='fact') IS DISTINCT FROM
     (SELECT pg_catalog.jsonb_agg(j.value-ARRAY['economic_group_id','financial_digest','parent_revision_id']
       ORDER BY j.value->>'member_id',j.value->>'collection',j.value->>'local_id')
      FROM pg_catalog.jsonb_array_elements(plan->'facts') j(value)) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  FOR item IN SELECT * FROM (VALUES ('mapping','mappings'),('authority','authorities'),('parent','parents'),
    ('effect','facts'),('head','heads')) r(kind,collection) LOOP
   IF (SELECT COALESCE(pg_catalog.jsonb_agg(j.value->item.kind ORDER BY j.ordinal),'[]'::jsonb)
    FROM pg_catalog.jsonb_array_elements(rows) WITH ORDINALITY j(value,ordinal) WHERE j.value->>'type'=item.kind)
     IS DISTINCT FROM plan->item.collection THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  END LOOP;
  FOR candidate IN SELECT j.value FROM pg_catalog.jsonb_array_elements(plan->'mappings') j(value) LOOP
   target:=candidate->'target';
   key:=(candidate->>'member_id')||':'||(candidate->>'entity_kind')||':'||(candidate->>'local_id')||':'||
    (target->>'mode')||':'||(target->>'id')||':'||(target->>'version');
   IF NOT seen_candidates ? key THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
  END LOOP;
 END IF;
""".replace('PROPOSED_BODY', _ENTITY_BODY_SQL.replace('p_tenant', 'tenant').replace('p_portfolio', 'portfolio')).replace(
    'INITIAL_REVIEW_CANDIDATES', _INITIAL_REVIEW_CANDIDATES).replace(
    'MEMBER_RESULT', _MEMBER_RESULT_SQL.replace('SET_CLEANUP_STATE', 'selected.cleanup_state'))


_PREPARE_CLOSURES_SQL = r"""
 IF review->>'state'='NEEDS_MAPPING' THEN
  IF EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(rows) j(value)
            WHERE j.value->>'type' IN ('absent_account','closure_refused')) THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 ELSE
  closure_mappings:=COALESCE(plan->'mappings',decisions->'mappings');
  WITH holdings AS MATERIALIZED (CURRENT_HOLDINGS),
  accounts AS (HOLDINGS_ACCOUNTS),
  coverage AS MATERIALIZED (
   SELECT m.key AS member_id,g.value->'account_local_id' AS local_id,
    m.value#>'{provenance,evidence_at}' AS evidence_at,
    (m.value#>>'{provenance,evidence_at,token}')::timestamptz AS evidence_clock,
    member.connection_id,
    (SELECT array_agg((p.value#>>'{target,id}')::uuid)
     FROM pg_catalog.jsonb_array_elements(closure_mappings) p(value)
     WHERE p.value->>'member_id'=m.key AND p.value->>'entity_kind'='account'
      AND p.value->'local_id'=g.value->'account_local_id') AS mapped_accounts
   FROM pg_catalog.jsonb_each(staged) m(key,value)
   JOIN wl_ingestion.members member ON (member.tenant_id,member.portfolio_id,member.set_id,member.id)=
    (tenant,portfolio,selected.id,m.key::uuid)
   CROSS JOIN LATERAL pg_catalog.jsonb_array_elements(m.value->'coverage') g(value)
   WHERE g.value->>'kind'='holdings'
  ), closing_member AS (
   SELECT DISTINCT ON (g.connection_id) g.connection_id,g.member_id,g.evidence_at
    FROM coverage g ORDER BY g.connection_id,g.evidence_clock DESC,g.member_id COLLATE "C" DESC
  ), answers AS (
   SELECT j.value,j.ordinal FROM pg_catalog.jsonb_array_elements(decisions->'closures')
    WITH ORDINALITY j(value,ordinal)
  ), absent AS (
   SELECT a.*,c.member_id,c.evidence_at,
    CASE WHEN a.head_count<=64 THEN COALESCE(ans.value->>'choice','keep') ELSE 'keep' END AS choice
   FROM accounts a JOIN closing_member c USING(connection_id)
   LEFT JOIN answers ans ON a.account_id=(ans.value->>'account_id')::uuid
   WHERE a.connection_count=1 AND a.all_pinned AND NOT a.closed AND NOT EXISTS(
    SELECT 1 FROM coverage g WHERE g.mapped_accounts[1]=a.account_id)
  ), expected_rows AS (
   SELECT row_number() OVER (ORDER BY a.account_id) AS ordinal,
    pg_catalog.jsonb_build_object('type','absent_account','account_id',a.account_id::text,
     'account_version',a.account_version,'label',a.label,'connection_id',a.connection_id::text,
     'last_snapshot_at',a.as_of,'position_count',a.position_count,'head_count',a.head_count,
     'heads',a.heads,'choice',a.choice) AS value
   FROM absent a
  ), actual_rows AS (
   SELECT row_number() OVER (ORDER BY j.ordinal) AS ordinal,j.value-'ordinal' AS value
   FROM pg_catalog.jsonb_array_elements(rows) WITH ORDINALITY j(value,ordinal)
   WHERE j.value->>'type'='absent_account'
  ), refused AS (
   SELECT COALESCE(pg_catalog.jsonb_agg(ans.value ORDER BY ans.ordinal),'[]'::jsonb) AS value
   FROM answers ans LEFT JOIN absent a ON a.account_id=(ans.value->>'account_id')::uuid
   WHERE a.account_id IS NULL OR (ans.value->>'choice'='close' AND a.head_count>64)
  )
  SELECT EXISTS (SELECT 1 FROM coverage g WHERE pg_catalog.cardinality(g.mapped_accounts) IS DISTINCT FROM 1)
    OR EXISTS (SELECT 1 FROM expected_rows x FULL JOIN actual_rows y USING (ordinal)
      WHERE x.value IS DISTINCT FROM y.value)
    OR refused.value IS DISTINCT FROM (
      SELECT COALESCE(pg_catalog.jsonb_agg(j.value->'closure' ORDER BY j.ordinal),'[]'::jsonb)
      FROM pg_catalog.jsonb_array_elements(rows) WITH ORDINALITY j(value,ordinal)
      WHERE j.value->>'type'='closure_refused')
    OR (review->>'state'='READY' AND refused.value<>'[]'::jsonb)
    OR (plan IS NOT NULL AND COALESCE(plan->'closures','[]'::jsonb) IS DISTINCT FROM (
     SELECT COALESCE(pg_catalog.jsonb_agg(pg_catalog.jsonb_build_object(
      'account_id',a.account_id::text,'account_version',a.account_version,'connection_id',a.connection_id::text,
      'closing_member_id',a.member_id,'closing_time',a.evidence_at,'heads',a.heads)
      ORDER BY a.account_id),'[]'::jsonb) FROM absent a WHERE a.choice='close'))
    OR EXISTS (
     SELECT 1 FROM pg_catalog.jsonb_array_elements(plan->'facts') f(value)
     CROSS JOIN LATERAL pg_catalog.jsonb_array_elements_text(
      staged->(f.value->>'member_id')->'snapshots'->((f.value->>'local_id')::integer)->'coverage_local_ids') loc(id)
     JOIN coverage g ON g.member_id=f.value->>'member_id' AND g.local_id=
      staged->g.member_id->'coverage'->(loc.id::integer)->'account_local_id'
     JOIN accounts a ON a.account_id=g.mapped_accounts[1]
     WHERE f.value->>'collection'='snapshots' AND f.value->>'action' NOT IN ('duplicate','historical')
      AND staged->g.member_id->'coverage'->(loc.id::integer)->>'kind'='holdings'
      AND a.closed_at IS NOT NULL AND g.evidence_clock<=a.closed_at),
   EXISTS (SELECT 1 FROM absent a WHERE a.position_count>2147483647 OR a.head_count>2147483647),
   EXISTS (SELECT 1 FROM holdings h WHERE h.connection_id IS NULL)
  INTO closure_mismatch,closure_limit,closure_basis_invalid FROM refused;
  IF closure_basis_invalid THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
  IF closure_limit THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
  IF closure_mismatch THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 END IF;
"""


def prepare_preview_ddl(*, closures=False, scale=False, streams=False):
    """Render the checked preview write with no accepted-fact mutation."""
    from ..ingestion.contracts import MAX_SET, definition
    if streams and not (closures and scale):
        raise ValueError("streams requires closures and scale")
    profile = 'live' if streams else 'scale' if scale else 'closures' if closures else 'r7'
    request_shape = _MinimalScalarPredicate(profile=profile).compile(
        'p_request', definition('PreparePreviewRequest', 'wire', profile=profile), 'wire')
    if scale:
        bundle_shape = _review_bundle_shape_sql(profile)
    else:
        bundle_shape = _MinimalScalarPredicate(profile=profile).compile(
            'payload', definition('ReviewBundle', 'wire', profile=profile), 'wire')
    declarations, review_rows = _PREPARE_SCOPE_DECLARATIONS, _PREPARE_REVIEW_ROWS
    if scale:
        declarations += " shape_status integer;\n"
    if streams:
        declarations += _PREPARE_STREAMS_DECLARATIONS
        review_rows = review_rows.replace("  ELSE NULL;\n  END CASE;\n", _PREPARE_STREAMS_CASE + "  ELSE NULL;\n  END CASE;\n", 1)
        review_rows = review_rows.replace(" END LOOP;\n IF disclosed_entities<>entity_count", " END LOOP;\n" + _PREPARE_STREAMS_AFTER_LOOP + " IF disclosed_entities<>entity_count", 1)
    if closures:
        declarations += " closure_mappings jsonb;closure_mismatch boolean;closure_limit boolean;closure_basis_invalid boolean;\n"
        review_rows += (_scale_prepare_closures_sql('tenant', 'portfolio') if scale else
                        _PREPARE_CLOSURES_SQL.replace(
                            'CURRENT_HOLDINGS', _current_holdings_sql('tenant', 'portfolio')).replace(
                            'HOLDINGS_ACCOUNTS', _HOLDINGS_ACCOUNTS_SQL))
    sql = r"""
CREATE FUNCTION wl_ingestion.prepare_preview_v1(p_worker uuid,p_token text,p_request jsonb,p_bytes bytea)
RETURNS jsonb LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $prepare$
DECLARE
 SCOPE_DECLARATIONS
 payload jsonb;cursor integer;depth integer:=0;quoted boolean:=false;escaped boolean:=false;current_byte integer;
 review jsonb;plan jsonb;rows jsonb;stage record;item record;row_data jsonb;
 authority jsonb;reference jsonb;side text;resolved uuid;authority_left uuid;authority_right uuid;
 prior_link wl_ingestion.authority_links%ROWTYPE;
 candidate jsonb;target jsonb;issuer_target jsonb;source jsonb;identity jsonb;issuer jsonb;refs jsonb;body jsonb;evidence jsonb;
 staged jsonb:='{}'::jsonb;seen_members jsonb:='{}'::jsonb;
 seen_entities jsonb:='{}'::jsonb;seen_facts jsonb:='{}'::jsonb;seen_candidates jsonb:='{}'::jsonb;
 entity_count integer:=0;fact_count integer:=0;disclosed_entities integer:=0;disclosed_facts integer:=0;matches integer;
 kind text;local_id text;collection text;key text;code text;request_digest text;ack jsonb;result_revision bigint;
 review_bytes bytea;plan_bytes bytea;preview_id uuid;preview wl_ingestion.previews%ROWTYPE;
BEGIN
 IF NOT REQUEST_SHAPE OR p_request->>'work_kind'<>'prepare' OR p_request->'member_id'<>'null'::jsonb OR
  p_bytes IS NULL OR pg_catalog.octet_length(p_bytes)<>(p_request->>'payload_bytes')::integer THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid'); END IF;
 guard:=wl_ingestion._guard_worker_v1(p_worker,p_token,p_request);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 LEASE_LOCKS
 IF (p_request->>'expected_set_revision',p_request->>'accepted_generation',p_request->>'mapping_generation',
  p_request->>'control_generation') IS DISTINCT FROM
  (held.prepare_set_revision::text,held.prepare_accepted_generation::text,held.prepare_mapping_generation::text,
   held.prepare_control_generation::text) OR
  (root.accepted_generation,root.mapping_generation,root.control_generation) IS DISTINCT FROM
  (held.prepare_accepted_generation,held.prepare_mapping_generation,held.prepare_control_generation) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 IF pg_catalog.encode(pg_catalog.sha256(p_bytes),'hex')<>p_request->>'bundle_digest' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_request)),'hex');
 IF held.state='finished' THEN
  IF held.last_request_id IS DISTINCT FROM (p_request->>'request_id')::uuid OR n>=selected.expires_at THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  IF held.last_request_digest IS DISTINCT FROM request_digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict'; END IF;
  ack:=pg_catalog.convert_from(held.last_result_bytes,'UTF8')::jsonb;
  SELECT * INTO preview FROM wl_ingestion.previews WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id
   AND id=(ack->>'preview_id')::uuid FOR SHARE;
  IF preview.id IS NULL OR preview.set_revision<>selected.revision OR selected.state IS DISTINCT FROM ack->>'state' OR
   preview.review_digest IS DISTINCT FROM ack->>'review_digest' OR preview.plan_digest IS DISTINCT FROM ack->>'plan_digest'
   OR n>=preview.expires_at THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  STAGE_CHECK
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',ack||pg_catalog.jsonb_build_object('outcome','already_prepared'));
 END IF;
 ACTIVE_CHECK
 STAGE_CHECK
 STORED_DECISIONS
 BYTE_CHECK
 IF NOT BUNDLE_SHAPE THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 review:=payload->'review';plan:=NULLIF(payload->'plan','null'::jsonb);rows:=review#>'{content,rows}';
 IF selected.state='NORMALIZING' AND review->>'state'='READY' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_mapping_required'; END IF;
 preview_id:=(review->>'id')::uuid;
 result_revision:=selected.revision+CASE WHEN review->>'state'='READY' THEN 1 ELSE 0 END;
 IF (review->>'set_id',review->>'set_revision',review->>'accepted_generation',review->>'mapping_generation',
  review->>'control_generation') IS DISTINCT FROM
  (selected.id::text,result_revision::text,root.accepted_generation::text,root.mapping_generation::text,
   root.control_generation::text) OR (review#>>'{expires_at,token}')::timestamptz IS DISTINCT FROM selected.expires_at THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 IF review->>'content_digest' IS DISTINCT FROM pg_catalog.encode(
  pg_catalog.sha256(wl_ingestion._canonical_v1(review->'content')),'hex') OR
  (plan IS NOT NULL)<>(review->>'state'='READY') THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 plan_bytes:=CASE WHEN plan IS NOT NULL THEN wl_ingestion._canonical_v1(plan) END;
 IF review->>'plan_digest' IS DISTINCT FROM pg_catalog.encode(pg_catalog.sha256(plan_bytes),'hex') OR
  (plan IS NOT NULL AND (plan->>'preview_id' IS DISTINCT FROM review->>'id' OR
   plan->'expires_at' IS DISTINCT FROM review->'expires_at' OR
   plan->>'review_content_digest' IS DISTINCT FROM review->>'content_digest')) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 REVIEW_ROWS
 review_bytes:=wl_ingestion._canonical_v1(review);
 IF HELD_BYTES+pg_catalog.octet_length(review_bytes)+COALESCE(pg_catalog.octet_length(plan_bytes),0)>selected.reserved_bytes THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
 n:=wl_identity._clock_timestamp_v1();
 ORIGIN_CHECK
 ACTIVE_CHECK
 UPDATE wl_ingestion.sets SET state=review->>'state',revision=result_revision,
  prepare_session_digest=NULL,prepare_credential_version=NULL
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
 INSERT INTO wl_ingestion.previews(tenant_id,portfolio_id,id,set_id,set_revision,decision_revision,plan_bytes,plan_digest,
  expected_accepted_generation,expected_mapping_generation,expected_control_generation,incarnation,restore_epoch,realm_digest,
  expires_at,created_at,purge_at,review_bytes,review_digest)
 VALUES(tenant,portfolio,preview_id,selected.id,result_revision,COALESCE(decision.revision,0),plan_bytes,review->>'plan_digest',
  root.accepted_generation,root.mapping_generation,root.control_generation,selected.incarnation,selected.restore_epoch,
  selected.realm_digest,selected.expires_at,n,selected.expires_at,review_bytes,
  pg_catalog.encode(pg_catalog.sha256(review_bytes),'hex'));
 IF plan IS NOT NULL THEN PERFORM wl_ingestion._references_v1(tenant,portfolio,preview_id); END IF;
 n:=wl_identity._clock_timestamp_v1();
 ORIGIN_CHECK
 IF n IS NULL OR NOT pg_catalog.isfinite(n) OR n>=held.expires_at OR n>=selected.expires_at THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 ack:=pg_catalog.jsonb_build_object('version',1,'job_id',held.id::text,'fence',held.fence::text,
  'preview_id',preview_id::text,'review_digest',pg_catalog.encode(pg_catalog.sha256(review_bytes),'hex'),
  'plan_digest',review->'plan_digest','set_revision',result_revision::text,'state',review->'state','outcome','prepared');
 UPDATE wl_ingestion.leases SET state='finished',last_request_id=(p_request->>'request_id')::uuid,
  last_request_digest=request_digest,last_result_bytes=wl_ingestion._canonical_v1(ack)
 WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=held.id;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',ack);
EXCEPTION WHEN SQLSTATE '22023' THEN
 code:=SQLERRM;
 IF code NOT IN ('import_invalid','import_limit','import_stale','import_expired','import_evidence_unsupported','import_conflict',
  'import_mapping_required','authentication_required','credentials_changed','instance_not_ready','session_changed','source_unavailable') THEN
  RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN unique_violation THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_conflict');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $prepare$;
REVOKE ALL ON FUNCTION wl_ingestion.prepare_preview_v1(uuid,text,jsonb,bytea) FROM PUBLIC;
"""
    if scale:
        check = (" IF NOT BUNDLE_SHAPE THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;\n")
        if check not in sql:
            raise AssertionError('prepare bundle shape check missing')
        sql = sql.replace(check, bundle_shape +
            " IF shape_status<>0 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;\n", 1)
        plan_call = " IF plan IS NOT NULL THEN PERFORM wl_ingestion._references_v1(tenant,portfolio,preview_id); END IF;\n"
        if plan_call not in sql:
            raise AssertionError('prepare plan call missing')
        sql = sql.replace(plan_call,
            " IF plan IS NOT NULL THEN PERFORM wl_ingestion._validate_plan_v1(tenant,portfolio,selected.id,plan_bytes);\n"
            "  PERFORM wl_ingestion._references_v1(tenant,portfolio,preview_id); END IF;\n", 1)
    return sql.replace('SCOPE_DECLARATIONS', declarations).replace('REQUEST_SHAPE', request_shape).replace(
        'LEASE_LOCKS', _PREPARE_LEASE_LOCKS.replace('ROW_LOCK', 'FOR UPDATE')).replace(
        'ACTIVE_CHECK', _PREPARE_ACTIVE_CHECK).replace('STAGE_CHECK', _PREPARE_STAGE_CHECK).replace(
        'STORED_DECISIONS', _stored_decisions_sql(closures=closures)).replace('BYTE_CHECK', _checked_bytes_sql(MAX_SET)).replace(
        'BUNDLE_SHAPE', bundle_shape).replace('REVIEW_ROWS', review_rows).replace(
        'HELD_BYTES', _HELD_BYTES_SQL).replace('ORIGIN_CHECK', _PREPARE_ORIGIN_CHECK)


# The normalize job ID of a held attempt: its member's database-built context.
_ATTEMPT_JOB_SQL = "pg_catalog.convert_from(m.context_bytes,'UTF8')::jsonb->>'job_id'"


def _NATIVE_REFUSAL_SQL(lease: str, member: str) -> str:
    # SQL built the context. No worker may launch this kind while this rule exists.
    return f"""({lease}.work_kind='normalize' AND {lease}.state='finished' AND
     {lease}.raw_slot='held' AND {lease}.token_digest IS NOT NULL AND
     {lease}.cleanup_proof_bytes IS NULL AND {member}.state='rejected' AND
     {member}.error_code='import_evidence_unsupported' AND
     pg_catalog.convert_from({member}.context_bytes,'UTF8')::jsonb->>'payload_kind'='native_discovery_v1') IS TRUE"""


# cleanup_set_v1 accounts for each raw slot held by a fenced normalize attempt,
# releases it once, and purges the set's transient rows only when none is left.
CLEANUP_SET_DDL = r"""
CREATE FUNCTION wl_ingestion.cleanup_set_v1(p_worker uuid,p_token text,p_request jsonb,p_bytes bytea) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $cleanup$
DECLARE guard jsonb;selected wl_ingestion.sets%ROWTYPE;held wl_ingestion.leases%ROWTYPE;attempt record;
 tenant uuid;portfolio uuid;scopes integer;n timestamptz;request_digest text;code text;ack jsonb;proofs jsonb;
 released integer:=0;waiting integer:=0;changed integer;outcome text;
BEGIN
 IF p_bytes IS NOT NULL OR pg_catalog.jsonb_typeof(p_request) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_request) ORDER BY 1)<>ARRAY['cleanup_proofs','credential_epoch','fence',
   'job_id','member_id','realm_digest','request_id','set_id','version','work_kind']::text[] OR
  p_request->'version' IS DISTINCT FROM '1'::jsonb OR p_request->'work_kind' IS DISTINCT FROM '"cleanup"'::jsonb OR
  p_request->'member_id' IS DISTINCT FROM 'null'::jsonb OR
  pg_catalog.jsonb_typeof(p_request->'fence')<>'string' OR (p_request->>'fence') COLLATE "C" !~ '^[1-9][0-9]{0,17}$' OR
  pg_catalog.jsonb_typeof(p_request->'job_id')<>'string' OR (p_request->>'job_id') COLLATE "C" !~ 'UUID_RE' OR
  p_request->>'job_id'='00000000-0000-0000-0000-000000000000' OR
  pg_catalog.jsonb_typeof(p_request->'set_id')<>'string' OR (p_request->>'set_id') COLLATE "C" !~ 'UUID_RE' OR
  p_request->>'set_id'='00000000-0000-0000-0000-000000000000' OR
  pg_catalog.jsonb_typeof(p_request->'request_id')<>'string' OR (p_request->>'request_id') COLLATE "C" !~ 'UUID_RE' OR
  p_request->>'request_id'='00000000-0000-0000-0000-000000000000' OR PROOFS_SHAPE THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_worker_v1(p_worker,p_token,p_request);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 -- The live-lease and selection rechecks rely on READ COMMITTED snapshots.
 IF pg_catalog.current_setting('transaction_isolation')<>'read committed' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 request_digest:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(p_request)),'hex');
 -- Scope comes from the stored set, never from the worker.
 SELECT pg_catalog.count(*),(pg_catalog.array_agg(x.tenant_id))[1],(pg_catalog.array_agg(x.portfolio_id))[1]
  INTO scopes,tenant,portfolio FROM wl_ingestion.sets x WHERE x.id=(p_request->>'set_id')::uuid;
 IF scopes<>1 THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 -- Raw quota rows, then storage quota rows, precede the root (finish and _purge_v1
 -- each take one of these pairs in the same order).
 PERFORM 1 FROM wl_ingestion.instance_budgets WHERE bucket='raw' FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.quotas WHERE tenant_id=tenant AND portfolio_id=portfolio AND bucket='raw' FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.instance_budgets WHERE bucket='storage' FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.quotas WHERE tenant_id=tenant AND portfolio_id=portfolio AND bucket='storage' FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.roots WHERE tenant_id=tenant AND portfolio_id=portfolio FOR UPDATE;
 SELECT * INTO selected FROM wl_ingestion.sets WHERE tenant_id=tenant AND portfolio_id=portfolio
  AND id=(p_request->>'set_id')::uuid FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.members WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 PERFORM 1 FROM wl_ingestion.leases WHERE tenant_id=tenant AND portfolio_id=portfolio AND set_id=selected.id ORDER BY id FOR UPDATE;
 n:=wl_identity._clock_timestamp_v1();
 SELECT * INTO held FROM wl_ingestion.leases l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND
  l.set_id=selected.id AND l.id=(p_request->>'job_id')::uuid AND l.work_kind='cleanup';
 IF held.id IS NULL OR held.fence::text<>p_request->>'fence' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 -- Only the worker the lease names, holding the token it claimed with.
 IF held.worker_id<>p_worker OR held.token_digest IS DISTINCT FROM guard#>>'{value,token_digest}' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='authentication_required'; END IF;
 -- A lost acknowledgement: the finished lease returns its exact stored result.
 IF held.state='finished' THEN
  IF held.last_request_id IS DISTINCT FROM (p_request->>'request_id')::uuid OR
   held.last_request_digest IS DISTINCT FROM request_digest THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.convert_from(held.last_result_bytes,'UTF8')::jsonb);
 END IF;
 -- A restore or new incarnation since the claim makes the lease stale.
 IF held.state<>'active' OR n>=held.expires_at OR selected.state NOT IN TERMINAL OR
  held.incarnation::text<>guard#>>'{value,incarnation}' OR held.restore_epoch::text<>guard#>>'{value,restore_epoch}' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_stale'; END IF;
 -- Each proof names a normalize attempt of this set that was bound to a handoff
 -- token, at most three times.
 IF EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(p_request->'cleanup_proofs') q(value) WHERE NOT EXISTS(
   SELECT 1 FROM wl_ingestion.leases l JOIN wl_ingestion.members m ON m.tenant_id=l.tenant_id AND
    m.portfolio_id=l.portfolio_id AND m.set_id=l.set_id AND m.id=l.member_id
   WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.set_id=selected.id AND l.work_kind='normalize' AND
    l.token_digest IS NOT NULL AND l.fence::text=q.value->>'fence' AND ATTEMPT_JOB=q.value->>'job_id')) OR
  EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(p_request->'cleanup_proofs') q(value)
   GROUP BY q.value->>'job_id',q.value->>'fence' HAVING pg_catalog.count(*)>3) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 -- Owner decision: a never-bound attempt or a native pre-launch refusal without
 -- a matching proof waits for the raw deadline. Otherwise every proof must show
 -- no live child. Pending or failed proofs keep the slot held for a later cleanup.
 FOR attempt IN SELECT l.id,l.fence,l.token_digest,l.created_at,ATTEMPT_JOB AS job,
   NATIVE_REFUSAL AS native_refusal FROM wl_ingestion.leases l
   JOIN wl_ingestion.members m ON m.tenant_id=l.tenant_id AND m.portfolio_id=l.portfolio_id AND
    m.set_id=l.set_id AND m.id=l.member_id
   WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND l.set_id=selected.id AND l.work_kind='normalize' AND
    l.raw_slot='held' AND l.state NOT IN ('offered','active') ORDER BY l.id LOOP
  IF attempt.token_digest IS NULL THEN
   -- Never bound: no launcher has the bytes. The API may still hold a raw
   -- buffer until the fixed 120-second raw deadline from reserve has passed.
   IF n<attempt.created_at+interval '120 seconds' THEN waiting:=waiting+1; CONTINUE; END IF;
   UPDATE wl_ingestion.leases SET raw_slot='released' WHERE tenant_id=tenant AND portfolio_id=portfolio AND
    id=attempt.id AND raw_slot='held';
   GET DIAGNOSTICS changed=ROW_COUNT;
   released:=released+changed;
   CONTINUE;
  END IF;
  SELECT pg_catalog.jsonb_agg(q.value ORDER BY q.o) INTO proofs FROM
   pg_catalog.jsonb_array_elements(p_request->'cleanup_proofs') WITH ORDINALITY q(value,o)
   WHERE q.value->>'job_id' IS NOT DISTINCT FROM attempt.job AND q.value->>'fence'=attempt.fence::text;
  IF attempt.native_refusal AND proofs IS NULL THEN
   IF n<attempt.created_at+interval '120 seconds' THEN waiting:=waiting+1; CONTINUE; END IF;
   UPDATE wl_ingestion.leases SET raw_slot='released' WHERE tenant_id=tenant AND portfolio_id=portfolio AND
    id=attempt.id AND raw_slot='held';
   GET DIAGNOSTICS changed=ROW_COUNT;
   released:=released+changed;
   CONTINUE;
  END IF;
  IF proofs IS NULL THEN waiting:=waiting+1; CONTINUE; END IF;
  IF NOT EXISTS(SELECT 1 FROM pg_catalog.jsonb_array_elements(proofs) q(value)
    WHERE q.value->>'state' NOT IN ('absent','not_created')) THEN
   UPDATE wl_ingestion.leases SET raw_slot='released',cleanup_proof_bytes=wl_ingestion._canonical_v1(proofs)
    WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=attempt.id AND raw_slot='held';
   GET DIAGNOSTICS changed=ROW_COUNT;
   released:=released+changed;
  ELSE
   UPDATE wl_ingestion.leases SET cleanup_proof_bytes=wl_ingestion._canonical_v1(proofs)
    WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=attempt.id AND raw_slot='held';
   waiting:=waiting+1;
  END IF;
 END LOOP;
 -- A terminal set has no live normalize attempt; one still live is never released.
 IF EXISTS(SELECT 1 FROM wl_ingestion.leases l WHERE l.tenant_id=tenant AND l.portfolio_id=portfolio AND
   l.set_id=selected.id AND l.work_kind='normalize' AND l.raw_slot='held' AND l.state IN ('offered','active')) THEN
  waiting:=waiting+1; END IF;
 FOR i IN 1..released LOOP PERFORM wl_ingestion._quota_v1(tenant,portfolio,'raw',-1,0); END LOOP;
 IF selected.cleanup_state='complete' THEN outcome:='already_purged';
 ELSIF waiting=0 THEN outcome:='purged';
 ELSE
  outcome:='cleanup_pending';
  -- Owner decision: keep a retryable failed state and the storage reservation.
  IF selected.cleanup_state='pending' THEN
   UPDATE wl_ingestion.sets SET cleanup_state='failed' WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=selected.id;
  END IF;
 END IF;
 ack:=pg_catalog.jsonb_build_object('version',1,'job_id',held.id::text,'fence',held.fence::text,'set_id',selected.id::text,
  'cleanup_complete',outcome<>'cleanup_pending','quota_released',released>0 OR outcome='purged','outcome',outcome);
 -- The lease finishes before the purge; _purge_v1 waits only for non-cleanup leases.
 UPDATE wl_ingestion.leases SET state='finished',last_request_id=(p_request->>'request_id')::uuid,
  last_request_digest=request_digest,last_result_bytes=wl_ingestion._canonical_v1(ack)
  WHERE tenant_id=tenant AND portfolio_id=portfolio AND id=held.id;
 IF outcome='purged' THEN PERFORM wl_ingestion._purge_v1(tenant,portfolio,selected.id); END IF;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',ack);
EXCEPTION WHEN SQLSTATE '22023' THEN
 -- Every change above rolls back with this block, including any release.
 code:=SQLERRM;
 IF code NOT IN CODES THEN code:='import_invalid'; END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code',code);
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $cleanup$;
REVOKE ALL ON FUNCTION wl_ingestion.cleanup_set_v1(uuid,text,jsonb,bytea) FROM PUBLIC;
""".replace('PROOFS_SHAPE', _proofs_shape_sql(12, same_job=False).strip()).replace('ATTEMPT_JOB', _ATTEMPT_JOB_SQL).replace(
    'NATIVE_REFUSAL', _NATIVE_REFUSAL_SQL('l', 'm')).replace(
    'TERMINAL', _TERMINAL_SQL).replace('CODES', _WORKER_CODES_SQL).replace('UUID_RE', _UUID_RE)

# One-ID reads: live authentication first, then only the caller's own scope.
# They take no locks, write nothing and never grant authority for a later write.
READ_SET_DDL = r"""
CREATE FUNCTION wl_ingestion.read_set_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $read_set$
DECLARE guard jsonb;tenant uuid;portfolio uuid;result jsonb;
BEGIN
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>ARRAY['set_id']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'set_id')<>'string' OR (p_payload->>'set_id') COLLATE "C" !~ 'UUID_RE' OR
  p_payload->>'set_id'='00000000-0000-0000-0000-000000000000' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 SELECT SET_RESULT INTO result FROM wl_ingestion.sets x WHERE x.tenant_id=tenant AND x.portfolio_id=portfolio
  AND x.id=(p_payload->>'set_id')::uuid;
 IF result IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
EXCEPTION WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $read_set$;
REVOKE ALL ON FUNCTION wl_ingestion.read_set_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('SET_RESULT', _SET_RESULT_SQL).replace('UUID_RE', _UUID_RE)

READ_RECEIPT_DDL = r"""
CREATE FUNCTION wl_ingestion.read_receipt_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $read_receipt$
DECLARE guard jsonb;tenant uuid;portfolio uuid;saved wl_ingestion.receipts%ROWTYPE;
 entry wl_ingestion.audit%ROWTYPE;result jsonb;
BEGIN
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>ARRAY['receipt_id']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'receipt_id')<>'string' OR (p_payload->>'receipt_id') COLLATE "C" !~ 'UUID_RE' OR
  p_payload->>'receipt_id'='00000000-0000-0000-0000-000000000000' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 -- Historical receipts from earlier restore realms stay readable in the owner scope.
 SELECT * INTO saved FROM wl_ingestion.receipts r WHERE r.tenant_id=tenant AND r.portfolio_id=portfolio
  AND r.id=(p_payload->>'receipt_id')::uuid;
 IF saved.id IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 IF pg_catalog.octet_length(saved.result_bytes) NOT BETWEEN 1 AND 16384 OR saved.result_bytes<>
  wl_ingestion._canonical_v1(pg_catalog.convert_from(saved.result_bytes,'UTF8')::jsonb) THEN
  RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 IF saved.operation_kind='ACCEPT' THEN
  RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.convert_from(saved.result_bytes,'UTF8')::jsonb);
 END IF;
 -- Control receipts store their set view; the history DTO is rebuilt from the row
 -- and its audit entry. They change no facts.
 SELECT * INTO entry FROM wl_ingestion.audit a WHERE a.tenant_id=tenant AND a.portfolio_id=portfolio AND a.receipt_id=saved.id;
 IF entry.id IS NULL THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 result:=pg_catalog.jsonb_build_object('id',saved.id::text,'operation_id',saved.operation_id::text,
  'kind',saved.operation_kind,'origin_incarnation',saved.incarnation::text,
  'origin_restore_epoch',saved.restore_epoch::text,'preview_id',saved.preview_id::text,'plan_digest',saved.plan_digest,
  'accepted_generation',entry.after_accepted_generation::text,'mapping_generation',entry.after_mapping_generation::text,
  'new_facts','0','historical_facts','0','duplicates','0','no_change',true,'created_at',INSTANT);
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',result);
EXCEPTION WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $read_receipt$;
REVOKE ALL ON FUNCTION wl_ingestion.read_receipt_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('UUID_RE', _UUID_RE).replace('INSTANT', _instant_sql('saved.created_at'))


# A verified cursor payload is rechecked against live authority; its MAC was
# already checked by the API, which alone holds the cursor key. The realm digest
# is the SHA-256 of the canonical realm object the user guard derives.
_CURSOR_PRELUDE_SQL = r"""
 realm:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(guard#>'{value,realm}')),'hex');
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1;
 n:=wl_identity._clock_timestamp_v1();
 SELECT * INTO ss FROM wl_identity.sessions WHERE token_digest=p_digest;
SESSION_RECHECK
 horizon:=LEAST(ss.expires_at,ss.last_activity+interval '1800 seconds');
 IF p_payload->'cursor'<>'null'::jsonb THEN
  cur:=p_payload->'cursor';
  IF pg_catalog.jsonb_typeof(cur)<>'object' OR
   ARRAY(SELECT pg_catalog.jsonb_object_keys(cur) ORDER BY 1)<>ARRAY['after_key','expires_at','filter',
    'portfolio_id','realm_digest','resource_id','resource_revision','review_digest','user_id','version']::text[] OR
   cur->'version'<>'1'::jsonb OR cur->>'user_id' IS DISTINCT FROM tenant::text OR
   cur->>'portfolio_id' IS DISTINCT FROM portfolio::text OR cur->>'realm_digest' IS DISTINCT FROM realm OR
   pg_catalog.jsonb_typeof(cur->'after_key')<>'string' OR pg_catalog.jsonb_typeof(cur->'expires_at')<>'string' OR
   (cur->>'expires_at') COLLATE "C" !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{6}\+00:00$' THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid'); END IF;
  -- An expired cursor, or one outliving this session, starts over.
  IF (cur->>'expires_at')::timestamptz<=n OR (cur->>'expires_at')::timestamptz>horizon THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 END IF;
"""


def _cursor_next_sql(resource, revision, review, filter_, after, horizon):
    return ("pg_catalog.jsonb_build_object('version',1,'user_id',tenant::text,'portfolio_id',portfolio::text,"
            "'realm_digest',realm,'resource_id'," + resource + ",'resource_revision'," + revision +
            ",'review_digest'," + review + ",'filter'," + filter_ + ",'after_key'," + after +
            ",'expires_at',pg_catalog.to_char((" + horizon + ") AT TIME ZONE 'UTC','YYYY-MM-DD\"T\"HH24:MI:SS.US')||'+00:00')")


_STATES_SQL = "('RECEIVING','NORMALIZING','RECONCILING','NEEDS_MAPPING','CONFLICT','READY','COMMITTED','REJECTED','CANCELLED','EXPIRED')"

READ_SETS_DDL = r"""
CREATE FUNCTION wl_ingestion.read_sets_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $read_sets$
DECLARE guard jsonb;st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;
 tenant uuid;portfolio uuid;realm text;n timestamptz;horizon timestamptz;cur jsonb;
 page_size integer;wanted text;after_at timestamptz;after_id uuid;items jsonb;last_at timestamptz;last_id uuid;more boolean;
BEGIN
 -- Fixed query keys only: cursor (already MAC-verified, or null), limit and an optional state.
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>ARRAY['cursor','limit','state']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'limit')<>'string' OR
  (p_payload->>'limit') COLLATE "C" !~ '^([1-9]|[1-4][0-9]|50)$' OR
  pg_catalog.jsonb_typeof(p_payload->'state') NOT IN ('string','null') OR
  (p_payload->'state'<>'null'::jsonb AND p_payload->>'state' NOT IN STATES) THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 page_size:=(p_payload->>'limit')::integer;wanted:=p_payload->>'state';
CURSOR_PRELUDE
 IF cur IS NOT NULL THEN
  -- A list cursor names no resource and keeps the filter it was issued for.
  IF cur->'resource_id'<>'null'::jsonb OR cur->'resource_revision'<>'null'::jsonb OR
   cur->'review_digest'<>'null'::jsonb OR cur->>'filter' IS DISTINCT FROM wanted OR
   (cur->>'after_key') COLLATE "C" !~ '^(0|[1-9][0-9]{0,18}):[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid'); END IF;
  after_at:='1970-01-01T00:00:00+00:00'::timestamptz+
   pg_catalog.split_part(cur->>'after_key',':',1)::bigint*interval '1 microsecond';
  after_id:=pg_catalog.split_part(cur->>'after_key',':',2)::uuid;
 END IF;
 -- Newest first by creation time, then ID; the page reads one row ahead.
 SELECT COALESCE(pg_catalog.jsonb_agg(q.result ORDER BY q.created_at DESC,q.id DESC) FILTER (WHERE q.position<=page_size),'[]'::jsonb),
  pg_catalog.max(q.created_at) FILTER (WHERE q.position=page_size),
  (pg_catalog.array_agg(q.id) FILTER (WHERE q.position=page_size))[1],
  pg_catalog.count(*)>page_size
  INTO items,last_at,last_id,more FROM (
   SELECT SET_RESULT AS result,x.created_at,x.id,
    pg_catalog.row_number() OVER (ORDER BY x.created_at DESC,x.id DESC) AS position
   FROM wl_ingestion.sets x WHERE x.tenant_id=tenant AND x.portfolio_id=portfolio AND (wanted IS NULL OR x.state=wanted)
    AND (after_at IS NULL OR (x.created_at,x.id)<(after_at,after_id))
   ORDER BY x.created_at DESC,x.id DESC LIMIT page_size+1) q;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('items',items,
  'next',CASE WHEN more THEN NEXT_CURSOR ELSE NULL END));
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('session_changed','instance_not_ready') THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code',SQLERRM); END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $read_sets$;
REVOKE ALL ON FUNCTION wl_ingestion.read_sets_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('CURSOR_PRELUDE', _CURSOR_PRELUDE_SQL).replace('SESSION_RECHECK', _identity.check_session()).replace(
    'SET_RESULT', _SET_RESULT_SQL).replace('STATES', _STATES_SQL).replace('NEXT_CURSOR', _cursor_next_sql(
    'NULL', 'NULL', 'NULL', 'wanted',
    "((EXTRACT(EPOCH FROM last_at)*1000000)::bigint)::text||':'||last_id::text", 'horizon'))

# Rows of one page stop before this many canonical bytes; metadata adds at most
# 16 KiB, so a page stays within the declared 4 MiB + 16 KiB response bound.
PREVIEW_PAGE_BYTES = 4194304

READ_PREVIEW_DDL = r"""
CREATE FUNCTION wl_ingestion.read_preview_v1(p_digest text,p_user uuid,p_version bigint,p_realm jsonb,
 p_catalog_digest text,p_payload jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $read_preview$
DECLARE guard jsonb;st wl_pg.instance_state%ROWTYPE;ss wl_identity.sessions%ROWTYPE;
 preview wl_ingestion.previews%ROWTYPE;selected wl_ingestion.sets%ROWTYPE;
 tenant uuid;portfolio uuid;realm text;n timestamptz;horizon timestamptz;cur jsonb;
 page_size integer;start_at integer:=0;total integer;used bigint:=0;rows jsonb:='[]'::jsonb;
 document jsonb;one jsonb;taken integer:=0;
BEGIN
 IF pg_catalog.jsonb_typeof(p_payload) IS DISTINCT FROM 'object' OR
  ARRAY(SELECT pg_catalog.jsonb_object_keys(p_payload) ORDER BY 1)<>ARRAY['cursor','limit','preview_id']::text[] OR
  pg_catalog.jsonb_typeof(p_payload->'preview_id')<>'string' OR (p_payload->>'preview_id') COLLATE "C" !~ 'UUID_RE' OR
  p_payload->>'preview_id'='00000000-0000-0000-0000-000000000000' OR
  pg_catalog.jsonb_typeof(p_payload->'limit')<>'string' OR
  (p_payload->>'limit') COLLATE "C" !~ '^([1-9]|[1-4][0-9]|50)$' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 guard:=wl_ingestion._guard_user_v1(p_digest,p_user,p_version,p_realm,p_catalog_digest);
 IF guard->>'ok' IS DISTINCT FROM 'true' THEN RETURN guard; END IF;
 tenant:=(guard#>>'{value,tenant_id}')::uuid;portfolio:=(guard#>>'{value,portfolio_id}')::uuid;
 page_size:=(p_payload->>'limit')::integer;
CURSOR_PRELUDE
 SELECT * INTO preview FROM wl_ingestion.previews v WHERE v.tenant_id=tenant AND v.portfolio_id=portfolio
  AND v.id=(p_payload->>'preview_id')::uuid;
 IF preview.id IS NULL THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','not_found'); END IF;
 SELECT * INTO selected FROM wl_ingestion.sets x WHERE x.tenant_id=tenant AND x.portfolio_id=portfolio AND x.id=preview.set_id;
 IF pg_catalog.encode(pg_catalog.sha256(preview.review_bytes),'hex')<>preview.review_digest OR
  preview.review_bytes<>wl_ingestion._canonical_v1(pg_catalog.convert_from(preview.review_bytes,'UTF8')::jsonb) THEN
  RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 document:=pg_catalog.convert_from(preview.review_bytes,'UTF8')::jsonb;
 IF pg_catalog.jsonb_typeof(document#>'{content,rows}')<>'array' OR document->>'id' IS DISTINCT FROM preview.id::text THEN
  RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error'; END IF;
 horizon:=LEAST(horizon,selected.expires_at,preview.expires_at);
 IF cur IS NOT NULL THEN
  -- A page cursor is tied to this exact preview, revision and review document.
  IF cur->'filter'<>'null'::jsonb OR cur->>'resource_id' IS DISTINCT FROM preview.id::text OR
   cur->>'resource_revision' IS DISTINCT FROM preview.set_revision::text OR
   cur->>'review_digest' IS DISTINCT FROM preview.review_digest OR
   (cur->>'after_key') COLLATE "C" !~ '^[1-9][0-9]{0,8}$' THEN
   RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
  IF (cur->>'expires_at')::timestamptz>horizon THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
  start_at:=(cur->>'after_key')::integer;
 END IF;
 total:=pg_catalog.jsonb_array_length(document#>'{content,rows}');
 -- A review may have no rows; its first page is then empty. Only a cursor can
 -- point past the end.
 IF cur IS NOT NULL AND start_at>=total THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_stale'); END IF;
 -- Whole rows only: stop before the row or byte bound, never truncate a row.
 WHILE start_at+taken<total AND taken<page_size LOOP
  one:=document#>ARRAY['content','rows',(start_at+taken)::text];
  EXIT WHEN taken>0 AND used+pg_catalog.octet_length(wl_ingestion._canonical_v1(one))>PAGE_BYTES;
  used:=used+pg_catalog.octet_length(wl_ingestion._canonical_v1(one));
  rows:=rows||pg_catalog.jsonb_build_array(one);taken:=taken+1;
 END LOOP;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('page',
  pg_catalog.jsonb_build_object('id',preview.id::text,'set_id',preview.set_id::text,
   'set_revision',preview.set_revision::text,'state',selected.state,'preview_digest',preview.plan_digest,
   'expires_at',INSTANT,'rows',rows,
   -- Confirmation needs the current READY revision with its complete Plan before expiry.
   'can_confirm',(selected.state='READY' AND preview.plan_bytes IS NOT NULL AND
    selected.revision=preview.set_revision AND n<selected.expires_at AND n<preview.expires_at),
   'review_digest',preview.review_digest,'content_digest',document->>'content_digest',
   'accepted_generation',preview.expected_accepted_generation::text,
   'mapping_generation',preview.expected_mapping_generation::text,
   'control_generation',preview.expected_control_generation::text),
  'next',CASE WHEN start_at+taken<total AND horizon>n THEN NEXT_CURSOR ELSE NULL END));
EXCEPTION WHEN SQLSTATE '22023' THEN
 IF SQLERRM IN ('session_changed','instance_not_ready') THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code',SQLERRM); END IF;
 RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $read_preview$;
REVOKE ALL ON FUNCTION wl_ingestion.read_preview_v1(text,uuid,bigint,jsonb,text,jsonb) FROM PUBLIC;
""".replace('CURSOR_PRELUDE', _CURSOR_PRELUDE_SQL).replace('SESSION_RECHECK', _identity.check_session()).replace(
    'UUID_RE', _UUID_RE).replace('PAGE_BYTES', str(PREVIEW_PAGE_BYTES)).replace(
    'INSTANT', _instant_sql('preview.expires_at')).replace('NEXT_CURSOR', _cursor_next_sql(
    'preview.id::text', 'preview.set_revision::text', 'preview.review_digest', 'NULL',
    '(start_at+taken)::text', 'horizon'))


def user_guard_ddl():
    """Render the declared private guard without altering predecessor providers.

    The complete migration must verify its ownership/privileges and the source
    profile before any application can reach it. Current source/profile pins
    remain checks for new effects, after proven receipt replay.
    """
    from . import identity_schema as identity
    guard = identity.GUARD
    if guard.count("'0002_identity'") != 1:
        raise ValueError('Frozen identity guard changed')
    guard = guard.replace("'0002_identity'", "'0004_ingestion'")
    anchor = ' SELECT * INTO a FROM wl_identity.instance_auth_state WHERE id=1 FOR UPDATE;'
    if guard.count(anchor) != 1:
        raise ValueError('Frozen identity lock order changed')
    guard = guard.replace(anchor, """
 SELECT * INTO ingestion_state FROM wl_ingestion.instance_state WHERE id=1 FOR SHARE;
 IF ingestion_state.id IS NULL OR NOT ingestion_state.ready THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready');
 END IF;
""" + anchor)
    body = guard + """
 IF NOT a.bootstrap_closed OR a.admin_user_id IS NULL THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready');
 END IF;
""" + identity.user_lock('p_user') + identity.session_lock('p_digest') + """
 SELECT * INTO cs FROM wl_sources.catalog_state WHERE id=1 FOR SHARE;
 PERFORM 1 FROM wl_pg.portfolios WHERE tenant_id=u.id AND portfolio_id=u.portfolio_id FOR KEY SHARE;
 portfolio_found:=FOUND;
""" + identity.CLOCK + """
 IF p_realm IS DISTINCT FROM """ + identity.realm() + """ THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready');
 END IF;
 IF cs.id IS NULL OR p_catalog_digest IS DISTINCT FROM cs.digest THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','source_catalog_unavailable');
 END IF;
""" + identity.check_user(version='p_version') + identity.check_session() + """
 IF ss.user_id<>u.id OR ss.credential_version<>u.credential_version THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','session_changed');
 END IF;
 IF NOT portfolio_found THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready');
 END IF;
 PERFORM pg_catalog.set_config('ledger.tenant_id',u.id::text,true),
  pg_catalog.set_config('ledger.portfolio_id',u.portfolio_id::text,true);
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object(
  'tenant_id',u.id::text,'portfolio_id',u.portfolio_id::text,'realm',""" + identity.realm() + """));
"""
    return """CREATE FUNCTION wl_ingestion._guard_user_v1(
 p_digest text,p_user uuid,p_version bigint,p_realm jsonb,p_catalog_digest text) RETURNS jsonb
 LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $user_guard$
DECLARE st wl_pg.instance_state%ROWTYPE;a wl_identity.instance_auth_state%ROWTYPE;
 u wl_identity.users%ROWTYPE;ss wl_identity.sessions%ROWTYPE;
 cs wl_sources.catalog_state%ROWTYPE;ingestion_state wl_ingestion.instance_state%ROWTYPE;
 n timestamptz;portfolio_found boolean;
BEGIN
""" + body + """END $user_guard$;
REVOKE ALL ON FUNCTION wl_ingestion._guard_user_v1(text,uuid,bigint,jsonb,text) FROM PUBLIC;
"""


def worker_guard_ddl():
    """Render the private worker guard every worker function calls first.

    Identity is the actual database login mapped to an enabled registry row. The
    worker UUID, token and request fields are assertions checked against it; they
    are never scope authority. Lease, fence and token checks belong to each
    worker function. Cleanup must not depend on a live user session.
    """
    from . import identity_schema as identity
    return r"""CREATE FUNCTION wl_ingestion._guard_worker_v1(p_worker uuid,p_token text,p_request jsonb) RETURNS jsonb
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $worker_guard$
DECLARE st wl_pg.instance_state%ROWTYPE;ingestion_state wl_ingestion.instance_state%ROWTYPE;
 w wl_ingestion.workers%ROWTYPE;n timestamptz;realm text;
BEGIN
 IF p_worker IS NULL OR p_worker='00000000-0000-0000-0000-000000000000'::uuid OR p_token IS NULL OR
  p_token COLLATE "C" !~ '^[0-9a-f]{64}$' OR pg_catalog.jsonb_typeof(p_request) IS DISTINCT FROM 'object' OR
  pg_catalog.jsonb_typeof(p_request->'realm_digest') IS DISTINCT FROM 'string' OR
  pg_catalog.jsonb_typeof(p_request->'credential_epoch') IS DISTINCT FROM 'string' OR
  (p_request->>'realm_digest') COLLATE "C" !~ '^[0-9a-f]{64}$' OR
  (p_request->>'credential_epoch') COLLATE "C" !~ '^[1-9][0-9]{0,17}$' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
 END IF;
 -- Shared instance rows first, as in the declared lock order.
 SELECT * INTO st FROM wl_pg.instance_state WHERE id=1 FOR SHARE;
 IF st.id IS NULL OR NOT st.ready OR
  (SELECT pg_catalog.count(*)<>1 OR pg_catalog.max(version_num) IS DISTINCT FROM '0004_ingestion' FROM wl_pg.alembic_version) THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready');
 END IF;
 SELECT * INTO ingestion_state FROM wl_ingestion.instance_state WHERE id=1 FOR SHARE;
 IF ingestion_state.id IS NULL OR NOT ingestion_state.ready THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready');
 END IF;
 n:=wl_identity._clock_timestamp_v1();
 IF n IS NULL OR NOT pg_catalog.isfinite(n) THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready'); END IF;
 -- The registry row must belong to the role that actually logged in.
 SELECT * INTO w FROM wl_ingestion.workers x WHERE x.id=p_worker FOR SHARE;
 IF w.id IS NULL OR w.login_role IS DISTINCT FROM session_user THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','authentication_required'); END IF;
 IF NOT w.enabled OR w.credential_epoch::text IS DISTINCT FROM p_request->>'credential_epoch' THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','credentials_changed'); END IF;
 realm:=pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(""" + identity.realm() + r""")),'hex');
 IF p_request->>'realm_digest' IS DISTINCT FROM realm THEN
  RETURN pg_catalog.jsonb_build_object('ok',false,'code','instance_not_ready'); END IF;
 RETURN pg_catalog.jsonb_build_object('ok',true,'value',pg_catalog.jsonb_build_object('worker_id',w.id::text,
  'credential_epoch',w.credential_epoch::text,'realm_digest',realm,
  'token_digest',pg_catalog.encode(pg_catalog.sha256(pg_catalog.decode(p_token,'hex')),'hex'),
  'incarnation',st.incarnation::text,'restore_epoch',st.restore_epoch::text));
EXCEPTION WHEN serialization_failure OR deadlock_detected OR lock_not_available OR query_canceled THEN RAISE;
WHEN data_exception THEN RETURN pg_catalog.jsonb_build_object('ok',false,'code','import_invalid');
WHEN OTHERS THEN RAISE EXCEPTION USING ERRCODE='XX000',MESSAGE='internal_error';
END $worker_guard$;
REVOKE ALL ON FUNCTION wl_ingestion._guard_worker_v1(uuid,text,jsonb) FROM PUBLIC;
"""

CANONICAL_DDL = r'''
CREATE FUNCTION wl_ingestion._canonical_v1(p_value jsonb) RETURNS bytea
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $canonical$
DECLARE rendered text;maximum_depth integer;bad_number boolean;
BEGIN
 IF p_value IS NULL THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 IF pg_catalog.octet_length(p_value::text)>33554432 THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit';
 END IF;
 -- Traverse the tree once, ordering opening/scalar/closing pieces by a numeric
 -- path. This avoids a recursive function call and repeated tree scan per scalar.
 WITH RECURSIVE nodes(value,path,depth,prefix) AS (
  SELECT p_value,ARRAY[0],0,''::text
  UNION ALL
  SELECT child.value,nodes.path||child.ordinal,nodes.depth+1,
   CASE WHEN child.ordinal=1 THEN '' ELSE ',' END||child.label
  FROM nodes CROSS JOIN LATERAL (
   SELECT object_child.value,
    pg_catalog.row_number() OVER(ORDER BY object_child.key COLLATE "C")::integer AS ordinal,
    pg_catalog.to_jsonb(object_child.key)::text||':' AS label
   FROM pg_catalog.jsonb_each(CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='object'
    THEN nodes.value ELSE '{}'::jsonb END) object_child
   UNION ALL
   SELECT array_child.value,array_child.ordinal::integer,''::text
   FROM pg_catalog.jsonb_array_elements(CASE WHEN pg_catalog.jsonb_typeof(nodes.value)='array'
    THEN nodes.value ELSE '[]'::jsonb END) WITH ORDINALITY array_child(value,ordinal)
  ) child WHERE nodes.depth<33
 ), properties AS (
  SELECT *,pg_catalog.jsonb_typeof(value) AS kind FROM nodes
 ), pieces AS (
  SELECT path||0 AS position,prefix||CASE kind WHEN 'object' THEN '{' WHEN 'array' THEN '['
   ELSE value::text END AS token FROM properties
  UNION ALL
  SELECT path||2147483647,CASE kind WHEN 'object' THEN '}' ELSE ']' END
   FROM properties WHERE kind IN ('object','array')
 )
 SELECT max(depth),pg_catalog.bool_or(CASE WHEN kind='number'
  THEN value::text COLLATE "C" !~ '^-?(0|[1-9][0-9]*)$' ELSE false END),
  (SELECT pg_catalog.string_agg(token,'' ORDER BY position) FROM pieces)
 INTO maximum_depth,bad_number,rendered FROM properties;
 IF maximum_depth>32 THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit'; END IF;
 IF bad_number THEN RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid'; END IF;
 IF pg_catalog.octet_length(pg_catalog.convert_to(rendered,'UTF8'))>16777216 THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit';
 END IF;
 RETURN pg_catalog.convert_to(rendered,'UTF8');
END $canonical$;
REVOKE ALL ON FUNCTION wl_ingestion._canonical_v1(jsonb) FROM PUBLIC;
'''


# A partial guard fragment; a complete checked migration must install all guards.
IMMUTABLE_DDL = r'''
CREATE FUNCTION wl_ingestion._immutable_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $immutable$
BEGIN
 IF TG_TABLE_SCHEMA<>'wl_ingestion' OR TG_TABLE_NAME NOT IN
  ('accepted_inputs','accepted_plans','source_revisions','mappings',
   'authority_links','lineage','receipts','audit') OR TG_WHEN<>'BEFORE'
  OR TG_LEVEL<>'ROW' OR TG_OP<>'INSERT' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 -- Direct application DML remains denied by the profile grants. This trigger
 -- enforces append-only storage; the checked acceptance functions establish
 -- authorization and validate the complete accepted evidence before insertion.
 RETURN NEW;
END $immutable$;
REVOKE ALL ON FUNCTION wl_ingestion._immutable_v1() FROM PUBLIC;
'''


def immutable_ddl(*, closures=False, scale=False):
    if scale:
        additions = "'account_closures','revision_bookings','head_effects'"
        return IMMUTABLE_DDL.replace("'lineage','receipts','audit'", "'lineage','receipts','audit'," + additions)
    if not closures:
        return IMMUTABLE_DDL
    return IMMUTABLE_DDL.replace("'lineage','receipts','audit'", "'lineage','receipts','audit','account_closures'")


OUTBOX_GUARD_DDL = r'''
CREATE FUNCTION wl_ingestion._outbox_guard_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $outbox$
DECLARE payload jsonb; field text; item jsonb; at_value jsonb; parts text[];
 token text; zone text; clock_at timestamptz; local_at timestamp;
 offset_minutes integer; counter_value text;
BEGIN
 IF TG_TABLE_SCHEMA<>'wl_ingestion' OR TG_TABLE_NAME<>'outbox' OR
  TG_WHEN<>'BEFORE' OR TG_LEVEL<>'ROW' OR TG_OP<>'INSERT' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 IF NEW.payload_bytes IS NULL OR pg_catalog.octet_length(NEW.payload_bytes)=0 THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 IF pg_catalog.octet_length(NEW.payload_bytes)>4194304 THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit';
 END IF;
 payload:=pg_catalog.convert_from(NEW.payload_bytes,'UTF8')::jsonb;
 IF NEW.payload_bytes<>wl_ingestion._canonical_v1(payload) OR
  NEW.payload_digest<>pg_catalog.encode(pg_catalog.sha256(NEW.payload_bytes),'hex') OR
  pg_catalog.jsonb_typeof(payload)<>'object' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 IF NOT payload ?& ARRAY['version','type','tenant_id','portfolio_id','receipt_id',
  'accepted_generation','mapping_generation','plan_digest','changed_revision_ids',
  'changed_head_keys','accepted_at'] OR
  payload-ARRAY['version','type','tenant_id','portfolio_id','receipt_id',
  'accepted_generation','mapping_generation','plan_digest','changed_revision_ids',
  'changed_head_keys','accepted_at']<>'{}'::jsonb THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 IF payload->'version'<>'1'::jsonb OR payload->'type'<>'"facts.accepted.v1"'::jsonb OR
  NEW.version<>1 OR NEW.type<>'facts.accepted.v1' OR NEW.dispatched_at IS NOT NULL THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 FOREACH field IN ARRAY ARRAY['tenant_id','portfolio_id','receipt_id'] LOOP
  token:=payload->>field;
  IF pg_catalog.jsonb_typeof(payload->field)<>'string' OR
   token COLLATE "C" !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR
   token='00000000-0000-0000-0000-000000000000' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
  END IF;
 END LOOP;
 IF payload->>'tenant_id'<>NEW.tenant_id::text OR
  payload->>'portfolio_id'<>NEW.portfolio_id::text OR
  payload->>'receipt_id'<>NEW.receipt_id::text OR
  pg_catalog.jsonb_typeof(payload->'plan_digest')<>'string' OR
  payload->>'plan_digest' COLLATE "C" !~ '^[0-9a-f]{64}$' OR
  payload->>'plan_digest'<>NEW.plan_digest THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 FOREACH field IN ARRAY ARRAY['accepted_generation','mapping_generation'] LOOP
  counter_value:=payload->>field;
  IF pg_catalog.jsonb_typeof(payload->field)<>'string' OR
   counter_value COLLATE "C" !~ '^(0|[1-9][0-9]{0,18})$' OR
   (pg_catalog.length(counter_value)=19 AND
    counter_value COLLATE "C">'9223372036854775807') THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
  END IF;
 END LOOP;
 IF payload->>'accepted_generation'<>NEW.accepted_generation::text THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 FOREACH field IN ARRAY ARRAY['changed_revision_ids','changed_head_keys'] LOOP
  IF pg_catalog.jsonb_typeof(payload->field)<>'array' THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
  END IF;
  IF pg_catalog.jsonb_array_length(payload->field)>40000 THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_limit';
  END IF;
  FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(payload->field) LOOP
   token:=item#>>'{}';
   IF pg_catalog.jsonb_typeof(item)<>'string' OR
    (field='changed_head_keys' AND token COLLATE "C" !~ '^[0-9a-f]{64}$') OR
    (field='changed_revision_ids' AND
     (token COLLATE "C" !~ '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR
      token='00000000-0000-0000-0000-000000000000')) THEN
    RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
   END IF;
  END LOOP;
 END LOOP;
 at_value:=payload->'accepted_at';
 IF pg_catalog.jsonb_typeof(at_value)<>'object' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 IF NOT at_value ?& ARRAY['tag','token','zone','fractional_digits'] OR
  at_value-ARRAY['tag','token','zone','fractional_digits']<>'{}'::jsonb OR
  at_value->'tag'<>'"instant"'::jsonb OR
  pg_catalog.jsonb_typeof(at_value->'token')<>'string' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 token:=at_value->>'token'; zone:=at_value->>'zone';
 IF at_value->'zone'<>'null'::jsonb AND
  (pg_catalog.jsonb_typeof(at_value->'zone')<>'string' OR pg_catalog.length(zone)>128 OR
   zone COLLATE "C" !~ '^[A-Za-z0-9_+./-]+$' OR
   pg_catalog.string_to_array(zone,'/') && ARRAY['.','..']) THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 parts:=pg_catalog.regexp_match(token COLLATE "C",
  E'^([0-9]{4})-([0-9]{2})-([0-9]{2})T([0-9]{2}):([0-9]{2}):([0-9]{2})(\\.[0-9]{1,6})?(Z|[+-][0-9]{2}:[0-9]{2})$');
 IF parts IS NULL THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 IF at_value->'fractional_digits'<>pg_catalog.to_jsonb(
   CASE WHEN parts[7] IS NULL THEN 0 ELSE pg_catalog.length(parts[7])-1 END) OR
  parts[1]::integer=0 OR parts[4]::integer>23 OR parts[5]::integer>59 OR
  parts[6]::integer>59 OR parts[8]='-00:00' THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 offset_minutes:=0;
 IF parts[8]<>'Z' THEN
  IF pg_catalog.substr(parts[8],2,2)::integer>23 OR
   pg_catalog.substr(parts[8],5,2)::integer>59 THEN
   RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
  END IF;
  offset_minutes:=(pg_catalog.substr(parts[8],2,2)::integer*60+
   pg_catalog.substr(parts[8],5,2)::integer)*CASE WHEN pg_catalog.left(parts[8],1)='-' THEN -1 ELSE 1 END;
 END IF;
 -- A manual offset preserves the frozen codec's valid +/-23:59 envelope;
 -- PostgreSQL's direct timestamptz input has a narrower offset bound.
 local_at:=pg_catalog.make_timestamp(parts[1]::integer,parts[2]::integer,parts[3]::integer,
  parts[4]::integer,parts[5]::integer,(parts[6]||COALESCE(parts[7],''))::double precision);
 clock_at:=pg_catalog.timezone('UTC',local_at-pg_catalog.make_interval(mins=>offset_minutes));
 IF NOT pg_catalog.isfinite(NEW.created_at) OR clock_at<>NEW.created_at THEN
  RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
 END IF;
 -- This guard binds the immutable event envelope. The checked effects function
 -- still proves actual accepted references, generations and changed-head sets.
 RETURN NEW;
EXCEPTION WHEN OTHERS THEN
 IF SQLSTATE='22023' AND SQLERRM IN ('import_invalid','import_limit') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
END $outbox$;
REVOKE ALL ON FUNCTION wl_ingestion._outbox_guard_v1() FROM PUBLIC;
'''


# Row-local storage invariants for mutable control rows. The checked functions
# still authenticate, take locks in the declared order and recheck live source
# authority; this guard only rejects states no checked function may produce.
_SWEEP_STAGE_GUARD_PREFIX = r"""
    -- IMP-007R (owner answer Q24): in a live set, only the stage of the attempt the
    -- claim_plan_v1 sweep closed. Its member is reupload_required at that attempt's fence,
    -- the attempt's normalize lease is expired (only the sweep expires one) and the stage
    -- is no older than the attempt.
    IF TG_TABLE_NAME<>'stages' THEN REJECT; END IF;
    IF NOT EXISTS(SELECT 1 FROM wl_ingestion.members m JOIN wl_ingestion.leases l ON l.tenant_id=m.tenant_id AND
      l.portfolio_id=m.portfolio_id AND l.set_id=m.set_id AND l.member_id=m.id
     WHERE m.tenant_id=OLD.tenant_id AND m.portfolio_id=OLD.portfolio_id AND m.set_id=OLD.set_id AND
      m.id=OLD.member_id AND m.state='reupload_required' AND m.stage_digest IS NULL AND
      l.work_kind='normalize' AND l.fence=m.fence AND l.state='expired' AND l.created_at<=OLD.created_at) THEN
    """

_SWEEP_STAGE_GUARD_SUFFIX = '\n   END IF;'

TRANSITION_DDL = r'''
CREATE FUNCTION wl_ingestion._transition_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $transition$
DECLARE n timestamptz; parent wl_ingestion.sets%ROWTYPE; root wl_ingestion.roots%ROWTYPE;
 member wl_ingestion.members%ROWTYPE; worker wl_ingestion.workers%ROWTYPE;
 terminal text[]:=ARRAY['COMMITTED','REJECTED','CANCELLED','EXPIRED'];
 allowed text[]; latest bigint;
BEGIN
 IF TG_TABLE_SCHEMA<>'wl_ingestion' OR TG_WHEN<>'BEFORE' OR TG_LEVEL<>'ROW' OR TG_TABLE_NAME NOT IN
  ('roots','sets','members','leases','stages','decisions','previews','quotas',
   'instance_state','instance_budgets','workers') THEN REJECT;
 END IF;
 n:=wl_identity._clock_timestamp_v1();
 IF NOT pg_catalog.isfinite(n) THEN REJECT; END IF;
 -- Callers lock parents before children; reads here never take a later lock.
 IF TG_TABLE_NAME IN ('members','leases','stages','decisions','previews') THEN
  SELECT * INTO parent FROM wl_ingestion.sets s WHERE s.tenant_id=
   CASE WHEN TG_OP='DELETE' THEN OLD.tenant_id ELSE NEW.tenant_id END AND s.portfolio_id=
   CASE WHEN TG_OP='DELETE' THEN OLD.portfolio_id ELSE NEW.portfolio_id END AND s.id=
   CASE WHEN TG_OP='DELETE' THEN OLD.set_id ELSE NEW.set_id END;
  IF parent.id IS NULL THEN REJECT; END IF;
 END IF;

 IF TG_TABLE_NAME='roots' THEN
  IF TG_OP='INSERT' THEN
   IF NEW.accepted_generation<>0 OR NEW.mapping_generation<>0 OR NEW.control_generation<>0 THEN REJECT; END IF;
  ELSIF TG_OP='UPDATE' THEN
   -- Each counter advances at most once for one accepted or control effect.
   IF (NEW.tenant_id,NEW.portfolio_id) IS DISTINCT FROM (OLD.tenant_id,OLD.portfolio_id) OR
    NEW.accepted_generation-OLD.accepted_generation NOT IN (0,1) OR
    NEW.mapping_generation-OLD.mapping_generation NOT IN (0,1) OR
    NEW.control_generation-OLD.control_generation NOT IN (0,1) THEN REJECT; END IF;
  ELSE REJECT; END IF;
  RETURN NEW;

 ELSIF TG_TABLE_NAME='sets' THEN
  IF TG_OP='INSERT' THEN
   SELECT * INTO root FROM wl_ingestion.roots r WHERE r.tenant_id=NEW.tenant_id AND r.portfolio_id=NEW.portfolio_id;
   IF root.tenant_id IS NULL OR NEW.state<>'RECEIVING' OR NEW.revision<>1 OR NEW.receipt_id IS NOT NULL OR
    NEW.cleanup_state<>'not_needed' OR NEW.created_at>n OR n>=NEW.expires_at THEN REJECT; END IF;
   RETURN NEW;
  ELSIF TG_OP<>'UPDATE' THEN REJECT; END IF;
  IF (NEW.tenant_id,NEW.portfolio_id,NEW.id,NEW.actor_user_id,NEW.creation_operation_id,
    NEW.request_digest,NEW.incarnation,NEW.restore_epoch,NEW.realm_digest,NEW.created_at,
    NEW.expires_at,NEW.member_count,NEW.reserved_bytes) IS DISTINCT FROM
   (OLD.tenant_id,OLD.portfolio_id,OLD.id,OLD.actor_user_id,OLD.creation_operation_id,
    OLD.request_digest,OLD.incarnation,OLD.restore_epoch,OLD.realm_digest,OLD.created_at,
    OLD.expires_at,OLD.member_count,OLD.reserved_bytes) OR
   (OLD.receipt_id IS NOT NULL AND NEW.receipt_id IS DISTINCT FROM OLD.receipt_id) OR
   (NEW.state=OLD.state AND (NEW.prepare_session_digest,NEW.prepare_credential_version) IS DISTINCT FROM
    (OLD.prepare_session_digest,OLD.prepare_credential_version)) THEN REJECT; END IF;
  IF OLD.state=ANY(terminal) THEN
   -- A terminal set is never revived; only its transient cleanup progresses.
   IF NEW.state<>OLD.state OR NEW.revision<>OLD.revision THEN REJECT; END IF;
  ELSE
   IF NEW.state<>OLD.state THEN
    allowed:=CASE OLD.state WHEN 'RECEIVING' THEN ARRAY['NORMALIZING']
     WHEN 'NORMALIZING' THEN ARRAY['NEEDS_MAPPING','CONFLICT']
     WHEN 'RECONCILING' THEN ARRAY['NEEDS_MAPPING','CONFLICT','READY']
     WHEN 'NEEDS_MAPPING' THEN ARRAY['RECONCILING'] WHEN 'CONFLICT' THEN ARRAY['RECONCILING']
     WHEN 'READY' THEN ARRAY['RECONCILING','COMMITTED'] ELSE ARRAY[]::text[] END
     ||ARRAY['CANCELLED','EXPIRED','REJECTED'];
    IF NOT NEW.state=ANY(allowed) THEN REJECT; END IF;
   END IF;
   -- Once the DB clock reaches expiry, the only live change is EXPIRED.
   IF (n>=OLD.expires_at)<>(NEW.state='EXPIRED') THEN EXPIRED; END IF;
   -- Decisions, cancellation, READY preparation and acceptance each advance the
   -- set revision once; upload, discovery-only preparation and expiry do not.
   IF NEW.revision-OLD.revision<>(CASE WHEN NEW.state<>OLD.state AND
    NEW.state IN ('RECONCILING','CANCELLED','READY','COMMITTED') THEN 1 ELSE 0 END) THEN REJECT; END IF;
  END IF;
  IF (NOT NEW.state=ANY(terminal) AND NEW.cleanup_state<>'not_needed') OR
   (NEW.cleanup_state<>OLD.cleanup_state AND NOT (
    (OLD.cleanup_state='not_needed' AND NEW.cleanup_state='pending') OR
    (OLD.cleanup_state='pending' AND NEW.cleanup_state IN ('complete','failed')) OR
    (OLD.cleanup_state='failed' AND NEW.cleanup_state='pending'))) THEN REJECT; END IF;
  RETURN NEW;

 ELSIF TG_TABLE_NAME='members' THEN
  IF TG_OP='INSERT' THEN
   IF parent.state<>'RECEIVING' OR n>=parent.expires_at OR NEW.ordinal>=parent.member_count OR
    NEW.state<>'waiting' OR NEW.fence<>1 OR NEW.context_bytes IS NULL OR NEW.raw_digest IS NOT NULL OR
    NEW.raw_bytes IS NOT NULL OR NEW.raw_deadline IS NOT NULL OR NEW.stage_digest IS NOT NULL OR
    NEW.error_code IS NOT NULL THEN REJECT; END IF;
   RETURN NEW;
  ELSIF TG_OP<>'UPDATE' THEN REJECT; END IF;
  -- The selection, source generations and wrapper captured at creation stay pinned.
  IF (NEW.tenant_id,NEW.portfolio_id,NEW.set_id,NEW.id,NEW.ordinal,NEW.connection_id,
    NEW.connection_version,NEW.installation_id,NEW.format_version,NEW.context_digest,
    NEW.connection_generation,NEW.enablement_generation,NEW.availability_generation,
    NEW.wrapper_profile_digest) IS DISTINCT FROM
   (OLD.tenant_id,OLD.portfolio_id,OLD.set_id,OLD.id,OLD.ordinal,OLD.connection_id,
    OLD.connection_version,OLD.installation_id,OLD.format_version,OLD.context_digest,
    OLD.connection_generation,OLD.enablement_generation,OLD.availability_generation,
    OLD.wrapper_profile_digest) OR
   (NEW.context_bytes IS DISTINCT FROM OLD.context_bytes AND
    (NEW.context_bytes IS NOT NULL OR NOT parent.state=ANY(terminal))) OR
   (NEW.raw_digest IS NULL)<>(NEW.raw_bytes IS NULL) THEN REJECT; END IF;
  IF OLD.state IN ('rejected','cancelled','expired','committed') THEN
   IF (NEW.state,NEW.fence,NEW.raw_digest,NEW.raw_bytes,NEW.raw_deadline,NEW.stage_digest,NEW.error_code)
    IS DISTINCT FROM (OLD.state,OLD.fence,OLD.raw_digest,OLD.raw_bytes,OLD.raw_deadline,
    OLD.stage_digest,OLD.error_code) THEN REJECT; END IF;
   RETURN NEW;
  END IF;
  IF NEW.state<>OLD.state THEN
   allowed:=CASE OLD.state WHEN 'waiting' THEN ARRAY['receiving','reupload_required']
    WHEN 'receiving' THEN ARRAY['normalizing','reupload_required']
    WHEN 'normalizing' THEN ARRAY['admitted','reupload_required']
    WHEN 'reupload_required' THEN ARRAY['receiving'] WHEN 'admitted' THEN ARRAY['committed']
    ELSE ARRAY[]::text[] END||ARRAY['rejected','cancelled','expired'];
   IF NOT NEW.state=ANY(allowed) THEN REJECT; END IF;
  END IF;
  -- A member's terminal outcome follows its already locked set.
  IF NEW.state IN ('committed','cancelled','expired','rejected') THEN
   IF parent.state<>pg_catalog.upper(NEW.state) THEN REJECT; END IF;
  ELSIF parent.state=ANY(terminal) THEN REJECT;
  ELSIF n>=parent.expires_at THEN EXPIRED;
  END IF;
  -- A new raw attempt advances the fence; reserve and bind fill empty fields once.
  IF NEW.fence-OLD.fence NOT IN (0,1) OR
   (OLD.state='reupload_required' AND NEW.state='receiving' AND NEW.fence<>OLD.fence+1) OR
   ((NEW.raw_digest,NEW.raw_bytes,NEW.raw_deadline) IS DISTINCT FROM
    (OLD.raw_digest,OLD.raw_bytes,OLD.raw_deadline) AND NEW.fence=OLD.fence AND
    NOT (OLD.raw_digest IS NULL AND (OLD.raw_deadline IS NULL OR NEW.raw_deadline=OLD.raw_deadline))) OR
   (NEW.state IN ('normalizing','admitted','committed') AND NEW.raw_digest IS NULL) OR
   (NEW.state IN ('admitted','committed') AND (NEW.stage_digest IS NULL OR NEW.error_code IS NOT NULL)) THEN
   REJECT; END IF;
  IF NEW.stage_digest IS DISTINCT FROM OLD.stage_digest AND (OLD.stage_digest IS NOT NULL OR
   OLD.state<>'normalizing' OR NEW.state<>'admitted' OR NOT EXISTS(SELECT 1 FROM wl_ingestion.stages g
    WHERE g.tenant_id=NEW.tenant_id AND g.portfolio_id=NEW.portfolio_id AND g.set_id=NEW.set_id
     AND g.member_id=NEW.id AND g.digest=NEW.stage_digest)) THEN REJECT; END IF;
  RETURN NEW;

 ELSIF TG_TABLE_NAME='leases' THEN
  IF TG_OP='DELETE' THEN REJECT; END IF;
  SELECT * INTO worker FROM wl_ingestion.workers w WHERE w.id=NEW.worker_id;
  IF NEW.work_kind='normalize' THEN
   SELECT * INTO member FROM wl_ingestion.members m WHERE m.tenant_id=NEW.tenant_id AND
    m.portfolio_id=NEW.portfolio_id AND m.set_id=NEW.set_id AND m.id=NEW.member_id;
   IF member.id IS NULL THEN REJECT; END IF;
  END IF;
  IF TG_OP='INSERT' THEN
   IF NEW.work_kind='prepare' THEN
    SELECT * INTO root FROM wl_ingestion.roots r WHERE r.tenant_id=NEW.tenant_id AND r.portfolio_id=NEW.portfolio_id;
    IF NEW.state<>'active' OR parent.state NOT IN ('NORMALIZING','RECONCILING') OR root.tenant_id IS NULL OR
     (NEW.session_digest,NEW.credential_version) IS DISTINCT FROM
      (parent.prepare_session_digest,parent.prepare_credential_version) OR
     (NEW.prepare_set_revision,NEW.prepare_accepted_generation,NEW.prepare_mapping_generation,
      NEW.prepare_control_generation) IS DISTINCT FROM
      (parent.revision,root.accepted_generation,root.mapping_generation,root.control_generation) THEN REJECT; END IF;
   END IF;
   IF worker.id IS NULL OR NOT worker.enabled OR NEW.state NOT IN ('offered','active') OR
    NEW.created_at>n OR NEW.expires_at<=n OR NEW.incarnation<>parent.incarnation OR
    NEW.restore_epoch<>parent.restore_epoch OR NEW.last_request_id IS NOT NULL OR
    -- Raw reception has a short unbound offer; any token-bound lease lasts at most 60s.
    NEW.expires_at>NEW.created_at+(CASE WHEN NEW.work_kind='normalize' AND NEW.token_digest IS NULL
     THEN interval '30 seconds' ELSE interval '60 seconds' END) OR
    (NEW.state='active' AND (NEW.work_kind='normalize' OR NEW.token_digest IS NULL OR
     NEW.claim_request_id IS NULL)) OR (NEW.state='offered' AND NEW.claim_request_id IS NOT NULL) OR
    (NEW.work_kind='cleanup')<>(parent.state=ANY(terminal)) OR
    (NEW.work_kind<>'cleanup' AND n>=parent.expires_at) OR
    (NEW.work_kind='normalize' AND (NEW.fence<>member.fence OR
     member.state NOT IN ('waiting','receiving'))) OR
    -- Every normalize attempt starts holding the raw slot reserve took for it.
    (NEW.work_kind='normalize' AND NEW.raw_slot IS DISTINCT FROM 'held') OR
    NEW.cleanup_proof_bytes IS NOT NULL OR
    -- At most one live cleanup lease per set.
    (NEW.work_kind='cleanup' AND EXISTS(SELECT 1 FROM wl_ingestion.leases l WHERE l.tenant_id=NEW.tenant_id AND
     l.portfolio_id=NEW.portfolio_id AND l.set_id=NEW.set_id AND l.work_kind='cleanup' AND
     l.state IN ('offered','active'))) THEN REJECT; END IF;
   RETURN NEW;
  END IF;
  IF (NEW.tenant_id,NEW.portfolio_id,NEW.id,NEW.set_id,NEW.member_id,NEW.work_kind,NEW.attempt,
    NEW.fence,NEW.worker_id,NEW.session_digest,NEW.credential_version,NEW.incarnation,
    NEW.restore_epoch,NEW.created_at,NEW.prepare_set_revision,NEW.prepare_accepted_generation,
    NEW.prepare_mapping_generation,NEW.prepare_control_generation) IS DISTINCT FROM
   (OLD.tenant_id,OLD.portfolio_id,OLD.id,OLD.set_id,OLD.member_id,OLD.work_kind,OLD.attempt,
    OLD.fence,OLD.worker_id,OLD.session_digest,OLD.credential_version,OLD.incarnation,
    OLD.restore_epoch,OLD.created_at,OLD.prepare_set_revision,OLD.prepare_accepted_generation,
    OLD.prepare_mapping_generation,OLD.prepare_control_generation) THEN REJECT; END IF;
  -- A raw slot returns once. An unbound attempt or a native pre-launch refusal
  -- waits until the 120-second raw deadline; otherwise all proofs for this fence
  -- must show no live child. A recorded proof can be replaced while held, never dropped.
  IF (NEW.raw_slot IS DISTINCT FROM OLD.raw_slot AND NOT (OLD.raw_slot='held' AND NEW.raw_slot='released' AND
     NEW.state NOT IN ('offered','active') AND ((OLD.token_digest IS NULL AND
      n>=OLD.created_at+interval '120 seconds') OR
     (NATIVE_REFUSAL AND NEW.state='finished' AND NEW.cleanup_proof_bytes IS NULL AND
      n>=OLD.created_at+interval '120 seconds') OR (NEW.cleanup_proof_bytes IS NOT NULL AND
     pg_catalog.jsonb_typeof(pg_catalog.convert_from(NEW.cleanup_proof_bytes,'UTF8')::jsonb)='array' AND
     pg_catalog.jsonb_array_length(pg_catalog.convert_from(NEW.cleanup_proof_bytes,'UTF8')::jsonb)>0 AND NOT EXISTS(
      SELECT 1 FROM pg_catalog.jsonb_array_elements(pg_catalog.convert_from(NEW.cleanup_proof_bytes,'UTF8')::jsonb) q(value)
      WHERE (q.value->>'state' IS DISTINCT FROM 'absent' AND q.value->>'state' IS DISTINCT FROM 'not_created') OR
       q.value->>'fence' IS DISTINCT FROM NEW.fence::text))))) OR
   (NEW.cleanup_proof_bytes IS DISTINCT FROM OLD.cleanup_proof_bytes AND
    (NEW.cleanup_proof_bytes IS NULL OR OLD.raw_slot IS DISTINCT FROM 'held')) THEN REJECT; END IF;
  IF OLD.state IN ('finished','expired','cancelled') THEN
   -- A closed attempt changes only its raw-slot and cleanup-proof record.
   IF (NEW.state,NEW.expires_at,NEW.token_digest,NEW.claim_request_id,NEW.claim_request_digest,
     NEW.last_request_id,NEW.last_request_digest,NEW.last_result_bytes) IS DISTINCT FROM
    (OLD.state,OLD.expires_at,OLD.token_digest,OLD.claim_request_id,OLD.claim_request_digest,
     OLD.last_request_id,OLD.last_request_digest,OLD.last_result_bytes) THEN REJECT; END IF;
   RETURN NEW;
  END IF;
  IF NEW.state<>OLD.state AND NOT NEW.state=ANY(CASE OLD.state
   WHEN 'offered' THEN ARRAY['active','expired','cancelled']
   ELSE ARRAY['finished','expired','cancelled'] END) THEN REJECT; END IF;
  IF NEW.state='expired' THEN
   IF n<OLD.expires_at OR NEW.expires_at<>OLD.expires_at THEN REJECT; END IF;
  ELSIF NEW.state IN ('offered','active','finished') THEN
   -- Work after the deadline, a disabled worker or a newer member fence is stale.
   IF n>=OLD.expires_at OR NOT worker.enabled OR
    (NEW.work_kind<>'cleanup' AND parent.state=ANY(terminal)) OR
    (NEW.work_kind='normalize' AND member.fence<>NEW.fence) THEN EXPIRED; END IF;
  END IF;
  IF (NEW.token_digest IS DISTINCT FROM OLD.token_digest AND NOT (OLD.token_digest IS NULL AND
    OLD.state='offered' AND NEW.state='offered')) OR
   ((NEW.claim_request_id,NEW.claim_request_digest) IS DISTINCT FROM
    (OLD.claim_request_id,OLD.claim_request_digest) AND NOT (OLD.claim_request_id IS NULL AND
    OLD.state='offered' AND NEW.state='active')) OR
   (NEW.state='active' AND (NEW.token_digest IS NULL OR NEW.claim_request_id IS NULL)) OR
   ((NEW.last_request_id,NEW.last_request_digest,NEW.last_result_bytes) IS DISTINCT FROM
    (OLD.last_request_id,OLD.last_request_digest,OLD.last_result_bytes) AND OLD.state<>'active') OR
   (NEW.expires_at<>OLD.expires_at AND (NEW.state NOT IN ('offered','active') OR NEW.expires_at<=n OR
    NEW.expires_at>n+interval '60 seconds')) THEN REJECT; END IF;
  RETURN NEW;

 ELSIF TG_TABLE_NAME IN ('stages','decisions','previews') THEN
  IF TG_OP='DELETE' THEN
   -- Transient review/evidence rows are removed only after terminal state or expiry.
   IF NOT (parent.state=ANY(terminal) OR n>=OLD.purge_at) THENSWEEP_STAGE_PREFIX REJECT; END IF;SWEEP_STAGE_SUFFIX
   RETURN OLD;
  ELSIF TG_OP<>'INSERT' THEN REJECT; END IF;
  IF parent.state=ANY(terminal) THEN REJECT; END IF;
  IF n>=parent.expires_at THEN EXPIRED; END IF;
  IF NEW.created_at>n OR NEW.purge_at<>parent.expires_at THEN REJECT; END IF;
  IF TG_TABLE_NAME='stages' THEN
   IF NOT EXISTS(SELECT 1 FROM wl_ingestion.members m WHERE m.tenant_id=NEW.tenant_id AND
    m.portfolio_id=NEW.portfolio_id AND m.set_id=NEW.set_id AND m.id=NEW.member_id AND
    m.state='normalizing') THEN REJECT; END IF;
   RETURN NEW;
  END IF;
  SELECT pg_catalog.max(d.revision) INTO latest FROM wl_ingestion.decisions d
   WHERE d.tenant_id=NEW.tenant_id AND d.portfolio_id=NEW.portfolio_id AND d.set_id=NEW.set_id;
  IF TG_TABLE_NAME='decisions' THEN
   IF parent.state<>'RECONCILING' OR NEW.revision<>COALESCE(latest,0)+1 THEN REJECT; END IF;
   RETURN NEW;
  END IF;
  SELECT * INTO root FROM wl_ingestion.roots r WHERE r.tenant_id=NEW.tenant_id AND r.portfolio_id=NEW.portfolio_id;
  -- A preview pins the set after preparation and the current root generations.
  IF parent.state NOT IN ('NEEDS_MAPPING','CONFLICT','READY') OR
   (NEW.plan_bytes IS NOT NULL)<>(parent.state='READY') OR NEW.set_revision<>parent.revision OR
   NEW.decision_revision<>COALESCE(latest,0) OR root.tenant_id IS NULL OR
   (NEW.expected_accepted_generation,NEW.expected_mapping_generation,NEW.expected_control_generation)
    IS DISTINCT FROM (root.accepted_generation,root.mapping_generation,root.control_generation) OR
   (NEW.incarnation,NEW.restore_epoch,NEW.realm_digest) IS DISTINCT FROM
    (parent.incarnation,parent.restore_epoch,parent.realm_digest) OR
   NEW.expires_at>parent.expires_at THEN REJECT; END IF;
  RETURN NEW;

 ELSIF TG_TABLE_NAME IN ('quotas','instance_budgets') THEN
  IF TG_OP='INSERT' THEN
   IF NEW.used_count<>0 OR NEW.reserved_bytes<>0 OR NEW.lease_count<>0 OR NEW.outstanding_sets<>0 OR
    NEW.window_start>n THEN REJECT; END IF;
   RETURN NEW;
  ELSIF TG_OP<>'UPDATE' THEN REJECT; END IF;
  IF NEW.bucket<>OLD.bucket THEN REJECT; END IF;
  -- Instance rows have no scope columns, so read them only for quotas.
  IF TG_TABLE_NAME='quotas' THEN
   IF (NEW.tenant_id,NEW.portfolio_id) IS DISTINCT FROM (OLD.tenant_id,OLD.portfolio_id) THEN REJECT; END IF;
  END IF;
  -- Only the rate count resets with a 300s window; held bytes/leases/sets never do.
  IF NEW.window_start<>OLD.window_start THEN
   IF NEW.window_start<OLD.window_start+interval '300 seconds' OR NEW.window_start>n OR
    (NEW.reserved_bytes,NEW.lease_count,NEW.outstanding_sets) IS DISTINCT FROM
    (OLD.reserved_bytes,OLD.lease_count,OLD.outstanding_sets) THEN REJECT; END IF;
  ELSIF NEW.used_count<OLD.used_count THEN REJECT; END IF;
  RETURN NEW;

 ELSIF TG_TABLE_NAME='instance_state' THEN
  IF TG_OP='INSERT' THEN
   IF NEW.ready THEN REJECT; END IF;
   RETURN NEW;
  ELSIF TG_OP<>'UPDATE' THEN REJECT; END IF;
  -- Readiness covers one verified catalog and runtime profile.
  IF NEW.id<>OLD.id OR (OLD.ready AND NEW.ready AND
   (NEW.wrapper_catalog_bytes,NEW.wrapper_catalog_digest,NEW.runtime_profile_digest) IS DISTINCT FROM
   (OLD.wrapper_catalog_bytes,OLD.wrapper_catalog_digest,OLD.runtime_profile_digest)) THEN REJECT; END IF;
  RETURN NEW;

 ELSE
  IF TG_OP='INSERT' THEN RETURN NEW; ELSIF TG_OP<>'UPDATE' THEN REJECT; END IF;
  IF NEW.id<>OLD.id OR NEW.credential_epoch<OLD.credential_epoch OR
   ((NEW.login_role,NEW.peer_identity) IS DISTINCT FROM (OLD.login_role,OLD.peer_identity) AND
    NEW.credential_epoch=OLD.credential_epoch) THEN REJECT; END IF;
  RETURN NEW;
 END IF;
EXCEPTION WHEN OTHERS THEN
 IF SQLSTATE='22023' AND SQLERRM IN ('import_invalid','import_expired') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
END $transition$;
REVOKE ALL ON FUNCTION wl_ingestion._transition_v1() FROM PUBLIC;
'''.replace('SWEEP_STAGE_PREFIX', _SWEEP_STAGE_GUARD_PREFIX).replace('SWEEP_STAGE_SUFFIX', _SWEEP_STAGE_GUARD_SUFFIX).replace(
    'NATIVE_REFUSAL', _NATIVE_REFUSAL_SQL('OLD', 'member')).replace('REJECT;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';").replace(
    'EXPIRED;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_expired';")


# Current-head storage guard. _references_v1 still proves source authority,
# economic group binding and observation order before the effects write.
HEAD_DDL = r'''
CREATE FUNCTION wl_ingestion._head_v1() RETURNS trigger
LANGUAGE plpgsql SECURITY DEFINER SET search_path=pg_catalog,pg_temp AS $head$
DECLARE target wl_ingestion.source_revisions%ROWTYPE; node wl_ingestion.source_revisions%ROWTYPE;
 scope jsonb; item jsonb; token text; ids text[]; path uuid[]; cursor_id uuid;
 reached boolean:=false;
BEGIN
 IF TG_TABLE_SCHEMA<>'wl_ingestion' OR TG_TABLE_NAME NOT IN ('activity_heads','snapshot_heads') OR
  TG_WHEN<>'BEFORE' OR TG_LEVEL<>'ROW' OR TG_OP NOT IN ('INSERT','UPDATE') THEN REJECT; END IF;

 IF TG_TABLE_NAME='activity_heads' THEN
  IF TG_OP='UPDATE' AND (NEW.tenant_id,NEW.portfolio_id,NEW.economic_group_id) IS DISTINCT FROM
   (OLD.tenant_id,OLD.portfolio_id,OLD.economic_group_id) THEN REJECT; END IF;
  SELECT * INTO target FROM wl_ingestion.source_revisions r WHERE r.tenant_id=NEW.tenant_id AND
   r.portfolio_id=NEW.portfolio_id AND r.id=NEW.revision_id;
  IF target.id IS NULL OR target.collection<>'records' OR
   target.accepted_change NOT IN ('original','correction','void') OR
   pg_catalog.convert_from(target.typed_bytes,'UTF8')::jsonb->>'record_type' IS DISTINCT FROM 'activity' OR
   NEW.active<>(target.accepted_change<>'void') THEN REJECT; END IF;
  IF TG_OP='UPDATE' AND NEW.revision_id=OLD.revision_id THEN
   IF NEW.active<>OLD.active THEN REJECT; END IF;
   RETURN NEW;
  END IF;
  -- Walk explicit accepted parents; an update must descend from the old head.
  path:=ARRAY[target.id]; cursor_id:=target.parent_id;
  WHILE cursor_id IS NOT NULL LOOP
   IF TG_OP='UPDATE' AND cursor_id=OLD.revision_id THEN reached:=true; EXIT; END IF;
   IF cursor_id=ANY(path) THEN CONFLICT; END IF;
   SELECT * INTO node FROM wl_ingestion.source_revisions r WHERE r.tenant_id=NEW.tenant_id AND
    r.portfolio_id=NEW.portfolio_id AND r.id=cursor_id;
   IF node.id IS NULL OR node.collection<>'records' OR
    node.accepted_change NOT IN (CASE WHEN TG_OP='INSERT' THEN 'original' ELSE 'correction' END,'correction') THEN
    CONFLICT; END IF;
   path:=path||node.id; cursor_id:=node.parent_id;
  END LOOP;
  IF TG_OP='UPDATE' AND (NOT reached OR NOT OLD.active OR target.accepted_change NOT IN ('correction','void')) THEN
   CONFLICT; END IF;
  -- Another group heading any revision of this chain, above, below or beside the
  -- target, would fork one economic history. Walk only this tree: up through
  -- parents, then down every branch by the parent index. UNION stops on cycles.
  IF EXISTS(WITH RECURSIVE mine(id) AS (
    SELECT NEW.revision_id UNION SELECT r.parent_id FROM wl_ingestion.source_revisions r JOIN mine ON r.id=mine.id
     WHERE r.tenant_id=NEW.tenant_id AND r.portfolio_id=NEW.portfolio_id AND r.parent_id IS NOT NULL
   ), tree(id) AS (
    SELECT id FROM mine UNION SELECT r.id FROM wl_ingestion.source_revisions r JOIN tree ON r.parent_id=tree.id
     WHERE r.tenant_id=NEW.tenant_id AND r.portfolio_id=NEW.portfolio_id
   ) SELECT 1 FROM tree JOIN wl_ingestion.activity_heads h ON h.revision_id=tree.id
    WHERE h.tenant_id=NEW.tenant_id AND h.portfolio_id=NEW.portfolio_id AND
     h.economic_group_id<>NEW.economic_group_id) THEN CONFLICT; END IF;
  RETURN NEW;
 END IF;

 IF TG_OP='UPDATE' AND (NEW.tenant_id,NEW.portfolio_id,NEW.key_digest,NEW.account_id,NEW.fact_kind,
   NEW.scope_bytes) IS DISTINCT FROM (OLD.tenant_id,OLD.portfolio_id,OLD.key_digest,OLD.account_id,
   OLD.fact_kind,OLD.scope_bytes) THEN REJECT; END IF;
 scope:=pg_catalog.convert_from(NEW.scope_bytes,'UTF8')::jsonb;
 IF pg_catalog.jsonb_typeof(scope)<>'object' OR NOT scope ?& ARRAY['tag','category','instrument_ids'] OR
  scope-ARRAY['tag','category','instrument_ids']<>'{}'::jsonb OR
  pg_catalog.jsonb_typeof(scope->'instrument_ids')<>'array' OR
  pg_catalog.jsonb_array_length(scope->'instrument_ids')>2048 OR
  NOT (scope->'category' IN ('null'::jsonb,'"SECURITY"'::jsonb,'"CASH"'::jsonb,'"CRYPTO"'::jsonb,
   '"UNSUPPORTED"'::jsonb)) THEN REJECT; END IF;
 ids:=ARRAY[]::text[];
 FOR item IN SELECT value FROM pg_catalog.jsonb_array_elements(scope->'instrument_ids') LOOP
  token:=item#>>'{}';
  -- Canonical IDs are sorted and unique; each names an existing scoped instrument.
  IF pg_catalog.jsonb_typeof(item)<>'string' OR token COLLATE "C" !~
    '^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$' OR
   token='00000000-0000-0000-0000-000000000000' OR
   (pg_catalog.cardinality(ids)>0 AND token COLLATE "C"<=ids[pg_catalog.cardinality(ids)] COLLATE "C") OR
   NOT EXISTS(SELECT 1 FROM wl_pg.instruments i WHERE i.tenant_id=NEW.tenant_id AND
    i.portfolio_id=NEW.portfolio_id AND i.id=token::uuid) THEN REJECT; END IF;
  ids:=ids||token;
 END LOOP;
 IF NOT ((scope->>'tag'='all' AND scope->'category'='null'::jsonb AND pg_catalog.cardinality(ids)=0) OR
   (scope->>'tag'='category' AND scope->'category'<>'null'::jsonb AND pg_catalog.cardinality(ids)=0) OR
   (scope->>'tag'='instruments' AND scope->'category'='null'::jsonb AND pg_catalog.cardinality(ids)>0)) OR
  -- The key is the declared SnapshotHeadKey preimage, not a caller label.
  NEW.key_digest<>pg_catalog.encode(pg_catalog.sha256(wl_ingestion._canonical_v1(
   pg_catalog.jsonb_build_object('version',1,'tenant_id',NEW.tenant_id::text,
    'portfolio_id',NEW.portfolio_id::text,'account_id',NEW.account_id::text,
    'record_kind','holdings','instrument_scope',scope))),'hex') THEN REJECT; END IF;
 IF EXISTS(SELECT 1 FROM wl_ingestion.source_revisions r WHERE r.tenant_id=NEW.tenant_id AND
   r.portfolio_id=NEW.portfolio_id AND r.id IN (NEW.latest_revision_id,NEW.complete_base_revision_id) AND
   (r.collection<>'snapshots' OR r.accepted_change NOT IN ('original','correction'))) OR
  NOT EXISTS(SELECT 1 FROM wl_ingestion.source_revisions r WHERE r.tenant_id=NEW.tenant_id AND
   r.portfolio_id=NEW.portfolio_id AND r.id=NEW.latest_revision_id) OR
  (NEW.complete_base_revision_id IS NOT NULL AND NOT EXISTS(SELECT 1 FROM wl_ingestion.source_revisions r
   WHERE r.tenant_id=NEW.tenant_id AND r.portfolio_id=NEW.portfolio_id AND r.id=NEW.complete_base_revision_id))
  THEN REJECT; END IF;
 IF TG_OP='INSERT' THEN
  IF NEW.complete_base_revision_id<>NEW.latest_revision_id THEN CONFLICT; END IF;
  RETURN NEW;
 END IF;
 IF NEW.latest_revision_id=OLD.latest_revision_id THEN
  IF NEW.complete_base_revision_id IS DISTINCT FROM OLD.complete_base_revision_id THEN CONFLICT; END IF;
  RETURN NEW;
 END IF;
 -- A newer complete observation replaces the base; a partial one preserves it.
 IF NEW.complete_base_revision_id IS DISTINCT FROM OLD.complete_base_revision_id AND
  NEW.complete_base_revision_id IS DISTINCT FROM NEW.latest_revision_id THEN CONFLICT; END IF;
 SELECT * INTO target FROM wl_ingestion.source_revisions r WHERE r.tenant_id=NEW.tenant_id AND
  r.portfolio_id=NEW.portfolio_id AND r.id=NEW.latest_revision_id;
 IF target.accepted_change='correction' AND target.parent_id<>OLD.latest_revision_id THEN CONFLICT; END IF;
 -- The head cannot move back onto an ancestor of its current observation.
 path:=ARRAY[OLD.latest_revision_id]; cursor_id:=OLD.latest_revision_id;
 LOOP
  SELECT r.parent_id INTO cursor_id FROM wl_ingestion.source_revisions r WHERE r.tenant_id=NEW.tenant_id AND
   r.portfolio_id=NEW.portfolio_id AND r.id=cursor_id;
  EXIT WHEN cursor_id IS NULL;
  IF cursor_id=NEW.latest_revision_id OR cursor_id=ANY(path) THEN CONFLICT; END IF;
  path:=path||cursor_id;
 END LOOP;
 RETURN NEW;
EXCEPTION WHEN OTHERS THEN
 IF SQLSTATE='22023' AND SQLERRM IN ('import_invalid','import_conflict') THEN RAISE; END IF;
 RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';
END $head$;
REVOKE ALL ON FUNCTION wl_ingestion._head_v1() FROM PUBLIC;
'''.replace('REJECT;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_invalid';").replace(
    'CONFLICT;', "RAISE EXCEPTION USING ERRCODE='22023',MESSAGE='import_conflict';")


def _enum(column, choices):
    return column + ' IN (' + ','.join("'" + x + "'" for x in choices) + ')'


def _json_bytes(column, maximum, digest_column=None, nullable=False):
    result = [f'pg_catalog.octet_length({column}) BETWEEN 1 AND {maximum}',
              f'{column}=wl_ingestion._canonical_v1(pg_catalog.convert_from({column},\'UTF8\')::jsonb)']
    if digest_column:
        result.append(f'{digest_column}=pg_catalog.encode(pg_catalog.sha256({column}),\'hex\')')
    # Optional payloads remain nullable while every nonnull payload satisfies the
    # same restrictions. The explicit branch keeps NULL out of _canonical_v1,
    # which rejects NULL instead of returning unknown to the CHECK.
    if nullable:
        return [f'{column} IS NULL OR (' + ' AND '.join('(' + x + ')' for x in result) + ')']
    return result


def _value_rules(table):
    name = table['name']
    result = []
    for column in table['columns']:
        key, kind = column['name'], column['type']
        if kind == 'uuid':
            result.append(key + "<>'00000000-0000-0000-0000-000000000000'::uuid")
        elif kind == 'bigint':
            result.append(key + '>=0')
        elif kind == 'timestamptz':
            result.append(f'pg_catalog.isfinite({key})')
        elif kind == 'text':
            if (key in {'digest', 'installation_id'} or key.endswith('_digest')
                    or key.endswith('_version') and key != 'format_version'
                    or key == 'source_key' and name == 'source_revisions'):
                # source_revision is source text, not a digest. SourceKey's hash
                # is never accepted without the exact selector from its input.
                result.append(key + " COLLATE \"C\" ~ '^[0-9a-f]{64}$'")
            else:
                result.append(f'pg_catalog.length({key})<=4096')
    specific = {
        'sets': [
            _enum('state', ('RECEIVING','NORMALIZING','RECONCILING','NEEDS_MAPPING','CONFLICT',
                            'READY','COMMITTED','REJECTED','CANCELLED','EXPIRED')),
            'revision>=1', 'member_count BETWEEN 1 AND 4', 'actor_user_id=tenant_id',
            "expires_at=created_at+interval '86400 seconds'", 'reserved_bytes<=16777216',
            "(state='COMMITTED')=(receipt_id IS NOT NULL)",
            '(prepare_session_digest IS NULL)=(prepare_credential_version IS NULL)',
            "(prepare_session_digest IS NOT NULL)=(state IN ('NORMALIZING','RECONCILING'))",
            'prepare_credential_version>=1',
            _enum('cleanup_state', ('not_needed','pending','complete','failed'))],
        'members': [
            'ordinal BETWEEN 0 AND 3', 'raw_bytes BETWEEN 1 AND 10485760',
            'context_bytes IS NULL OR pg_catalog.octet_length(context_bytes) BETWEEN 1 AND 1048576',
            "context_bytes IS NULL OR context_digest=pg_catalog.encode(pg_catalog.sha256(context_bytes),'hex')",
            'availability_generation>=1',
            _enum('state', ('waiting','receiving','normalizing','admitted','reupload_required',
                            'rejected','cancelled','expired','committed'))],
        'leases': [
            _enum('work_kind', ('normalize','prepare','cleanup')), 'attempt>=1', 'fence>=1',
            _enum('state', ('offered','active','finished','expired','cancelled')),
            "(work_kind='normalize')=(member_id IS NOT NULL)", 'expires_at>=created_at',
            '(claim_request_id IS NULL)=(claim_request_digest IS NULL)',
            '(last_request_id IS NULL)=(last_request_digest IS NULL)',
            '(last_request_id IS NULL)=(last_result_bytes IS NULL)',
            "(work_kind='prepare')=(prepare_set_revision IS NOT NULL)",
            "(work_kind='prepare')=(prepare_accepted_generation IS NOT NULL)",
            "(work_kind='prepare')=(prepare_mapping_generation IS NOT NULL)",
            "(work_kind='prepare')=(prepare_control_generation IS NOT NULL)",
            'prepare_set_revision>=1',
            # Each normalize attempt took one raw slot at reserve; this records
            # whether it still holds it. Proofs belong to normalize attempts only.
            "(work_kind='normalize')=(raw_slot IS NOT NULL)", "raw_slot IN ('held','released')",
            "cleanup_proof_bytes IS NULL OR work_kind='normalize'"],
        'stages': ["codec='minimal-evidence-v1'", 'purge_at>=created_at'],
        'decisions': ['revision>=1','purge_at>=created_at'],
        'previews': ['set_revision>=1', '(plan_bytes IS NULL)=(plan_digest IS NULL)',
            'pg_catalog.octet_length(review_bytes)+COALESCE(pg_catalog.octet_length(plan_bytes),0)<=16777216',
            'purge_at>=created_at'],
        'accepted_inputs': ["codec='minimal-evidence-v1'"],
        'accepted_plans': ["codec='acceptance-plan-v1'"],
        'source_revisions': [
            _enum('collection', ('records','coverage','snapshots','membership')),
            _enum('source_change', ('original','correction','void')),
            _enum('accepted_change', ('original','correction','void','mirror','historical')),
            "pg_catalog.length(source_revision) BETWEEN 1 AND 256",
            "local_id COLLATE \"C\" ~ '^(0|[1-9][0-9]{0,7})$'",
            "accepted_change NOT IN ('correction','void') OR parent_id IS NOT NULL"],
        'snapshot_heads': ["fact_kind='holdings'"],
        'mappings': ['revision>=1', _enum('entity_kind', ('account','instrument','issuer')),
            "(entity_kind='account' AND account_id IS NOT NULL AND account_version IS NOT NULL "
            "AND instrument_id IS NULL AND instrument_version IS NULL AND issuer_id IS NULL AND issuer_version IS NULL) OR "
            "(entity_kind='instrument' AND instrument_id IS NOT NULL AND instrument_version IS NOT NULL "
            "AND account_id IS NULL AND account_version IS NULL AND issuer_id IS NULL AND issuer_version IS NULL) OR "
            "(entity_kind='issuer' AND issuer_id IS NOT NULL AND issuer_version IS NOT NULL "
            "AND account_id IS NULL AND account_version IS NULL AND instrument_id IS NULL AND instrument_version IS NULL)"],
        'authority_links': ['revision>=1', _enum('decision_kind', ('mirror','independent','authority','historical_only')),
            "(right_revision_id IS NULL)=(decision_kind='historical_only')", 'left_revision_id<>right_revision_id',
            'pg_catalog.length(evidence_reference) BETWEEN 1 AND 256'],
        'lineage': [_enum('collection', ('records','coverage','snapshots','membership')),
            "local_id COLLATE \"C\" ~ '^(0|[1-9][0-9]{0,7})$'"],
        'receipts': [_enum('operation_kind', ('CREATE','DECISIONS','CANCEL','ACCEPT')),
            "(operation_kind='ACCEPT')=(accepted_plan_id IS NOT NULL)",
            "(operation_kind='ACCEPT')=(plan_digest IS NOT NULL)"],
        'audit': [_enum('action', ('CREATED','DECIDED','CANCELLED','ACCEPTED','NO_CHANGE'))],
        'outbox': ["version=1", "type='facts.accepted.v1'", 'dispatched_at IS NULL'],
        'quotas': [_enum('bucket', ('read','control','raw','storage')),
            'reserved_bytes<=134217728','lease_count<=1','outstanding_sets<=8'],
        'instance_budgets': [_enum('bucket', ('read','control','raw','storage')),
            'reserved_bytes<=1073741824','lease_count<=4','outstanding_sets<=64'],
        'instance_state': ['id=1'],
        'workers': ['credential_epoch>=1','pg_catalog.length(peer_identity) BETWEEN 1 AND 256'],
    }
    result.extend(specific.get(name, ()))
    payloads = {
        'leases': [('last_result_bytes', 16384, None), ('cleanup_proof_bytes', 4096, None)],
        'stages': [('minimal_bytes', 4194304, 'digest')],
        'decisions': [('canonical_bytes', 16777216, 'digest')],
        'previews': [('plan_bytes', 16777216, 'plan_digest'), ('review_bytes', 16777216, 'review_digest')],
        'accepted_inputs': [('canonical_bytes', 4194304, 'digest')],
        'accepted_plans': [('canonical_bytes', 16777216, 'digest')],
        'source_revisions': [('typed_bytes', 4194304, 'typed_digest')],
        'snapshot_heads': [('scope_bytes', 4194304, None)],
        'lineage': [('source_claim_bytes', 4194304, None)],
        'receipts': [('result_bytes', 16384, None)],
        'outbox': [('payload_bytes', 4194304, 'payload_digest')],
        'instance_state': [('wrapper_catalog_bytes', 4194304, 'wrapper_catalog_digest')],
    }
    optional = {x['name'] for x in table['columns'] if x['nullable']}
    for column, maximum, hash_column in payloads.get(name, ()):
        result.extend(_json_bytes(column, maximum, hash_column, column in optional))
    return result


def tables_ddl():
    """Render tables/constraints only; no automatic migration or runtime grants."""
    spec = inventory()
    result = ['CREATE SCHEMA wl_ingestion;', 'REVOKE ALL ON SCHEMA wl_ingestion FROM PUBLIC;',
              CANONICAL_DDL]
    for table in spec['tables']:
        name = table['name']
        columns = []
        for item in table['columns']:
            key, kind = item['name'], item['type']
            generated = ''
            if name == 'mappings' and key in {'entity_id', 'entity_version'}:
                suffix = '_id' if key == 'entity_id' else '_version'
                generated = ' GENERATED ALWAYS AS (COALESCE(' + ','.join(
                    x + suffix for x in ('account','instrument','issuer')) + ')) STORED'
            columns.append(key + ' ' + kind + generated + ('' if item['nullable'] else ' NOT NULL'))
        for index in spec['indexes_and_unique_constraints']:
            if index['table'] == name and index['kind'] in {'PRIMARY_KEY', 'UNIQUE'}:
                phrase = 'PRIMARY KEY' if index['kind'] == 'PRIMARY_KEY' else 'UNIQUE'
                columns.append('CONSTRAINT ' + index['name'] + ' ' + phrase +
                               '(' + ','.join(index['columns']) + ')')
        rules = _value_rules(table)
        columns.append('CONSTRAINT ' + name + '_values_ck CHECK(' +
                       ' AND '.join('(' + rule + ')' for rule in rules) + ')')
        result.append('CREATE TABLE wl_ingestion.' + name + '(\n ' + ',\n '.join(columns) + '\n);')
        if table['scope'] == 'tenant':
            result.append('ALTER TABLE wl_ingestion.' + name + ' ENABLE ROW LEVEL SECURITY;')
            result.append('ALTER TABLE wl_ingestion.' + name + ' FORCE ROW LEVEL SECURITY;')
    for fk in spec['foreign_keys']:
        result.append('ALTER TABLE wl_ingestion.' + fk['table'] + ' ADD CONSTRAINT ' + fk['name'] +
            ' FOREIGN KEY(' + ','.join(fk['columns']) + ') REFERENCES ' + fk['target'] +
            '(' + ','.join(fk['target_columns']) + ') ON UPDATE NO ACTION ON DELETE NO ACTION'
            ' DEFERRABLE INITIALLY DEFERRED;')
    predicates = {
        'UNIQUE_PARTIAL_NORMALIZE_ACTIVE': "work_kind='normalize' AND state IN ('offered','active')",
        'UNIQUE_PARTIAL_PREPARE_ACTIVE': "work_kind='prepare' AND state IN ('offered','active')",
        'UNIQUE_PARTIAL_CLAIM_REQUEST_NOT_NULL': 'claim_request_id IS NOT NULL',
    }
    for index in spec['indexes_and_unique_constraints']:
        if index['kind'] in {'PRIMARY_KEY','UNIQUE'}:
            continue
        result.append('CREATE ' + ('' if index['kind'] == 'INDEX' else 'UNIQUE ') +
            'INDEX ' + index['name'] + ' ON wl_ingestion.' + index['table'] +
            '(' + ','.join(index['columns']) + ')' +
            (' WHERE ' + predicates[index['kind']] if index['kind'] in predicates else '') + ';')
    result.append('REVOKE ALL ON ALL TABLES IN SCHEMA wl_ingestion FROM PUBLIC;')
    return '\n'.join(result)


def policies_ddl(runtime_role, owner_role, *, tables=TENANT_TABLES):
    """Render explicit forced-RLS policies for verified migration-owned roles."""
    for role in (runtime_role, owner_role):
        if (type(role) is not str or role == 'public'
                or not re.fullmatch(r'[a-z_][a-z0-9_]{0,62}', role, re.ASCII)):
            raise ValueError('Invalid migration role')
    if runtime_role == owner_role:
        raise ValueError('Separate migration role required')
    if type(tables) is not tuple or not tables or any(
            type(name) is not str or not re.fullmatch(r'[a-z_]+', name, re.ASCII) for name in tables):
        raise ValueError('Invalid policy table')
    statements = []
    for name in tables:
        statements.extend([
            f'CREATE POLICY runtime_scope ON wl_ingestion.{name} TO "{runtime_role}" USING('
            "tenant_id=NULLIF(pg_catalog.current_setting('ledger.tenant_id',true),'')::uuid AND "
            "portfolio_id=NULLIF(pg_catalog.current_setting('ledger.portfolio_id',true),'')::uuid);",
            f'CREATE POLICY operator_scope ON wl_ingestion.{name} TO "{owner_role}" USING(true) WITH CHECK(true);',
        ])
    return '\n'.join(statements)


def triggers_ddl():
    """Install only after every exact guard function has been independently checked."""
    statements = []
    for trigger in inventory()['triggers']:
        statements.append('CREATE TRIGGER ' + trigger['name'] + ' BEFORE ' +
            ' OR '.join(trigger['events']) + ' ON wl_ingestion.' + trigger['table'] +
            ' FOR EACH ROW EXECUTE FUNCTION wl_ingestion.' + trigger['function'] + '();')
    return '\n'.join(statements)
