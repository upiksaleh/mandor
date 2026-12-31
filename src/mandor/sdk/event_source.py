"""How mandor hears about something that happened elsewhere, such as a label on an issue."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from mandor.sdk.check import CheckResult


@dataclass(frozen=True, slots=True, kw_only=True)
class EventType:
    """A kind of event that a workflow can wait for."""

    name: str
    """Such as `github.issues.labeled`."""
    adds_label: bool = False
    """Then a workflow also names the label it waits for."""
    details: Mapping[str, Collection[str]] = field(default_factory=dict[str, Collection[str]])
    """What an event of this kind tells besides the work item, such as `{"review": ["author"]}`.

    The inputs of a trigger use it by these names.
    """


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkItemContent:
    """The task an event is about, as it was at that moment. Anybody may have written it."""

    title: str
    body: str
    url: str


@dataclass(frozen=True, slots=True, kw_only=True)
class IncomingEvent:
    """An event in the terms of mandor. The source has made sure that it is genuine."""

    event_type: str
    """What happened. A workflow can wait for it when it is among the `event_types`."""
    delivery_id: str
    """The same whenever the source reports this event again."""
    repository_ref: str
    """The `external_ref` that projects use for the repository."""
    external_ref: str
    """What people call the work item, such as `owner/app#12`."""
    actor_ref: str
    """Who caused it, such as `github:octocat`."""
    actor_is_trusted: bool
    """False when the source let somebody do it who has no say in the repository."""
    author_ref: str
    """Who wrote the work item. That can be somebody else."""
    author_is_trusted: bool
    """False when they have no say in the repository, and are not mandor itself either."""
    occurred_at: datetime
    payload: WorkItemContent
    before: tuple[str, ...]
    after: tuple[str, ...]
    """The labels of the work item before and after the event."""
    details: Mapping[str, Mapping[str, str]] = field(default_factory=dict[str, Mapping[str, str]])
    """The values of the `details` its type names."""
    branch: str | None = None
    """Where the work on this item is, when it is a pull request."""
    is_from_fork: bool = False
    """The branch is in a repository of somebody else, so nothing can be added to it."""
    closes: bool = False
    """The work item was closed, for whatever reason. That only ends what mandor keeps for it."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Polled:
    """What a source answered."""

    events: tuple[IncomingEvent, ...]
    """Oldest first. Those that were reported before do no harm."""
    cursor: str
    """Where to go on the next time. Only the source knows what it means."""


class EventSource(Protocol):
    """Reports events of one provider. A project names the same provider for a repository."""

    @property
    def event_types(self) -> Collection[EventType]:
        """Describe every event a workflow may wait for."""
        ...

    @property
    def polls(self) -> bool:
        """Tell whether mandor has to ask for the events with `poll`, or waits for `receive`."""
        ...

    def check(self) -> CheckResult:
        """Tell whether the source has what it needs to hear of events, without asking anybody."""
        ...

    async def receive(self, headers: Mapping[str, str], body: bytes) -> IncomingEvent | None:
        """Check a request and translate it. The names of the headers are in lowercase.

        Returns `None` for an event no workflow can wait for, and for every event while the
        source `polls`. Raises `AUTHENTICATION_REQUIRED` when the request is not genuine, and
        `EVENT_INVALID` when it cannot be read.
        """
        ...

    async def poll(self, repository_ref: str, cursor: str | None) -> Polled:
        """Return what happened in a repository since an earlier answer.

        Without a `cursor`, nothing has: what happened before mandor knew the repository is none
        of its business. After a failure mandor asks again with the same cursor, so an answer
        has to be complete.
        """
        ...
