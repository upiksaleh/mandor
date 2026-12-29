"""Create approvals."""

import sqlalchemy as sa
from alembic import op

revision = "0008"
down_revision = "0007"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "approvals",
        sa.Column("approval_id", sa.String(), nullable=False),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("requester", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("gate", sa.JSON(none_as_null=True)),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("approver", sa.String()),
        sa.Column("channel", sa.String()),
        sa.Column("decided_at", sa.DateTime(timezone=True)),
        sa.Column("evidence", sa.String()),
        sa.PrimaryKeyConstraint("approval_id", name="pk_approvals"),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["operations.operation_id"], name="fk_approvals_operation_id"
        ),
    )
    op.create_index("ix_approvals_operation_id", "approvals", ["operation_id"])


def downgrade() -> None:
    op.drop_table("approvals")
