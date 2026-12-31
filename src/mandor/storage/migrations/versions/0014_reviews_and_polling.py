"""Store how far events were read, what else they tell, and why an approval is needed."""

import sqlalchemy as sa
from alembic import op

revision = "0014"
down_revision = "0013"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "event_cursors",
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("repository_ref", sa.String(), nullable=False),
        sa.Column("cursor", sa.String()),
        sa.Column("read_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String()),
        sa.PrimaryKeyConstraint("source", "repository_ref", name="pk_event_cursors"),
    )
    op.add_column(
        "outbox_events", sa.Column("details", sa.JSON(), nullable=False, server_default="{}")
    )
    op.add_column("outbox_events", sa.Column("outsider", sa.String()))
    op.add_column("work_items", sa.Column("branch", sa.String()))
    op.add_column("approvals", sa.Column("reason", sa.String()))
    op.create_table(
        "agent_turns",
        sa.Column("turn_id", sa.String(), nullable=False),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("profile", sa.String(), nullable=False),
        sa.Column("client", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("is_new_session", sa.Boolean(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("process", sa.JSON(none_as_null=True)),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("usage", sa.JSON(none_as_null=True)),
        sa.Column("error", sa.String()),
        sa.PrimaryKeyConstraint("turn_id", name="pk_agent_turns"),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["operations.operation_id"], name="fk_agent_turns_operation_id"
        ),
    )
    op.create_index("ix_agent_turns_operation_id", "agent_turns", ["operation_id"])
    op.create_index("ix_agent_turns_session", "agent_turns", ["session"])


def downgrade() -> None:
    op.drop_table("agent_turns")
    op.drop_column("approvals", "reason")
    op.drop_column("work_items", "branch")
    op.drop_column("outbox_events", "outsider")
    op.drop_column("outbox_events", "details")
    op.drop_table("event_cursors")
