"""Install account closures only inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import closure_schema

revision = "0007_account_closures"
down_revision = "0006_user_preferences"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    roles = attributes.get("closures_operator_roles")
    if roles is None:
        raise RuntimeError("Explicit account closures operator transaction required")
    runtime_role, owner_role = roles
    bind = op.get_bind()
    fault = attributes.get("closures_fault")
    for point, sql in closure_schema.phases(runtime_role, owner_role):
        bind.exec_driver_sql(sql, execution_options={"no_parameters": True})
        if fault is not None:
            fault(point)


def downgrade():
    raise RuntimeError("Destructive account closures downgrade is not supported")
