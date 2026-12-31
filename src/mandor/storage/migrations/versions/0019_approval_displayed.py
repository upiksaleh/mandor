"""Remember when an approval was shown in a GitHub status comment."""

import sqlalchemy as sa
from alembic import op

revision = "0019"
down_revision = "0018"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("approvals", sa.Column("displayed_at", sa.DateTime(timezone=True)))


def downgrade() -> None:
    op.drop_column("approvals", "displayed_at")
