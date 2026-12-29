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
