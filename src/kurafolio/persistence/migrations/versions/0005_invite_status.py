"""Install the invitation status function only inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import invite_status_schema

revision = "0005_invite_status"
down_revision = "0004_ingestion"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    if not attributes.get("invite_status_operator"):
        raise RuntimeError("Explicit invite status operator transaction required")
    op.get_bind().exec_driver_sql(invite_status_schema.ddl(), execution_options={"no_parameters": True})
    fault = attributes.get("invite_status_fault")
    if fault is not None:
        fault("after_functions")


def downgrade():
    raise RuntimeError("Destructive invite status downgrade is not supported")
