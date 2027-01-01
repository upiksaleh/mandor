from datetime import UTC, datetime
from typing import Any

from sqlalchemy import (
    JSON,
    DateTime,
    Dialect,
    ForeignKey,
    MetaData,
    TypeDecorator,
    UniqueConstraint,
)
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
    operation_id: Mapped[str | None] = mapped_column(index=True)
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


class AgentClientRow(Base):
    __tablename__ = "agent_clients"

    name: Mapped[str] = mapped_column(primary_key=True)
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    default_project: Mapped[str | None] = mapped_column(ForeignKey("projects.name"))
    token_digest: Mapped[str | None] = mapped_column(index=True, unique=True)


class AgentRegistrationRow(Base):
    __tablename__ = "agent_registrations"

    registration_id: Mapped[str] = mapped_column(primary_key=True)
    agent: Mapped[str] = mapped_column(ForeignKey("agent_clients.name"))
    registered_at: Mapped[datetime] = mapped_column(UtcDateTime)
    requester: Mapped[str]
    manifest: Mapped[dict[str, Any]] = mapped_column(JSON)
    default_project_granted: Mapped[bool]


class WorkItemRow(Base):
    __tablename__ = "work_items"
    __table_args__ = (UniqueConstraint("project_id", "provider", "external_ref"),)

    work_item_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"))
    provider: Mapped[str]
    external_ref: Mapped[str]
    title: Mapped[str]
    url: Mapped[str]
    branch: Mapped[str | None]


class WorkItemReferenceRow(Base):
    __tablename__ = "work_item_references"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), primary_key=True)
    provider: Mapped[str] = mapped_column(primary_key=True)
    external_ref: Mapped[str] = mapped_column(primary_key=True)
    work_item_id: Mapped[str] = mapped_column(ForeignKey("work_items.work_item_id"))


class WorktreeRow(Base):
    __tablename__ = "worktrees"

    worktree_id: Mapped[str] = mapped_column(primary_key=True)
    repository_id: Mapped[str] = mapped_column(ForeignKey("repository_bindings.repository_id"))
    name: Mapped[str]
    work_item_id: Mapped[str | None] = mapped_column(
        ForeignKey("work_items.work_item_id"), index=True
    )
    path: Mapped[str | None]
    git_name: Mapped[str]
    branch: Mapped[str]
    saved_commit: Mapped[str | None]
    is_set_up: Mapped[bool]
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    last_used_at: Mapped[datetime] = mapped_column(UtcDateTime)
    closed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    removed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class EventCursorRow(Base):
    __tablename__ = "event_cursors"

    source: Mapped[str] = mapped_column(primary_key=True)
    repository_ref: Mapped[str] = mapped_column(primary_key=True)
    cursor: Mapped[str | None]
    read_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    error: Mapped[str | None]


class OutboxEventRow(Base):
    __tablename__ = "outbox_events"
    __table_args__ = (UniqueConstraint("source", "delivery_id"),)

    event_id: Mapped[str] = mapped_column(primary_key=True)
    source: Mapped[str]
    event_type: Mapped[str]
    delivery_id: Mapped[str]
    project_id: Mapped[str | None] = mapped_column(ForeignKey("projects.project_id"))
    repository: Mapped[str | None]
    work_item_id: Mapped[str | None] = mapped_column(ForeignKey("work_items.work_item_id"))
    external_ref: Mapped[str]
    actor_ref: Mapped[str]
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime)
    received_at: Mapped[datetime] = mapped_column(UtcDateTime)
    correlation_id: Mapped[str]
    payload: Mapped[dict[str, Any]] = mapped_column(JSON)
    before: Mapped[list[str]] = mapped_column(JSON)
    after: Mapped[list[str]] = mapped_column(JSON)
    details: Mapped[dict[str, Any]] = mapped_column(JSON)
    outsider: Mapped[str | None]
    outcomes: Mapped[list[dict[str, Any]] | None] = mapped_column(JSON(none_as_null=True))


class OperationRow(Base):
    __tablename__ = "operations"

    operation_id: Mapped[str] = mapped_column(primary_key=True)
    project: Mapped[str] = mapped_column(ForeignKey("projects.name"))
    repository: Mapped[str]
    agent: Mapped[str] = mapped_column(ForeignKey("agent_clients.name"))
    workflow: Mapped[str]
    requester: Mapped[str]
    correlation_id: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    state: Mapped[str]
    revision: Mapped[int]
    failure_code: Mapped[str | None]
    failure_message: Mapped[str | None]
    failure_retryable: Mapped[bool | None]
    work_item_id: Mapped[str | None] = mapped_column(ForeignKey("work_items.work_item_id"))
    parent_operation_id: Mapped[str | None] = mapped_column(
        ForeignKey("operations.operation_id"), index=True
    )


class OperationEventRow(Base):
    __tablename__ = "operation_events"

    operation_id: Mapped[str] = mapped_column(
        ForeignKey("operations.operation_id"), primary_key=True
    )
    revision: Mapped[int] = mapped_column(primary_key=True)
    from_state: Mapped[str | None]
    to_state: Mapped[str]
    occurred_at: Mapped[datetime] = mapped_column(UtcDateTime)


class OperationRunRow(Base):
    __tablename__ = "operation_runs"

    operation_id: Mapped[str] = mapped_column(
        ForeignKey("operations.operation_id"), primary_key=True
    )
    lease_token: Mapped[str | None]
    lease_expires_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    retry_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    attempts: Mapped[int]
    base_commit: Mapped[str | None]
    setup_done: Mapped[bool]
    pid: Mapped[int | None]
    process_started: Mapped[str | None]
    engine_run_id: Mapped[str | None]
    worktree_id: Mapped[str | None] = mapped_column(ForeignKey("worktrees.worktree_id"))


class AgentTurnRow(Base):
    __tablename__ = "agent_turns"

    turn_id: Mapped[str] = mapped_column(primary_key=True)
    operation_id: Mapped[str] = mapped_column(ForeignKey("operations.operation_id"), index=True)
    profile: Mapped[str]
    client: Mapped[str]
    session: Mapped[str] = mapped_column(index=True)
    is_new_session: Mapped[bool]
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    process: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    usage: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    error: Mapped[str | None]


class AgentSessionRow(Base):
    __tablename__ = "agent_sessions"

    worktree_id: Mapped[str] = mapped_column(ForeignKey("worktrees.worktree_id"), primary_key=True)
    profile: Mapped[str] = mapped_column(primary_key=True)
    session: Mapped[str]
    profile_digest: Mapped[str]
    last_used_at: Mapped[datetime] = mapped_column(UtcDateTime)


class ApprovalRow(Base):
    __tablename__ = "approvals"

    approval_id: Mapped[str] = mapped_column(primary_key=True)
    operation_id: Mapped[str] = mapped_column(ForeignKey("operations.operation_id"), index=True)
    requester: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)
    expires_at: Mapped[datetime] = mapped_column(UtcDateTime)
    reason: Mapped[str | None]
    gate: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    state: Mapped[str]
    approver: Mapped[str | None]
    channel: Mapped[str | None]
    decided_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    evidence: Mapped[str | None]
    displayed_at: Mapped[datetime | None] = mapped_column(UtcDateTime)


class PromptSnapshotRow(Base):
    __tablename__ = "prompt_snapshots"

    operation_id: Mapped[str] = mapped_column(
        ForeignKey("operations.operation_id"), primary_key=True
    )
    prompt: Mapped[str]
    prompt_digest: Mapped[str]
    inputs: Mapped[dict[str, Any]] = mapped_column(JSON)
    workflow_version: Mapped[int]
    workflow_digest: Mapped[str]
    template: Mapped[str]
    template_version: Mapped[int]
    template_digest: Mapped[str]
    profile_version: Mapped[int]
    profile_digest: Mapped[str]
    command: Mapped[list[str]] = mapped_column(JSON)
    env: Mapped[list[str]] = mapped_column(JSON)
    timeout_minutes: Mapped[int]
    engine: Mapped[str]
    engine_workflow: Mapped[str | None]
    engine_definition: Mapped[str | None]
    may_start: Mapped[list[str]] = mapped_column(JSON)
    auto_start: Mapped[bool]
    labels: Mapped[list[str]] = mapped_column(JSON)
    reviewers: Mapped[list[str]] = mapped_column(JSON)


class IdempotencyKeyRow(Base):
    __tablename__ = "idempotency_keys"

    key: Mapped[str] = mapped_column(primary_key=True)
    request_digest: Mapped[str]
    operation_id: Mapped[str] = mapped_column(ForeignKey("operations.operation_id"))
    created_at: Mapped[datetime] = mapped_column(UtcDateTime)


class ExternalActionRow(Base):
    __tablename__ = "external_actions"

    key: Mapped[str] = mapped_column(primary_key=True)
    operation_id: Mapped[str | None] = mapped_column(
        ForeignKey("operations.operation_id"), index=True
    )
    kind: Mapped[str]
    repository_id: Mapped[str] = mapped_column(ForeignKey("repository_bindings.repository_id"))
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    actor: Mapped[str | None]
    state: Mapped[str]
    number: Mapped[int | None]
    url: Mapped[str | None]


class ManagedResourceRow(Base):
    __tablename__ = "managed_resources"
    __table_args__ = (
        UniqueConstraint("project_id", "provider", "kind", "repository_id", "logical_name"),
    )

    resource_id: Mapped[str] = mapped_column(primary_key=True)
    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"))
    repository_id: Mapped[str | None] = mapped_column(
        ForeignKey("repository_bindings.repository_id")
    )
    provider: Mapped[str]
    kind: Mapped[str]
    logical_name: Mapped[str]
    desired_spec: Mapped[dict[str, Any]] = mapped_column(JSON)
    ownership: Mapped[str]
    managed_by: Mapped[str]
    lifecycle_state: Mapped[str]
    external_ref: Mapped[str | None]
    observed_spec: Mapped[dict[str, Any] | None] = mapped_column(JSON(none_as_null=True))
    observed_digest: Mapped[str | None]
    last_sync_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    last_error: Mapped[str | None]
    adopted: Mapped[bool]


class ResourceSyncRunRow(Base):
    __tablename__ = "resource_sync_runs"

    run_id: Mapped[str] = mapped_column(primary_key=True)
    resource_id: Mapped[str] = mapped_column(ForeignKey("managed_resources.resource_id"))
    started_at: Mapped[datetime] = mapped_column(UtcDateTime)
    finished_at: Mapped[datetime | None] = mapped_column(UtcDateTime)
    error: Mapped[str | None]


class ProjectRow(Base):
    __tablename__ = "projects"

    project_id: Mapped[str] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    active: Mapped[bool]
    operators: Mapped[list[str]] = mapped_column(JSON)
    status_comments: Mapped[bool]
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
    setup: Mapped[list[str]] = mapped_column(JSON)
    active: Mapped[bool]


class ProjectMembershipRow(Base):
    __tablename__ = "project_memberships"

    project_id: Mapped[str] = mapped_column(ForeignKey("projects.project_id"), primary_key=True)
    agent: Mapped[str] = mapped_column(primary_key=True)
    role: Mapped[str]
    mcp_workflows: Mapped[list[str]] = mapped_column(JSON, server_default="[]")


class MergeEntryRow(Base):
    __tablename__ = "merge_entries"

    ref: Mapped[str] = mapped_column(primary_key=True)
    number: Mapped[int] = mapped_column(primary_key=True)
    operation_id: Mapped[str]
    entered: Mapped[datetime] = mapped_column(UtcDateTime)
    head: Mapped[str]
    reason: Mapped[str]
    state: Mapped[str]
    manual: Mapped[bool]
    evidence: Mapped[str]
    since: Mapped[datetime | None] = mapped_column(UtcDateTime)
    base: Mapped[str]
    expected_tree: Mapped[str]
    inherited: Mapped[list[str]] = mapped_column(JSON)
    notify: Mapped[bool]
    workflow: Mapped[str | None]


class MergePauseRow(Base):
    __tablename__ = "merge_pauses"

    ref: Mapped[str] = mapped_column(primary_key=True)
