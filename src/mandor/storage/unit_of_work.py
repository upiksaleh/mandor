from types import TracebackType
from typing import Self

from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from mandor.storage.actions import SqlActionRepository
from mandor.storage.agents import SqlAgentRepository
from mandor.storage.approvals import SqlApprovalRepository
from mandor.storage.audit import SqlAuditLog
from mandor.storage.events import (
    SqlEventRepository,
    SqlReadingRepository,
    SqlWorkItemRepository,
)
from mandor.storage.merging import SqlMergeRepository
from mandor.storage.operations import (
    SqlIdempotencyKeys,
    SqlOperationRepository,
    SqlRunRepository,
    SqlSnapshotRepository,
)
from mandor.storage.projects import SqlProjectRepository
from mandor.storage.resources import SqlResourceRepository
from mandor.storage.turns import SqlTurnRepository
from mandor.storage.worktrees import SqlWorktreeRepository


class SqlUnitOfWork:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session = AsyncSession(engine)
        self.actions = SqlActionRepository(self._session)
        self.agents = SqlAgentRepository(self._session)
        self.approvals = SqlApprovalRepository(self._session)
        self.audit = SqlAuditLog(self._session)
        self.events = SqlEventRepository(self._session)
        self.idempotency = SqlIdempotencyKeys(self._session)
        self.merges = SqlMergeRepository(self._session)
        self.operations = SqlOperationRepository(self._session)
        self.projects = SqlProjectRepository(self._session)
        self.readings = SqlReadingRepository(self._session)
        self.resources = SqlResourceRepository(self._session)
        self.runs = SqlRunRepository(self._session)
        self.snapshots = SqlSnapshotRepository(self._session)
        self.turns = SqlTurnRepository(self._session)
        self.work_items = SqlWorkItemRepository(self._session)
        self.worktrees = SqlWorktreeRepository(self._session)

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
