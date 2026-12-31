from collections.abc import Callable
from types import TracebackType
from typing import Protocol, Self

from mandor.core.actions.model import ActionRepository
from mandor.core.agents.model import AgentRepository
from mandor.core.approvals.model import ApprovalRepository
from mandor.core.audit import AuditLog
from mandor.core.events.model import EventRepository, ReadingRepository, WorkItemRepository
from mandor.core.merging.model import MergeRepository
from mandor.core.operations.model import (
    IdempotencyKeys,
    OperationRepository,
    RunRepository,
    SnapshotRepository,
)
from mandor.core.projects.model import ProjectRepository
from mandor.core.resources.model import ResourceRepository
from mandor.core.turns.model import TurnRepository
from mandor.core.worktrees.model import WorktreeRepository


class UnitOfWork(Protocol):
    """One transaction. Leaving the block without `commit()` discards every change."""

    @property
    def actions(self) -> ActionRepository: ...

    @property
    def agents(self) -> AgentRepository: ...

    @property
    def approvals(self) -> ApprovalRepository: ...

    @property
    def audit(self) -> AuditLog: ...

    @property
    def events(self) -> EventRepository: ...

    @property
    def idempotency(self) -> IdempotencyKeys: ...

    @property
    def merges(self) -> MergeRepository: ...

    @property
    def operations(self) -> OperationRepository: ...

    @property
    def projects(self) -> ProjectRepository: ...

    @property
    def readings(self) -> ReadingRepository: ...

    @property
    def resources(self) -> ResourceRepository: ...

    @property
    def runs(self) -> RunRepository: ...

    @property
    def snapshots(self) -> SnapshotRepository: ...

    @property
    def turns(self) -> TurnRepository: ...

    @property
    def work_items(self) -> WorkItemRepository: ...

    @property
    def worktrees(self) -> WorktreeRepository: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...


UnitOfWorkFactory = Callable[[], UnitOfWork]
