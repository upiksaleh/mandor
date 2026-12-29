from dataclasses import dataclass

from mandor.domain.identity.model import AgentManifest


@dataclass(frozen=True, slots=True, kw_only=True)
class RegisterAgent:
    """Register an agent, or replace the manifest of a registered one."""

    agent: str
    manifest: AgentManifest
    requester: str
    correlation_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class SetDefaultProject:
    agent: str
    project: str
    requester: str
    correlation_id: str
