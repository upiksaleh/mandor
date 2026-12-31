"""What GitHub sends, and what mandor makes of it."""

import asyncio
import hashlib
import hmac
import json
from collections.abc import Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from fake_github import CLIENT_ID, Access, FakeGitHub, example

from mandor.plugins.github.events import (
    CHANGES_REQUESTED,
    COMMENTED,
    LABELED,
    OPENED,
    PULL_REQUEST_LABELED,
    GitHubEvents,
)
from mandor.plugins.github.webhooks import SECRET
from mandor.sdk import (
    CheckStatus,
    ErrorCode,
    IncomingEvent,
    MandorError,
    PluginContext,
    Polled,
)

PAYLOAD = (Path(__file__).parents[1] / "fixtures" / "github" / "issues-labeled.json").read_bytes()
KEY = "It's a Secret to Everybody"


def _webhooks(secret: str | None = KEY) -> GitHubEvents:
    environment = {} if secret is None else {SECRET: secret}
    return GitHubEvents(
        PluginContext(data_path=Path(), config_path=Path(), environment=environment)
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
    return asyncio.run(_webhooks().receive(_headers(body, event), body))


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
        asyncio.run(_webhooks(secret).receive(headers, body))
    assert KEY not in caught.value.message
    return caught.value.code


def test_label_becomes_an_event() -> None:
    event = _receive(PAYLOAD)
    assert event is not None
    assert event.event_type == "github.issues.labeled"
    assert event.event_type in [known.name for known in _webhooks().event_types]
    assert event.delivery_id == "72d3162e-cc78-11e3-81ab-4c9367dc0958"
    assert (event.repository_ref, event.external_ref) == ("Owner/app", "Owner/app#12")
    assert (event.actor_ref, event.actor_is_trusted) == ("github:maintainer", True)
    assert event.occurred_at == datetime(2026, 1, 2, 4, 5, 6, tzinfo=UTC)
    assert (event.before, event.after) == (("bug",), ("bug", "Ready-Dev"))
    assert event.payload.title == "Export fails for empty lists"
    assert event.payload.body == "Steps:\n1. Open an empty list\n2. Export it"
    assert event.payload.url == "https://github.com/Owner/app/issues/12"


def test_opened_issue_becomes_an_event() -> None:
    event = _receive(_changed(action="opened"))
    assert event is not None
    assert event.event_type == OPENED
    assert event.before == ()
    assert event.after == ("bug", "Ready-Dev")
    assert event.external_ref == "Owner/app#12"


def test_issue_without_a_description_has_an_empty_body() -> None:
    event = _receive(_changed(issue__body=None))
    assert event is not None
    assert event.payload.body == ""


def test_comment_becomes_an_event_with_its_first_command_line() -> None:
    payload = json.loads(PAYLOAD)
    comment = json.loads(
        (Path(__file__).parents[1] / "fixtures" / "github" / "issue-comment.json").read_bytes()
    )
    payload.update(action="created", comment=comment, sender=comment["user"])
    event = _receive(json.dumps(payload).encode(), "issue_comment")
    assert event is not None
    assert event.event_type == COMMENTED
    assert event.external_ref == "Owner/app#12"
    assert event.details == {"comment": {"body": "Me too"}}


@pytest.mark.parametrize("action", ["edited", "deleted"])
def test_edited_or_deleted_comments_do_not_become_commands(action: str) -> None:
    payload = json.loads(PAYLOAD)
    comment = json.loads(
        (Path(__file__).parents[1] / "fixtures" / "github" / "issue-comment.json").read_bytes()
    )
    payload.update(action=action, comment=comment, sender=comment["user"])
    assert _receive(json.dumps(payload).encode(), "issue_comment") is None


def test_comments_by_bots_are_ignored() -> None:
    payload = json.loads(PAYLOAD)
    comment = json.loads(
        (Path(__file__).parents[1] / "fixtures" / "github" / "issue-comment.json").read_bytes()
    )
    comment["user"]["type"] = "Bot"
    payload.update(action="created", comment=comment, sender=comment["user"])
    assert _receive(json.dumps(payload).encode(), "issue_comment") is None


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
        ("issues", {"action": "unlabeled"}),
        ("issues", {"label": None}),
    ],
)
def test_other_events_are_ignored(event: str, changes: dict[str, Any]) -> None:
    assert _receive(_changed(**changes), event) is None


def test_signature_of_the_documentation_is_accepted() -> None:
    signature = "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
    headers = {"x-github-event": "ping", "x-hub-signature-256": signature}
    assert asyncio.run(_webhooks().receive(headers, b"Hello, World!")) is None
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


def _submitted(github: FakeGitHub, review: Mapping[str, Any], number: int = 1) -> bytes:
    """Return what GitHub sends for a review."""
    content = {
        "action": "submitted",
        # The only place where GitHub writes it like this.
        "review": {**review, "state": review["state"].lower()},
        "pull_request": github.items["owner/app"][number - 1],
        "repository": {"full_name": "owner/app"},
        "sender": example("user"),
    }
    return json.dumps(content).encode()


@pytest.fixture
def source(github: FakeGitHub, tmp_path: Path) -> GitHubEvents:
    """Asks GitHub as an App."""
    return GitHubEvents(_context(github, tmp_path, events="poll"))


def _context(github: FakeGitHub, folder: Path, **settings: str) -> PluginContext:
    key = folder / "key.pem"
    key.write_text(github.private_key)
    app = {"client_id": CLIENT_ID, "credential_ref": f"file://{key}"}
    environment = {SECRET: KEY}
    return PluginContext(
        data_path=folder,
        config_path=folder / "mandor.yaml",
        environment=environment,
        settings={**app, **settings},
    )


class _Reader:
    """Asks a source the way the server does, always going on where the last answer ended."""

    def __init__(self, source: GitHubEvents) -> None:
        self.source = source
        self.cursor: str | None = None
        self._known: set[str] = set()

    def ask(self) -> Polled:
        # One loop per call would leave connections of the last one behind.
        polled = asyncio.run(self.source.poll("owner/app", self.cursor))
        self.cursor = polled.cursor
        return polled

    def new(self) -> Sequence[IncomingEvent]:
        """Return the events that no earlier answer had. mandor remembers those."""
        found = [event for event in self.ask().events if event.delivery_id not in self._known]
        self._known |= {event.delivery_id for event in found}
        return found


@pytest.fixture
def reader(source: GitHubEvents) -> _Reader:
    return _Reader(source)


def _issue(github: FakeGitHub, by: str = "reporter", **fields: Any) -> int:
    return github.add_issue("owner/app", Access(by), **fields)["number"]


def _paths(github: FakeGitHub) -> list[str]:
    return [request.path.removeprefix("/repos/owner/app") for request in github.requests]


def test_history_of_a_repository_that_is_new_to_mandor_is_none_of_its_business(
    github: FakeGitHub, reader: _Reader
) -> None:
    github.label("owner/app", _issue(github), "ready-dev")
    github.add_pull("owner/app", "feat/2-add")
    github.add_review("owner/app", 2, "Too long ago")
    assert reader.ask().events == ()
    assert reader.ask().events == ()
    # An update of something else does not bring it back either.
    github.label("owner/app", 2, "bug")
    [event] = reader.ask().events
    assert event.event_type == PULL_REQUEST_LABELED


def test_label_is_found_once(github: FakeGitHub, reader: _Reader) -> None:
    number = _issue(github, title="Export fails", body="One\r\nTwo")
    reader.ask()
    github.label("owner/app", number, "ready-dev")
    [event] = reader.new()
    assert (event.event_type, event.external_ref) == (LABELED, "owner/app#1")
    assert (event.actor_ref, event.actor_is_trusted) == ("github:maintainer", True)
    assert (event.before, event.after) == ((), ("ready-dev",))
    assert (event.payload.title, event.payload.body) == ("Export fails", "One\nTwo")
    assert (event.branch, event.is_from_fork) == (None, False)
    assert [reader.new(), reader.new(), reader.new()] == [[], [], []]


def test_opened_issue_is_found_by_polling(github: FakeGitHub, reader: _Reader) -> None:
    reader.ask()
    _issue(github, title="Needs triage")
    github.add_pull("owner/app", "feat/2-add")
    [event] = reader.new()
    assert (event.event_type, event.external_ref) == (OPENED, "owner/app#1")
    assert event.before == ()
    assert event.after == ()
    assert reader.new() == []
    outsider = _receive(_changed(action="opened", issue__author_association="NONE"))
    assert outsider and not outsider.actor_is_trusted


def test_webhook_and_question_make_the_same_event_of_a_label(
    github: FakeGitHub, reader: _Reader
) -> None:
    number = _issue(github, title="Export fails", body="One\r\nTwo")
    reader.ask()
    github.label("owner/app", number, "ready-dev")
    issue = github.items["owner/app"][0]
    payload = {
        "action": "labeled",
        "issue": issue,
        "label": {"name": "ready-dev"},
        "repository": {"full_name": "owner/app"},
        "sender": {"login": "maintainer"},
    }
    sent = _receive(json.dumps(payload).encode())
    [found] = reader.new()
    assert sent is not None
    # A webhook does not say which event it is about, so a source never does both.
    assert found.delivery_id.startswith("event:")
    assert replace(sent, delivery_id=found.delivery_id) == found


def test_webhook_and_question_make_the_same_event_of_a_review(
    github: FakeGitHub, reader: _Reader, tmp_path: Path
) -> None:
    github.add_pull("owner/app", "feat/1-add")
    reader.ask()
    comments = [
        {"path": "app.py", "line": 12, "body": "This is\r\nnever empty"},
        {"path": "README.md", "line": None, "original_line": None, "body": "Mention it"},
    ]
    review = github.add_review("owner/app", 1, "Almost.\r\nTwo things:", *comments)
    [found] = reader.new()
    assert (found.event_type, found.external_ref) == (CHANGES_REQUESTED, "owner/app#1")
    assert (found.actor_ref, found.actor_is_trusted) == ("github:maintainer", True)
    assert (found.branch, found.is_from_fork) == ("feat/1-add", False)
    assert found.details == {
        "review": {
            "author": "github:maintainer",
            "body": "Almost.\nTwo things:",
            "comments": "app.py:12: This is\nnever empty\n\nREADME.md: Mention it",
        }
    }
    body = _submitted(github, review)
    source = GitHubEvents(_context(github, tmp_path))
    sent = asyncio.run(source.receive(_headers(body, "pull_request_review"), body))
    assert sent == found


@pytest.mark.parametrize("state", ["APPROVED", "COMMENTED", "DISMISSED"])
def test_other_reviews_ask_for_nothing(github: FakeGitHub, reader: _Reader, state: str) -> None:
    github.add_pull("owner/app", "feat/1-add")
    reader.ask()
    review = github.add_review("owner/app", 1, "Fine", state=state)
    assert reader.new() == []
    assert _receive(_submitted(github, review), "pull_request_review") is None


def test_review_of_an_outsider_and_of_a_fork_can_be_told_apart(
    github: FakeGitHub, reader: _Reader
) -> None:
    github.add_pull("owner/app", "feat/1-add")
    fork = github.add_pull("owner/app", "patch-1", by="reporter")
    gone = github.add_pull("owner/app", "patch-2", by="reporter")
    fork["head"]["repo"]["full_name"] = "reporter/app"
    gone["head"]["repo"] = None
    reader.ask()
    github.requests.clear()
    github.add_review("owner/app", 1, "No!", by="stranger", association="NONE")
    github.add_review("owner/app", 2, "Yes, but")
    github.add_review("owner/app", 3, "Yes, but")
    outsider, forked, vanished = reader.new()
    assert (outsider.actor_is_trusted, outsider.is_from_fork) == (False, False)
    assert (forked.actor_is_trusted, forked.is_from_fork) == (True, True)
    assert vanished.is_from_fork
    # Nothing comes of them, so GitHub is not asked for the details.
    assert not [path for path in _paths(github) if "/pulls/" in path and path.endswith("/comments")]


def test_whoever_approves_has_nothing_left_to_ask_for(github: FakeGitHub, reader: _Reader) -> None:
    github.add_pull("owner/app", "feat/1-add")
    reader.ask()
    github.add_review("owner/app", 1, "Shorten it", by="ada")
    github.add_review("owner/app", 1, "Test it", by="grace")
    github.add_review("owner/app", 1, "", by="ada", state="APPROVED")
    assert [event.actor_ref for event in reader.new()] == ["github:grace"]


def test_nothing_that_happened_while_nobody_asked_is_lost(
    github: FakeGitHub, reader: _Reader
) -> None:
    numbers = [_issue(github) for _ in range(70)]
    for number in range(71, 106):
        github.add_pull("owner/app", f"feat/{number}")
    reader.ask()
    for number in numbers:
        github.label("owner/app", number, "ready-dev")
    for number in range(71, 106):
        github.add_review("owner/app", number, "Shorten it")
    # More than fits into one answer of GitHub. The oldest comes first.
    events = reader.new()
    assert [event.external_ref for event in events] == [f"owner/app#{n}" for n in range(1, 106)]
    assert reader.new() == []


def test_label_that_was_added_again_and_again_counts_once(
    github: FakeGitHub, reader: _Reader
) -> None:
    number = _issue(github)
    reader.ask()
    for _ in range(3):
        github.label("owner/app", number, "ready-dev")
        github.unlabel("owner/app", number, "ready-dev")
    github.label("owner/app", number, "Ready-Dev")
    github.label("owner/app", number, "bug")
    first, second = reader.new()
    assert (first.after, second.after) == (("Ready-Dev", "bug"), ("Ready-Dev", "bug"))
    assert (first.before, second.before) == (("bug",), ("Ready-Dev",))
    # While somebody asks, taking it away and adding it again is a new wish.
    github.unlabel("owner/app", number, "Ready-Dev")
    github.label("owner/app", number, "Ready-Dev")
    assert len(reader.new()) == 1


def test_label_that_is_gone_again_was_not_added(github: FakeGitHub, reader: _Reader) -> None:
    number = _issue(github)
    reader.ask()
    github.label("owner/app", number, "ready-dev")
    github.unlabel("owner/app", number, "ready-dev")
    [event] = reader.new()
    assert (event.before, event.after) == ((), ())


def test_label_on_a_pull_request_is_something_else(github: FakeGitHub, reader: _Reader) -> None:
    github.add_pull("owner/app", "feat/1-add")
    reader.ask()
    github.label("owner/app", 1, "ready-dev")
    [event] = reader.new()
    assert (event.event_type, event.external_ref) == (PULL_REQUEST_LABELED, "owner/app#1")


def test_failed_checks_are_one_event_with_both_jobs(github: FakeGitHub, reader: _Reader) -> None:
    pull = github.add_pull("owner/app", "feat/1-add", by="octoapp[bot]")
    reader.ask()
    sha = pull["head"]["sha"]
    pull["updated_at"] = github.next_second()
    github.permissions.update(checks="read", actions="read")
    github.check_runs["owner/app", sha] = [
        {
            "name": "lint",
            "status": "completed",
            "conclusion": "failure",
            "html_url": "https://ci/lint",
        },
        {
            "name": "tests",
            "status": "completed",
            "conclusion": "failure",
            "html_url": "https://ci/tests",
        },
    ]
    [event] = reader.new()
    assert event.event_type == "github.checks.failed"
    assert "lint" in event.details["checks"]["summary"]
    assert "tests" in event.details["checks"]["summary"]


def test_checks_of_a_person_pull_request_are_ignored(github: FakeGitHub, reader: _Reader) -> None:
    github.permissions.update(checks="read", actions="read")
    pull = github.add_pull("owner/app", "feat/1-add", by="ada")
    reader.ask()
    pull["updated_at"] = github.next_second()
    github.check_runs["owner/app", pull["head"]["sha"]] = [
        {"name": "tests", "status": "completed", "conclusion": "failure"}
    ]
    assert reader.new() == []


def test_a_replaced_commit_does_not_report_the_old_failed_check(
    github: FakeGitHub, reader: _Reader
) -> None:
    github.permissions.update(checks="read", actions="read")
    pull = github.add_pull("owner/app", "feat/1-add", by="octoapp[bot]")
    reader.ask()
    old = pull["head"]["sha"]
    pull["head"]["sha"] = "new-sha"
    pull["updated_at"] = github.next_second()
    github.check_runs["owner/app", old] = [
        {"name": "tests", "status": "completed", "conclusion": "failure"}
    ]
    assert reader.new() == []


def test_author_of_an_issue_form_is_not_trusted(github: FakeGitHub, reader: _Reader) -> None:
    number = _issue(github, author_association="NONE")
    reader.ask()
    github.label("owner/app", number, "ready-dev", by="reporter")
    [event] = reader.new()
    assert (event.actor_ref, event.actor_is_trusted) == ("github:reporter", False)


@pytest.mark.parametrize(
    ("author", "association", "trusted"),
    [
        ("ada", "OWNER", True),
        ("ada", "MEMBER", True),
        ("ada", "COLLABORATOR", True),
        ("ada", "CONTRIBUTOR", False),
        ("ada", "FIRST_TIME_CONTRIBUTOR", False),
        ("ada", "NONE", False),
        # GitHub does not count the bot of mandor as somebody with a say, but mandor does.
        ("octoapp[bot]", "NONE", True),
        ("another[bot]", "NONE", False),
        # Nobody may call themselves like this, and it would not help either.
        ("octoapp", "NONE", False),
        (None, "NONE", False),
        (None, "OWNER", False),
    ],
)
def test_author_who_has_no_say_is_told_apart(
    github: FakeGitHub, reader: _Reader, author: str | None, association: str, trusted: bool
) -> None:
    number = _issue(github, by=author or "x", author_association=association)
    pull = github.add_pull("owner/app", "feat/2-add", by=author or "x")
    pull["author_association"] = association
    if author is None:
        github.items["owner/app"][0]["user"] = pull["user"] = None
    reader.ask()
    github.label("owner/app", number, "ready-dev")
    github.add_review("owner/app", 2, "Shorten it")
    for event in reader.new():
        assert event.author_ref == f"github:{author or 'ghost'}"
        assert event.author_is_trusted is trusted
        # Whoever added the label or wrote the review is somebody else.
        assert event.actor_is_trusted


def test_webhook_does_without_the_app(github: FakeGitHub) -> None:
    number = _issue(github, by="octoapp[bot]", author_association="NONE")
    github.label("owner/app", number, "ready-dev")
    payload = {
        "action": "labeled",
        "issue": github.items["owner/app"][0],
        "label": {"name": "ready-dev"},
        "repository": {"full_name": "owner/app"},
        "sender": {"login": "maintainer"},
    }
    event = _receive(json.dumps(payload).encode())
    assert event is not None
    # Nobody can tell whose bot it is, so somebody has to have a look.
    assert (event.author_ref, event.author_is_trusted) == ("github:octoapp[bot]", False)


@pytest.mark.parametrize("kind", ["issues", "pull_request"])
def test_webhook_and_question_agree_on_what_was_closed(
    github: FakeGitHub, reader: _Reader, kind: str
) -> None:
    if kind == "issues":
        _issue(github, by="stranger", author_association="NONE")
    else:
        github.add_pull("owner/app", "feat/1-add", by="stranger")
    reader.ask()
    github.close_item("owner/app", 1, by="stranger")
    [found] = reader.new()
    assert (found.event_type, found.external_ref) == (f"github.{kind}.closed", "owner/app#1")
    # It starts nothing, so anybody may do it.
    assert (found.closes, found.actor_is_trusted) == (True, True)
    assert found.event_type not in [known.name for known in reader.source.event_types]
    payload = {
        "action": "closed",
        "issue" if kind == "issues" else kind: github.items["owner/app"][0],
        "repository": {"full_name": "owner/app"},
        "sender": {"login": "stranger"},
    }
    sent = _receive(json.dumps(payload).encode(), kind)
    assert sent is not None
    assert replace(sent, delivery_id=found.delivery_id, occurred_at=found.occurred_at) == found


def test_item_that_is_open_again_was_not_closed(github: FakeGitHub, reader: _Reader) -> None:
    github.add_pull("owner/app", "feat/1-add")
    reader.ask()
    github.close_item("owner/app", 1)
    github.items["owner/app"][0]["state"] = "open"
    github.add_event("owner/app", 1, "reopened", None, "octocat")
    assert reader.new() == []


def test_entry_that_shows_up_late_is_found_all_the_same(
    github: FakeGitHub, reader: _Reader
) -> None:
    first, second = _issue(github), _issue(github)
    reader.ask()
    github.label("owner/app", first, "ready-dev")
    late = github.events["owner/app"].pop()
    github.label("owner/app", second, "ready-dev")
    assert [event.external_ref for event in reader.new()] == ["owner/app#2"]
    github.events["owner/app"].insert(0, late)
    assert [event.external_ref for event in reader.new()] == ["owner/app#1"]


@pytest.mark.parametrize(
    "path", ["/issues/events", "/pulls", "/pulls/2/reviews", "/pulls/2/reviews/{}/comments"]
)
def test_answer_is_complete_or_there_is_none(
    github: FakeGitHub, reader: _Reader, path: str
) -> None:
    number = _issue(github)
    github.add_pull("owner/app", "feat/2-add")
    reader.ask()
    github.label("owner/app", number, "ready-dev")
    review = github.add_review("owner/app", 2, "Shorten it")
    # As often as mandor tries again.
    place = ("GET", "/repos/owner/app" + path.format(review["id"]))
    github.lost += [place] * 4
    with pytest.raises(MandorError) as caught:
        reader.ask()
    assert caught.value.retryable
    assert [event.external_ref for event in reader.new()] == ["owner/app#1", "owner/app#2"]


def test_app_that_may_not_read_says_what_it_needs_and_works_once_it_may(
    github: FakeGitHub, reader: _Reader
) -> None:
    del github.permissions["pull_requests"]
    with pytest.raises(MandorError, match='"Pull requests", read-only') as caught:
        reader.ask()
    assert caught.value.code is ErrorCode.ACTOR_NOT_AVAILABLE
    github.permissions["pull_requests"] = "write"
    github.permissions.update(checks="read", actions="read")
    assert reader.ask().events == ()
    levels = [r.body["permissions"] for r in github.requests if r.path.endswith("/access_tokens")]
    assert levels[-1] == {
        "issues": "read",
        "pull_requests": "read",
        "checks": "read",
        "actions": "read",
    }


def test_corrected_key_works_without_a_new_start(
    github: FakeGitHub, reader: _Reader, tmp_path: Path
) -> None:
    (tmp_path / "key.pem").write_text("not a key")
    with pytest.raises(MandorError, match="not the private key") as caught:
        reader.ask()
    assert caught.value.code is ErrorCode.ACTOR_NOT_AVAILABLE
    (tmp_path / "key.pem").write_text(github.private_key)
    assert reader.ask().events == ()


def test_source_asks_again_once_github_allows_it(github: FakeGitHub, reader: _Reader) -> None:
    path = "/repos/owner/app/issues/events"
    github.answer("GET", path, 429, retry_after="0")
    with pytest.raises(MandorError) as caught:
        reader.ask()
    assert (caught.value.retryable, "retry_at" in caught.value.details) == (True, True)
    del github.answers["GET", path]
    assert reader.ask().events == ()


def test_webhook_is_no_second_way_while_mandor_asks(
    github: FakeGitHub, source: GitHubEvents
) -> None:
    assert source.polls
    assert source.check().status is CheckStatus.OK
    assert asyncio.run(source.receive(_headers(PAYLOAD), PAYLOAD)) is None
    # It is not for everybody to find out.
    with pytest.raises(MandorError) as caught:
        asyncio.run(source.receive({"x-github-event": "issues"}, PAYLOAD))
    assert caught.value.code is ErrorCode.AUTHENTICATION_REQUIRED


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        ({"events": "poll"}, "events: mandor can only ask GitHub with a credential_ref"),
        ({"events": "push"}, "events: Input should be 'webhook' or 'poll'"),
    ],
)
def test_wrong_setting_is_named(settings: dict[str, object], problem: str) -> None:
    context = PluginContext(data_path=Path(), config_path=Path(), environment={}, settings=settings)
    with pytest.raises(MandorError) as caught:
        GitHubEvents(context)
    assert f"plugins.settings.github.{problem}" in caught.value.message


def test_poll_ignores_old_edited_and_bot_comments_and_resolves_the_pr_branch(
    github: FakeGitHub, reader: _Reader
) -> None:
    github.add_pull("owner/app", "fix/1", by="ada")
    github.comment("owner/app", 1, "ada", "/mandor stop")
    assert reader.ask().events == ()
    edited = github.comment("owner/app", 1, "ada", "/mandor approve")
    edited["updated_at"] = github.next_second()
    github.comment("owner/app", 1, "octoapp[bot]", "/mandor approve")
    github.comment("owner/app", 1, "ada", "/mandor review")
    [event] = reader.new()
    assert event.details["comment"]["body"] == "/mandor review"
    assert event.branch == "fix/1"
    assert reader.new() == []


def test_only_the_installed_bot_can_trigger_fixes_and_every_check_must_finish(
    github: FakeGitHub, reader: _Reader
) -> None:
    github.permissions.update(checks="read", actions="read")
    pull = github.add_pull("owner/app", "fix/1", by="octoapp[bot]")
    other = github.add_pull("owner/app", "fix/2", by="other[bot]")
    other["head"]["sha"] = "different"
    reader.ask()
    sha = pull["head"]["sha"]
    failed = {
        "name": "unit",
        "status": "completed",
        "conclusion": "failure",
        "html_url": "https://github.com/owner/app/actions/runs/12/job/42",
    }
    github.check_runs["owner/app", "different"] = [failed]
    pending = {"name": "last", "status": "in_progress"}
    github.check_runs["owner/app", sha] = [
        failed,
        *[{"name": str(n), "status": "completed", "conclusion": "success"} for n in range(99)],
        pending,
    ]
    assert reader.new() == []
    github.answer("GET", "/repos/owner/app/actions/jobs/42/logs", 302, Location=github.url + "log")
    # The tail must come from the stream, beyond what can arrive with the headers.
    github.answer("GET", "/log", 200, "x" * 1_000_000 + "\x00expected\x1b green")
    pending.update(status="completed", conclusion="success")
    [event] = reader.new()
    summary = event.details["checks"]["summary"]
    assert "unit: https://github.com/" in summary
    assert len(summary) <= 20000
    assert summary.endswith("expected green")
    assert reader.new() == []
    failed.update(conclusion="success")
    assert reader.new() == []
