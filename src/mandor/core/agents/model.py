from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from mandor.sdk.errors import ErrorCode, MandorError


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentManifest:
    """What an agent says about itself. It grants nothing."""

    client: str
    protocol_version: int = 1
    models: tuple[str, ...] = ()
    reasoning_efforts: tuple[str, ...] = ()
    cloud: bool = False
    runners: tuple[str, ...] = ()
    environment: Mapping[str, str] = field(default_factory=dict[str, str])
    default_project: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentClient:
    name: str
    manifest: AgentManifest
    default_project: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentRegistration:
    """One entry of the history. `default_project_granted` answers the request in the manifest."""

    registration_id: str
    agent: str
    registered_at: datetime
    requester: str
    manifest: AgentManifest
    default_project_granted: bool


def agent_not_registered(name: str) -> MandorError:
    return MandorError(
        ErrorCode.AGENT_NOT_REGISTERED,
        f"agent {name} is not registered; run `mandor agent register {name}`",
        details={"agent": name},
    )


class AgentRepository(Protocol):
    async def list(self) -> Sequence[AgentClient]:
        """Return every agent by name."""
        ...

    async def find(self, name: str) -> AgentClient | None: ...

    async def save(self, agent: AgentClient) -> None:
        """Insert or replace the agent. Its token stays the same."""
        ...

    async def find_by_token(self, token_digest: str) -> AgentClient | None: ...

    async def has_token(self, name: str) -> bool: ...

    async def set_token(self, name: str, token_digest: str) -> None:
        """Replace the token of a stored agent. Only its digest is ever stored."""
        ...

    def add_registration(self, registration: AgentRegistration) -> None: ...

    async def registrations(self, agent: str) -> Sequence[AgentRegistration]:
        """Return the append-only history, oldest first."""
        ...
