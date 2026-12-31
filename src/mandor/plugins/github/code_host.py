"""Issues, comments, and pull requests on GitHub, as whoever the settings or a command choose."""

from collections.abc import Callable
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING

from pydantic import BaseModel, RootModel

from mandor.plugins.github.identities import Identities
from mandor.plugins.github.reviews import Reviews, comments_of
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
    NewItem,
    NewPullRequest,
    PluginContext,
    Review,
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
_FOR_PUSHES = {"contents": "write"}


class _Item(BaseModel):
    """What an issue, a comment, and a pull request have in common."""

    number: int | None = None
    html_url: str
    body: str | None = None


class _Items(RootModel[list[_Item]]):
    pass


class GitHubCodeHost:
    def __init__(self, context: PluginContext) -> None:
        settings = read_settings(context.settings) if context.settings else None
        self._identities = Identities(context, settings)
        self._act_as = settings.act_as if settings else ActAs()
        self._has_settings = settings is not None

    async def check(self) -> tuple[CheckResult, ...]:
        """Report everybody but the bot, which looks after the labels as well."""
        if not self._has_settings:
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
        path, fields = _request_for(item, request.marker)
        made = await (await self._sign_in(request)).request(repository, "POST", path, _Item, fields)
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
            author=await api.author(repository_ref) if identity == "bot" else None,
        )

    async def _sign_in(self, request: CreateRequest) -> "GitHubApi":
        permissions = {
            NewIssue: _FOR_ISSUES,
            NewComment: _FOR_COMMENTS,
            NewPullRequest: _FOR_PULL_REQUESTS,
        }
        return await self._identities.sign_in(
            self._identity(request), permissions[type(request.item)]
        )

    def _identity(self, request: CreateRequest) -> str:
        chosen = {
            NewIssue: self._act_as.issue,
            NewComment: self._act_as.comment,
            NewPullRequest: self._act_as.pull_request,
        }
        return request.identity or chosen[type(request.item)] or self._act_as.default


def _request_for(item: NewItem, marker: str) -> tuple[str, dict[str, object]]:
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
