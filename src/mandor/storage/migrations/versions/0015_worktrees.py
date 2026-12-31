"""Remember where each worktree is, and what else a work item is known as."""

import sqlalchemy as sa
from alembic import op

revision = "0015"
down_revision = "0014"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_item_references",
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("external_ref", sa.String(), nullable=False),
        sa.Column("work_item_id", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint(
            "project_id", "provider", "external_ref", name="pk_work_item_references"
        ),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.project_id"], name="fk_work_item_references_project_id"
        ),
        sa.ForeignKeyConstraint(
            ["work_item_id"],
            ["work_items.work_item_id"],
            name="fk_work_item_references_work_item_id",
        ),
    )
    op.create_table(
        "worktrees",
        sa.Column("worktree_id", sa.String(), nullable=False),
        sa.Column("repository_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("work_item_id", sa.String()),
        sa.Column("path", sa.String()),
        sa.Column("git_name", sa.String(), nullable=False),
        sa.Column("branch", sa.String(), nullable=False),
        sa.Column("saved_commit", sa.String()),
        sa.Column("is_set_up", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("closed_at", sa.DateTime(timezone=True)),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.PrimaryKeyConstraint("worktree_id", name="pk_worktrees"),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repository_bindings.repository_id"],
            name="fk_worktrees_repository_id",
        ),
        sa.ForeignKeyConstraint(
            ["work_item_id"], ["work_items.work_item_id"], name="fk_worktrees_work_item_id"
        ),
    )
    op.create_index("ix_worktrees_work_item_id", "worktrees", ["work_item_id"])
    # Written out, because Alembic would build this table again to add a foreign key.
    op.execute(
        "ALTER TABLE operation_runs ADD COLUMN worktree_id VARCHAR "
        "CONSTRAINT fk_operation_runs_worktree_id REFERENCES worktrees (worktree_id)"
    )
    # Until now every operation had a worktree of its own, at a place that only the runner knows.
    op.execute(
        "INSERT INTO worktrees (worktree_id, repository_id, name, git_name, branch, saved_commit, "
        "is_set_up, created_at, last_used_at) "
        "SELECT 'wt' || substr(o.operation_id, 3), b.repository_id, o.operation_id, "
        "o.operation_id, 'mandor/' || o.operation_id, r.base_commit, r.setup_done, o.created_at, "
        "o.created_at FROM operation_runs r "
        "JOIN operations o ON o.operation_id = r.operation_id "
        "JOIN projects p ON p.name = o.project "
        "JOIN repository_bindings b ON b.project_id = p.project_id AND b.name = o.repository "
        "WHERE r.base_commit IS NOT NULL"
    )
    op.execute(
        "UPDATE operation_runs SET worktree_id = 'wt' || substr(operation_id, 3) "
        "WHERE base_commit IS NOT NULL"
    )


def downgrade() -> None:
    op.drop_column("operation_runs", "worktree_id")
    op.drop_table("worktrees")
    op.drop_table("work_item_references")
