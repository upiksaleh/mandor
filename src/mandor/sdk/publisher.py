"""How the work of an operation leaves this machine."""

from dataclasses import dataclass
from typing import Protocol

from mandor.sdk.runner import GitAccess, Worktree


@dataclass(frozen=True, slots=True, kw_only=True)
class Published:
    branch: str
    commit: str
    commits: int
    is_new: bool
    """False when the repository already had this commit on the branch."""


class Publisher(Protocol):
    async def publish(
        self,
        worktree: Worktree,
        base_commit: str,
        message: str | None,
        branch: str,
        access: GitAccess | None,
    ) -> Published:
        """Send the work of an operation to its repository, as this branch.

        `message` commits what is not committed yet. Commits and pushes belong to the user
        running mandor, unless there is an `access`. Raises `PUBLISH_POLICY_BLOCKED` when there
        is nothing to send, when git does not allow the name of the branch, or when the
        repository refuses it, for example because somebody else added commits to the branch.
        """
        ...
