"""Create operations and their state changes."""

import sqlalchemy as sa
from alembic import op

revision = "0004"
down_revision = "0003"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operations",
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("project", sa.String(), nullable=False),
        sa.Column("repository", sa.String(), nullable=False),
        sa.Column("agent", sa.String(), nullable=False),
        sa.Column("workflow", sa.String(), nullable=False),
        sa.Column("requester", sa.String(), nullable=False),
        sa.Column("correlation_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("failure_code", sa.String()),
        sa.Column("failure_message", sa.String()),
        sa.Column("failure_retryable", sa.Boolean()),
        sa.PrimaryKeyConstraint("operation_id", name="pk_operations"),
        sa.ForeignKeyConstraint(["project"], ["projects.name"], name="fk_operations_project"),
        sa.ForeignKeyConstraint(["agent"], ["agent_clients.name"], name="fk_operations_agent"),
    )
    op.create_table(
        "operation_events",
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("revision", sa.Integer(), nullable=False),
        sa.Column("from_state", sa.String()),
        sa.Column("to_state", sa.String(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("operation_id", "revision", name="pk_operation_events"),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["operations.operation_id"], name="fk_operation_events_operation_id"
        ),
    )


def downgrade() -> None:
    op.drop_table("operation_events")
    op.drop_table("operations")
