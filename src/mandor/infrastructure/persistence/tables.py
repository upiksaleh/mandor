from datetime import UTC, datetime

from sqlalchemy import DateTime, Dialect, ForeignKey, MetaData, TypeDecorator, UniqueConstraint
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship


class UtcDateTime(TypeDecorator[datetime]):
    """Keeps datetimes aware: SQLite drops the time zone, so it is restored on read."""

    impl = DateTime(timezone=True)
    cache_ok = True

    def process_bind_param(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None:
            return None
        if value.tzinfo is None:
            raise ValueError("refusing to store a datetime without a time zone")
        return value.astimezone(UTC)

    def process_result_value(self, value: datetime | None, dialect: Dialect) -> datetime | None:
        if value is None or value.tzinfo is not None:
            return value
        return value.replace(tzinfo=UTC)


class Base(DeclarativeBase):
    # SQLite can only alter a constraint in a later migration when it has a name.
    metadata = MetaData(
        naming_convention={
            "ix": "ix_%(table_name)s_%(column_0_N_name)s",
            "uq": "uq_%(table_name)s_%(column_0_N_name)s",
            "ck": "ck_%(table_name)s_%(constraint_name)s",
            "fk": "fk_%(table_name)s_%(column_0_N_name)s",
            "pk": "pk_%(table_name)s",
        }
    )


class AuditRecordRow(Base):
    __tablename__ = "audit_records"

    audit_id: Mapped[str] = mapped_column(primary_key=True)
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime)
    requester: Mapped[str]
    command: Mapped[str]
    result: Mapped[str]
    correlation_id: Mapped[str] = mapped_column(index=True)
    agent: Mapped[str | None]
    runner: Mapped[str | None]
    project: Mapped[str | None]
    repository: Mapped[str | None]
    effective_actor: Mapped[str | None]
    input_reference: Mapped[str | None]
    input_summary: Mapped[str | None]
    policy_decision: Mapped[str | None]
    prompt_version: Mapped[str | None]
    workflow_version: Mapped[str | None]
    resource_provider: Mapped[str | None]
    resource_kind: Mapped[str | None]
    desired_digest: Mapped[str | None]
    observed_digest: Mapped[str | None]
    change_plan: Mapped[str | None]
    error: Mapped[str | None]


class ProjectRow(Base):
    __tablename__ = "projects"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    active: Mapped[bool]
    repositories: Mapped[list["RepositoryBindingRow"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="RepositoryBindingRow.name"
    )
    memberships: Mapped[list["ProjectMembershipRow"]] = relationship(
        cascade="all, delete-orphan", lazy="selectin", order_by="ProjectMembershipRow.agent"
    )


class RepositoryBindingRow(Base):
    __tablename__ = "repository_bindings"
    __table_args__ = (UniqueConstraint("project_id", "name"),)

    repository_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"))
    name: Mapped[str]
    provider: Mapped[str]
    external_ref: Mapped[str]
    role: Mapped[str]
    default_branch: Mapped[str]
    working_directory: Mapped[str]
    active: Mapped[bool]


class ProjectMembershipRow(Base):
    __tablename__ = "project_memberships"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), primary_key=True)
    agent: Mapped[str] = mapped_column(primary_key=True)
    role: Mapped[str]
