"""Store the digest of the token each agent proves its identity with."""

import sqlalchemy as sa
from alembic import op

revision = "0011"
down_revision = "0010"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("agent_clients", sa.Column("token_digest", sa.String()))
    op.create_index("ix_agent_clients_token_digest", "agent_clients", ["token_digest"], unique=True)


def downgrade() -> None:
    op.drop_index("ix_agent_clients_token_digest", "agent_clients")
    op.drop_column("agent_clients", "token_digest")
