from dataclasses import dataclass

from mandor.domain.projects.model import ProjectDeclaration


@dataclass(frozen=True, slots=True)
class BootstrapConfig:
    """Make the stored projects match the declared ones."""

    projects: tuple[ProjectDeclaration, ...]
    requester: str
    correlation_id: str
