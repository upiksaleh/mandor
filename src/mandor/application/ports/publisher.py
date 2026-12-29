from dataclasses import dataclass
from typing import Protocol

from mandor.domain.repositories.model import RepositorySpec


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
        operation_id: str,
        repository: RepositorySpec,
        base_commit: str,
        message: str | None,
    ) -> Published:
        """Send the work of an operation to its repository, as a branch of its own.

        `message` commits what is not committed yet. Raises `PUBLISH_POLICY_BLOCKED` when
        there is nothing to send, or when the repository refuses it.
        """
        ...
