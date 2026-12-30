import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from mandor.core.digest import digest
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.resource_provider import FieldChange, ObservedResource, PlanAction, ResourcePlan


class Ownership(StrEnum):
    MANAGED = "managed"
    OBSERVED = "observed"
    """mandor reads the resource and never changes it."""


class LifecycleState(StrEnum):
    DECLARED = "declared"
    """In the configuration, and never looked for at the vendor."""
    PLANNED = "planned"
    """About to be changed. When it stays like this, mandor ended before it knew the outcome."""
    APPLIED = "applied"
    """Accepted by a vendor that is not done yet."""
    IN_SYNC = "in_sync"
    DRIFTED = "drifted"
    """Different from the declaration when mandor last looked, or not there at all."""
    ERROR = "error"
    ORPHANED = "orphaned"
    """No longer in the configuration. The vendor still has it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class ResourceDeclaration:
    """What the configuration says about one resource."""

    provider: str
    kind: str
    project: str
    repository: str | None
    """Missing for a kind that is not in a repository."""
    name: str
    spec: Mapping[str, object]
    ownership: Ownership = Ownership.MANAGED
    source: str = ""
    """The file it is in."""

    def __str__(self) -> str:
        return title(self.project, self.repository, self.provider, self.kind, self.name)


@dataclass(frozen=True, slots=True, kw_only=True)
class ManagedResource:
    """A declared resource, and how the vendor had it when mandor last looked."""

    resource_id: str
    project_id: str
    repository_id: str | None
    provider: str
    kind: str
    logical_name: str
    desired_spec: Mapping[str, object]
    ownership: Ownership
    managed_by: str = "config"
    lifecycle_state: LifecycleState = LifecycleState.DECLARED
    external_ref: str | None = None
    """Kept when the resource disappears, so it also tells that there was one."""
    observed_spec: Mapping[str, object] | None = None
    observed_digest: str | None = None
    last_sync_at: datetime | None = None
    last_error: str | None = None
    adopted: bool = False
    """Whether mandor may overwrite what the vendor has: it made it, or was told to take it."""

    @property
    def observed(self) -> ObservedResource:
        """What the vendor had when mandor last looked."""
        has_one = self.observed_spec is not None
        return ObservedResource(
            external_ref=self.external_ref if has_one else None, spec=self.observed_spec
        )

    @property
    def is_ready(self) -> bool:
        """Whether an agent can be told to use it."""
        return self.external_ref is not None and self.lifecycle_state is not LifecycleState.ORPHANED


@dataclass(frozen=True, slots=True, kw_only=True)
class ResourceRun:
    """One change that was sent to a vendor. It is stored before, and finished afterwards.

    One without `finished_at` is still going on, or mandor ended before it knew the outcome.
    """

    run_id: str
    resource_id: str
    started_at: datetime
    finished_at: datetime | None = None
    error: str | None = None


@dataclass(frozen=True, slots=True)
class ListedResource:
    """A resource together with the names people know its place by."""

    resource: ManagedResource
    project: str
    repository: RepositorySpec | None

    @property
    def name(self) -> str:
        return self.resource.logical_name

    def __str__(self) -> str:
        found, place = self.resource, self.repository.name if self.repository else None
        return title(self.project, place, found.provider, found.kind, found.logical_name)


class Outcome(StrEnum):
    """What becomes of a resource when somebody applies its declaration."""

    CREATE = "create"
    UPDATE = "update"
    NO_CHANGE = "no change"
    NOT_ADOPTED = "not adopted"
    """Somebody else made it, and it is different."""
    READ_ONLY = "read only"
    """It is different, but declared as one that mandor only reads."""
    UNSUPPORTED = "unsupported"
    UNREADABLE = "unreadable"


@dataclass(frozen=True, slots=True, kw_only=True)
class PlannedResource:
    """What mandor found when it looked at a resource, and what it would do about it."""

    listed: ListedResource
    read_at: datetime
    outcome: Outcome
    changes: tuple[FieldChange, ...] = ()
    """What makes it different from its declaration."""
    observed: ObservedResource | None = None
    """Missing when mandor could not look."""
    refusal: MandorError | None = None
    """Why nothing can be done, although there is something to do."""

    @property
    def is_change(self) -> bool:
        return self.outcome in (Outcome.CREATE, Outcome.UPDATE)

    @property
    def takes_over(self) -> bool:
        """Whether the change overwrites what somebody else made."""
        is_ours = self.observed is not None and is_adopted(self.listed.resource, self.observed)
        return self.outcome is Outcome.UPDATE and not is_ours


def decide(
    resource: ManagedResource, observed: ObservedResource, plan: ResourcePlan, *, adopt: bool
) -> tuple[Outcome, MandorError | None]:
    """Tell what mandor may do, and why not more. The provider only told what is different."""
    if plan.action is PlanAction.NO_CHANGE:
        return Outcome.NO_CHANGE, None
    if resource.ownership is Ownership.OBSERVED:
        return Outcome.READ_ONLY, MandorError(
            ErrorCode.RESOURCE_OWNERSHIP_REQUIRED,
            "its ownership is observed, so mandor only reads it",
        )
    if plan.action is PlanAction.CREATE:
        return Outcome.CREATE, None
    if adopt or is_adopted(resource, observed):
        return Outcome.UPDATE, None
    return Outcome.NOT_ADOPTED, MandorError(
        ErrorCode.RESOURCE_OWNERSHIP_REQUIRED,
        "somebody else made it, and it is different; to overwrite it, pass --adopt",
    )


def title(project: str, repository: str | None, provider: str, kind: str, name: str) -> str:
    """Name a resource for people, such as `example/app github label ready-dev`."""
    return f"{project}{f'/{repository}' if repository else ''} {provider} {kind} {name}"


def is_adopted(resource: ManagedResource, observed: ObservedResource) -> bool:
    """Tell whether mandor may overwrite this very thing, not one that took its name since."""
    return resource.adopted and observed.external_ref == resource.external_ref


def after_reading(
    resource: ManagedResource,
    observed: ObservedResource,
    *,
    is_same: bool,
    at: datetime,
    by_mandor: bool = False,
) -> ManagedResource:
    """Record how the vendor has a resource.

    `is_same` tells whether that is as declared, and `by_mandor` whether mandor just made it so.
    """
    is_gone = observed.spec is None
    adopted = (
        by_mandor or is_same or (is_gone and resource.adopted) or is_adopted(resource, observed)
    )
    return replace(
        resource,
        lifecycle_state=LifecycleState.IN_SYNC if is_same else LifecycleState.DRIFTED,
        external_ref=resource.external_ref if is_gone else observed.external_ref,
        observed_spec=observed.spec,
        observed_digest=None if observed.spec is None else spec_digest(observed.spec),
        last_sync_at=at,
        last_error=None,
        adopted=adopted and resource.ownership is Ownership.MANAGED,
    )


def after_failure(resource: ManagedResource, error: MandorError) -> ManagedResource:
    return replace(
        resource,
        lifecycle_state=LifecycleState.ERROR,
        last_error=f"{error.code}: {error.message}",
    )


def spec_digest(spec: Mapping[str, object]) -> str:
    return digest(json.dumps(spec, sort_keys=True).encode())


def prompt_key(name: str) -> str:
    """Return what prompts call a resource, such as `ready_dev` for `ready-dev`."""
    return re.sub("[^a-z0-9]", "_", name.lower())


class ResourceRepository(Protocol):
    async def list(self) -> Sequence[ManagedResource]:
        """Return the resources of every project, orphaned ones included."""
        ...

    async def find(self, resource_id: str) -> ManagedResource | None: ...

    async def save(self, resource: ManagedResource) -> None: ...

    async def save_run(self, run: ResourceRun) -> None: ...
