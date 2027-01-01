"""Grant no remote workflow access to existing project members."""

import sqlalchemy as sa
from alembic import op

revision = "0025"
down_revision = "0024"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "project_memberships",
        sa.Column("mcp_workflows", sa.JSON(), nullable=False, server_default="[]"),
    )


def downgrade() -> None:
    op.drop_column("project_memberships", "mcp_workflows")
