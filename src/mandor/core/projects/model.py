from collections.abc import Callable, Sequence
from dataclasses import dataclass, replace
from typing import Protocol

from mandor.core.ids import IdPrefix
from mandor.sdk.repository import RepositorySpec


@dataclass(frozen=True, slots=True)
class RepositoryBinding:
    """A repository tied to a project. It is deactivated, never deleted, as history refers to it."""

    repository_id: str
    spec: RepositorySpec
    active: bool = True


@dataclass(frozen=True, slots=True)
class Membership:
    """A role of one agent in one project. The agent may not have registered yet."""

    agent: str
    role: str
    mcp_workflows: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True)
class ProjectDeclaration:
    """What the configuration says about one project. Both tuples are sorted by name."""

    name: str
    repositories: tuple[RepositorySpec, ...]
    memberships: tuple[Membership, ...]
    operators: tuple[str, ...] = ()
    status_comments: bool = False


@dataclass(frozen=True, slots=True)
class Project:
    """Both tuples are sorted by name, so equal projects compare equal."""

    project_id: str
    name: str
    repositories: tuple[RepositoryBinding, ...]
    memberships: tuple[Membership, ...]
    active: bool = True
    operators: tuple[str, ...] = ()
    status_comments: bool = False

    def role_of(self, agent: str) -> str | None:
        return next((member.role for member in self.memberships if member.agent == agent), None)

    def allows_mcp_workflow(self, agent: str, workflow: str) -> bool:
        return any(
            member.agent == agent and workflow in member.mcp_workflows
            for member in self.memberships
        )

    def repository(self, name: str) -> RepositorySpec:
        """Return a repository an operation refers to. Bindings are never removed."""
        return next(binding.spec for binding in self.repositories if binding.spec.name == name)

    def deactivated(self) -> "Project":
        """Keep the project for history, but take away every role in it."""
        return replace(
            self,
            active=False,
            repositories=tuple(replace(binding, active=False) for binding in self.repositories),
            memberships=(),
        )


def reconcile(
    current: Project | None, declared: ProjectDeclaration, new_id: Callable[[IdPrefix], str]
) -> Project:
    """Return the project as declared. IDs survive, also when something returns after removal."""
    known = {binding.spec.name: binding for binding in current.repositories} if current else {}
    bindings = {name: replace(binding, active=False) for name, binding in known.items()}
    for spec in declared.repositories:
        repository_id = (
            known[spec.name].repository_id if spec.name in known else new_id(IdPrefix.REPOSITORY)
        )
        bindings[spec.name] = RepositoryBinding(repository_id, spec)
    return Project(
        project_id=current.project_id if current else new_id(IdPrefix.PROJECT),
        name=declared.name,
        repositories=tuple(bindings[name] for name in sorted(bindings)),
        memberships=declared.memberships,
        operators=declared.operators,
        status_comments=declared.status_comments,
    )


class ProjectRepository(Protocol):
    async def list(self) -> Sequence[Project]:
        """Return every project by name, inactive ones included."""
        ...

    async def find(self, name: str) -> Project | None: ...

    async def save(self, project: Project) -> None:
        """Insert or replace the project together with its repositories and memberships."""
        ...
