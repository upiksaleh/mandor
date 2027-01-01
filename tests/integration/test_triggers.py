"""From a stored event to the operations it starts."""

import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import pytest
from fake_github import TOKEN, Access
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.events.model import Event, EventOutcome
from mandor.core.operations.model import Operation, OperationState, PromptSnapshot
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import IncomingEvent, WorkItemContent
from mandor.storage.database import open_engine
from mandor.storage.events import SqlEventRepository
from mandor.storage.unit_of_work import SqlUnitOfWork

MANDOR = Path(sys.executable).parent / "mandor"
CONFIG = """\
version: 1
projects:
  example:
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: clone
    agents:
      claude:
        role: developer
"""
TRIGGER = """\
trigger:
  event: github.issues.labeled
  label: ready-dev
  input:
    task: |
      {{ work_item.external_ref }} {{ work_item.title }} [{{ work_item.labels | join(', ') }}]
      {{ work_item.url }}
      {{ work_item.body }}
"""
BODY = "{{ 7 * 7 }} {% raw %} {{ input.task }} $(touch x) `id` 🎉\n\n- [ ] keep\tthis"
LABELED = IncomingEvent(
    event_type="github.issues.labeled",
    delivery_id="delivery-1",
    repository_ref="owner/app",
    external_ref="owner/app#12",
    actor_ref="github:octocat",
    actor_is_trusted=True,
    author_ref="github:octocat",
    author_is_trusted=True,
    occurred_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    payload=WorkItemContent(
        title="Export {{ fails }}", body=BODY, url="https://github.com/owner/app/issues/12"
    ),
    before=("bug",),
    after=("bug", "Ready-Dev"),
)


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _run(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _receive(config_file: Path, *incoming: IncomingEvent) -> None:
    async def run() -> None:
        async with Container(config_file).application() as application:
            for event in incoming:
                assert await application.events.receive("github", event, f"cor_{event.delivery_id}")

    asyncio.run(run())


def _dispatch(config_file: Path) -> list[Event]:
    """Handle every waiting event the way the worker does, and return them."""

    async def run() -> list[Event]:
        handled: list[Event] = []
        async with Container(config_file).application() as application:
            while event := await application.events.dispatch():
                handled.append(event)
            await application.events.send_status()
        return handled

    return asyncio.run(run())


def _outcomes(config_file: Path, incoming: IncomingEvent = LABELED) -> tuple[EventOutcome, ...]:
    _receive(config_file, incoming)
    [event] = _dispatch(config_file)
    assert event.outcomes is not None
    return event.outcomes


def _stored(config_file: Path, operation_id: str | None) -> tuple[Operation, PromptSnapshot]:
    async def run() -> tuple[Operation | None, PromptSnapshot | None]:
        engine = open_engine(load_config(config_file).database_path)
        async with SqlUnitOfWork(engine) as uow:
            found = (
                await uow.operations.find(operation_id or ""),
                await uow.snapshots.find(operation_id or ""),
            )
        await engine.dispose()
        return found

    operation, snapshot = asyncio.run(run())
    assert operation is not None
    assert snapshot is not None
    return operation, snapshot


def _operations(config_file: Path) -> list[str]:
    lines = _run(config_file, "operation", "list").splitlines()
    return [line.split()[0] for line in lines if line != "no operations"]


def _workflow(config_file: Path, name: str = "implement") -> Path:
    return config_file.parent / ".mandor" / "workflow-rules" / f"{name}.yaml"


@pytest.fixture
def ready(tmp_path: Path) -> Path:
    """An installation in which the label `ready-dev` starts the workflow `implement`."""
    clone = tmp_path / "clone"
    options = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", clone], check=True)
    commit = ("commit", "--quiet", "--allow-empty", "--message", "first")
    subprocess.run(["git", *options, *commit], cwd=clone, check=True)
    path = tmp_path / "mandor.yaml"
    _run(path, "init")
    path.write_text(CONFIG)
    rule = _workflow(path)
    rule.write_text(rule.read_text() + TRIGGER)
    _run(path, "db", "migrate")
    _run(path, "agent", "register", "claude", "--client", "claude-code")
    return path


def test_label_starts_an_operation_with_the_text_of_the_issue(ready: Path) -> None:
    [outcome] = _outcomes(ready)
    assert outcome.workflow == "implement"
    operation, snapshot = _stored(ready, outcome.operation_id)
    # Whatever the text looks like, nothing in it is ever treated as a template.
    assert snapshot.prompt.endswith(
        "owner/app#12 Export {{ fails }} [bug, Ready-Dev]\n"
        f"https://github.com/owner/app/issues/12\n{BODY}\n\n"
    )
    assert (operation.requester, operation.correlation_id) == ("github:octocat", "cor_delivery-1")
    status = _run(ready, "operation", "status", operation.operation_id)
    assert "  state: queued\n" in status
    assert " by github:octocat\n" in status
    assert (
        "  work item: owner/app#12 Export {{ fails }}\n"
        "    https://github.com/owner/app/issues/12\n" in status
    )
    assert _run(ready, "event", "list").splitlines()[1:] == [
        f"  implement: {operation.operation_id}"
    ]


def test_each_operation_works_with_the_text_of_its_own_event(ready: Path) -> None:
    edited = replace(LABELED.payload, title="Edited", body="by somebody else")
    _receive(ready, LABELED, replace(LABELED, delivery_id="delivery-2", payload=edited))
    prompts: list[str] = []
    for event in _dispatch(ready):
        assert event.outcomes is not None
        prompts.append(_stored(ready, event.outcomes[0].operation_id)[1].prompt)
    assert "Export {{ fails }}" in prompts[0]
    assert "somebody else" not in prompts[0]
    assert "Edited" in prompts[1]


@pytest.mark.parametrize(
    "change",
    [
        {"before": ("bug", "ready-dev")},
        {"after": ("bug", "ready")},
        {"after": ("bug",)},
        {"event_type": "github.issues.unlabeled"},
    ],
)
def test_label_that_was_not_just_added_starts_nothing(ready: Path, change: Any) -> None:
    assert _outcomes(ready, replace(LABELED, **change)) == ()
    assert _run(ready, "event", "list").splitlines()[1:] == ["  no workflow"]
    assert _operations(ready) == []


REVIEWED = replace(
    LABELED,
    event_type="github.pull_request.changes_requested",
    delivery_id="review:80",
    external_ref="owner/app#13",
    after=("bug",),
    details={"review": {"author": "github:octocat", "body": "{{ 1 }}", "comments": "a.py:3: no"}},
    branch="feat/12-export",
)


@pytest.fixture
def revising(ready: Path) -> Path:
    """An installation in which a review also starts something, the workflow `revise`."""
    _workflow(ready, "revise").write_text(
        "version: 1\nprompt: implement\nrole: developer\napproval: none\n"
        "trigger:\n  event: github.pull_request.changes_requested\n  input:\n"
        "    task: '{{ review.author }}: {{ review.body }} ({{ review.comments }})'\n"
    )
    return ready


def test_review_starts_an_operation_with_what_the_reviewer_wrote(revising: Path) -> None:
    [outcome] = _outcomes(revising, REVIEWED)
    assert outcome.workflow == "revise"
    operation, snapshot = _stored(revising, outcome.operation_id)
    assert snapshot.prompt.endswith("github:octocat: {{ 1 }} (a.py:3: no)\n")
    assert operation.requester == "github:octocat"
    assert (
        _run(revising, "event", "list")
        .splitlines()[0]
        .endswith("  owner/app#13  changes requested  example")
    )
    # Whoever takes the operation learns where the earlier work is.
    assert _claimed_branch(revising) == "feat/12-export"


def test_review_that_is_reported_twice_starts_one_operation(revising: Path) -> None:
    async def receive() -> list[Event | None]:
        async with Container(revising).application() as application:
            receive = application.events.receive
            return [await receive("github", REVIEWED, f"cor_{n}") for n in range(2)]

    first, second = asyncio.run(receive())
    assert (first is not None, second) == (True, None)
    _dispatch(revising)
    assert len(_operations(revising)) == 1


@pytest.mark.parametrize(
    ("change", "code", "reason"),
    [
        (
            {"actor_ref": "github:stranger", "actor_is_trusted": False},
            ErrorCode.PROJECT_ACCESS_DENIED,
            "github:stranger has no say in owner/app; somebody who has must do it",
        ),
        (
            {"is_from_fork": True},
            ErrorCode.EVENT_INVALID,
            "the branch of owner/app#13 is in a fork, which mandor cannot push to",
        ),
    ],
)
def test_review_nothing_can_come_of_is_explained(
    revising: Path, change: Any, code: ErrorCode, reason: str
) -> None:
    _receive(revising, replace(REVIEWED, **change))
    assert _dispatch(revising) == []
    assert _operations(revising) == []
    assert _run(revising, "event", "list").splitlines()[1:] == [f"  {code}: {reason}"]


LIMIT = "revise was started as often for this as its max_runs allows (5); raise it to go on"


def _reviews(count: int, first: int = 1, **changes: Any) -> list[IncomingEvent]:
    numbers = range(first, first + count)
    return [replace(REVIEWED, delivery_id=f"review:{n}", **changes) for n in numbers]


@pytest.fixture
def answering(revising: Path, github: Any, monkeypatch: pytest.MonkeyPatch) -> Path:
    """The same installation, with a way to answer on GitHub."""
    settings = "{github: {credential_ref: 'env://MANDOR_GITHUB_TOKEN'}}"
    revising.write_text(f"{CONFIG}plugins: {{settings: {settings}}}\n")
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", TOKEN)
    for _ in range(14):
        github.add_issue("owner/app", Access("ada"))
    return revising


@pytest.fixture
def status_answering(answering: Path) -> Path:
    text = answering.read_text()
    answering.write_text(text.replace("  example:\n", "  example:\n    status_comments: true\n"))
    return answering


def test_status_comment_is_one_idempotent_comment_per_operation(
    status_answering: Path, github: Any
) -> None:
    [outcome] = _outcomes(status_answering, *_reviews(1, 1))
    assert outcome.operation_id
    [comment] = github.comments["owner/app", 13]
    assert f"Mandor operation `{outcome.operation_id}`" in comment["body"]
    assert "State: **queued**" in comment["body"]
    assert len(github.comments["owner/app", 13]) == 1


def test_status_comments_can_be_disabled_per_project(answering: Path, github: Any) -> None:
    [outcome] = _outcomes(answering, *_reviews(1, 1))
    assert outcome.operation_id
    assert github.comments.get(("owner/app", 13), []) == []


def test_reviews_do_not_go_round_in_circles(answering: Path, github: Any) -> None:
    _receive(answering, *_reviews(7))
    *started, sixth, seventh = _dispatch(answering)
    assert all(event.outcomes and event.outcomes[0].operation_id for event in started)
    refused = EventOutcome(workflow="revise", error=ErrorCode.RUN_LIMIT_REACHED, reason=LIMIT)
    assert (sixth.outcomes, seventh.outcomes) == ((refused,), (refused,))
    assert len(_operations(answering)) == 5
    shown = _run(answering, "event", "list").splitlines()[:2]
    assert shown[1] == f"  revise: RUN_LIMIT_REACHED: {LIMIT}"
    # Whoever reviews does not look at mandor, so it says so there, and does not repeat itself.
    [comment] = github.comments["owner/app", 13]
    assert comment["body"].startswith(f"Nothing was started: {LIMIT}.")
    audit = _run(answering, "audit", "show", comment["body"].split("mandor:")[1].split()[0])
    assert "create_comment succeeded, requested by github:octocat\n" in audit
    assert "    policy: mandor tells why it does nothing\n" in audit

    # Neither other work nor other workflows count, and an operator decides about every run.
    [other] = _outcomes(answering, *_reviews(1, 8, external_ref="owner/app#14"))
    assert other.operation_id
    assert _outcomes(answering)[0].operation_id
    run = ("workflow", "run", "revise", "--project", "example", "--input", "task=x")
    assert _run(answering, *run).startswith("op_")
    rule = _workflow(answering, "revise")
    rule.write_text(f"{rule.read_text()}max_runs: 6\n")
    [raised] = _outcomes(answering, *_reviews(1, 9))
    assert raised.operation_id
    assert len(github.comments["owner/app", 13]) == 1


def test_limit_holds_when_nobody_can_be_told(revising: Path, github: Any) -> None:
    # mandor has no way to sign in to GitHub here.
    rule = _workflow(revising, "revise")
    rule.write_text(f"{rule.read_text()}max_runs: 1\n")
    _receive(revising, *_reviews(3))
    outcomes = [event.outcomes and event.outcomes[0].error for event in _dispatch(revising)]
    assert outcomes == [None, *2 * [ErrorCode.RUN_LIMIT_REACHED]]
    assert github.comments == {}


def test_last_run_is_not_refused_after_a_crash(
    revising: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def die(repository: SqlEventRepository, *arguments: object) -> None:
        raise RuntimeError("killed")

    rule = _workflow(revising, "revise")
    rule.write_text(f"{rule.read_text()}max_runs: 1\n")
    _receive(revising, REVIEWED)
    with monkeypatch.context() as patch:
        patch.setattr(SqlEventRepository, "settle", die)
        with pytest.raises(RuntimeError, match="killed"):
            _dispatch(revising)
    [event] = _dispatch(revising)
    assert event.outcomes == (
        EventOutcome(workflow="revise", operation_id=_operations(revising)[0]),
    )


OUTSIDER = replace(LABELED, author_ref="github:stranger", author_is_trusted=False)
WHY = "github:stranger wrote this, and has no say in owner/app"


def test_text_of_an_outsider_waits_until_somebody_has_read_it(ready: Path) -> None:
    [outcome] = _outcomes(ready, OUTSIDER)
    operation, snapshot = _stored(ready, outcome.operation_id)
    assert operation.state is OperationState.AWAITING_APPROVAL
    status = _run(ready, "operation", "status", operation.operation_id)
    assert f"  waits because: {WHY}\n" in status
    approval = _run(ready, "approval", "list").split()[0]
    shown = _run(ready, "approval", "approve", approval, "--yes")
    assert f"\nreason: {WHY}\n" in shown
    # The whole prompt, so nothing gets past whoever decides.
    assert "\n".join(f"  {line}" for line in snapshot.prompt.splitlines()) in shown
    assert _stored(ready, outcome.operation_id)[0].state is OperationState.QUEUED
    audit = _run(ready, "audit", "show", operation.operation_id)
    assert f"policy: agent has role developer; an operator has to approve: {WHY}\n" in audit


def test_text_of_an_insider_is_worked_on_at_once(ready: Path) -> None:
    [outcome] = _outcomes(ready)
    assert _stored(ready, outcome.operation_id)[0].state is OperationState.QUEUED


@pytest.mark.parametrize(
    ("mode", "incoming", "state", "reason"),
    [
        ("none", OUTSIDER, OperationState.QUEUED, None),
        ("before_run", OUTSIDER, OperationState.AWAITING_APPROVAL, WHY),
        ("before_run", LABELED, OperationState.AWAITING_APPROVAL, None),
        ("untrusted", OUTSIDER, OperationState.AWAITING_APPROVAL, WHY),
        ("untrusted", LABELED, OperationState.QUEUED, None),
    ],
)
def test_workflow_decides_who_has_to_be_asked(
    ready: Path, mode: str, incoming: IncomingEvent, state: OperationState, reason: str | None
) -> None:
    rule = _workflow(ready)
    rule.write_text(f"{rule.read_text()}approval: {mode}\n")
    [outcome] = _outcomes(ready, incoming)
    operation, _ = _stored(ready, outcome.operation_id)
    assert operation.state is state
    status = _run(ready, "operation", "status", operation.operation_id)
    assert (f"  waits because: {reason}\n" in status) is (reason is not None)


def test_operator_who_starts_it_needs_no_approval(ready: Path) -> None:
    run = ("workflow", "run", "implement", "--project", "example", "--input", "task=x")
    operation, _ = _stored(ready, _run(ready, *run).strip())
    assert operation.state is OperationState.QUEUED


def test_label_without_a_branch_starts_from_the_default_one(ready: Path) -> None:
    _outcomes(ready)
    assert _claimed_branch(ready) is None


def _claimed_branch(config_file: Path) -> str | None:
    async def run() -> str | None:
        container = Container(config_file)
        async with container.worker() as worker:
            claim = await worker._leases.claim()
        assert claim is not None
        return claim.branch

    return asyncio.run(run())


def test_refused_workflow_does_not_stop_the_others(ready: Path) -> None:
    rule = _workflow(ready).read_text()
    _workflow(ready, "another").write_text(rule.replace("role: developer", "role: planner"))
    refused, started = _outcomes(ready)
    assert (refused.workflow, refused.error) == ("another", ErrorCode.AGENT_REQUIRED)
    assert (started.workflow, started.error) == ("implement", None)
    assert _operations(ready) == [started.operation_id]
    assert _run(ready, "event", "list").splitlines()[1:] == [
        "  another: AGENT_REQUIRED: name an agent: no agent has role planner in project example",
        f"  implement: {started.operation_id}",
    ]
    audit = _run(ready, "audit", "show", started.operation_id or "")
    assert "receive_event succeeded, requested by github:octocat" in audit
    assert "refused" not in audit


def test_ambiguous_agent_is_explained(ready: Path) -> None:
    ready.write_text(ready.read_text() + "      codex:\n        role: developer\n")
    [outcome] = _outcomes(ready)
    assert (outcome.error, outcome.operation_id) == (ErrorCode.AGENT_REQUIRED, None)
    assert "claude, codex have role developer" in _run(ready, "event", "list")


def test_failing_template_does_not_quote_the_issue(ready: Path) -> None:
    rule = _workflow(ready)
    rule.write_text(
        rule.read_text().replace("work_item.body }}", "work_item.body.format_map(1) }}")
    )
    [outcome] = _outcomes(ready, replace(LABELED, payload=replace(LABELED.payload, body="{top}")))
    assert outcome.error is ErrorCode.PROMPT_TEMPLATE_INVALID
    assert outcome.reason is not None
    assert outcome.reason.startswith("trigger input task cannot be rendered")
    assert "top" not in outcome.reason


def test_event_of_a_worker_that_died_starts_nothing_twice(
    ready: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def die(repository: SqlEventRepository, *arguments: object) -> None:
        raise RuntimeError("killed")

    _receive(ready, LABELED)
    with monkeypatch.context() as patch:
        patch.setattr(SqlEventRepository, "settle", die)
        with pytest.raises(RuntimeError, match="killed"):
            _dispatch(ready)
    [operation] = _operations(ready)
    [event] = _dispatch(ready)
    assert event.outcomes == (EventOutcome(workflow="implement", operation_id=operation),)
    assert _operations(ready) == [operation]
    assert _dispatch(ready) == []


def test_event_waits_until_the_workflows_can_be_read(ready: Path) -> None:
    rule = _workflow(ready)
    text = rule.read_text()
    rule.write_text(text.replace("role: developer", "rule: developer"))
    _receive(ready, LABELED)
    with pytest.raises(MandorError) as caught:
        _dispatch(ready)
    assert caught.value.code is ErrorCode.WORKFLOW_INVALID
    assert _run(ready, "event", "list").splitlines()[1:] == ["  waiting"]
    rule.write_text(text)
    [event] = _dispatch(ready)
    assert event.outcomes is not None
    assert _operations(ready) == [event.outcomes[0].operation_id]


def _wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "gave up waiting"
        time.sleep(0.1)


@pytest.fixture
def worker(ready: Path) -> Iterator[subprocess.Popen[str]]:
    command = [MANDOR, "--config", ready, "worker", "run"]
    process = subprocess.Popen(command, stderr=subprocess.PIPE, text=True)
    yield process
    process.kill()
    process.communicate()


def test_events_do_not_wait_for_a_running_agent(ready: Path, worker: subprocess.Popen[str]) -> None:
    started = ready.parent / "started"
    source = f"import pathlib, time; pathlib.Path({str(started)!r}).touch(); time.sleep(60)"
    profile = ready.parent / ".mandor" / "agent-profiles" / "claude.yaml"
    command = json.dumps([sys.executable, "-c", source])
    profile.write_text(f"version: 1\ncommand: {command}\ntimeout_minutes: 1\n")
    _receive(ready, LABELED)
    _wait_for(started.exists)
    rule = _workflow(ready)
    rule.write_text(rule.read_text() + "approval: before_run\n")
    _receive(ready, replace(LABELED, delivery_id="delivery-2"))
    _wait_for(lambda: _run(ready, "approval", "list") != "no pending approvals\n")
    waiting, running = _operations(ready)
    assert "  state: running\n" in _run(ready, "operation", "status", running)
    assert "  state: awaiting_approval\n" in _run(ready, "operation", "status", waiting)
    worker.terminate()
    _, log = worker.communicate(timeout=30)
    assert worker.returncode == 0
    entries = [json.loads(line) for line in log.splitlines()]
    handled = [entry for entry in entries if entry["event"] == "event_dispatched"]
    assert [entry["operations"] for entry in handled] == [[running], [waiting]]
    assert "Export" not in log


@pytest.fixture
def operated(status_answering: Path) -> Path:
    text = status_answering.read_text()
    status_answering.write_text(
        text.replace("  example:\n", '  example:\n    operators: ["github:Ada"]\n')
    )
    return status_answering


def _comment(number: int, line: str, by: str = "ada", **fields: Any) -> IncomingEvent:
    return replace(
        LABELED,
        event_type="github.issue_comment.created",
        actor_ref=f"github:{by}",
        delivery_id=f"comment:{number}",
        details={"comment": {"body": line}},
        before=LABELED.after,
        **{"occurred_at": datetime.now(UTC) + timedelta(minutes=1), **fields},
    )


def test_only_a_new_command_by_an_operator_can_decide_the_displayed_approval(
    operated: Path, github: Any
) -> None:
    [first] = _outcomes(operated, OUTSIDER)
    [second] = _outcomes(
        operated, replace(OUTSIDER, delivery_id="other", external_ref="owner/app#13")
    )
    [comment] = github.comments["owner/app", 12]
    original = comment["body"]
    assert WHY in original and "command:" in original and "prompt:" in original
    _receive(
        operated,
        _comment(1, "/mandor approve", "stranger"),
        _comment(2, "> /mandor approve"),
        _comment(3, "hello\n/mandor approve"),
    )
    ignored = _dispatch(operated)
    assert all(event.work_item_id is None for event in ignored)
    assert comment["body"] == original
    [early] = _outcomes(operated, _comment(4, "/mandor approve", occurred_at=LABELED.occurred_at))
    assert early.error is ErrorCode.APPROVAL_REQUIRED
    assert "Command refused" in comment["body"]
    assert _stored(operated, first.operation_id)[0].state is OperationState.AWAITING_APPROVAL
    [decision] = _outcomes(operated, _comment(5, "/mandor approve"))
    assert decision.operation_id == first.operation_id
    assert _stored(operated, first.operation_id)[0].state is OperationState.QUEUED
    assert _stored(operated, second.operation_id)[0].state is OperationState.AWAITING_APPROVAL
    assert "**queued**" in comment["body"]
    assert first.operation_id
    audit = _run(operated, "audit", "show", first.operation_id)
    assert "decide_approval approved, requested by github:ada" in audit
    assert "decided by an operator on github" in audit
    [denied] = _outcomes(operated, _comment(6, "/mandor reject", external_ref="owner/app#13"))
    assert _stored(operated, denied.operation_id)[0].state is OperationState.CANCELLED


@pytest.mark.parametrize("recover", [False, True])
def test_each_sub_issue_gets_its_own_approval_before_work_starts(
    operated: Path, github: Any, monkeypatch: pytest.MonkeyPatch, recover: bool
) -> None:
    rule = _workflow(operated)
    rule.write_text(rule.read_text() + "may_start: [issue-to-pr]\n")
    child_rule = _workflow(operated, "issue-to-pr")
    child_rule.write_text(child_rule.read_text() + "approval: before_run\n")
    [parent] = _outcomes(operated)
    assert parent.operation_id
    _claimed_branch(operated)
    monkeypatch.setenv("MANDOR_OPERATION", parent.operation_id)

    def start_child(title: str) -> str:
        url = _run(
            operated, "github", "issue", "--parent", "12", "--title", title, "--body-file", "-"
        )
        number = url.strip().rsplit("/", 1)[1]
        inputs = ("--input", f"issue=owner/app#{number}", "--input", f"title={title}")
        return _run(
            operated, "workflow", "run", "issue-to-pr", *inputs, "--input", "body=Add it"
        ).strip()

    async def restart() -> None:
        async with Container(operated).worker():
            pass

    with monkeypatch.context() as patch:
        if recover:
            # Simulate children created before their status deliveries were recorded.
            patch.setattr("mandor.storage.operations.queue_status", AsyncMock())
        first = start_child("CSV")
        second = start_child("PDF")
    if recover:
        _dispatch(operated)
        assert ("owner/app", 15) not in github.comments
        asyncio.run(restart())
    _dispatch(operated)
    [original] = github.comments["owner/app", 12]
    assert parent.operation_id in original["body"]
    for number, child, title in ((15, first, "CSV"), (16, second, "PDF")):
        [shown] = github.comments["owner/app", number]
        assert child in shown["body"] and f"Title: {title}" in shown["body"]
        assert "Waiting for an operator" in shown["body"]

    [early] = _outcomes(
        operated,
        _comment(
            1, "/mandor approve", external_ref="owner/app#15", occurred_at=LABELED.occurred_at
        ),
    )
    assert early.error is ErrorCode.APPROVAL_REQUIRED
    [decision] = _outcomes(operated, _comment(2, "/mandor approve", external_ref="owner/app#15"))
    assert decision.operation_id == first
    asyncio.run(restart())
    _dispatch(operated)
    assert _stored(operated, first)[0].state is OperationState.QUEUED
    assert _stored(operated, second)[0].state is OperationState.AWAITING_APPROVAL
    [updated] = github.comments["owner/app", 15]
    assert "**queued**" in updated["body"]
    [waiting] = github.comments["owner/app", 16]
    assert second in waiting["body"] and "**awaiting_approval**" in waiting["body"]


def test_child_on_the_same_work_item_replies_in_the_parents_thread(
    operated: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rule = _workflow(operated, "revise")
    rule.write_text(rule.read_text() + "may_start: [implement]\n")
    [parent] = _outcomes(operated, REVIEWED)
    assert parent.operation_id
    _claimed_branch(operated)
    monkeypatch.setenv("MANDOR_OPERATION", parent.operation_id)
    child = _run(operated, "workflow", "run", "implement", "--input", "task=x").strip()
    _dispatch(operated)
    comments = github.comments["owner/app", 13]
    assert len(comments) == 2
    assert any(child in comment["body"] for comment in comments)
    assert any(parent.operation_id in comment["body"] for comment in comments)


def test_private_parent_does_not_publish_a_child_prompt(
    operated: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    rule = _workflow(operated)
    rule.write_text(rule.read_text() + "may_start: [issue-to-pr]\n")
    child_rule = _workflow(operated, "issue-to-pr")
    child_rule.write_text(child_rule.read_text() + "approval: before_run\n")
    parent = _run(
        operated, "workflow", "run", "implement", "--project", "example", "--input", "task=x"
    ).strip()
    _claimed_branch(operated)
    _receive(operated, replace(LABELED, after=()))
    _dispatch(operated)
    monkeypatch.setenv("MANDOR_OPERATION", parent)
    inputs = ("--input", "issue=owner/app#12", "--input", "title=Private", "--input", "body=x")
    child = _run(operated, "workflow", "run", "issue-to-pr", *inputs).strip()
    assert _stored(operated, child)[0].work_item_id
    _dispatch(operated)
    assert not github.comments


def test_an_undelivered_or_truncated_prompt_cannot_be_approved(operated: Path, github: Any) -> None:
    route = "/repos/owner/app/issues/12/comments"
    github.answer("POST", route, 403)
    [start] = _outcomes(operated, OUTSIDER)
    assert not github.comments
    [refused] = _outcomes(operated, _comment(1, "/mandor approve"))
    assert refused.error is ErrorCode.APPROVAL_REQUIRED
    assert _stored(operated, start.operation_id)[0].state is OperationState.AWAITING_APPROVAL
    del github.answers["POST", route]
    github.lost.append(("POST", route))
    _dispatch(operated)
    _dispatch(operated)
    [shown] = github.comments["owner/app", 12]
    assert "Waiting for an operator" in shown["body"]
    long = replace(
        OUTSIDER,
        delivery_id="long",
        external_ref="owner/app#14",
        payload=replace(OUTSIDER.payload, body="x" * 66000),
    )
    _outcomes(operated, long)
    [shown] = github.comments["owner/app", 14]
    assert "Use the CLI" in shown["body"]
    [refused] = _outcomes(operated, _comment(2, "/mandor approve", external_ref="owner/app#14"))
    assert refused.error is ErrorCode.APPROVAL_REQUIRED


def test_a_revision_preserves_the_original_until_the_replacement_is_valid(operated: Path) -> None:
    [start] = _outcomes(operated, OUTSIDER)
    [refused] = _outcomes(operated, _comment(1, "/mandor revise don't change the API"))
    assert refused.error is ErrorCode.PROMPT_CONTEXT_INCOMPLETE
    assert _stored(operated, start.operation_id)[0].state is OperationState.AWAITING_APPROVAL
    prompt = operated.parent / ".mandor" / "prompts" / "implement.md"
    prompt.write_text(
        prompt.read_text().replace(
            "input:\n", "input:\n  feedback: {type: string, required: false}\n"
        )
        + "{{ input.feedback }}\n"
    )
    [accepted] = _outcomes(operated, _comment(2, "/mandor revise don't change the API"))
    old, original = _stored(operated, start.operation_id)
    new, revised = _stored(operated, accepted.operation_id)
    assert old.state is OperationState.CANCELLED
    assert new.state is OperationState.AWAITING_APPROVAL
    assert old.work_item_id == new.work_item_id
    assert revised.inputs == {**original.inputs, "feedback": "don't change the API"}


def test_comment_run_is_deduplicated_and_preserves_outsider_approval(operated: Path) -> None:
    command = _comment(
        1, "/mandor run implement", author_is_trusted=False, author_ref="github:guest"
    )
    [outcome] = _outcomes(operated, command)
    assert _stored(operated, outcome.operation_id)[0].state is OperationState.AWAITING_APPROVAL

    async def replay() -> None:
        async with Container(operated).application() as application:
            assert await application.events.receive("github", command, "again") is None

    asyncio.run(replay())
    assert len(_operations(operated)) == 1
    [stopped] = _outcomes(operated, _comment(2, "/mandor stop"))
    assert _stored(operated, stopped.operation_id)[0].state is OperationState.CANCELLED
    [review] = _outcomes(
        operated,
        _comment(3, "/mandor review reviewer", external_ref="owner/app#14", branch="fix/14"),
    )
    assert _stored(operated, review.operation_id)[1].inputs["profile"] == "reviewer"


def test_a_stop_replayed_after_a_crash_only_cancels_one_operation(
    operated: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def die(repository: SqlEventRepository, *arguments: object) -> None:
        raise RuntimeError("killed")

    [first] = _outcomes(operated)
    [second] = _outcomes(operated, _comment(1, "/mandor run implement"))
    _receive(operated, _comment(2, "/mandor stop"))
    with monkeypatch.context() as patch:
        patch.setattr(SqlEventRepository, "settle", die)
        with pytest.raises(RuntimeError, match="killed"):
            _dispatch(operated)
    [event] = _dispatch(operated)
    assert event.outcomes and event.outcomes[0].operation_id == second.operation_id
    assert _stored(operated, second.operation_id)[0].state is OperationState.CANCELLED
    assert _stored(operated, first.operation_id)[0].state is OperationState.QUEUED


def test_retry_after_expiry_cannot_skip_approval_and_all_attempts_count(operated: Path) -> None:
    rule = _workflow(operated)
    rule.write_text(rule.read_text() + "max_runs: 2\n")
    [start] = _outcomes(operated, OUTSIDER)

    class Later:
        def now(self) -> datetime:
            return datetime.now(UTC) + timedelta(days=8)

    async def expire() -> None:
        container = Container(operated)
        container.clock = Later()
        async with container.application() as application:
            await application.events.receive("github", _comment(1, "/mandor approve"), "expired")
            event = await application.events.dispatch()
            assert (
                event and event.outcomes and event.outcomes[0].error is ErrorCode.APPROVAL_REQUIRED
            )
        async with container.worker() as worker:
            assert await worker._leases.claim() is None

    asyncio.run(expire())
    assert _stored(operated, start.operation_id)[0].state is OperationState.FAILED
    [other] = _outcomes(operated, _comment(2, "/mandor run implement"))
    [cancelled] = _outcomes(operated, _comment(3, "/mandor stop"))
    assert cancelled.operation_id == other.operation_id
    [limit] = _outcomes(operated, _comment(4, "/mandor run implement"))
    assert limit.error is ErrorCode.RUN_LIMIT_REACHED
    [retry] = _outcomes(operated, _comment(5, "/mandor retry"))
    assert retry.operation_id == start.operation_id
    assert _stored(operated, retry.operation_id)[0].state is OperationState.AWAITING_APPROVAL


def test_migration_keeps_existing_approvals_private(
    ready: Path, migrate_down: Callable[[Path, str], None]
) -> None:
    [start] = _outcomes(ready, OUTSIDER)
    migrate_down(load_config(ready).database_path, "0016")
    _run(ready, "db", "migrate")

    async def read() -> None:
        async with Container(ready).application() as application:
            [pending] = await application.approvals.pending()
            assert pending.operation.operation_id == start.operation_id
            assert pending.approval.displayed_at is None

    asyncio.run(read())
    [refused] = _outcomes(ready, _comment(1, "/mandor approve"))
    assert refused.error is ErrorCode.PROJECT_ACCESS_DENIED
