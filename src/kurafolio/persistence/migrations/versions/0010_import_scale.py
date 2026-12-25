"""Install the import scale revision inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import scale_schema

revision = "0010_import_scale"
down_revision = "0009_market_prices"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    roles = attributes.get("scale_operator_roles")
    operator = attributes.get("scale_operator")
    if roles is None or operator is None:
        raise RuntimeError("Explicit import scale operator transaction required")
    runtime_role, market_role, owner_role = roles
    if owner_role != operator:
        raise RuntimeError("Explicit import scale operator transaction required")
    bind = op.get_bind()
    fault = attributes.get("scale_fault")
    for point, sql in scale_schema.phases(runtime_role, market_role, owner_role):
        if sql.strip():
            bind.exec_driver_sql(sql, execution_options={"no_parameters": True})
        if fault is not None:
            fault(point)


def downgrade():
    raise RuntimeError("Import scale downgrade is not supported")
