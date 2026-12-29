"""Create agents and their registration history."""

import sqlalchemy as sa
from alembic import op

revision = "0003"
down_revision = "0002"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_clients",
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("default_project", sa.String()),
        sa.PrimaryKeyConstraint("name", name="pk_agent_clients"),
        sa.ForeignKeyConstraint(
            ["default_project"], ["projects.name"], name="fk_agent_clients_default_project"
        ),
    )
    op.create_table(
        "agent_registrations",
        sa.Column("registration_id", sa.String(), nullable=False),
        sa.Column("agent", sa.String(), nullable=False),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requester", sa.String(), nullable=False),
        sa.Column("manifest", sa.JSON(), nullable=False),
        sa.Column("default_project_granted", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("registration_id", name="pk_agent_registrations"),
        sa.ForeignKeyConstraint(
            ["agent"], ["agent_clients.name"], name="fk_agent_registrations_agent"
        ),
    )


def downgrade() -> None:
    op.drop_table("agent_registrations")
    op.drop_table("agent_clients")
