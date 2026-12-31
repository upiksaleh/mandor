from collections.abc import Sequence
from dataclasses import asdict, fields

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.worktrees.model import StoredWorktree
from mandor.storage.tables import OperationRunRow, WorktreeRow


class SqlWorktreeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, worktree_id: str) -> StoredWorktree | None:
        row = await self._session.get(WorktreeRow, worktree_id)
        return _to_worktree(row) if row else None

    async def of_operation(self, operation_id: str) -> StoredWorktree | None:
        row = await self._session.scalar(
            select(WorktreeRow)
            .join(OperationRunRow, OperationRunRow.worktree_id == WorktreeRow.worktree_id)
            .where(OperationRunRow.operation_id == operation_id)
        )
        return _to_worktree(row) if row else None

    async def of_work_item(self, work_item_id: str) -> StoredWorktree | None:
        row = await self._session.scalar(
            select(WorktreeRow).where(
                WorktreeRow.work_item_id == work_item_id, WorktreeRow.removed_at.is_(None)
            )
        )
        return _to_worktree(row) if row else None

    async def present(self) -> Sequence[StoredWorktree]:
        rows = await self._session.scalars(
            select(WorktreeRow)
            .where(WorktreeRow.removed_at.is_(None))
            .order_by(WorktreeRow.last_used_at.desc(), WorktreeRow.worktree_id)
        )
        return [_to_worktree(row) for row in rows]

    async def save(self, worktree: StoredWorktree) -> None:
        await self._session.merge(WorktreeRow(**asdict(worktree)))
        # Nothing tells the session that a run needs its worktree to be written first.
        await self._session.flush()


def _to_worktree(row: WorktreeRow) -> StoredWorktree:
    return StoredWorktree(
        **{field.name: getattr(row, field.name) for field in fields(StoredWorktree)}
    )
