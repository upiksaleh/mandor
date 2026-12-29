"""Create the progress and lease of running operations."""

import sqlalchemy as sa
from alembic import op

revision = "0007"
down_revision = "0006"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "operation_runs",
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("lease_token", sa.String()),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True)),
        sa.Column("base_commit", sa.String()),
        sa.Column("setup_done", sa.Boolean(), nullable=False),
        sa.Column("pid", sa.Integer()),
        sa.Column("process_started", sa.String()),
        sa.PrimaryKeyConstraint("operation_id", name="pk_operation_runs"),
        sa.ForeignKeyConstraint(
            ["operation_id"], ["operations.operation_id"], name="fk_operation_runs_operation_id"
        ),
    )


def downgrade() -> None:
    op.drop_table("operation_runs")
