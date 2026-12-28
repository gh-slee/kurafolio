"""Install the market prices schema inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import market_schema

revision = "0009_market_prices"
down_revision = "0008_bounded_validators"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    roles = attributes.get("market_roles")
    operator = attributes.get("market_operator")
    if roles is None or operator is None:
        raise RuntimeError("Explicit market prices operator transaction required")
    runtime_role, market_role, owner_role = roles
    if owner_role != operator:
        raise RuntimeError("Explicit market prices operator transaction required")
    bind = op.get_bind()
    fault = attributes.get("market_fault")
    for point, sql in market_schema.phases(runtime_role, market_role, owner_role):
        bind.exec_driver_sql(sql, execution_options={"no_parameters": True})
        if fault is not None:
            fault(point)


def downgrade():
    raise RuntimeError("Destructive market prices downgrade is not supported")
