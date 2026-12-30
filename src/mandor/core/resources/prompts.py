"""What prompts can say about resources: `resources.<provider>.<kind>s.<key>.<field>`."""

import shlex
from collections.abc import Iterable, Mapping, Sequence

from mandor.core.projects.model import Project, RepositoryBinding
from mandor.core.resources.model import (
    LifecycleState,
    ManagedResource,
    Ownership,
    ResourceDeclaration,
    prompt_key,
)
from mandor.core.workflows.model import Fields
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.resource_provider import ResourceCapabilities

AVAILABLE = "available"
_FIELDS = ("name", "external_ref")


def resource_fields(
    declared: Iterable[ResourceDeclaration], capabilities: Mapping[str, ResourceCapabilities]
) -> Mapping[str, Mapping[str, Fields]]:
    """Return what prompts can name: the declared resources of every project, and their fields."""
    keys: dict[str, dict[str, dict[str, Fields]]] = {
        provider: {_plural(kind): {} for kind in known.kinds}
        for provider, known in capabilities.items()
    }
    for resource in declared:
        keys[resource.provider][_plural(resource.kind)][prompt_key(resource.name)] = _FIELDS
    # These are lists, which can be empty, so they do not depend on what is declared.
    return {**keys, AVAILABLE: {provider: tuple(kinds) for provider, kinds in keys.items()}}


def resource_context(
    fields: Mapping[str, Mapping[str, Fields]],
    resources: Sequence[ManagedResource],
    project: Project,
    repository: RepositoryBinding,
) -> dict[str, object]:
    """Return the values for one operation. Using one that does not fit raises the reason."""
    here = {
        (resource.provider, _plural(resource.kind), prompt_key(resource.logical_name)): resource
        for resource in resources
        if resource.project_id == project.project_id
        and resource.repository_id in (repository.repository_id, None)
        and resource.lifecycle_state is not LifecycleState.ORPHANED
    }
    context: dict[str, object] = {}
    available: dict[str, object] = {}
    for provider, kinds in fields.items():
        if provider == AVAILABLE:
            continue
        context[provider] = {
            kind: {
                key: _values(here.get((provider, kind, key)), f"{provider}.{kind}.{key}", project)
                for key in keys
            }
            for kind, keys in kinds.items()
        }
        available[provider] = {
            kind: sorted(
                resource.logical_name
                for (its_provider, its_kind, _), resource in here.items()
                if (its_provider, its_kind) == (provider, kind) and resource.is_ready
            )
            for kind in kinds
        }
    return {**context, AVAILABLE: available}


def _values(
    resource: ManagedResource | None, path: str, project: Project
) -> Mapping[str, object] | MandorError:
    if resource is None:
        return MandorError(
            ErrorCode.PROMPT_CONTEXT_INCOMPLETE,
            f"the prompt uses resources.{path}, which is not declared for the repository of this "
            f"operation in project {project.name}",
            details={"fields": [f"resources.{path}"]},
        )
    if not resource.is_ready:
        name = resource.logical_name
        how = "sync" if resource.ownership is Ownership.OBSERVED else "apply"
        command = shlex.join(("mandor", "resource", how, name, "--project", project.name))
        return MandorError(
            ErrorCode.RESOURCE_NOT_READY,
            f"the prompt uses the {resource.provider} {resource.kind} {name}, which mandor has "
            f"not seen yet; run `{command}`",
            details={"resource": name},
        )
    return {"name": resource.logical_name, "external_ref": resource.external_ref}


def _plural(kind: str) -> str:
    return f"{kind}s"
