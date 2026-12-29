from collections.abc import Callable
from dataclasses import dataclass, replace

from mandor.domain.common.ids import IdPrefix
from mandor.domain.repositories.model import RepositoryBinding, RepositorySpec


@dataclass(frozen=True, slots=True)
class Membership:
    """A role of one agent in one project. The agent may not have registered yet."""

    agent: str
    role: str


@dataclass(frozen=True, slots=True)
class ProjectDeclaration:
    """What the configuration says about one project. Both tuples are sorted by name."""

    name: str
    repositories: tuple[RepositorySpec, ...]
    memberships: tuple[Membership, ...]


@dataclass(frozen=True, slots=True)
class Project:
    """Both tuples are sorted by name, so equal projects compare equal."""

    project_id: str
    name: str
    repositories: tuple[RepositoryBinding, ...]
    memberships: tuple[Membership, ...]
    active: bool = True

    def role_of(self, agent: str) -> str | None:
        return next((member.role for member in self.memberships if member.agent == agent), None)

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
    )
