"""Remember queued pull requests and paused repositories across restarts."""

import sqlalchemy as sa
from alembic import op

revision = "0020"
down_revision = "0019"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "merge_entries",
        sa.Column("ref", sa.String(), primary_key=True),
        sa.Column("number", sa.Integer(), primary_key=True),
        sa.Column("operation_id", sa.String(), nullable=False),
        sa.Column("entered", sa.DateTime(timezone=True), nullable=False),
        sa.Column("head", sa.String(), nullable=False),
        sa.Column("reason", sa.String(), nullable=False),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("manual", sa.Boolean(), nullable=False),
        sa.Column("evidence", sa.String(), nullable=False),
        sa.Column("since", sa.DateTime(timezone=True)),
        sa.Column("base", sa.String(), nullable=False),
        sa.Column("expected_tree", sa.String(), nullable=False),
        sa.Column("inherited", sa.JSON(), nullable=False),
        sa.Column("notify", sa.Boolean(), nullable=False),
        sa.Column("workflow", sa.String()),
    )
    op.create_table("merge_pauses", sa.Column("ref", sa.String(), primary_key=True))


def downgrade() -> None:
    op.drop_table("merge_pauses")
    op.drop_table("merge_entries")
