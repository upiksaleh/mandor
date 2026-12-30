"""Create what mandor made at code hosts, such as comments and pull requests."""

import sqlalchemy as sa
from alembic import op

revision = "0013"
down_revision = "0012"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "external_actions",
        sa.Column("key", sa.String(), nullable=False),
        sa.Column("operation_id", sa.String()),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("repository_id", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("actor", sa.String()),
        sa.Column("state", sa.String(), nullable=False),
        sa.Column("number", sa.Integer()),
        sa.Column("url", sa.String()),
        sa.PrimaryKeyConstraint("key", name="pk_external_actions"),
        sa.ForeignKeyConstraint(
            ["operation_id"],
            ["operations.operation_id"],
            name="fk_external_actions_operation_id",
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repository_bindings.repository_id"],
            name="fk_external_actions_repository_id",
        ),
    )
    op.create_index("ix_external_actions_operation_id", "external_actions", ["operation_id"])


def downgrade() -> None:
    op.drop_table("external_actions")
