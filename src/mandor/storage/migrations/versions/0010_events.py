"""Create events from elsewhere and the work items they are about."""

import sqlalchemy as sa
from alembic import op

revision = "0010"
down_revision = "0009"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "work_items",
        sa.Column("work_item_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("external_ref", sa.String(), nullable=False),
        sa.Column("title", sa.String(), nullable=False),
        sa.Column("url", sa.String(), nullable=False),
        sa.PrimaryKeyConstraint("work_item_id", name="pk_work_items"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.project_id"], name="fk_work_items_project_id"
        ),
        sa.UniqueConstraint(
            "project_id",
            "provider",
            "external_ref",
            name="uq_work_items_project_id_provider_external_ref",
        ),
    )
    op.create_table(
        "outbox_events",
        sa.Column("event_id", sa.String(), nullable=False),
        sa.Column("source", sa.String(), nullable=False),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("delivery_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String()),
        sa.Column("repository", sa.String()),
        sa.Column("work_item_id", sa.String()),
        sa.Column("external_ref", sa.String(), nullable=False),
        sa.Column("actor_ref", sa.String(), nullable=False),
        sa.Column("occurred_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("received_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("correlation_id", sa.String(), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("before", sa.JSON(), nullable=False),
        sa.Column("after", sa.JSON(), nullable=False),
        sa.Column("outcomes", sa.JSON(none_as_null=True)),
        sa.PrimaryKeyConstraint("event_id", name="pk_outbox_events"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.project_id"], name="fk_outbox_events_project_id"
        ),
        sa.ForeignKeyConstraint(
            ["work_item_id"], ["work_items.work_item_id"], name="fk_outbox_events_work_item_id"
        ),
        sa.UniqueConstraint("source", "delivery_id", name="uq_outbox_events_source_delivery_id"),
    )
    # Written out, because Alembic would build this table again to add a foreign key, and the
    # tables that refer to it do not allow that.
    op.execute(
        "ALTER TABLE operations ADD COLUMN work_item_id VARCHAR "
        "CONSTRAINT fk_operations_work_item_id REFERENCES work_items (work_item_id)"
    )


def downgrade() -> None:
    op.drop_column("operations", "work_item_id")
    op.drop_table("outbox_events")
    op.drop_table("work_items")
