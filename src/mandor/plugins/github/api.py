"""The one place that talks to GitHub.

Importing it takes a quarter of a second, so only do that when there is something to ask.
"""

import asyncio
import re
from collections.abc import AsyncGenerator, Mapping
from datetime import UTC, datetime, timedelta
from itertools import count
from typing import Any, cast
from urllib.parse import quote

import httpx2
from githubkit import AppAuthStrategy, GitHub, TokenAuthStrategy
from githubkit.cache import MemCacheStrategy
from githubkit.exception import GitHubException, RateLimitExceeded, RequestFailed
from githubkit.retry import RetryOption
from pydantic import BaseModel, Field, RootModel, ValidationError

from mandor.plugins.github.settings import API_VERSION, SETTINGS, no_actor
from mandor.sdk import ErrorCode, MandorError, Secret

BASE_URL = "https://api.github.com/"
WEB_URL = "https://github.com/"
_VERSION_HEADER = "X-GitHub-Api-Version"
_TIMEOUT_SECONDS = 15
_PAUSES = (1, 2, 4)
"""Seconds before each new attempt when a connection broke."""
_PAGE = 100
_REPOSITORY = re.compile(r"(?!\.{1,2}/)[\w.-]+/(?!\.{1,2}$)[\w.-]+", re.ASCII)


class _App(BaseModel):
    slug: str


class _User(BaseModel):
    login: str
    id: int


class _Installation(BaseModel):
    id: int


class _Token(BaseModel):
    token: str = Field(repr=False)


class _Repository(BaseModel):
    full_name: str


class _Problem(BaseModel):
    field: str | None = None
    code: str | None = None
    message: str | None = None

    def __str__(self) -> str:
        return ": ".join(part for part in (self.field, self.message or self.code) if part)


class _Refusal(BaseModel):
    """What GitHub says about a request it did not carry out."""

    message: str
    errors: list[_Problem | str] = []

    def __str__(self) -> str:
        details = ", ".join(str(problem) for problem in self.errors)
        return f"{self.message} ({details})" if details else self.message


class GitHubApi:
    """Asks as one identity: an App when there is a `client_id`, and the owner of a token otherwise.

    What an App gets is good for one repository and for `permissions`, and for nothing else.
    `advice` says what to do when GitHub does not accept the credential.
    """

    def __init__(
        self,
        credential: Secret,
        client_id: str | None,
        permissions: Mapping[str, str],
        advice: str,
    ) -> None:
        self._credential = credential
        self._permissions = permissions
        self._advice = advice
        self._app = None
        if client_id is not None:
            self._app = AppAuthStrategy(None, credential.reveal(), client_id=client_id)
        elif not re.fullmatch(r"[!-~]+", credential.reveal()):
            # Sent as a header, it would come back in the text of an error.
            raise no_actor(
                f"the credential is not a token; for the private key of a GitHub App, also set "
                f"client_id under {SETTINGS}"
            )
        self._client: GitHub[Any] = GitHub(
            self._app or TokenAuthStrategy(credential.reveal()),
            base_url=BASE_URL,
            user_agent="mandor",
            timeout=_TIMEOUT_SECONDS,
            # A change is decided on what GitHub has now, so nothing may come from a cache.
            http_cache=False,
            # The default one is shared by the whole process.
            cache_strategy=MemCacheStrategy(),
            auto_retry=_retry,
        )
        self._clients: dict[str, GitHub[Any]] = {}
        self._limited_until: datetime | None = None
        self._login: str | None = None

    async def login(self) -> str:
        """Return the name GitHub shows as the author of what this identity does."""
        if self._login is None and self._app:
            app = await self._send(self._client, "GET", "/app", _App)
            self._login = f"{app.slug}[bot]" if app else None
        elif self._login is None:
            user = await self._send(self._client, "GET", "/user", _User)
            self._login = user.login if user else None
        if self._login is None:
            raise no_actor("GitHub does not know who the credential belongs to")
        return self._login

    async def author(self, repository: str) -> tuple[str, str]:
        """Return the name and email address that link a commit to this identity on GitHub."""
        login = await self.login()
        client = await self._signed_in(repository)
        user = await self._send(client, "GET", f"/users/{quote(login, safe='')}", _User)
        if user is None:
            raise no_actor(f"GitHub does not know the user {login}")
        return login, f"{user.id}+{login}@users.noreply.github.com"

    async def require_access(self, repository: str) -> None:
        """Make sure that this identity may use the repository, with all its permissions."""
        client = await self._signed_in(repository)
        # Even this harmless request makes an App ask for its token, which GitHub refuses when
        # the App lacks one of the permissions.
        if await self._send(client, "GET", f"/repos/{repository}", _Repository) is None:
            raise no_actor(f"GitHub does not let mandor see {repository}")

    async def token(self, repository: str) -> Secret:
        """Return a token for git, which cannot sign in as an App."""
        if self._app is None:
            return self._credential
        body = {"repositories": [repository.split("/")[1]], "permissions": self._permissions}
        path = f"/app/installations/{await self._installation(repository)}/access_tokens"
        answer = await self._send(self._client, "POST", path, _Token, body)
        if answer is None:
            raise no_actor(f"the GitHub App is no longer installed on {repository}")
        return Secret(answer.token)

    async def request[Answer: BaseModel](
        self,
        repository: str,
        method: str,
        path: str,
        answer: type[Answer],
        body: Mapping[str, object] | None = None,
        params: Mapping[str, str | int] | None = None,
    ) -> Answer | None:
        """Ask about one repository, such as `owner/app`. Returns `None` when it is not there."""
        client = await self._signed_in(repository)
        return await self._send(client, method, f"/repos/{repository}{path}", answer, body, params)

    async def job_log(self, repository: str, job: int) -> str:
        """GitHub redirects the request to a temporary plain text download."""
        client: Any = await self._signed_in(repository)  # GitHubKit leaves request types open.
        try:
            # Keep the client open until the entire redirected response has been read.
            async with client:
                response = await client.arequest(
                    "GET",
                    f"/repos/{repository}/actions/jobs/{job}/logs",
                    headers={_VERSION_HEADER: API_VERSION},
                    stream=True,
                )
                tail = ""
                async for part in response.aiter_text(chunk_size=20_000):
                    tail = (tail + part)[-20_000:]
                return tail
        except GitHubException as error:
            if isinstance(error, RequestFailed) and error.response.status_code == 404:
                return ""
            raise self._failure(error) from error

    async def entries[Entry](
        self,
        repository: str,
        path: str,
        page: type[RootModel[list[Entry]]],
        **params: str,
    ) -> AsyncGenerator[Entry]:
        """Go through a list, and only ask for as much of it as somebody reads."""
        size = int(params.setdefault("per_page", str(_PAGE)))
        for number in count(1):
            asked = {**params, "page": number}
            found = await self.request(repository, "GET", path, page, params=asked)
            if found is None:
                raise MandorError(
                    ErrorCode.RESOURCE_NOT_FOUND, f"there is no {path[1:]} in {repository}"
                )
            for entry in found.root:
                yield entry
            if len(found.root) < size:
                return

    async def _signed_in(self, repository: str) -> GitHub[Any]:
        client = self._clients.get(repository)
        if client is None:
            client = self._clients[repository] = await self._sign_in(repository)
        return client

    async def _sign_in(self, repository: str) -> GitHub[Any]:
        """Return a client for one repository. An App gets a token that is good for nothing else."""
        if self._app:
            return self._client.with_auth(
                self._app.as_installation(
                    await self._installation(repository),
                    repositories=[repository.split("/")[1]],
                    # GitHubKit names every permission there is, and GitHub checks them anyway.
                    permissions=cast(Any, self._permissions),
                )
            )
        _require_repository(repository)
        # GitHub hides a repository from a token as if only the thing in it was missing.
        if await self._send(self._client, "GET", f"/repos/{repository}", _Repository):
            return self._client
        raise no_actor(f"the token cannot see {repository}, or there is no such repository")

    async def _installation(self, repository: str) -> int:
        _require_repository(repository)
        path = f"/repos/{repository}/installation"
        installation = await self._send(self._client, "GET", path, _Installation)
        if installation is None:
            raise no_actor(
                f"the GitHub App is not installed on {repository}, or there is no such "
                'repository; choose "Install App" in the settings of the App'
            )
        return installation.id

    async def _send[Answer: BaseModel](
        self,
        client: Any,  # GitHubKit leaves parts of its types open.
        method: str,
        path: str,
        answer: type[Answer],
        body: Mapping[str, object] | None = None,
        params: Mapping[str, str | int] | None = None,
    ) -> Answer | None:
        if self._limited_until and datetime.now(UTC) < self._limited_until:
            # GitHub may ban whoever goes on asking.
            raise _limited(self._limited_until)
        try:
            response = await client.arequest(
                method, path, json=body, params=params, headers={_VERSION_HEADER: API_VERSION}
            )
            return answer.model_validate_json(response.content)
        except GitHubException as error:
            if isinstance(error, RequestFailed) and error.response.status_code == 404:
                return None
            raise self._failure(error) from error
        except ValidationError:
            raise _unreadable() from None

    def _failure(self, error: GitHubException) -> MandorError:
        # Asking for a token of the App can fail as well, inside of the request that needs it.
        inner: object = getattr(error, "exc", None)
        cause = inner if isinstance(inner, RequestFailed) else error
        if isinstance(cause, RateLimitExceeded):
            self._limited_until = datetime.now(UTC) + cause.retry_after
            return _limited(self._limited_until)
        if isinstance(cause, RequestFailed):
            return self._refused(cause)
        if isinstance(inner, httpx2.RequestError):
            return _unreachable(inner)
        return no_actor(
            f"the credential is not the private key of a GitHub App ({type(inner).__name__}); "
            f"check credential_ref under {SETTINGS}"
        )

    def _refused(self, error: RequestFailed) -> MandorError:
        status = error.response.status_code
        try:
            refusal = _Refusal.model_validate_json(error.response.content)
        except ValidationError:
            # A proxy on the way answers with a page.
            refusal = _Refusal(message=error.response.reason_phrase)
        reason = f"{status} {refusal}"
        if status >= 500:
            return _unavailable(f"GitHub does not work right now: {reason}", retryable=True)
        if status == 401:
            return no_actor(f"GitHub does not accept the credential: {reason}; {self._advice}")
        if status == 403 or _asks_for_token(error.request):
            needed = _names(self._permissions)
            return no_actor(f"GitHub does not allow it: {reason}; mandor needs {needed}")
        if status == 422:
            exists = any(
                isinstance(e, _Problem) and e.code == "already_exists" for e in refusal.errors
            )
            code = ErrorCode.RESOURCE_DRIFT_DETECTED if exists else ErrorCode.RESOURCE_SPEC_INVALID
            return MandorError(code, f"GitHub refuses it: {reason}")
        return _unavailable(f"GitHub gave an unexpected answer: {reason}")


async def ask_to_sign_in[Answer: BaseModel](
    path: str, body: Mapping[str, str], answer: type[Answer]
) -> Answer:
    """Ask the pages that give people their tokens. They tell a refusal in the field `error`."""
    headers = {"Accept": "application/json", "User-Agent": "mandor"}
    attempt = 0
    async with httpx2.AsyncClient(timeout=_TIMEOUT_SECONDS, headers=headers) as client:
        while True:
            try:
                response = await client.post(f"{WEB_URL}login/{path}", json=body)
                return answer.model_validate_json(response.content)
            except httpx2.RequestError as error:
                if attempt == len(_PAUSES):
                    raise _unreachable(error) from error
            except ValidationError:
                raise _unreadable() from None
            await asyncio.sleep(_PAUSES[attempt])
            attempt += 1


def _retry(error: GitHubException, attempt: int) -> RetryOption:
    """Ask again after a broken connection, and once more after a failure of GitHub itself.

    What makes something is not repeated here: it could be there already, so somebody has to look
    first. What GitHubKit does by itself also waits until a rate limit ends, for up to an hour,
    and prints a traceback for every attempt.
    """
    cause: Any = getattr(error, "exc", None)
    limit = 0
    if isinstance(cause, httpx2.RequestError):
        limit = len(_PAUSES)
    elif isinstance(cause, httpx2.HTTPStatusError | RequestFailed):
        limit = int(cause.response.status_code >= 500)
    if attempt >= limit or (
        cause.request.method in ("POST", "PUT") and not _asks_for_token(cause.request)
    ):
        return RetryOption(False)
    return RetryOption(True, timedelta(seconds=_PAUSES[attempt]))


def _asks_for_token(request: httpx2.Request) -> bool:
    """Tell a request that only signs in, sometimes on the way to another one."""
    return request.url.path.endswith("/access_tokens")


def _require_repository(repository: str) -> None:
    if not _REPOSITORY.fullmatch(repository):
        raise no_actor(f"{repository} is not a repository on GitHub, such as owner/app")


def _names(permissions: Mapping[str, str]) -> str:
    """Name permissions the way the settings of an App do."""
    levels = {"read": "read-only", "write": "read and write"}
    named = [
        f'"{name.replace("_", " ").capitalize()}", {levels[level]}'
        for name, level in permissions.items()
    ]
    return f"the repository permission {', and '.join(named)}"


def _limited(until: datetime) -> MandorError:
    moment = until.isoformat(timespec="seconds")
    return MandorError(
        ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE,
        f"GitHub accepts no more requests until {moment}; try again then",
        details={"retry_at": moment},
        retryable=True,
    )


def _unreachable(error: httpx2.RequestError) -> MandorError:
    reason = f"{type(error).__name__} {error}".rstrip()
    return _unavailable(f"cannot reach GitHub: {reason}", retryable=True)


def _unreadable() -> MandorError:
    # Without the cause, whose text would quote the answer.
    return _unavailable("GitHub gave an answer that mandor cannot read")


def _unavailable(message: str, *, retryable: bool = False) -> MandorError:
    return MandorError(ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, message, retryable=retryable)
