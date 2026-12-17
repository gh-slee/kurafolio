"""Install bounded validators only inside the explicit operator transaction."""
from alembic import context, op
from kurafolio.persistence import validator_schema

revision = "0008_bounded_validators"
down_revision = "0007_account_closures"
branch_labels = None
depends_on = None


def upgrade():
    attributes = context.config.attributes
    roles = attributes.get("validators_operator_roles")
    if roles is None:
        raise RuntimeError("Explicit bounded validators operator transaction required")
    runtime_role, owner_role = roles
    bind = op.get_bind()
    fault = attributes.get("validators_fault")
    for point, sql in validator_schema.phases(runtime_role, owner_role):
        bind.exec_driver_sql(sql, execution_options={"no_parameters": True})
        if fault is not None:
            fault(point)


def downgrade():
    raise RuntimeError("Bounded validators downgrade is not supported")
