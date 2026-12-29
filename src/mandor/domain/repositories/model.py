from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class RepositorySpec:
    """What the configuration says about one repository of a project."""

    name: str
    provider: str
    external_ref: str
    role: str
    default_branch: str
    working_directory: str
    setup: tuple[str, ...] = ()
    """Command that prepares a new worktree before the agent starts."""


@dataclass(frozen=True, slots=True)
class RepositoryBinding:
    """A repository tied to a project. It is deactivated, never deleted, as history refers to it."""

    repository_id: str
    spec: RepositorySpec
    active: bool = True
