from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Protocol

from mandor.sdk.runner import WorktreePlace


@dataclass(frozen=True, slots=True)
class WorktreeRules:
    """What the configuration says about worktrees, besides their folder."""

    name: str
    """A template for the name of one that belongs to a work item."""
    keep_for: timedelta | None
    """How long after its last operation. Without it, until the work item is closed."""


@dataclass(frozen=True, slots=True, kw_only=True)
class StoredWorktree:
    """The folder in which all operations of a work item work, one after the other."""

    worktree_id: str
    repository_id: str
    name: str
    """What an operator calls it."""
    work_item_id: str | None
    """Missing when it belongs to a single operation."""
    path: str | None
    git_name: str
    branch: str
    saved_commit: str | None = None
    """The newest of its commits known to be in the repository, or missing before the first."""
    is_set_up: bool = False
    """Whether the setup command worked for `saved_commit`."""
    created_at: datetime
    last_used_at: datetime
    closed_at: datetime | None = None
    """When its work item was closed. As long as it has one, it can still be taken up again."""
    removed_at: datetime | None = None

    @property
    def place(self) -> WorktreePlace:
        return WorktreePlace(path=self.path, git_name=self.git_name, branch=self.branch)

    @property
    def is_given_up(self) -> bool:
        """Tell whether it is gone, or about to be. No operation can use it again."""
        is_closed = self.closed_at is not None and self.work_item_id is None
        return self.removed_at is not None or is_closed


class WorktreeRepository(Protocol):
    async def find(self, worktree_id: str) -> StoredWorktree | None: ...

    async def of_operation(self, operation_id: str) -> StoredWorktree | None: ...

    async def of_work_item(self, work_item_id: str) -> StoredWorktree | None:
        """Return the one to go on in, if it is still there."""
        ...

    async def present(self) -> Sequence[StoredWorktree]:
        """Return all that were not removed, the one used last first."""
        ...

    async def save(self, worktree: StoredWorktree) -> None: ...
