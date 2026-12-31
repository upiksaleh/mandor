"""Store workflow permissions and automatic triage on the operation snapshot."""

import sqlalchemy as sa
from alembic import op

revision = "0024"
down_revision = "0023"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "prompt_snapshots", sa.Column("may_start", sa.JSON(), nullable=False, server_default="[]")
    )
    op.add_column(
        "prompt_snapshots",
        sa.Column("auto_start", sa.Boolean(), nullable=False, server_default="0"),
    )


def downgrade() -> None:
    op.drop_column("prompt_snapshots", "auto_start")
    op.drop_column("prompt_snapshots", "may_start")
