"""Create projects, their repositories, and agent roles."""

import sqlalchemy as sa
from alembic import op

revision = "0002"
down_revision = "0001"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "projects",
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", name="pk_projects"),
        sa.UniqueConstraint("name", name="uq_projects_name"),
    )
    op.create_table(
        "repository_bindings",
        sa.Column("repository_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("external_ref", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("default_branch", sa.String(), nullable=False),
        sa.Column("working_directory", sa.String(), nullable=False),
        sa.Column("active", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("repository_id", name="pk_repository_bindings"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.project_id"], name="fk_repository_bindings_project_id"
        ),
        sa.UniqueConstraint("project_id", "name", name="uq_repository_bindings_project_id_name"),
    )
    op.create_table(
        "project_memberships",
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("agent", sa.String(), nullable=False),
        sa.Column("role", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("project_id", "agent", name="pk_project_memberships"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.project_id"], name="fk_project_memberships_project_id"
        ),
    )


def downgrade() -> None:
    op.drop_table("project_memberships")
    op.drop_table("repository_bindings")
    op.drop_table("projects")
