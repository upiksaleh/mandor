"""Webhooks of GitHub. The only event with a use so far is a label that was added to an issue."""

import hashlib
import hmac
from collections.abc import Mapping

from pydantic import AwareDatetime, BaseModel, ValidationError

from mandor.sdk import (
    CheckResult,
    CheckStatus,
    ErrorCode,
    IncomingEvent,
    MandorError,
    PluginContext,
    WorkItemContent,
)

SECRET = "MANDOR_GITHUB_WEBHOOK_SECRET"
_LABELED = "github.issues.labeled"
INSIDERS = ("OWNER", "MEMBER", "COLLABORATOR")
"""What GitHub calls people with a say in a repository."""


class _Event(BaseModel):
    action: str | None = None


class _User(BaseModel):
    login: str


class _Label(BaseModel):
    name: str


class _Issue(BaseModel):
    number: int
    title: str
    body: str | None
    html_url: str
    user: _User | None
    author_association: str
    labels: list[_Label]
    updated_at: AwareDatetime


class _Repository(BaseModel):
    full_name: str


class _Labeled(BaseModel):
    issue: _Issue
    label: _Label | None = None
    repository: _Repository
    sender: _User


class GitHubWebhooks:
    event_types = (_LABELED,)

    def __init__(self, context: PluginContext) -> None:
        self._secret = context.environment.get(SECRET, "").encode()

    def check(self) -> CheckResult:
        name = "github webhooks"
        if self._secret:
            return CheckResult(name, CheckStatus.OK, f"{SECRET} is set")
        return CheckResult(
            name, CheckStatus.FAIL, f"{SECRET} is not set; it must hold the secret of the webhook"
        )

    def receive(self, headers: Mapping[str, str], body: bytes) -> IncomingEvent | None:
        self._require_genuine(headers.get("x-hub-signature-256", ""), body)
        if headers.get("x-github-event") != "issues" or _parse(_Event, body).action != "labeled":
            return None
        found = _parse(_Labeled, body)
        issue, label = found.issue, found.label
        if label is None:
            return None
        labels = tuple(label.name for label in issue.labels)
        # Adding a label takes the right to triage, except for one that comes with an issue form:
        # GitHub adds that for whoever opens the issue.
        is_author = issue.user is not None and issue.user.login == found.sender.login
        return IncomingEvent(
            event_type=_LABELED,
            delivery_id=_delivery(headers),
            repository_ref=found.repository.full_name,
            external_ref=f"{found.repository.full_name}#{issue.number}",
            actor_ref=f"github:{found.sender.login}",
            actor_is_trusted=not is_author or issue.author_association in INSIDERS,
            occurred_at=issue.updated_at,
            payload=WorkItemContent(
                title=issue.title,
                body=(issue.body or "").replace("\r\n", "\n"),
                url=issue.html_url,
            ),
            before=tuple(name for name in labels if name != label.name),
            after=labels,
        )

    def _require_genuine(self, signature: str, body: bytes) -> None:
        expected = f"sha256={hmac.new(self._secret, body, hashlib.sha256).hexdigest()}"
        # Compared as bytes, because a header may hold characters that strings refuse here.
        is_genuine = hmac.compare_digest(signature.encode(), expected.encode())
        # Without a secret anybody could sign.
        if not (is_genuine and self._secret):
            raise MandorError(
                ErrorCode.AUTHENTICATION_REQUIRED,
                "X-Hub-Signature-256 does not match the body and the secret of the webhook",
            )


def _delivery(headers: Mapping[str, str]) -> str:
    delivery = headers.get("x-github-delivery")
    if not delivery:
        raise _invalid("the header X-GitHub-Delivery is missing")
    return delivery


def _parse[Payload: BaseModel](model: type[Payload], body: bytes) -> Payload:
    try:
        return model.model_validate_json(body)
    except ValidationError as error:
        [problem, *_] = error.errors(include_url=False, include_context=False, include_input=False)
        if problem["type"] == "json_invalid":
            raise _invalid(
                "the body is not JSON; set the content type of the webhook to application/json"
            ) from None
        where = ".".join(str(part) for part in problem["loc"])
        raise _invalid(f"{where or 'the body'}: {problem['msg']}") from None


def _invalid(reason: str) -> MandorError:
    return MandorError(ErrorCode.EVENT_INVALID, f"cannot read the webhook: {reason}")
