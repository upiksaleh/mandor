from collections.abc import Sequence
from dataclasses import asdict, fields
from datetime import datetime
from types import TracebackType
from typing import Any, Self

from sqlalchemy import Select, insert, select, update
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from mandor.domain.approvals.model import Approval, ApprovalState, Gate, already_settled
from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.errors import ErrorCode
from mandor.domain.identity.model import AgentClient, AgentManifest, AgentRegistration
from mandor.domain.operations.model import (
    Operation,
    OperationChange,
    OperationEvent,
    OperationFailure,
    OperationState,
    transition_invalid,
)
from mandor.domain.operations.run import OperationRun
from mandor.domain.operations.snapshot import IdempotencyRecord, PromptSnapshot
from mandor.domain.projects.model import Membership, Project
from mandor.domain.repositories.model import RepositoryBinding, RepositorySpec
from mandor.infrastructure.persistence.tables import (
    AgentClientRow,
    AgentRegistrationRow,
    ApprovalRow,
    AuditRecordRow,
    IdempotencyKeyRow,
    OperationEventRow,
    OperationRow,
    OperationRunRow,
    ProjectMembershipRow,
    ProjectRow,
    PromptSnapshotRow,
    RepositoryBindingRow,
)


class SqlAuditLog:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, record: AuditRecord) -> None:
        self._session.add(AuditRecordRow(**asdict(record)))

    async def list(self) -> Sequence[AuditRecord]:
        return await self._read(select(AuditRecordRow))

    async def of_operation(self, operation_id: str) -> Sequence[AuditRecord]:
        return await self._read(
            select(AuditRecordRow).where(AuditRecordRow.operation_id == operation_id)
        )

    async def _read(self, query: Select[AuditRecordRow]) -> Sequence[AuditRecord]:
        order = (AuditRecordRow.occurred_at, AuditRecordRow.audit_id)
        rows = await self._session.scalars(query.order_by(*order))
        names = [field.name for field in fields(AuditRecord)]
        return [AuditRecord(**{name: getattr(row, name) for name in names}) for row in rows]


class SqlAgentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self) -> Sequence[AgentClient]:
        rows = await self._session.scalars(select(AgentClientRow).order_by(AgentClientRow.name))
        return [_to_agent(row) for row in rows]

    async def find(self, name: str) -> AgentClient | None:
        row = await self._session.get(AgentClientRow, name)
        return _to_agent(row) if row else None

    async def save(self, agent: AgentClient) -> None:
        await self._session.merge(AgentClientRow(**asdict(agent)))
        # Nothing tells the session that a registration needs its agent to be written first.
        await self._session.flush()

    def add_registration(self, registration: AgentRegistration) -> None:
        self._session.add(AgentRegistrationRow(**asdict(registration)))

    async def registrations(self, agent: str) -> Sequence[AgentRegistration]:
        rows = await self._session.scalars(
            select(AgentRegistrationRow)
            .where(AgentRegistrationRow.agent == agent)
            .order_by(AgentRegistrationRow.registered_at, AgentRegistrationRow.registration_id)
        )
        return [
            AgentRegistration(
                registration_id=row.registration_id,
                agent=row.agent,
                registered_at=row.registered_at,
                requester=row.requester,
                manifest=_to_manifest(row.manifest),
                default_project_granted=row.default_project_granted,
            )
            for row in rows
        ]


def _to_agent(row: AgentClientRow) -> AgentClient:
    return AgentClient(
        name=row.name, manifest=_to_manifest(row.manifest), default_project=row.default_project
    )


def _to_manifest(stored: dict[str, Any]) -> AgentManifest:
    # JSON has no tuples.
    values: dict[str, Any] = {
        name: tuple(value) if isinstance(value, list) else value for name, value in stored.items()
    }
    return AgentManifest(**values)


class SqlOperationRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, operation_id: str) -> Operation | None:
        row = await self._session.get(OperationRow, operation_id, populate_existing=True)
        return _to_operation(row) if row else None

    async def latest(
        self, limit: int, *, project: str | None = None, state: OperationState | None = None
    ) -> Sequence[Operation]:
        query = select(OperationRow).order_by(
            OperationRow.created_at.desc(), OperationRow.operation_id
        )
        if project is not None:
            query = query.where(OperationRow.project == project)
        if state is not None:
            query = query.where(OperationRow.state == state)
        return [_to_operation(row) for row in await self._session.scalars(query.limit(limit))]

    async def oldest_queued(self) -> Operation | None:
        row = await self._session.scalar(
            select(OperationRow)
            .where(OperationRow.state == OperationState.QUEUED)
            .order_by(OperationRow.created_at, OperationRow.operation_id)
            .limit(1)
        )
        return _to_operation(row) if row else None

    async def save(self, change: OperationChange) -> None:
        operation, event = change.operation, change.event
        failure = operation.failure
        values = {
            "state": operation.state,
            "revision": operation.revision,
            "failure_code": failure and failure.code,
            "failure_message": failure and failure.message,
            "failure_retryable": failure and failure.retryable,
        }
        if event.from_state is None:
            for name in (
                "operation_id",
                "project",
                "repository",
                "agent",
                "workflow",
                "requester",
                "correlation_id",
                "created_at",
            ):
                values[name] = getattr(operation, name)
            await self._session.execute(insert(OperationRow).values(values))
        else:
            # The revision also differs when the state came back to what it was before.
            updated = await self._session.scalar(
                update(OperationRow)
                .where(
                    OperationRow.operation_id == operation.operation_id,
                    OperationRow.state == event.from_state,
                    OperationRow.revision == operation.revision - 1,
                )
                .values(values)
                .returning(OperationRow.operation_id)
                .execution_options(synchronize_session=False)
            )
            if updated is None:
                raise transition_invalid(operation.operation_id, event.from_state, event.to_state)
        await self._session.execute(insert(OperationEventRow).values(asdict(event)))

    async def events(self, operation_id: str) -> Sequence[OperationEvent]:
        rows = await self._session.scalars(
            select(OperationEventRow)
            .where(OperationEventRow.operation_id == operation_id)
            .order_by(OperationEventRow.revision)
        )
        return [
            OperationEvent(
                operation_id=row.operation_id,
                revision=row.revision,
                from_state=OperationState(row.from_state) if row.from_state else None,
                to_state=OperationState(row.to_state),
                occurred_at=row.occurred_at,
            )
            for row in rows
        ]


def _to_operation(row: OperationRow) -> Operation:
    failure = None
    if row.failure_code is not None:
        failure = OperationFailure(
            ErrorCode(row.failure_code), row.failure_message or "", bool(row.failure_retryable)
        )
    return Operation(
        operation_id=row.operation_id,
        project=row.project,
        repository=row.repository,
        agent=row.agent,
        workflow=row.workflow,
        requester=row.requester,
        correlation_id=row.correlation_id,
        created_at=row.created_at,
        state=OperationState(row.state),
        revision=row.revision,
        failure=failure,
    )


class SqlApprovalRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, approval: Approval) -> None:
        self._session.add(ApprovalRow(**asdict(approval)))

    async def find(self, approval_id: str) -> Approval | None:
        row = await self._session.get(ApprovalRow, approval_id)
        return _to_approval(row) if row else None

    async def latest(self, operation_id: str) -> Approval | None:
        row = await self._session.scalar(
            select(ApprovalRow)
            .where(ApprovalRow.operation_id == operation_id)
            # One made in the same instant as the one it replaces is the one still pending.
            .order_by(
                ApprovalRow.created_at.desc(), (ApprovalRow.state == ApprovalState.PENDING).desc()
            )
            .limit(1)
        )
        return _to_approval(row) if row else None

    async def pending(self, expired_at: datetime | None = None) -> Sequence[Approval]:
        query = select(ApprovalRow).where(ApprovalRow.state == ApprovalState.PENDING)
        if expired_at is not None:
            query = query.where(ApprovalRow.expires_at <= expired_at)
        rows = await self._session.scalars(
            query.order_by(ApprovalRow.created_at, ApprovalRow.approval_id)
        )
        return [_to_approval(row) for row in rows]

    async def save(self, approval: Approval) -> None:
        updated = await self._session.scalar(
            update(ApprovalRow)
            .where(
                ApprovalRow.approval_id == approval.approval_id,
                ApprovalRow.state == ApprovalState.PENDING,
            )
            .values(asdict(approval))
            .returning(ApprovalRow.approval_id)
            .execution_options(synchronize_session=False)
        )
        if updated is None:
            raise already_settled(approval)


def _to_approval(row: ApprovalRow) -> Approval:
    values = {field.name: getattr(row, field.name) for field in fields(Approval)}
    values.update(state=ApprovalState(row.state), gate=Gate(**row.gate) if row.gate else None)
    return Approval(**values)


class SqlRunRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, operation_id: str) -> OperationRun | None:
        row = await self._session.get(OperationRunRow, operation_id)
        return _to_run(row) if row else None

    async def held(self) -> Sequence[OperationRun]:
        rows = await self._session.scalars(
            select(OperationRunRow).where(OperationRunRow.lease_token.is_not(None))
        )
        return [_to_run(row) for row in rows]

    async def save(self, run: OperationRun) -> None:
        await self._session.merge(OperationRunRow(**asdict(run)))


def _to_run(row: OperationRunRow) -> OperationRun:
    return OperationRun(**{field.name: getattr(row, field.name) for field in fields(OperationRun)})


class SqlSnapshotRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, snapshot: PromptSnapshot) -> None:
        self._session.add(PromptSnapshotRow(**asdict(snapshot)))

    async def find(self, operation_id: str) -> PromptSnapshot | None:
        row = await self._session.get(PromptSnapshotRow, operation_id)
        if row is None:
            return None
        values = {field.name: getattr(row, field.name) for field in fields(PromptSnapshot)}
        # JSON has no tuples.
        values.update(command=tuple(row.command), env=tuple(row.env))
        return PromptSnapshot(**values)


class SqlIdempotencyKeys:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, record: IdempotencyRecord) -> None:
        self._session.add(IdempotencyKeyRow(**asdict(record)))

    async def find(self, key: str) -> IdempotencyRecord | None:
        row = await self._session.get(IdempotencyKeyRow, key)
        if row is None:
            return None
        return IdempotencyRecord(
            **{field.name: getattr(row, field.name) for field in fields(IdempotencyRecord)}
        )


class SqlProjectRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self) -> Sequence[Project]:
        rows = await self._session.scalars(select(ProjectRow).order_by(ProjectRow.name))
        return [_to_project(row) for row in rows]

    async def find(self, name: str) -> Project | None:
        row = await self._session.scalar(select(ProjectRow).where(ProjectRow.name == name))
        return _to_project(row) if row else None

    async def save(self, project: Project) -> None:
        # merge() also deletes memberships that are no longer in the list.
        await self._session.merge(
            ProjectRow(
                project_id=project.project_id,
                name=project.name,
                active=project.active,
                repositories=[
                    RepositoryBindingRow(
                        repository_id=binding.repository_id,
                        project_id=project.project_id,
                        active=binding.active,
                        **asdict(binding.spec),
                    )
                    for binding in project.repositories
                ],
                memberships=[
                    ProjectMembershipRow(project_id=project.project_id, **asdict(membership))
                    for membership in project.memberships
                ],
            )
        )


def _to_project(row: ProjectRow) -> Project:
    return Project(
        project_id=row.project_id,
        name=row.name,
        active=row.active,
        repositories=tuple(
            RepositoryBinding(
                repository_id=binding.repository_id,
                active=binding.active,
                spec=RepositorySpec(
                    name=binding.name,
                    provider=binding.provider,
                    external_ref=binding.external_ref,
                    role=binding.role,
                    default_branch=binding.default_branch,
                    working_directory=binding.working_directory,
                    setup=tuple(binding.setup),
                ),
            )
            for binding in row.repositories
        ),
        memberships=tuple(
            Membership(agent=membership.agent, role=membership.role)
            for membership in row.memberships
        ),
    )


class SqlUnitOfWork:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session = AsyncSession(engine)
        self.agents = SqlAgentRepository(self._session)
        self.approvals = SqlApprovalRepository(self._session)
        self.audit = SqlAuditLog(self._session)
        self.idempotency = SqlIdempotencyKeys(self._session)
        self.operations = SqlOperationRepository(self._session)
        self.projects = SqlProjectRepository(self._session)
        self.runs = SqlRunRepository(self._session)
        self.snapshots = SqlSnapshotRepository(self._session)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._session.close()

    async def commit(self) -> None:
        await self._session.commit()
