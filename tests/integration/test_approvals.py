import asyncio
import os
import pty
import subprocess
import sys
from collections.abc import Awaitable, Callable
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from places import RULES
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.caller import Caller, agent_caller
from mandor.core.clock import SystemClock
from mandor.core.ids import RandomIdGenerator
from mandor.core.operations.model import Operation
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import OperationLeases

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


class LaterClock(SystemClock):
    def __init__(self, days: float) -> None:
        self._offset = timedelta(days=days)

    def now(self) -> datetime:
        return super().now() + self._offset


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _run(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _start(config_file: Path) -> tuple[str, str]:
    """Return the operation and the approval it waits for."""
    run = ("workflow", "run", "implement", "--project", "example", "--input", "task=private words")
    operation = _run(config_file, *run).strip()
    return operation, _pending(config_file)


def _pending(config_file: Path) -> str:
    return _run(config_file, "approval", "list").split()[0]


def _state(config_file: Path, operation: str) -> str:
    return _run(config_file, "operation", "status", operation).splitlines()[1].split(": ")[1]


def _with_database[T](config_file: Path, use: Callable[[UnitOfWorkFactory], Awaitable[T]]) -> T:
    async def run() -> T:
        engine = open_engine(load_config(config_file).database_path)
        try:
            return await use(partial(SqlUnitOfWork, engine))
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _decide(
    config_file: Path, approval: str, *decisions: bool, days: float = 0
) -> list[Operation | BaseException]:
    async def run() -> list[Operation | BaseException]:
        container = Container(config_file)
        container.clock = LaterClock(days)
        async with container.application() as application:
            decide = partial(application.approvals.decide, approval, channel="cli")
            caller = Caller("tester", "cor_1")
            pending = [decide(approve, caller) for approve in decisions]
            return await asyncio.gather(*pending, return_exceptions=True)

    return asyncio.run(run())


def _claim(config_file: Path, days: float = 0) -> bool:
    """Do what an idle worker does, and tell whether it found work."""

    async def use(unit_of_work: UnitOfWorkFactory) -> bool:
        clock, ids = LaterClock(days), RandomIdGenerator()
        runner = LocalRunner(config_file.parent / "var", os.environ)
        leases = OperationLeases(
            unit_of_work, clock, ids, requester="worker", runner=runner, rules=RULES
        )
        return await leases.claim() is not None

    return _with_database(config_file, use)


@pytest.fixture
def ready(tmp_path: Path) -> Path:
    path = tmp_path / "mandor.yaml"
    _run(path, "init")
    path.write_text(CONFIG)
    rule = tmp_path / ".mandor" / "workflow-rules" / "implement.yaml"
    rule.write_text(rule.read_text() + "approval: before_run\n")
    _run(path, "db", "migrate")
    _run(path, "agent", "register", "claude", "--client", "claude-code")
    return path


def test_operation_waits_until_it_is_approved(ready: Path) -> None:
    operation, approval = _start(ready)
    status = _run(ready, "operation", "status", operation)
    assert "  state: awaiting_approval\n" in status
    assert f"mandor approval approve {approval}" in status
    assert not _claim(ready)
    shown = _run(ready, "approval", "approve", approval, "--yes")
    assert "command: claude -p --permission-mode acceptEdits" in shown
    assert "  private words\n" in shown
    assert _state(ready, operation) == "queued"
    assert _run(ready, "approval", "list") == "no pending approvals\n"
    audit = _run(ready, "audit", "show", operation)
    assert "decide_approval approved, requested by " in audit
    assert "input: sha256:" in audit
    assert "private" not in audit
    assert _claim(ready)


def test_rejected_operation_is_cancelled(ready: Path) -> None:
    operation, approval = _start(ready)
    _run(ready, "approval", "reject", approval)
    assert _state(ready, operation) == "cancelled"
    assert not _claim(ready)
    result = _invoke(ready, "approval", "approve", approval, "--yes")
    assert result.stderr.startswith("STATE_TRANSITION_INVALID: ")
    assert _state(ready, operation) == "cancelled"


def test_only_one_of_two_decisions_counts(ready: Path) -> None:
    operation, approval = _start(ready)
    results = _decide(ready, approval, True, False)
    winners = [result for result in results if isinstance(result, Operation)]
    losers = [result for result in results if isinstance(result, MandorError)]
    assert len(winners) == 1
    assert [error.code for error in losers] == [ErrorCode.STATE_TRANSITION_INVALID]
    assert _state(ready, operation) == winners[0].state


@pytest.mark.parametrize("found_by", ["approver", "worker"])
def test_expired_approval_has_to_be_asked_for_again(ready: Path, found_by: str) -> None:
    operation, approval = _start(ready)
    assert not _claim(ready, days=6.9)
    assert _state(ready, operation) == "awaiting_approval"
    if found_by == "worker":
        assert not _claim(ready, days=7)
    [result] = _decide(ready, approval, True, days=7)
    assert isinstance(result, MandorError)
    status = _run(ready, "operation", "status", operation)
    assert "  state: failed\n" in status
    assert "error: APPROVAL_REQUIRED: " in status
    assert "(retryable)" in status
    assert "waits for approval" in _run(ready, "operation", "resume", operation)
    assert _pending(ready) != approval
    assert not _claim(ready)
    _run(ready, "approval", "approve", _pending(ready), "--yes")
    assert _claim(ready)


def test_cancel_ends_the_approval_too(ready: Path) -> None:
    operation, approval = _start(ready)
    _run(ready, "operation", "cancel", operation)
    assert _run(ready, "approval", "list") == "no pending approvals\n"
    [result] = _decide(ready, approval, True)
    assert isinstance(result, MandorError)
    assert _state(ready, operation) == "cancelled"


def test_resume_does_not_replace_a_decision(ready: Path) -> None:
    operation, _ = _start(ready)
    result = _invoke(ready, "operation", "resume", operation)
    assert result.stderr.startswith("APPROVAL_REQUIRED: ")
    assert _state(ready, operation) == "awaiting_approval"


def test_approver_sees_the_snapshot_and_not_the_file(ready: Path) -> None:
    operation, approval = _start(ready)

    async def read(unit_of_work: UnitOfWorkFactory) -> str:
        uow: UnitOfWork
        async with unit_of_work() as uow:
            snapshot = await uow.snapshots.find(operation)
            assert snapshot is not None
            return snapshot.prompt

    prompt = ready.parent / ".mandor" / "prompts" / "implement.md"
    prompt.write_text(prompt.read_text().replace("Work on this task", "Something else"))
    shown = _run(ready, "approval", "approve", approval, "--yes")
    lines = [line[2:] for line in shown.split("prompt:\n")[1].splitlines()[:-1]]
    assert lines == _with_database(ready, read).splitlines()


def test_nothing_is_approved_without_a_terminal(ready: Path) -> None:
    operation, approval = _start(ready)
    result = CliRunner().invoke(
        app, ["--config", str(ready), "approval", "approve", approval], input="y\n"
    )
    assert result.exit_code == 1
    assert "APPROVAL_REQUIRED: cannot ask" in result.stderr
    assert _state(ready, operation) == "awaiting_approval"


@pytest.mark.parametrize(("answer", "state"), [(b"y\n", "queued"), (b"n\n", "awaiting_approval")])
def test_answer_in_a_terminal_decides(ready: Path, answer: bytes, state: str) -> None:
    operation, approval = _start(ready)
    ours, theirs = pty.openpty()
    mandor = Path(sys.executable).parent / "mandor"
    command = [mandor, "--config", ready, "approval", "approve", approval]
    os.write(ours, answer)
    subprocess.run(command, stdin=theirs, capture_output=True, timeout=30)
    os.close(ours)
    os.close(theirs)
    assert _state(ready, operation) == state


@pytest.mark.parametrize("command", [("approve", "--yes"), ("reject",)])
def test_unknown_approval_is_reported(ready: Path, command: tuple[str, ...]) -> None:
    result = _invoke(ready, "approval", command[0], "apr_absent", *command[1:])
    assert result.stderr.startswith("APPROVAL_NOT_FOUND: ")


def test_agent_cannot_decide(ready: Path) -> None:
    operation, approval = _start(ready)

    async def decide() -> None:
        async with Container(ready).application() as application:
            caller = agent_caller("claude", "cor_1")
            await application.approvals.decide(approval, True, caller, channel="mcp")

    with pytest.raises(MandorError) as caught:
        asyncio.run(decide())
    assert caught.value.code is ErrorCode.PROJECT_ACCESS_DENIED
    assert _state(ready, operation) == "awaiting_approval"
    assert _pending(ready) == approval
