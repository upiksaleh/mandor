"""Issues, comments, and pull requests on GitHub, as whoever the settings or a command choose."""

import re
from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import AwareDatetime, BaseModel, RootModel

from mandor.plugins.github.identities import Identities
from mandor.plugins.github.merging import Merged, Numbers, branch_sha, facts
from mandor.plugins.github.reviews import Reviews, User, comments_of
from mandor.plugins.github.settings import ActAs, no_actor, read_settings
from mandor.sdk import (
    CheckResult,
    CheckStatus,
    Created,
    CreateRequest,
    ErrorCode,
    GitAccess,
    MandorError,
    NewComment,
    NewIssue,
    NewPullRequest,
    NewReview,
    PluginContext,
    PullFacts,
    Review,
    ReviewRequest,
    ReviewSubmission,
    RiskLabel,
)

if TYPE_CHECKING:
    from mandor.plugins.github.api import GitHubApi

_CLOCKS_DIFFER = timedelta(hours=1)
"""By how much the clock of this computer may be ahead of that of GitHub."""
_LONGEST_TEXT = 65_536
_CUT = "\n\n(cut here, there is more)"
_FOR_ISSUES = {"issues": "write"}
# GitHub asks for the one that belongs to what somebody comments on, and a number does not tell.
_FOR_COMMENTS = {"issues": "write", "pull_requests": "write"}
# Without the second one, GitHub answers that it cannot read the branches.
_FOR_PULL_REQUESTS = {"pull_requests": "write", "contents": "read"}
_FOR_REVIEWS = {"pull_requests": "read"}
_FOR_REVIEW_ACTIONS = {"pull_requests": "write"}
_FOR_PUSHES = {"contents": "write"}


class _Parent(BaseModel):
    id: int


class _Label(BaseModel):
    name: str


class _Labels(RootModel[list[_Label]]):
    pass


class _Item(BaseModel):
    """What an issue, a comment, and a pull request have in common."""

    number: int | None = None
    html_url: str
    body: str | None = None


class _Items(RootModel[list[_Item]]):
    pass


class _ReviewItem(BaseModel):
    user: User | None
    html_url: str
    body: str | None = None


class _ReviewItems(RootModel[list[_ReviewItem]]):
    pass


class _CommentItem(_ReviewItem):
    id: int
    updated_at: AwareDatetime


class _CommentItems(RootModel[list[_CommentItem]]):
    pass


class _PullInfo(BaseModel):
    number: int
    html_url: str = ""
    user: User | None = None
    requested_reviewers: list[User] = []


class _File(BaseModel):
    filename: str
    patch: str | None = None


class _Files(RootModel[list[_File]]):
    pass


class _Response(BaseModel):
    html_url: str | None = None


class GitHubCodeHost:
    def __init__(self, context: PluginContext) -> None:
        settings = read_settings(context.settings) if context.settings else None
        self._settings = settings
        self._identities = Identities(context, settings)
        self._act_as = settings.act_as if settings else ActAs()

    async def open_pulls(self, repository: str, base: str) -> tuple[int, ...]:
        api = await self._identities.sign_in("bot", _FOR_REVIEWS)
        return tuple(
            [
                pr.number
                async for pr in api.entries(
                    repository,
                    "/pulls",
                    Numbers,
                    state="open",
                    base=base,
                    sort="created",
                    direction="asc",
                )
            ]
        )

    async def pull_facts(
        self, repository: str, number: int, *, files: bool, labels: bool
    ) -> PullFacts:
        api = await self._identities.sign_in(
            "bot", {"pull_requests": "read", "contents": "read", "checks": "read", "issues": "read"}
        )
        bots = (
            tuple(
                [
                    (name, await (await self._identities.sign_in(name)).login())
                    for name in self._settings.bots
                ]
            )
            if self._settings
            else ()
        )
        return await facts(api, repository, number, files=files, labels=labels, bots=bots)

    async def update_branch(self, repository: str, number: int, head: str) -> None:
        api = await self._identities.sign_in("bot", {"contents": "write", "pull_requests": "write"})
        response = await api.request(
            repository,
            "PUT",
            f"/pulls/{number}/update-branch",
            _Response,
            {"expected_head_sha": head},
        )
        if response is None:
            raise no_actor(f"cannot update {repository}#{number}")

    async def merge(self, repository: str, pull: PullFacts, method: str) -> bool:
        api = await self._identities.sign_in("bot", _FOR_PUSHES)
        if await branch_sha(api, repository, pull.target) != pull.base:
            return False
        number = pull.number
        body = {
            "sha": pull.head,
            "merge_method": method,
            "commit_title": pull.title,
            "commit_message": "",
        }
        result = await api.request(repository, "PUT", f"/pulls/{number}/merge", Merged, body)
        if result is None:
            raise no_actor(f"cannot merge {repository}#{number}")
        return result.merged

    async def check(self, repositories: tuple[str, ...] = ()) -> tuple[CheckResult, ...]:
        """Report everybody but the bot, which looks after the labels as well."""
        if not self._settings:
            return ()
        results: list[CheckResult] = []
        for identity in sorted(self._act_as.signed_in - {"bot"}):
            try:
                actor = await self._identities.actor(identity)
                message, status = f"mandor acts as {actor}", CheckStatus.OK
            except MandorError as error:
                message = error.message
                status = CheckStatus.WARN if error.retryable else CheckStatus.FAIL
            results.append(CheckResult(f"github {identity}", status, message))
        if self._settings.events == "poll":
            for repository in repositories:
                for permission in ("checks", "actions"):
                    name = f"github {permission} {repository}"
                    try:
                        api = await self._identities.sign_in("bot", {permission: "read"})
                        await api.require_access(repository)
                    except MandorError as error:
                        results.append(CheckResult(name, CheckStatus.WARN, error.message))
                    else:
                        results.append(CheckResult(name, CheckStatus.OK, "read access"))
        return tuple(results)

    async def log_in(self, show: Callable[[str, str], None]) -> str:
        await self._identities.user_login().start(show)
        return await self._identities.actor("user-bot")

    async def log_out(self) -> bool:
        return await self._identities.user_login().end()

    async def actor(self, request: CreateRequest) -> str:
        await (await self._sign_in(request)).require_access(request.repository_ref)
        return await self._identities.actor(self._identity(request))

    async def create(self, request: CreateRequest) -> Created:
        item, repository = request.item, request.repository_ref
        if isinstance(item, NewReview):
            return await self.submit_review(
                repository, item.number, item.review, request.identity, request.marker
            )
        if isinstance(item, ReviewRequest):
            return await self.request_review(
                repository, item.number, item.reviewers, request.identity
            )
        api = await self._sign_in(request)
        if isinstance(item, RiskLabel):
            applied = await _risk(api, request, item, apply=True)
            assert applied is not None
            return applied
        path, fields = _request_for(item, request.marker)
        if isinstance(item, NewIssue) and item.parent:
            parent = await api.request(repository, "GET", f"/issues/{item.parent}", _Parent)
            if not parent:
                raise MandorError(ErrorCode.RESOURCE_NOT_FOUND, "parent issue not found")
            fields["parent_issue_id"] = parent.id
        made = await api.request(repository, "POST", path, _Item, fields)
        if made is None and isinstance(item, NewComment):
            raise MandorError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"there is no issue or pull request {item.number} in {repository}",
            )
        if made is None:
            # The repository itself was found. This is how GitHub hides what somebody may not do.
            raise no_actor(f"GitHub does not let {self._identity(request)} do this in {repository}")
        return _created(request, made)

    async def find(self, request: CreateRequest, since: datetime) -> Created | None:
        item, repository = request.item, request.repository_ref
        api = await self._sign_in(request)
        if isinstance(item, RiskLabel):
            return await _risk(api, request, item, apply=False)
        if isinstance(item, ReviewRequest):
            pull = await api.request(repository, "GET", f"/pulls/{item.number}", _PullInfo)
            if pull and set(item.reviewers) <= {user.login for user in pull.requested_reviewers}:
                return Created(
                    number=item.number, url=pull.html_url, ref=f"{repository}#{item.number}"
                )
            return None
        if isinstance(item, NewReview):
            login = await api.login()
            path = f"/pulls/{item.number}/reviews"
            async for made in api.entries(repository, path, _ReviewItems):
                if (
                    made.user
                    and made.user.login == login
                    and (made.body or "").endswith(_hidden(request.marker))
                ):
                    return Created(
                        number=item.number, url=made.html_url, ref=f"{repository}#{item.number}"
                    )
            return None
        if isinstance(item, NewPullRequest):
            head = f"{repository.split('/')[0]}:{item.head}"
            async for found in api.entries(repository, "/pulls", _Items, state="open", head=head):
                return _created(request, found)
            return None
        path, filters = "/issues", {"state": "all"}
        if isinstance(item, NewComment):
            path, filters = f"/issues/{item.number}/comments", {}
        start = (since - _CLOCKS_DIFFER).astimezone(UTC)
        filters["since"] = start.strftime("%Y-%m-%dT%H:%M:%SZ")
        async for found in api.entries(repository, path, _Items, **filters):
            if _hidden(request.marker) in (found.body or ""):
                return _created(request, found)
        return None

    async def requested_changes(
        self, repository_ref: str, number: int, identity: str | None
    ) -> Review | None:
        identity = identity or self._act_as.pull_request or self._act_as.default
        api = await self._identities.sign_in(identity, _FOR_REVIEWS)
        newest = None
        async for review in api.entries(repository_ref, f"/pulls/{number}/reviews", Reviews):
            if review.state == "CHANGES_REQUESTED" and review.is_by_insider:
                newest = review
        if newest is None:
            return None
        comments = await comments_of(api, repository_ref, number, newest)
        return Review(author=newest.author, body=newest.body or "", comments=comments)

    async def request_review(
        self, repository_ref: str, number: int, reviewers: tuple[str, ...], identity: str | None
    ) -> Created:
        if not reviewers:
            raise MandorError(ErrorCode.RESOURCE_SPEC_INVALID, "at least one reviewer is required")
        api = await self._identities.sign_in(
            identity or self._act_as.pull_request or self._act_as.default, _FOR_REVIEW_ACTIONS
        )
        found = await api.request(
            repository_ref,
            "POST",
            f"/pulls/{number}/requested_reviewers",
            _Response,
            {"reviewers": list(dict.fromkeys(reviewers))},
        )
        if found is None:
            raise MandorError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"there is no pull request {number} in {repository_ref}",
            )

        return Created(
            number=number,
            url=found.html_url or f"https://github.com/{repository_ref}/pull/{number}",
            ref=f"{repository_ref}#{number}",
        )

    async def status_comment(
        self,
        repository_ref: str,
        number: int,
        marker: str,
        body: str,
        identity: str | None,
    ) -> Created:
        chosen = identity or self._act_as.comment or self._act_as.default
        api = await self._identities.sign_in(chosen, _FOR_COMMENTS)
        hidden = _status_marker(marker)
        text = _text(body, hidden)
        login = await api.login()
        existing = None
        async for comment in api.entries(
            repository_ref, f"/issues/{number}/comments", _CommentItems
        ):
            if (
                comment.user
                and comment.user.login == login
                and (comment.body or "").endswith(hidden)
            ):
                existing = comment
                break
        if existing:
            found = await api.request(
                repository_ref,
                "PATCH",
                f"/issues/comments/{existing.id}",
                _CommentItem,
                {"body": text},
            )
        else:
            found = await api.request(
                repository_ref,
                "POST",
                f"/issues/{number}/comments",
                _CommentItem,
                {"body": text},
            )
        if found is None:
            raise MandorError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"there is no issue or pull request {number} in {repository_ref}",
            )
        return Created(
            number=number,
            url=found.html_url,
            ref=f"{repository_ref}#{number}",
            updated_at=found.updated_at,
        )

    async def submit_review(
        self,
        repository_ref: str,
        number: int,
        review: ReviewSubmission,
        identity: str | None,
        marker: str = "",
    ) -> Created:
        chosen = identity or self._act_as.pull_request or self._act_as.default
        api = await self._identities.sign_in(chosen, _FOR_REVIEW_ACTIONS)
        pull = await api.request(repository_ref, "GET", f"/pulls/{number}", _PullInfo)
        if pull is None:
            raise MandorError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"there is no pull request {number} in {repository_ref}",
            )
        valid = await _valid_review_lines(api, repository_ref, number)
        inline: list[dict[str, object]] = []
        rest: list[str] = []
        for comment in review.comments:
            if comment.line is not None and (comment.path, comment.line) in valid:
                inline.append(
                    {
                        "path": comment.path,
                        "line": comment.line,
                        "side": "RIGHT",
                        "body": comment.body,
                    }
                )
            else:
                rest.append(str(comment))
        body = review.body.strip()
        if rest:
            body = "\n\n".join(
                part
                for part in (body, "Findings outside the current diff:\n" + "\n".join(rest))
                if part
            )
        body = _text(body or "No findings.", _hidden(marker) if marker else "")
        event = {"approve": "APPROVE", "request_changes": "REQUEST_CHANGES"}.get(review.verdict)
        if event is None:
            raise MandorError(
                ErrorCode.RESOURCE_SPEC_INVALID,
                "review verdict must be approve or request_changes",
            )
        if pull.user and pull.user.login == await api.login():
            event = "COMMENT"
        fields: dict[str, object] = {"event": event, "body": body}
        if inline:
            fields["comments"] = inline
        made = await api.request(
            repository_ref,
            "POST",
            f"/pulls/{number}/reviews",
            _Response,
            fields,
        )
        if made is None:
            raise MandorError(ErrorCode.RESOURCE_NOT_FOUND, f"cannot review pull request {number}")
        return Created(
            number=number,
            url=made.html_url or f"{repository_ref}#{number}",
            ref=f"{repository_ref}#{number}",
        )

    async def git_access(self, repository_ref: str, identity: str | None) -> GitAccess | None:
        identity = identity or self._act_as.push
        if identity == "user":
            return None
        from mandor.plugins.github.api import WEB_URL

        api = await self._identities.sign_in(identity, _FOR_PUSHES)
        return GitAccess(
            actor=await self._identities.actor(identity),
            url=f"{WEB_URL}{repository_ref}.git",
            username="x-access-token",
            token=await api.token(repository_ref),
            # A commit the operator makes through the App is still theirs.
            author=await api.author(repository_ref) if identity != "user-bot" else None,
        )

    async def _sign_in(self, request: CreateRequest) -> "GitHubApi":
        permissions = {
            NewIssue: _FOR_ISSUES,
            RiskLabel: _FOR_ISSUES,
            NewComment: _FOR_COMMENTS,
            NewPullRequest: _FOR_PULL_REQUESTS,
            NewReview: _FOR_REVIEW_ACTIONS,
            ReviewRequest: _FOR_REVIEW_ACTIONS,
        }
        return await self._identities.sign_in(
            self._identity(request), permissions[type(request.item)]
        )

    def _identity(self, request: CreateRequest) -> str:
        chosen = {
            NewIssue: self._act_as.issue,
            RiskLabel: self._act_as.issue,
            NewComment: self._act_as.comment,
            NewPullRequest: self._act_as.pull_request,
            NewReview: self._act_as.pull_request,
            ReviewRequest: self._act_as.pull_request,
        }
        return request.identity or chosen[type(request.item)] or self._act_as.default


async def _risk(
    api: "GitHubApi", request: CreateRequest, item: RiskLabel, *, apply: bool
) -> Created | None:
    label = f"risk:{item.level}"
    repository = request.repository_ref
    path = f"/issues/{item.number}/labels"
    labels = await api.request(
        repository,
        "POST" if apply else "GET",
        path,
        _Labels,
        {"labels": [label]} if apply else None,
    )
    if labels and any(entry.name.casefold() == label for entry in labels.root):
        return Created(
            number=item.number,
            url=f"https://github.com/{repository}/pull/{item.number}",
            ref=f"{repository}#{item.number}",
        )
    if apply:
        raise MandorError(ErrorCode.RESOURCE_NOT_FOUND, f"could not apply {label}")
    return None


def _request_for(
    item: NewIssue | NewComment | NewPullRequest, marker: str
) -> tuple[str, dict[str, object]]:
    """Return where to send an item, and its fields."""
    if isinstance(item, NewIssue):
        body = _text(item.body, _hidden(marker))
        return "/issues", {"title": item.title, "body": body, "labels": list(item.labels)}
    if isinstance(item, NewComment):
        return f"/issues/{item.number}/comments", {"body": _text(item.body, _hidden(marker))}
    closes = f"Closes #{item.closes}\n\n" if item.closes else ""
    return "/pulls", {
        "title": item.title,
        "body": _text(closes + item.body),
        "head": item.head,
        "base": item.base,
        "draft": item.is_draft,
    }


def _hidden(marker: str) -> str:
    return f"\n\n<!-- mandor:{marker} -->"


def _status_marker(operation_id: str) -> str:
    return f"\n\n<!-- mandor:status:{operation_id} -->"


def _text(text: str, end: str = "") -> str:
    """Cut a text GitHub would refuse, because the work it tells about is already done."""
    room = _LONGEST_TEXT - len(end)
    if len(text) > room:
        text = text[: room - len(_CUT)] + _CUT
    return text + end


def _created(request: CreateRequest, found: _Item) -> Created:
    item = request.item
    number = item.number if isinstance(item, NewComment) else found.number
    if number is None:
        raise MandorError(
            ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, "GitHub gave an answer that mandor cannot read"
        )
    return Created(number=number, url=found.html_url, ref=f"{request.repository_ref}#{number}")


async def _valid_review_lines(
    api: "GitHubApi", repository: str, number: int
) -> set[tuple[str, int]]:
    valid: set[tuple[str, int]] = set()
    async for file in api.entries(repository, f"/pulls/{number}/files", _Files):
        if not file.patch:
            continue
        for match in re.finditer(r"^@@ -\d+(?:,\d+)? \+(\d+)(?:,(\d+))? @@", file.patch, re.M):
            start, count = int(match[1]), int(match[2] or "1")
            valid.update((file.filename, line) for line in range(start, start + count))
    return valid
