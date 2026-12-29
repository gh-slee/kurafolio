"""Install the competing streams revision inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import streams_schema

revision = "0011_competing_streams"
down_revision = "0010_import_scale"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    roles = attributes.get("streams_operator_roles")
    operator = attributes.get("streams_operator")
    if roles is None or operator is None:
        raise RuntimeError("Explicit competing streams operator transaction required")
    runtime_role, market_role, owner_role = roles
    if owner_role != operator:
        raise RuntimeError("Explicit competing streams operator transaction required")
    bind = op.get_bind()
    fault = attributes.get("streams_fault")
    for point, sql in streams_schema.phases(runtime_role, market_role, owner_role):
        if sql.strip():
            bind.exec_driver_sql(sql, execution_options={"no_parameters": True})
        if fault is not None:
            fault(point)


def downgrade():
    raise RuntimeError("Competing streams downgrade is not supported")
