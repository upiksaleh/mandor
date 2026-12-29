"""Store which engine runs an operation, its workflow, and the run it started."""

import sqlalchemy as sa
from alembic import op

revision = "0009"
down_revision = "0008"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "prompt_snapshots",
        sa.Column("engine", sa.String(), nullable=False, server_default="builtin"),
    )
    op.add_column("prompt_snapshots", sa.Column("engine_workflow", sa.String()))
    op.add_column("prompt_snapshots", sa.Column("engine_definition", sa.String()))
    op.add_column("operation_runs", sa.Column("engine_run_id", sa.String()))


def downgrade() -> None:
    op.drop_column("operation_runs", "engine_run_id")
    op.drop_column("prompt_snapshots", "engine_definition")
    op.drop_column("prompt_snapshots", "engine_workflow")
    op.drop_column("prompt_snapshots", "engine")
