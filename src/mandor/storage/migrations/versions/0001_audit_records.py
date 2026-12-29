"""Create the audit log."""

import sqlalchemy as sa
from alembic import op

revision = "0001"
down_revision = None
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "audit_records",
        sa.Column("audit_id", sa.String(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requester", sa.String(), nullable=False),
        sa.Column("command", sa.String(), nullable=False),
        sa.Column("result", sa.String(), nullable=False),
        sa.Column("correlation_id", sa.String(), nullable=False),
        sa.Column("agent", sa.String()),
        sa.Column("runner", sa.String()),
        sa.Column("project", sa.String()),
        sa.Column("repository", sa.String()),
        sa.Column("effective_actor", sa.String()),
        sa.Column("input_reference", sa.String()),
        sa.Column("input_summary", sa.String()),
        sa.Column("policy_decision", sa.String()),
        sa.Column("prompt_version", sa.String()),
        sa.Column("workflow_version", sa.String()),
        sa.Column("resource_provider", sa.String()),
        sa.Column("resource_kind", sa.String()),
        sa.Column("desired_digest", sa.String()),
        sa.Column("observed_digest", sa.String()),
        sa.Column("change_plan", sa.String()),
        sa.Column("error", sa.String()),
        sa.PrimaryKeyConstraint("audit_id", name="pk_audit_records"),
    )
    op.create_index("ix_audit_records_correlation_id", "audit_records", ["correlation_id"])


def downgrade() -> None:
    op.drop_table("audit_records")
