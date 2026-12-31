"""Keep the choices a triage agent was offered when its operation started."""

import sqlalchemy as sa
from alembic import op

revision = "0023"
down_revision = "0022"
branch_labels = None
depends_on = None


def upgrade() -> None:
    for name in ("labels", "reviewers"):
        op.add_column(
            "prompt_snapshots", sa.Column(name, sa.JSON(), nullable=False, server_default="[]")
        )


def downgrade() -> None:
    for name in ("labels", "reviewers"):
        op.drop_column("prompt_snapshots", name)
