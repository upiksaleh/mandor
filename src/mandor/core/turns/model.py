from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from mandor.sdk.agent_client import TokenUsage
from mandor.sdk.errors import ErrorCode
from mandor.sdk.runner import ProcessIdentity


@dataclass(frozen=True, slots=True, kw_only=True)
class Turn:
    """One question to an agent. It is stored before the agent starts, and again at the end."""

    turn_id: str
    operation_id: str
    profile: str
    client: str
    session: str
    """What the agent calls the conversation. Some only tell it with their answer."""
    is_new_session: bool
    started_at: datetime
    process: ProcessIdentity | None = None
    finished_at: datetime | None = None
    """Missing while the agent works, and when nobody was left to see it end."""
    usage: TokenUsage | None = None
    """For this turn alone."""
    error: ErrorCode | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentSession:
    """The conversation that the next turn of a profile in a worktree can go on with.

    All work on the same task happens in one worktree, so nothing else ever gets into it.
    """

    worktree_id: str
    profile: str
    session: str
    profile_digest: str
    """What the profile was like. An agent cannot change in the middle of a conversation."""
    last_used_at: datetime


class TurnRepository(Protocol):
    async def save(self, turn: Turn) -> None: ...

    async def of_operation(self, operation_id: str) -> Sequence[Turn]:
        """Return the oldest first."""
        ...

    async def of_session(self, session: str) -> Sequence[Turn]: ...

    async def find_session(self, worktree_id: str, profile: str) -> AgentSession | None: ...

    async def save_session(self, session: AgentSession) -> None:
        """Replace the one that the profile had in the same worktree."""
        ...
