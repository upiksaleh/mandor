"""Keep the operation tree used by workflows that start workflows."""

from alembic import op

revision = "0022"
down_revision = "0021"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.execute(
        "ALTER TABLE operations ADD COLUMN parent_operation_id VARCHAR "
        "CONSTRAINT fk_operations_parent_operation_id REFERENCES operations (operation_id)"
    )
    op.create_index("ix_operations_parent_operation_id", "operations", ["parent_operation_id"])


def downgrade() -> None:
    op.drop_index("ix_operations_parent_operation_id", table_name="operations")
    op.drop_column("operations", "parent_operation_id")
