"""What is checked about declared resources before any of them is stored."""

from collections.abc import Iterable, Mapping, Sequence
from typing import Protocol

from mandor.core.projects.resolution import project_not_active
from mandor.core.resources.model import ResourceDeclaration
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.resource_provider import ObservedResource, PlanResourceRequest, ResourceProvider


async def check_specs(
    declared: Iterable[ResourceDeclaration], providers: Mapping[str, ResourceProvider]
) -> None:
    """Let the providers check what only they understand, without asking any vendor."""
    problems: list[str] = []
    for resource in declared:
        request = PlanResourceRequest(
            kind=resource.kind, name=resource.name, spec=resource.spec, observed=ObservedResource()
        )
        try:
            await providers[resource.provider].plan(request)
        except MandorError as error:
            problems.append(f"{resource.source}: {resource}: {error.message}")
    if problems:
        raise invalid_resources(problems)


def invalid_resources(problems: Sequence[str]) -> MandorError:
    return MandorError(
        ErrorCode.RESOURCE_SPEC_INVALID,
        "invalid resources" + "".join(f"\n  {problem}" for problem in problems),
    )


class _Named(Protocol):
    @property
    def project(self) -> str: ...

    @property
    def name(self) -> str: ...


def choose[Found: _Named](
    found: Iterable[Found], names: Sequence[str], project: str | None, projects: Iterable[str]
) -> list[Found]:
    """Return the resources somebody asked for: those with the names, or all without any."""
    if project is not None and project not in projects:
        raise project_not_active(project)
    here = [resource for resource in found if project in (None, resource.project)]
    missing = sorted(set(names) - {resource.name for resource in here})
    if missing:
        where = f" in project {project}" if project else ""
        raise MandorError(
            ErrorCode.RESOURCE_NOT_FOUND,
            f"no declared resource named {', '.join(missing)}{where}",
            details={"resources": missing},
        )
    return [resource for resource in here if not names or resource.name in names]
