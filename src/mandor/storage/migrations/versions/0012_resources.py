"""Create the resources that mandor keeps at a vendor, and the changes it sent there."""

import sqlalchemy as sa
from alembic import op

revision = "0012"
down_revision = "0011"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "managed_resources",
        sa.Column("resource_id", sa.String(), nullable=False),
        sa.Column("project_id", sa.String(), nullable=False),
        sa.Column("repository_id", sa.String()),
        sa.Column("provider", sa.String(), nullable=False),
        sa.Column("kind", sa.String(), nullable=False),
        sa.Column("logical_name", sa.String(), nullable=False),
        sa.Column("desired_spec", sa.JSON(), nullable=False),
        sa.Column("ownership", sa.String(), nullable=False),
        sa.Column("managed_by", sa.String(), nullable=False),
        sa.Column("lifecycle_state", sa.String(), nullable=False),
        sa.Column("external_ref", sa.String()),
        sa.Column("observed_spec", sa.JSON(none_as_null=True)),
        sa.Column("observed_digest", sa.String()),
        sa.Column("last_sync_at", sa.DateTime(timezone=True)),
        sa.Column("last_error", sa.String()),
        sa.Column("adopted", sa.Boolean(), nullable=False),
        sa.PrimaryKeyConstraint("resource_id", name="pk_managed_resources"),
        sa.ForeignKeyConstraint(
            ["project_id"], ["projects.project_id"], name="fk_managed_resources_project_id"
        ),
        sa.ForeignKeyConstraint(
            ["repository_id"],
            ["repository_bindings.repository_id"],
            name="fk_managed_resources_repository_id",
        ),
        sa.UniqueConstraint(
            "project_id",
            "provider",
            "kind",
            "repository_id",
            "logical_name",
            name="uq_managed_resources_project_id_provider_kind_repository_id_logical_name",
        ),
    )
    op.create_table(
        "resource_sync_runs",
        sa.Column("run_id", sa.String(), nullable=False),
        sa.Column("resource_id", sa.String(), nullable=False),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True)),
        sa.Column("error", sa.String()),
        sa.PrimaryKeyConstraint("run_id", name="pk_resource_sync_runs"),
        sa.ForeignKeyConstraint(
            ["resource_id"],
            ["managed_resources.resource_id"],
            name="fk_resource_sync_runs_resource_id",
        ),
    )


def downgrade() -> None:
    op.drop_table("resource_sync_runs")
    op.drop_table("managed_resources")
