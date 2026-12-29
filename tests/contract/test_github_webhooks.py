"""What GitHub sends, and what mandor makes of it."""

import hashlib
import hmac
import json
from collections.abc import Mapping
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest

from mandor.plugins.github.webhooks import SECRET, GitHubWebhooks
from mandor.sdk import CheckStatus, ErrorCode, IncomingEvent, MandorError, PluginContext

PAYLOAD = (Path(__file__).parents[1] / "fixtures" / "github" / "issues-labeled.json").read_bytes()
KEY = "It's a Secret to Everybody"


def _webhooks(secret: str | None = KEY) -> GitHubWebhooks:
    environment = {} if secret is None else {SECRET: secret}
    return GitHubWebhooks(
        PluginContext(data_path=Path(), project_path=Path(), environment=environment)
    )


def _headers(body: bytes, event: str = "issues", secret: str = KEY) -> dict[str, str]:
    return {
        "x-github-event": event,
        "x-github-delivery": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
        "x-hub-signature-256": f"sha256={_hmac(secret, body, 'sha256')}",
        "x-hub-signature": f"sha1={_hmac(secret, body, 'sha1')}",
    }


def _hmac(secret: str, body: bytes, algorithm: str) -> str:
    return hmac.new(secret.encode(), body, getattr(hashlib, algorithm)).hexdigest()


def _receive(body: bytes, event: str = "issues") -> IncomingEvent | None:
    return _webhooks().receive(_headers(body, event), body)


def _changed(**changes: Any) -> bytes:
    """Return the payload with some values replaced, `issue__body` meaning the one in `issue`."""
    payload = json.loads(PAYLOAD)
    for path, value in changes.items():
        *parents, name = path.split("__")
        target = payload
        for parent in parents:
            target = target[parent]
        target[name] = value
    return json.dumps(payload).encode()


def _refusal(headers: Mapping[str, str], body: bytes, secret: str | None = KEY) -> ErrorCode:
    with pytest.raises(MandorError) as caught:
        _webhooks(secret).receive(headers, body)
    assert KEY not in caught.value.message
    return caught.value.code


def test_label_becomes_an_event() -> None:
    event = _receive(PAYLOAD)
    assert event is not None
    assert event.event_type == "github.issues.labeled"
    assert event.event_type in _webhooks().event_types
    assert event.delivery_id == "72d3162e-cc78-11e3-81ab-4c9367dc0958"
    assert (event.repository_ref, event.external_ref) == ("Owner/app", "Owner/app#12")
    assert (event.actor_ref, event.actor_is_trusted) == ("github:maintainer", True)
    assert event.occurred_at == datetime(2026, 1, 2, 4, 5, 6, tzinfo=UTC)
    assert (event.before, event.after) == (("bug",), ("bug", "Ready-Dev"))
    assert event.payload.title == "Export fails for empty lists"
    assert event.payload.body == "Steps:\n1. Open an empty list\n2. Export it"
    assert event.payload.url == "https://github.com/Owner/app/issues/12"


def test_issue_without_a_description_has_an_empty_body() -> None:
    event = _receive(_changed(issue__body=None))
    assert event is not None
    assert event.payload.body == ""


@pytest.mark.parametrize(
    ("sender", "association", "trusted"),
    [
        # An issue form adds its labels in the name of whoever opens the issue.
        ("reporter", "NONE", False),
        ("reporter", "CONTRIBUTOR", False),
        ("reporter", "FIRST_TIME_CONTRIBUTOR", False),
        ("reporter", "OWNER", True),
        ("reporter", "MEMBER", True),
        ("reporter", "COLLABORATOR", True),
        # Everybody else needed the right to add a label.
        ("maintainer", "NONE", True),
    ],
)
def test_only_an_outsider_labelling_the_own_issue_is_not_trusted(
    sender: str, association: str, trusted: bool
) -> None:
    body = _changed(sender={"login": sender}, issue__author_association=association)
    event = _receive(body)
    assert event is not None
    assert event.actor_is_trusted is trusted


def test_author_whose_account_is_gone_is_nobody_else() -> None:
    event = _receive(_changed(issue__user=None))
    assert event is not None
    assert event.actor_is_trusted


@pytest.mark.parametrize(
    ("event", "changes"),
    [
        ("ping", {}),
        ("push", {}),
        ("pull_request", {}),
        ("issues", {"action": "opened"}),
        ("issues", {"action": "unlabeled"}),
        ("issues", {"label": None}),
    ],
)
def test_other_events_are_ignored(event: str, changes: dict[str, Any]) -> None:
    assert _receive(_changed(**changes), event) is None


def test_signature_of_the_documentation_is_accepted() -> None:
    signature = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    headers = {"x-github-event": "ping", "x-hub-signature-256": signature}
    assert _webhooks().receive(headers, b"Hello, World!") is None
    assert _refusal(headers, b"Hello, World?") is ErrorCode.AUTHENTICATION_REQUIRED


@pytest.mark.parametrize("event", ["issues", "ping"])
@pytest.mark.parametrize(
    "changes",
    [
        {"x-hub-signature-256": None},
        {"x-hub-signature-256": ""},
        {"x-hub-signature-256": f"sha256={_hmac('another secret', PAYLOAD, 'sha256')}"},
        {"x-hub-signature-256": _hmac(KEY, PAYLOAD, "sha256")},
        {"x-hub-signature-256": f"sha1={_hmac(KEY, PAYLOAD, 'sha1')}"},
        {"x-hub-signature-256": "sha256=é"},
    ],
)
def test_request_without_a_valid_signature_is_refused(
    event: str, changes: dict[str, str | None]
) -> None:
    headers = {**_headers(PAYLOAD, event), **changes}
    sent = {name: value for name, value in headers.items() if value is not None}
    assert _refusal(sent, PAYLOAD) is ErrorCode.AUTHENTICATION_REQUIRED


@pytest.mark.parametrize("secret", [None, ""])
def test_nothing_is_genuine_without_a_secret(secret: str | None) -> None:
    headers = _headers(PAYLOAD, secret="")
    assert _refusal(headers, PAYLOAD, secret) is ErrorCode.AUTHENTICATION_REQUIRED
    assert _webhooks(secret).check().status is CheckStatus.FAIL
    assert SECRET in _webhooks(secret).check().message
    assert _webhooks().check().status is CheckStatus.OK


@pytest.mark.parametrize(
    ("body", "reason"),
    [
        (b"payload=%7B%7D", "application/json"),
        (b"[]", "the body"),
        (_changed(issue__title=None), "issue.title"),
        (_changed(sender={}), "sender.login"),
    ],
)
def test_unreadable_event_says_what_is_wrong(body: bytes, reason: str) -> None:
    with pytest.raises(MandorError, match=reason) as caught:
        _receive(body)
    assert caught.value.code is ErrorCode.EVENT_INVALID


def test_delivery_without_a_number_is_refused() -> None:
    headers = _headers(PAYLOAD)
    del headers["x-github-delivery"]
    assert _refusal(headers, PAYLOAD) is ErrorCode.EVENT_INVALID
