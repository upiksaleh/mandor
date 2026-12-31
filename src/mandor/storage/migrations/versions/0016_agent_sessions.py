"""Remember which session an agent can go on with in a worktree."""

import sqlalchemy as sa
from alembic import op

revision = "0016"
down_revision = "0015"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_sessions",
        sa.Column("worktree_id", sa.String(), nullable=False),
        sa.Column("profile", sa.String(), nullable=False),
        sa.Column("session", sa.String(), nullable=False),
        sa.Column("profile_digest", sa.String(), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("worktree_id", "profile", name="pk_agent_sessions"),
        sa.ForeignKeyConstraint(
            ["worktree_id"], ["worktrees.worktree_id"], name="fk_agent_sessions_worktree_id"
        ),
    )


def downgrade() -> None:
    op.drop_table("agent_sessions")
