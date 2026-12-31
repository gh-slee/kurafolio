"""Install the market FX revision inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import fx_schema

revision = "0012_market_fx"
down_revision = "0011_competing_streams"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    roles = attributes.get("fx_operator_roles")
    operator = attributes.get("fx_operator")
    if roles is None or operator is None:
        raise RuntimeError("Explicit market FX operator transaction required")
    runtime_role, market_role, owner_role = roles
    if owner_role != operator:
        raise RuntimeError("Explicit market FX operator transaction required")
    bind = op.get_bind()
    fault = attributes.get("fx_fault")
    for point, sql in fx_schema.phases(runtime_role, market_role, owner_role):
        if sql.strip():
            bind.exec_driver_sql(sql, execution_options={"no_parameters": True})
        if fault is not None:
            fault(point)


def downgrade():
    raise RuntimeError("Market FX downgrade is not supported")
