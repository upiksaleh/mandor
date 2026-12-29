"""How mandor hears about something that happened elsewhere, such as a label on an issue."""

from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from mandor.sdk.check import CheckResult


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
    """One of the `event_types` of the source."""
    delivery_id: str
    """The same whenever the source sends this event again."""
    repository_ref: str
    """The `external_ref` that projects use for the repository."""
    external_ref: str
    """What people call the work item, such as `owner/app#12`."""
    actor_ref: str
    """Who caused it, such as `github:octocat`."""
    actor_is_trusted: bool
    """False when the source let somebody do it who has no say in the repository."""
    occurred_at: datetime
    payload: WorkItemContent
    before: tuple[str, ...]
    after: tuple[str, ...]
    """The labels of the work item before and after the event."""


class EventSource(Protocol):
    """Receives events of one provider. A project names the same provider for a repository."""

    @property
    def event_types(self) -> Collection[str]:
        """Name every event a workflow may wait for, such as `github.issues.labeled`."""
        ...

    def check(self) -> CheckResult:
        """Tell whether the source has what it needs to tell a genuine request from others."""
        ...

    def receive(self, headers: Mapping[str, str], body: bytes) -> IncomingEvent | None:
        """Check a request and translate it. The names of the headers are in lowercase.

        Returns `None` for an event no workflow can wait for. Raises `AUTHENTICATION_REQUIRED`
        when the request is not genuine, and `EVENT_INVALID` when it cannot be read.
        """
        ...
