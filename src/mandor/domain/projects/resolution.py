from collections.abc import Mapping
from dataclasses import dataclass

from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.identity.model import AgentClient, agent_not_registered
from mandor.domain.projects.model import Project
from mandor.domain.repositories.model import RepositoryBinding


@dataclass(frozen=True, slots=True, kw_only=True)
class TargetRequest:
    """What the requester named. `role` comes from the workflow."""

    role: str
    project: str | None = None
    repository: str | None = None
    agent: str | None = None


@dataclass(frozen=True, slots=True)
class Target:
    project: Project
    repository: RepositoryBinding
    agent: AgentClient


def resolve_target(
    request: TargetRequest, projects: Mapping[str, Project], agents: Mapping[str, AgentClient]
) -> Target:
    """Decide where an operation runs and who does it. Nothing is ever guessed."""
    named = None
    if request.agent is not None:
        named = agents.get(request.agent)
        if named is None:
            raise agent_not_registered(request.agent)
    project = _project(request, named, projects)
    agent = _agent(request.role, named, project, agents)
    return Target(project, _repository(request.repository, project), agent)


def _project(
    request: TargetRequest, agent: AgentClient | None, projects: Mapping[str, Project]
) -> Project:
    name = request.project or (agent and agent.default_project)
    if not name:
        # A named repository is no hint: several projects may use the same one.
        raise MandorError(
            ErrorCode.PROJECT_CONTEXT_REQUIRED,
            "name a project, or an agent that has a default project",
        )
    project = projects.get(name)
    if project is None or not project.active:
        raise project_not_active(name)
    return project


def _agent(
    role: str, named: AgentClient | None, project: Project, agents: Mapping[str, AgentClient]
) -> AgentClient:
    if named is not None:
        if project.role_of(named.name) != role:
            raise MandorError(
                ErrorCode.PROJECT_ACCESS_DENIED,
                f"agent {named.name} does not have role {role} in project {project.name}",
                details={"agent": named.name, "project": project.name, "role": role},
            )
        return named
    holders = [member.agent for member in project.memberships if member.role == role]
    if len(holders) != 1:
        found = f"{', '.join(holders)} have" if holders else "no agent has"
        raise MandorError(
            ErrorCode.AGENT_REQUIRED,
            f"name an agent: {found} role {role} in project {project.name}",
            details={"project": project.name, "role": role, "agents": holders},
        )
    if holders[0] not in agents:
        raise agent_not_registered(holders[0])
    return agents[holders[0]]


def _repository(name: str | None, project: Project) -> RepositoryBinding:
    active = {binding.spec.name: binding for binding in project.repositories if binding.active}
    if name is None and len(active) == 1:
        return next(iter(active.values()))
    if name is None or name not in active:
        problem = "name a repository" if name is None else f"there is no repository {name}"
        raise MandorError(
            ErrorCode.REPOSITORY_REQUIRED,
            f"{problem}: project {project.name} has {', '.join(active) or 'none'}",
            details={"project": project.name, "repositories": list(active)},
        )
    return active[name]


def project_not_active(name: str) -> MandorError:
    return MandorError(
        ErrorCode.PROJECT_NOT_FOUND, f"no active project named {name}", details={"project": name}
    )
