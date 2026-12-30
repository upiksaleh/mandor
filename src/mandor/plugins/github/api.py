"""The one place that talks to the API of GitHub, always as the same App or user.

Importing it takes a quarter of a second, so only do that when there is something to ask.
"""

import re
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from typing import Any

import httpx2
from githubkit import AppAuthStrategy, GitHub, TokenAuthStrategy
from githubkit.cache import MemCacheStrategy
from githubkit.exception import GitHubException, RateLimitExceeded, RequestFailed
from githubkit.retry import RetryOption
from pydantic import BaseModel, ValidationError

from mandor.plugins.github.settings import SETTINGS
from mandor.sdk import ErrorCode, MandorError, Secret

BASE_URL = "https://api.github.com/"
_TIMEOUT_SECONDS = 15
_PERMISSION = 'the repository permission "Issues", read and write'
_REPOSITORY = re.compile(r"(?!\.{1,2}/)[\w.-]+/(?!\.{1,2}$)[\w.-]+", re.ASCII)


class _App(BaseModel):
    slug: str


class _User(BaseModel):
    login: str


class _Installation(BaseModel):
    id: int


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
    def __init__(self, credential: Secret, client_id: str | None, version: str) -> None:
        self._headers = {"X-GitHub-Api-Version": version}
        self._app = None
        if client_id is not None:
            self._app = AppAuthStrategy(None, credential.reveal(), client_id=client_id)
        elif not re.fullmatch(r"[!-~]+", credential.reveal()):
            # Sent as a header, it would come back in the text of an error.
            raise _no_actor(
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

    async def actor(self) -> str:
        """Name who GitHub shows as the author of a change."""
        if self._app:
            app = await self._send(self._client, "GET", "/app", _App)
            if app:
                return f"github:{app.slug}[bot]"
        else:
            user = await self._send(self._client, "GET", "/user", _User)
            if user:
                return f"github:{user.login}"
        raise _no_actor("GitHub does not know who the credential belongs to")

    async def request[Answer: BaseModel](
        self,
        repository: str,
        method: str,
        path: str,
        answer: type[Answer],
        body: Mapping[str, object] | None = None,
    ) -> Answer | None:
        """Ask about one repository, such as `owner/app`. Returns `None` when it is not there."""
        client = self._clients.get(repository)
        if client is None:
            client = self._clients[repository] = await self._sign_in(repository)
        return await self._send(client, method, f"/repos/{repository}{path}", answer, body)

    async def _sign_in(self, repository: str) -> GitHub[Any]:
        """Return a client for one repository. An App gets a token that is good for nothing else."""
        if not _REPOSITORY.fullmatch(repository):
            raise _no_actor(f"{repository} is not a repository on GitHub, such as owner/app")
        if self._app is None:
            # GitHub hides a repository from a token as if only the label was missing in it.
            if await self._send(self._client, "GET", f"/repos/{repository}", _Repository):
                return self._client
            raise _no_actor(f"the token cannot see {repository}, or there is no such repository")
        path = f"/repos/{repository}/installation"
        installation = await self._send(self._client, "GET", path, _Installation)
        if installation is None:
            raise _no_actor(
                f"the GitHub App is not installed on {repository}, or there is no such "
                'repository; choose "Install App" in the settings of the App'
            )
        return self._client.with_auth(
            self._app.as_installation(
                installation.id,
                repositories=[repository.split("/")[1]],
                permissions={"issues": "write"},
            )
        )

    async def _send[Answer: BaseModel](
        self,
        client: Any,  # GitHubKit leaves parts of its types open.
        method: str,
        path: str,
        answer: type[Answer],
        body: Mapping[str, object] | None = None,
    ) -> Answer | None:
        if self._limited_until:
            # GitHub may ban whoever goes on asking.
            raise _limited(self._limited_until)
        try:
            response = await client.arequest(method, path, json=body, headers=self._headers)
            return answer.model_validate_json(response.content)
        except GitHubException as error:
            if isinstance(error, RequestFailed) and error.response.status_code == 404:
                return None
            raise self._failure(error) from error
        except ValidationError as error:
            raise _unavailable("GitHub gave an answer that mandor cannot read") from error

    def _failure(self, error: GitHubException) -> MandorError:
        # Asking for a token of the App can fail as well, inside of the request that needs it.
        inner: object = getattr(error, "exc", None)
        cause = inner if isinstance(inner, RequestFailed) else error
        if isinstance(cause, RateLimitExceeded):
            self._limited_until = datetime.now(UTC) + cause.retry_after
            return _limited(self._limited_until)
        if isinstance(cause, RequestFailed):
            return _refused(cause, signing_in=cause is not error)
        if isinstance(inner, httpx2.RequestError):
            reason = f"{type(inner).__name__} {inner}".rstrip()
            return _unavailable(f"cannot reach GitHub: {reason}", retryable=True)
        return _no_actor(
            f"the credential is not the private key of a GitHub App ({type(inner).__name__}); "
            f"check credential_ref under {SETTINGS}"
        )


def _retry(error: GitHubException, attempt: int) -> RetryOption:
    """Ask once more after a failure of GitHub itself.

    What GitHubKit does by itself also waits until a rate limit ends, for up to an hour, and
    prints a traceback for every attempt.
    """
    is_theirs = isinstance(error, RequestFailed) and error.response.status_code >= 500
    return RetryOption(is_theirs and attempt == 0, timedelta(seconds=1))


def _refused(error: RequestFailed, *, signing_in: bool) -> MandorError:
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
        return _no_actor(
            f"GitHub does not accept the credential: {reason}; check credential_ref and client_id "
            f"under {SETTINGS}"
        )
    if signing_in or status == 403:
        return _no_actor(f"GitHub does not allow it: {reason}; mandor needs {_PERMISSION}")
    if status == 422:
        exists = any(isinstance(e, _Problem) and e.code == "already_exists" for e in refusal.errors)
        code = ErrorCode.RESOURCE_DRIFT_DETECTED if exists else ErrorCode.RESOURCE_SPEC_INVALID
        return MandorError(code, f"GitHub refuses it: {reason}")
    return _unavailable(f"GitHub gave an unexpected answer: {reason}")


def _no_actor(message: str) -> MandorError:
    return MandorError(ErrorCode.ACTOR_NOT_AVAILABLE, message)


def _limited(until: datetime) -> MandorError:
    return _unavailable(
        f"GitHub accepts no more requests until {until.isoformat(timespec='seconds')}; "
        "try again then",
        retryable=True,
    )


def _unavailable(message: str, *, retryable: bool = False) -> MandorError:
    return MandorError(ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, message, retryable=retryable)
