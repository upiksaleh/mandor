from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import datetime

from mandor.domain.common.errors import ErrorCode, MandorError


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
