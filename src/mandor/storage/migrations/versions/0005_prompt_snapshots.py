"""Create prompt snapshots and idempotency keys, and tie audit records to operations."""

import sqlalchemy as sa
from alembic import op

revision = "0005"
down_revision = "0004"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "prompt_snapshots",
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("prompt", sa.String(), nullable=False),
        sa.Column("prompt_digest", sa.String(), nullable=False),
        sa.Column("inputs", sa.JSON(), nullable=False),
        sa.Column("workflow_version", sa.Integer(), nullable=False),
        sa.Column("workflow_digest", sa.String(), nullable=False),
        sa.Column("template", sa.String(), nullable=False),
        sa.Column("template_version", sa.Integer(), nullable=False),
        sa.Column("template_digest", sa.String(), nullable=False),
        sa.Column("profile_version", sa.Integer(), nullable=False),
        sa.Column("profile_digest", sa.String(), nullable=False),
        sa.Column("command", sa.JSON(), nullable=False),
        sa.Column("env", sa.JSON(), nullable=False),
        sa.Column("timeout_minutes", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("operation_id", name="pk_prompt_snapshots"),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["operations.operation_id"], name="fk_prompt_snapshots_operation_id"
        ),
    )
    op.create_table(
        "idempotency_keys",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("request_digest", sa.String(), nullable=False),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("key", name="pk_idempotency_keys"),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["operations.operation_id"], name="fk_idempotency_keys_operation_id"
        ),
    )
    op.add_column("audit_records", sa.Column("operation_id", sa.String()))
    op.create_index("ix_audit_records_operation_id", "audit_records", ["operation_id"])


def downgrade() -> None:
    op.drop_index("ix_audit_records_operation_id", "audit_records")
    op.drop_column("audit_records", "operation_id")
    op.drop_table("idempotency_keys")
    op.drop_table("prompt_snapshots")
