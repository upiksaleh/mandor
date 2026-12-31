"""What happens on GitHub, and what mandor makes of it: a label on an issue, or a review.

GitHub sends it as a webhook, or mandor asks for it. Either way it becomes the same event.
"""

from collections.abc import Mapping
from datetime import UTC, datetime
from typing import Any

from pydantic import AwareDatetime, BaseModel, RootModel

from mandor.plugins.github.identities import Identities
from mandor.plugins.github.reviews import (
    INSIDERS,
    ListedReview,
    Reviews,
    User,
    comments_of,
    lines_of,
    name_of,
)
from mandor.plugins.github.settings import read_settings
from mandor.plugins.github.webhooks import SECRET, delivery_of, parse, require_genuine
from mandor.sdk import (
    CheckResult,
    CheckStatus,
    EventType,
    IncomingEvent,
    MandorError,
    PluginContext,
    Polled,
    ReviewComment,
    WorkItemContent,
)

LABELED = "github.issues.labeled"
CHANGES_REQUESTED = "github.pull_request.changes_requested"
CLOSED = "github.issues.closed"
PULL_REQUEST_CLOSED = "github.pull_request.closed"
_PERMISSIONS = {"issues": "read", "pull_requests": "read"}
_PAGE = "30"
"""Entries per answer. Most of the time nothing is new, and every entry holds a whole issue."""


class _Label(BaseModel):
    name: str


class _Issue(BaseModel):
    number: int
    title: str
    body: str | None
    html_url: str
    user: User | None
    author_association: str
    labels: list[_Label]
    updated_at: AwareDatetime

    @property
    def content(self) -> WorkItemContent:
        return WorkItemContent(title=self.title, body=lines_of(self.body), url=self.html_url)


class _Repository(BaseModel):
    full_name: str


class _Branch(BaseModel):
    ref: str
    repo: _Repository | None
    """Missing when somebody deleted their fork."""


class _Base(BaseModel):
    repo: _Repository


class _Pull(_Issue):
    head: _Branch
    base: _Base


class _Pulls(RootModel[list[_Pull]]):
    pass


class _ListedIssue(_Issue):
    state: str
    repository_url: str
    pull_request: Any = None
    """There when it is a pull request, which GitHub lists as an issue as well."""


class _IssueEvent(BaseModel):
    id: int
    event: str
    actor: User | None
    created_at: AwareDatetime
    issue: _ListedIssue | None = None
    label: _Label | None = None


class _IssueEvents(RootModel[list[_IssueEvent]]):
    pass


class _Webhook(BaseModel):
    action: str | None = None


class _Labeled(BaseModel):
    issue: _Issue
    label: _Label | None = None
    repository: _Repository
    sender: User


class _Submitted(BaseModel):
    pull_request: _Pull
    review: ListedReview


class _ClosedIssue(BaseModel):
    issue: _Issue
    repository: _Repository
    sender: User


class _ClosedPull(BaseModel):
    pull_request: _Pull
    repository: _Repository
    sender: User


class _Cursor(BaseModel):
    """The newest entry of each list in the last two answers.

    GitHub can show an entry a moment after a newer one, so reading always starts where the
    answer before the last one ended. mandor recognizes what it is told twice.
    """

    issue_events: tuple[int, int]
    pulls: tuple[AwareDatetime, AwareDatetime]


class GitHubEvents:
    event_types = (
        EventType(name=LABELED, adds_label=True),
        EventType(name=CHANGES_REQUESTED, details={"review": ("author", "body", "comments")}),
    )

    def __init__(self, context: PluginContext) -> None:
        settings = read_settings(context.settings) if context.settings else None
        self._identities = Identities(context, settings)
        self._secret = context.environment.get(SECRET, "")
        self.polls = settings is not None and settings.events == "poll"

    def check(self) -> CheckResult:
        if self.polls:
            return CheckResult("github events", CheckStatus.OK, "mandor asks GitHub for them")
        name = "github webhooks"
        if self._secret:
            return CheckResult(name, CheckStatus.OK, f"{SECRET} is set")
        return CheckResult(
            name, CheckStatus.FAIL, f"{SECRET} is not set; it must hold the secret of the webhook"
        )

    async def receive(self, headers: Mapping[str, str], body: bytes) -> IncomingEvent | None:
        require_genuine(self._secret, headers, body)
        if self.polls:
            # Asking finds the same event, under another name.
            return None
        kind = headers.get("x-github-event")
        action = None
        if kind in ("issues", "pull_request", "pull_request_review"):
            action = parse(_Webhook, body).action
        if kind == "issues" and action == "closed":
            issue = parse(_ClosedIssue, body)
            repository, delivery = issue.repository.full_name, delivery_of(headers)
            return _closed(
                *(CLOSED, issue.issue, issue.sender, repository, delivery),
                issue.issue.updated_at,
            )
        if kind == "pull_request" and action == "closed":
            pull = parse(_ClosedPull, body)
            repository, delivery = pull.repository.full_name, delivery_of(headers)
            return _closed(
                *(PULL_REQUEST_CLOSED, pull.pull_request, pull.sender, repository, delivery),
                pull.pull_request.updated_at,
            )
        if kind == "issues" and action == "labeled":
            labeled = parse(_Labeled, body)
            if labeled.label:
                return await self._labeled(
                    labeled.issue,
                    labeled.label,
                    labeled.sender,
                    labeled.repository.full_name,
                    delivery_of(headers),
                    labeled.issue.updated_at,
                )
        if kind == "pull_request_review" and action == "submitted":
            sent = parse(_Submitted, body)
            # In lowercase here, unlike in the answers of GitHub.
            if sent.review.state.upper() == "CHANGES_REQUESTED":
                return await self._changes_requested(sent.pull_request, sent.review)
        return None

    async def poll(self, repository_ref: str, cursor: str | None) -> Polled:
        last = _Cursor.model_validate_json(cursor) if cursor else None
        try:
            event_id, labels = await self._new_issue_events(
                repository_ref, last.issue_events[0] if last else None
            )
            updated_at, reviews = await self._new_reviews(
                repository_ref, last.pulls[0] if last else None
            )
        except MandorError as error:
            if not error.retryable:
                # The operator will correct the App or its key while this goes on.
                self._identities.forget()
            raise
        new = _Cursor(
            issue_events=(last.issue_events[1] if last else event_id, event_id),
            pulls=(last.pulls[1] if last else updated_at, updated_at),
        )
        events = sorted((*labels, *reviews), key=lambda event: event.occurred_at)
        return Polled(events=tuple(events), cursor=new.model_dump_json())

    async def _new_issue_events(
        self, repository: str, after: int | None
    ) -> tuple[int, list[IncomingEvent]]:
        """Return the labels that were added, and what was closed. This knows pull requests too."""
        api = await self._identities.sign_in("bot", _PERMISSIONS)
        newest, found = after or 0, dict[tuple[int, str], IncomingEvent]()
        async for entry in api.entries(repository, "/issues/events", _IssueEvents, per_page=_PAGE):
            newest = max(newest, entry.id)
            if after is None or entry.id <= after:
                break
            issue, label = entry.issue, entry.label
            if issue is None:
                continue
            full_name = "/".join(issue.repository_url.split("/")[-2:])
            origin = (entry.actor, full_name, f"event:{entry.id}", entry.created_at)
            # The newest comes first, and is enough: whoever sees that a label has no effect,
            # such as while mandor does not run, takes it away and adds it again.
            wish = (issue.number, label.name.casefold() if label else "")
            if wish in found:
                continue
            if entry.event == "labeled" and label and not issue.pull_request:
                found[wish] = await self._labeled(issue, label, *origin)
            elif entry.event == "closed" and issue.state == "closed":
                kind = PULL_REQUEST_CLOSED if issue.pull_request else CLOSED
                found[wish] = _closed(kind, issue, *origin)
        return newest, list(found.values())

    async def _new_reviews(
        self, repository: str, after: datetime | None
    ) -> tuple[datetime, list[IncomingEvent]]:
        api = await self._identities.sign_in("bot", _PERMISSIONS)
        newest, found = after or datetime.fromtimestamp(0, UTC), list[IncomingEvent]()
        newest_first = {"sort": "updated", "direction": "desc", "per_page": _PAGE}
        async for pull in api.entries(repository, "/pulls", _Pulls, state="open", **newest_first):
            newest = max(newest, pull.updated_at)
            # Whoever sends a review also updates the pull request.
            if after is None or pull.updated_at <= after:
                break
            waiting: list[ListedReview] = []
            path = f"/pulls/{pull.number}/reviews"
            async for review in api.entries(repository, path, Reviews):
                if review.state == "APPROVED":
                    # What they asked for before has been settled.
                    waiting = [found for found in waiting if found.author != review.author]
                elif review.state == "CHANGES_REQUESTED" and (review.submitted_at or after) > after:
                    waiting.append(review)
            found += [await self._changes_requested(pull, review) for review in waiting]
        return newest, found

    async def _changes_requested(self, pull: _Pull, review: ListedReview) -> IncomingEvent:
        repository, labels = pull.base.repo.full_name, tuple(label.name for label in pull.labels)
        is_from_fork = pull.head.repo is None or pull.head.repo.full_name != repository
        comments: tuple[ReviewComment, ...] = ()
        if review.is_by_insider and not is_from_fork:
            # Nothing comes of the others.
            api = await self._identities.sign_in("bot", _PERMISSIONS)
            comments = await comments_of(api, repository, pull.number, review)
        return IncomingEvent(
            event_type=CHANGES_REQUESTED,
            delivery_id=f"review:{review.id}",
            repository_ref=repository,
            external_ref=f"{repository}#{pull.number}",
            actor_ref=review.author,
            actor_is_trusted=review.is_by_insider,
            author_ref=f"github:{name_of(pull.user)}",
            author_is_trusted=await self._is_trusted(pull),
            occurred_at=review.submitted_at or pull.updated_at,
            payload=pull.content,
            before=labels,
            after=labels,
            details={
                "review": {
                    "author": review.author,
                    "body": lines_of(review.body),
                    "comments": "\n\n".join(str(comment) for comment in comments),
                }
            },
            branch=pull.head.ref,
            is_from_fork=is_from_fork,
        )

    async def _labeled(
        self,
        issue: _Issue,
        label: _Label,
        by: User | None,
        repository: str,
        delivery_id: str,
        occurred_at: datetime,
    ) -> IncomingEvent:
        labels = tuple(found.name for found in issue.labels)
        # Adding a label takes the right to triage, except for one that comes with an issue form:
        # GitHub adds that for whoever opens the issue.
        is_author = issue.user is not None and by is not None and issue.user.login == by.login
        return IncomingEvent(
            event_type=LABELED,
            delivery_id=delivery_id,
            repository_ref=repository,
            external_ref=f"{repository}#{issue.number}",
            actor_ref=f"github:{name_of(by)}",
            actor_is_trusted=not is_author or issue.author_association in INSIDERS,
            author_ref=f"github:{name_of(issue.user)}",
            author_is_trusted=await self._is_trusted(issue),
            occurred_at=occurred_at,
            payload=issue.content,
            # Without the label when somebody has taken it away since.
            before=tuple(name for name in labels if name != label.name),
            after=labels,
        )

    async def _is_trusted(self, item: _Issue) -> bool:
        """Tell whether the author of an issue or a pull request may tell an agent what to do."""
        if item.user is None or item.author_association in INSIDERS:
            return item.user is not None
        if item.user.type != "Bot":
            return False
        # GitHub never counts the bot of mandor as an insider, but what it opens comes from work
        # that somebody has allowed already.
        try:
            api = await self._identities.sign_in("bot", _PERMISSIONS)
            return item.user.login == await api.login()
        except MandorError:
            if self.polls:
                raise
            # A webhook does not come again, so rather ask the operator.
            return False


def _closed(
    kind: str,
    item: _Issue,
    by: User | None,
    repository: str,
    delivery_id: str,
    occurred_at: datetime,
) -> IncomingEvent:
    labels = tuple(label.name for label in item.labels)
    author = f"github:{name_of(item.user)}"
    return IncomingEvent(
        event_type=kind,
        delivery_id=delivery_id,
        repository_ref=repository,
        external_ref=f"{repository}#{item.number}",
        actor_ref=f"github:{name_of(by)}",
        # Authors can close what they opened. That starts nothing, so it does not matter who did.
        actor_is_trusted=True,
        author_ref=author,
        author_is_trusted=True,
        occurred_at=occurred_at,
        payload=item.content,
        before=labels,
        after=labels,
        closes=True,
    )
