"""How things at a vendor are kept the way the configuration describes them, such as labels.

A provider only translates. mandor decides what may be changed, asks for confirmation, and
records it.
"""

from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum
from typing import Protocol

from mandor.sdk.check import CheckResult


@dataclass(frozen=True, slots=True, kw_only=True)
class KindCapabilities:
    in_repository: bool
    """Whether each repository has resources of this kind, like labels, or only the project."""
    can_change: bool
    """False while the provider can only check a declaration. It is never observed then."""


@dataclass(frozen=True, slots=True)
class ResourceCapabilities:
    """What a provider knows about, by the `kind` that declarations use."""

    kinds: Mapping[str, KindCapabilities]


@dataclass(frozen=True, slots=True, kw_only=True)
class ObservedResource:
    """A resource as the vendor has it. Both fields are missing when the vendor has none."""

    external_ref: str | None = None
    """What the vendor calls it. It stays the same when the resource is changed."""
    spec: Mapping[str, object] | None = None
    """Every field a declaration may have, as JSON would hold it."""


class PlanAction(StrEnum):
    CREATE = "create"
    UPDATE = "update"
    NO_CHANGE = "no change"


@dataclass(frozen=True, slots=True, kw_only=True)
class FieldChange:
    field: str
    before: object
    """Missing when the resource is new."""
    after: object


@dataclass(frozen=True, slots=True, kw_only=True)
class ResourcePlan:
    action: PlanAction
    changes: tuple[FieldChange, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ObserveResourceRequest:
    kind: str
    name: str
    repository_ref: str | None
    """The `external_ref` of the repository, for a kind that is in one."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PlanResourceRequest:
    kind: str
    name: str
    spec: Mapping[str, object]
    """What the configuration asks for."""
    observed: ObservedResource


@dataclass(frozen=True, slots=True, kw_only=True)
class ApplyResourceRequest:
    kind: str
    name: str
    repository_ref: str | None
    plan: ResourcePlan


@dataclass(frozen=True, slots=True, kw_only=True)
class AppliedResource:
    observed: ObservedResource | None
    """The resource after the change. Missing when the vendor accepted it but is not done yet."""


class ResourceProvider(Protocol):
    """Reads and changes the resources of one vendor.

    Raises `ACTOR_NOT_AVAILABLE` when the vendor does not accept who mandor is, and
    `RESOURCE_PROVIDER_UNAVAILABLE` when it cannot be reached, marked as retryable when waiting
    helps.
    """

    provider_name: str
    """What declarations and repositories call it. It is registered under the same name."""
    api_version: str
    """The version of the API of the vendor it was written for."""

    async def check(self) -> CheckResult | None:
        """Tell whether the vendor accepts mandor, and as whom. `None` without any settings."""
        ...

    async def actor(self) -> str:
        """Name who the vendor sees when mandor changes something, such as `github:octocat`."""
        ...

    async def capabilities(self) -> ResourceCapabilities: ...

    async def observe(self, request: ObserveResourceRequest) -> ObservedResource:
        """Read a resource from the vendor, never from a cache."""
        ...

    async def plan(self, request: PlanResourceRequest) -> ResourcePlan:
        """Compare without the network. Only fields that `spec` has can differ.

        Raises `RESOURCE_SPEC_INVALID` when no vendor would accept the declaration. mandor
        checks every declaration this way, by comparing it with nothing.
        """
        ...

    async def apply(self, request: ApplyResourceRequest) -> AppliedResource:
        """Send the changes of the plan, and nothing else, as one change.

        Raises `RESOURCE_SPEC_INVALID` when the vendor refuses them, and
        `RESOURCE_DRIFT_DETECTED` when it turns out to have something else by now.
        """
        ...
