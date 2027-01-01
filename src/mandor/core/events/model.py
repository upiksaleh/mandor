from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from mandor.core.operations.model import OperationChange
from mandor.sdk.errors import ErrorCode
from mandor.sdk.event_source import WorkItemContent


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkItem:
    """A task that is kept somewhere else, as mandor last heard of it.

    An agent never works from this: whoever can edit the task could change it at any time.
    """

    work_item_id: str
    project_id: str
    provider: str
    external_ref: str
    title: str
    url: str
    branch: str | None = None
    """Where the work on it is in its repository, once there is any."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EventOutcome:
    """What an event led to for one workflow: an operation, or the reason there is none.

    Without a `workflow` the event was refused before any was looked at.
    """

    workflow: str | None = None
    operation_id: str | None = None
    error: ErrorCode | None = None
    reason: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Event:
    """Something that happened elsewhere. Only `outcomes` changes later, and only once."""

    event_id: str
    source: str
    event_type: str
    delivery_id: str
    project_id: str | None
    """Missing unless exactly one project uses the repository."""
    repository: str | None
    work_item_id: str | None
    external_ref: str
    actor_ref: str
    occurred_at: datetime
    received_at: datetime
    correlation_id: str
    payload: WorkItemContent
    before: tuple[str, ...]
    after: tuple[str, ...]
    details: Mapping[str, Mapping[str, str]] = field(default_factory=dict[str, Mapping[str, str]])
    outsider: str | None = None
    """Who wrote the work item, when they have no say in the repository."""
    outcomes: tuple[EventOutcome, ...] | None = None
    """Missing while the event waits for the worker, and empty when no workflow wanted it."""

    @property
    def added(self) -> tuple[str, ...]:
        """The labels that are new. Upper and lower case are the same."""
        known = {label.casefold() for label in self.before}
        return tuple(label for label in self.after if label.casefold() not in known)


@dataclass(frozen=True, slots=True)
class RepositoryReading:
    """How far mandor has read what happened in one repository."""

    source: str
    repository_ref: str
    """In lowercase."""
    cursor: str | None
    read_at: datetime | None
    """Missing until it worked once."""
    error: str | None
    """Why it did not work the last time, if it did not."""


class WorkItemRepository(Protocol):
    async def find(self, work_item_id: str) -> WorkItem | None: ...

    async def find_by_ref(
        self, project_id: str, provider: str, external_ref: str
    ) -> WorkItem | None:
        """Find it by its own reference or by an added one. Capitals make no difference."""
        ...

    async def save(self, item: WorkItem) -> None: ...

    async def add_reference(self, item: WorkItem, external_ref: str) -> None:
        """Let events of something else, such as a pull request, count for this work item."""
        ...


class EventRepository(Protocol):
    def add(self, event: Event) -> None: ...

    async def is_known(self, source: str, delivery_id: str) -> bool: ...

    async def latest(self, limit: int) -> Sequence[Event]:
        """Return the newest events first."""
        ...

    async def oldest_waiting(self) -> Event | None: ...

    async def restore_status(self, change: OperationChange) -> None:
        """Queue the current state only if the operation never had a status delivery."""
        ...

    async def pending_status(self) -> Sequence[Event]: ...

    async def refresh_status(self, operation_id: str, event_id: str, reason: str) -> None: ...

    async def settle(self, event_id: str, outcomes: tuple[EventOutcome, ...]) -> None: ...


class ReadingRepository(Protocol):
    async def find(self, source: str, repository_ref: str) -> RepositoryReading | None: ...

    async def save(self, reading: RepositoryReading) -> None: ...

    async def keep(self, source: str, repository_refs: Collection[str]) -> None:
        """Remove what is stored about all other repositories of a source."""
        ...
