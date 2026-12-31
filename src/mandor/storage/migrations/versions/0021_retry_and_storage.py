"""Remember retry timing and attempts for operations."""

import sqlalchemy as sa
from alembic import op

revision = "0021"
down_revision = "0020"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("operation_runs", sa.Column("retry_at", sa.DateTime(timezone=True)))
    op.add_column(
        "operation_runs", sa.Column("attempts", sa.Integer(), nullable=False, server_default="0")
    )


def downgrade() -> None:
    op.drop_column("operation_runs", "attempts")
    op.drop_column("operation_runs", "retry_at")
