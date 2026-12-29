from collections.abc import Callable, Sequence
from datetime import datetime
from types import TracebackType
from typing import Protocol, Self

from mandor.domain.approvals.model import Approval
from mandor.domain.audit.model import AuditRecord
from mandor.domain.identity.model import AgentClient, AgentRegistration
from mandor.domain.operations.model import (
    Operation,
    OperationChange,
    OperationEvent,
    OperationState,
)
from mandor.domain.operations.run import OperationRun
from mandor.domain.operations.snapshot import IdempotencyRecord, PromptSnapshot
from mandor.domain.projects.model import Project


class AuditLog(Protocol):
    """Append-only: there is deliberately no way to change or remove a record."""

    def add(self, record: AuditRecord) -> None: ...

    async def list(self) -> Sequence[AuditRecord]:
        """Return every record, oldest first."""
        ...

    async def of_operation(self, operation_id: str) -> Sequence[AuditRecord]: ...


class AgentRepository(Protocol):
    async def list(self) -> Sequence[AgentClient]:
        """Return every agent by name."""
        ...

    async def find(self, name: str) -> AgentClient | None: ...

    async def save(self, agent: AgentClient) -> None: ...

    def add_registration(self, registration: AgentRegistration) -> None: ...

    async def registrations(self, agent: str) -> Sequence[AgentRegistration]:
        """Return the append-only history, oldest first."""
        ...


class OperationRepository(Protocol):
    async def find(self, operation_id: str) -> Operation | None: ...

    async def latest(
        self, limit: int, *, project: str | None = None, state: OperationState | None = None
    ) -> Sequence[Operation]:
        """Return the newest operations first."""
        ...

    async def oldest_queued(self) -> Operation | None: ...

    async def save(self, change: OperationChange) -> None:
        """Store the new state and its event.

        Raises `STATE_TRANSITION_INVALID` when another process changed the state meanwhile.
        """
        ...

    async def events(self, operation_id: str) -> Sequence[OperationEvent]:
        """Return every state change, oldest first."""
        ...


class ApprovalRepository(Protocol):
    def add(self, approval: Approval) -> None: ...

    async def find(self, approval_id: str) -> Approval | None: ...

    async def latest(self, operation_id: str) -> Approval | None:
        """Return the one asked for last. Only that one can be pending."""
        ...

    async def pending(self, expired_at: datetime | None = None) -> Sequence[Approval]:
        """Return the oldest first, or only those that are too old at `expired_at`."""
        ...

    async def save(self, approval: Approval) -> None:
        """Store a decision. Raises `STATE_TRANSITION_INVALID` when there already is one."""
        ...


class RunRepository(Protocol):
    async def find(self, operation_id: str) -> OperationRun | None: ...

    async def held(self) -> Sequence[OperationRun]:
        """Return every run that has a lease, expired or not."""
        ...

    async def save(self, run: OperationRun) -> None: ...


class SnapshotRepository(Protocol):
    """Write once: there is deliberately no way to change a snapshot."""

    def add(self, snapshot: PromptSnapshot) -> None: ...

    async def find(self, operation_id: str) -> PromptSnapshot | None: ...


class IdempotencyKeys(Protocol):
    def add(self, record: IdempotencyRecord) -> None: ...

    async def find(self, key: str) -> IdempotencyRecord | None: ...


class ProjectRepository(Protocol):
    async def list(self) -> Sequence[Project]:
        """Return every project by name, inactive ones included."""
        ...

    async def find(self, name: str) -> Project | None: ...

    async def save(self, project: Project) -> None:
        """Insert or replace the project together with its repositories and memberships."""
        ...


class UnitOfWork(Protocol):
    """One transaction. Leaving the block without `commit()` discards every change."""

    @property
    def agents(self) -> AgentRepository: ...

    @property
    def approvals(self) -> ApprovalRepository: ...

    @property
    def audit(self) -> AuditLog: ...

    @property
    def idempotency(self) -> IdempotencyKeys: ...

    @property
    def operations(self) -> OperationRepository: ...

    @property
    def projects(self) -> ProjectRepository: ...

    @property
    def runs(self) -> RunRepository: ...

    @property
    def snapshots(self) -> SnapshotRepository: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...


UnitOfWorkFactory = Callable[[], UnitOfWork]
