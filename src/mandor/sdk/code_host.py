"""How mandor acts on the platform that hosts a repository: issues, comments, pull requests.

A plugin only translates. mandor decides who may ask, keeps anything from being made twice, and
records it.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol

from mandor.sdk.check import CheckResult
from mandor.sdk.merging import PullFacts
from mandor.sdk.runner import GitAccess


@dataclass(frozen=True, slots=True, kw_only=True)
class NewIssue:
    title: str
    body: str
    labels: tuple[str, ...] = ()
    parent: int | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class RiskLabel:
    number: int
    level: str


@dataclass(frozen=True, slots=True, kw_only=True)
class NewComment:
    number: int
    """The issue or pull request it belongs to."""
    body: str


@dataclass(frozen=True, slots=True, kw_only=True)
class NewPullRequest:
    title: str
    body: str
    head: str
    """The branch with the work. It has to be there already."""
    base: str
    closes: int | None = None
    """The issue that ends when the pull request is merged."""
    is_draft: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewSubmission:
    """A verdict and the findings to send to a pull request."""

    verdict: str
    body: str
    comments: tuple[ReviewComment, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewRequest:
    number: int
    reviewers: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class NewReview:
    number: int
    review: ReviewSubmission


NewItem = RiskLabel | NewIssue | NewComment | NewPullRequest | ReviewRequest | NewReview


@dataclass(frozen=True, slots=True, kw_only=True)
class CreateRequest:
    repository_ref: str
    """The `external_ref` of the repository."""
    item: NewItem
    marker: str
    """Tells this item from every other. It is kept in the text, where readers do not see it."""
    identity: str | None
    """Who to act as, by a name of the plugin. Without one, its settings decide."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Created:
    number: int
    url: str
    ref: str
    """What people call it, such as `owner/app#12`. Events use the same."""
    updated_at: datetime | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class ReviewComment:
    path: str
    line: int | None
    """Missing when the comment is about the whole file."""
    body: str

    def __str__(self) -> str:
        place = self.path if self.line is None else f"{self.path}:{self.line}"
        return f"{place}: {self.body}"


@dataclass(frozen=True, slots=True, kw_only=True)
class Review:
    """What a reviewer wants to have changed in a pull request."""

    author: str
    body: str
    comments: tuple[ReviewComment, ...]


class CodeHost(Protocol):
    """Acts on one platform. A project names the same provider for a repository.

    Raises `ACTOR_NOT_AVAILABLE` when the platform does not accept the identity, and
    `RESOURCE_PROVIDER_UNAVAILABLE` when it cannot be reached, marked as retryable when waiting
    helps. Details with a `retry_at` say that seconds are not enough.
    """

    async def check(self, repositories: tuple[str, ...] = ()) -> tuple[CheckResult, ...]:
        """Tell as whom the settings let mandor act, and whether the platform accepts that."""
        ...

    async def log_in(self, show: Callable[[str, str], None]) -> str:
        """Let the operator allow mandor to act as them, and name who the platform shows then.

        `show` gets the address the operator has to open, and the code to enter there.
        """
        ...

    async def log_out(self) -> bool:
        """Forget what `log_in` got. Returns whether there was anything."""
        ...

    async def actor(self, request: CreateRequest) -> str:
        """Name who the platform will show as the author, such as `github:octocat`.

        Raises already here when this identity lacks a right that the request needs, as far as
        the platform tells without making the item.
        """
        ...

    async def create(self, request: CreateRequest) -> Created:
        """Make the item, with one attempt. A retryable failure leaves open whether it is there."""
        ...

    async def find(self, request: CreateRequest, since: datetime) -> Created | None:
        """Look for an item that was made after `since`, by its marker.

        A pull request is found by its branch instead, whoever opened it, as long as it is open.
        """
        ...

    async def requested_changes(
        self, repository_ref: str, number: int, identity: str | None
    ) -> Review | None:
        """Return the newest review that asks for changes, by somebody with a say in the matter."""
        ...

    async def status_comment(
        self,
        repository_ref: str,
        number: int,
        marker: str,
        body: str,
        identity: str | None,
    ) -> Created:
        """Create or update the one status comment identified by a hidden marker."""
        ...

    async def git_access(self, repository_ref: str, identity: str | None) -> GitAccess | None:
        """Return what git needs to commit and push. `None` leaves it to the user running mandor."""
        ...

    async def open_pulls(self, repository: str, base: str) -> tuple[int, ...]: ...

    async def pull_facts(
        self, repository: str, number: int, *, files: bool, labels: bool
    ) -> PullFacts: ...

    async def update_branch(self, repository: str, number: int, head: str) -> None: ...

    async def merge(self, repository: str, pull: PullFacts, method: str) -> bool: ...
