"""From a stored event to the operations it starts."""

import asyncio
import json
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.events.model import Event, EventOutcome
from mandor.core.operations.model import Operation, PromptSnapshot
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
    rule.write_text(rule.read_text().replace("approval: none", "approval: before_run"))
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
