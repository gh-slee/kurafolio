"""Install the user preferences table and functions only inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import preferences_schema

revision = "0006_user_preferences"
down_revision = "0005_invite_status"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    if not attributes.get("preferences_operator"):
        raise RuntimeError("Explicit preferences operator transaction required")
    op.get_bind().exec_driver_sql(preferences_schema.ddl(), execution_options={"no_parameters": True})
    fault = attributes.get("preferences_fault")
    if fault is not None:
        fault("after_functions")


def downgrade():
    raise RuntimeError("Destructive preferences downgrade is not supported")
