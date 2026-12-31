import asyncio
from collections.abc import Awaitable, Callable
from dataclasses import replace
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.caller import Caller
from mandor.core.clock import SystemClock
from mandor.core.ids import RandomIdGenerator
from mandor.core.operations.model import OperationState, PromptSnapshot, transition
from mandor.core.operations.start import OperationStart, StartOperation
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.storage.database import open_engine
from mandor.storage.operations import SqlSnapshotRepository
from mandor.storage.unit_of_work import SqlUnitOfWork

COMMAND = StartOperation(
    workflow="implement",
    project="example",
    inputs={"task": "private words"},
    idempotency_key="key",
)
CALLER = Caller("tester", "cor_1")


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _run(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _start(config_file: Path, *arguments: str, task: str = "fix it") -> str:
    run = ("workflow", "run", "implement", "--project", "example", "--input", f"task={task}")
    return _run(config_file, *run, *arguments).strip()


def _with_database[T](config_file: Path, read: Callable[[SqlUnitOfWork], Awaitable[T]]) -> T:
    async def run() -> T:
        engine = open_engine(load_config(config_file).database_path)
        async with SqlUnitOfWork(engine) as uow:
            result = await read(uow)
        await engine.dispose()
        return result

    return asyncio.run(run())


def _snapshot(config_file: Path, operation_id: str) -> PromptSnapshot:
    snapshot = _with_database(config_file, lambda uow: uow.snapshots.find(operation_id))
    assert snapshot is not None
    return snapshot


def _start_results(config_file: Path) -> list[tuple[str, str | None]]:
    """Return result and error of every audited attempt to start an operation."""
    records = _with_database(config_file, lambda uow: uow.audit.list())
    return [(r.result, r.error) for r in records if r.command == "start_operation"]


def _handle(config_file: Path, *commands: StartOperation) -> list[str]:
    async def run() -> list[str]:
        async with Container(config_file).application() as application:
            return [
                (await application.operation_start.start(c, CALLER)).operation_id for c in commands
            ]

    return asyncio.run(run())


@pytest.fixture
def ready(tmp_path: Path) -> Path:
    path = tmp_path / "mandor.yaml"
    _run(path, "init")
    head, example = path.read_text().split("# projects:\n")
    path.write_text(f"{head}projects:\n{example.replace('# ', '')}")
    _run(path, "db", "migrate")
    _run(path, "agent", "register", "claude", "--client", "claude-code")
    return path


def test_started_operation_is_queued_with_its_whole_history(ready: Path) -> None:
    operation = _start(ready)
    status = _run(ready, "operation", "status", operation)
    assert status.startswith(f"{operation}\n  state: queued\n  project: example\n")
    assert "  repository: app\n  agent: claude\n  workflow: implement\n" in status
    assert "error" not in status
    lines = _run(ready, "audit", "show", operation).splitlines()
    assert [line.split("  state ")[1] for line in lines[:4]] == [
        "- -> requested",
        "requested -> authorized",
        "authorized -> planned",
        "planned -> queued",
    ]
    assert "  start_operation succeeded, requested by " in lines[4]
    assert "    policy: agent has role developer" in lines


def test_workflow_children_are_limited_and_shown(
    ready: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    rule = ready.parent / ".mandor/workflow-rules/implement.yaml"
    rule.write_text(rule.read_text() + "may_start: [implement, feature]\n")
    parent = _start(ready)
    rule.write_text(rule.read_text().replace("feature]", "feature, issue-to-pr]"))

    async def running(uow: SqlUnitOfWork) -> None:
        operation = await uow.operations.oldest_queued((), ())
        assert operation
        await uow.operations.save(
            transition(operation, OperationState.RUNNING, SystemClock().now())
        )
        await uow.commit()

    monkeypatch.setenv("MANDOR_OPERATION", parent)

    def refused(*args: str) -> None:
        assert _invoke(ready, "workflow", "run", *args).stderr.startswith("PROJECT_ACCESS_DENIED:")

    refused("implement", "--input", "task=x")
    _with_database(ready, running)
    refused("issue-to-pr")
    refused("implement", "--project", "other", "--input", "task=x")
    first = _start(ready)
    second = _run(ready, "workflow", "run", "feature", "--input", "task=y").strip()
    status = _run(ready, "operation", "status", parent)
    assert first != second and first in status and second in status
    assert f"  parent: {parent}\n" in _run(ready, "operation", "status", first)
    for number in range(8):
        _start(ready, task=str(number))
    assert _start(ready) == first
    refused("implement", "--input", "task=eleven")
    _run(ready, "operation", "cancel", parent)
    assert "state: queued" in _run(ready, "operation", "status", first)
    _with_database(ready, running)
    monkeypatch.setenv("MANDOR_OPERATION", first)
    refused("implement", "--input", "task=grandchild")


def test_existing_operation_survives_workflow_migration(
    ready: Path, migrate_down: Callable[[Path, str], None]
) -> None:
    operation = _start(ready)
    migrate_down(load_config(ready).database_path, "0021")
    assert "0022" in _run(ready, "db", "migrate")
    assert _snapshot(ready, operation).may_start == ()
    assert "parent:" not in _run(ready, "operation", "status", operation)


def test_file_content_reaches_the_prompt_unchanged(ready: Path) -> None:
    content = "keep {{ operation.id }}\r\n{% raw %} $(touch x) é\n"
    task = ready.parent / "task.md"
    task.write_bytes(content.encode())
    run = ("operation", "start", "--workflow", "implement", "--project", "example")
    operation = _run(ready, *run, "--input-file", f"task={task}").strip()
    snapshot = _snapshot(ready, operation)
    assert snapshot.prompt == (
        "Work only in the current folder. Do not push.\n\n"
        f"Work on this task in the app repository of example:\n\n{content}\n"
    )
    assert snapshot.inputs == {"task": content}


def test_later_edits_do_not_change_the_snapshot(ready: Path) -> None:
    operation = _start(ready)
    before = _snapshot(ready, operation)
    assert before.command[:2] == ("claude", "-p")
    folder = ready.parent / ".mandor"
    for name, old, new in (
        ("prompts/implement.md", "Work on", "Ignore"),
        ("workflow-rules/implement.yaml", "engine: builtin\n", ""),
        ("agent-profiles/claude.yaml", "timeout_minutes: 60", "timeout_minutes: 5"),
    ):
        file = folder / name
        file.write_text(file.read_text().replace(old, new))
    after = _snapshot(ready, _start(ready))
    assert _snapshot(ready, operation) == before
    assert after.timeout_minutes == 5
    assert after.workflow_digest != before.workflow_digest
    assert after.template_digest != before.template_digest
    assert after.profile_digest != before.profile_digest


@pytest.mark.parametrize(
    ("arguments", "code", "named"),
    [
        (("--project", "example"), "PROMPT_CONTEXT_INCOMPLETE", "task"),
        (("--project", "example", "--input", "task=x", "--input", "tusk=y"),
         "PROMPT_CONTEXT_INCOMPLETE", "tusk"),
        (("--input", "task=x"), "PROJECT_CONTEXT_REQUIRED", "project"),
        (("--agent", "claude", "--input", "task=x"), "PROJECT_CONTEXT_REQUIRED", "project"),
        (("--project", "example", "--agent", "codex", "--input", "task=x"),
         "PROJECT_ACCESS_DENIED", "codex"),
    ],
)  # fmt: skip
def test_refused_request_leaves_one_audit_record(
    ready: Path, arguments: tuple[str, ...], code: str, named: str
) -> None:
    _run(ready, "agent", "register", "codex", "--client", "codex")
    result = _invoke(ready, "workflow", "run", "implement", *arguments)
    assert result.exit_code == 1
    assert result.stderr.startswith(f"{code}: ")
    assert named in result.stderr
    assert _run(ready, "operation", "list") == "no operations\n"
    assert _start_results(ready) == [("refused", code)]


def test_unknown_workflow_is_refused_and_audited(ready: Path) -> None:
    result = _invoke(ready, "workflow", "run", "absent", "--project", "example")
    assert result.stderr.startswith("WORKFLOW_NOT_FOUND: ")
    assert _start_results(ready) == [("refused", "WORKFLOW_NOT_FOUND")]


def test_agent_without_a_profile_is_refused(ready: Path) -> None:
    (ready.parent / ".mandor" / "agent-profiles" / "claude.yaml").unlink()
    result = _invoke(
        ready, "workflow", "run", "implement", "--project", "example", "--input", "task=x"
    )
    assert result.stderr.startswith("RUNNER_UNAVAILABLE: ")
    assert "agent-profiles/claude.yaml" in result.stderr


def test_default_project_is_used_until_the_role_is_gone(ready: Path) -> None:
    _run(ready, "project", "set-default", "claude", "example")
    run = ("workflow", "run", "implement", "--agent", "claude", "--input", "task=x")
    _run(ready, *run)
    ready.write_text(ready.read_text().replace("role: developer", "role: reviewer"))
    assert _invoke(ready, *run).stderr.startswith("PROJECT_ACCESS_DENIED: ")


def test_same_key_starts_one_operation(ready: Path) -> None:
    first, second = _handle(ready, COMMAND, COMMAND)
    assert first == second
    assert len(_run(ready, "operation", "list").splitlines()) == 1
    with pytest.raises(MandorError) as caught:
        _handle(ready, replace(COMMAND, inputs={"task": "something else"}))
    assert caught.value.code is ErrorCode.IDEMPOTENCY_CONFLICT
    assert len(_run(ready, "operation", "list").splitlines()) == 1


def test_failure_halfway_leaves_nothing(ready: Path) -> None:
    class BrokenSnapshots(SqlSnapshotRepository):
        def add(self, snapshot: PromptSnapshot) -> None:
            raise RuntimeError("disk full")

    class BrokenUnitOfWork(SqlUnitOfWork):
        async def __aenter__(self) -> "BrokenUnitOfWork":
            self.snapshots = BrokenSnapshots(self._session)
            return self

    async def run() -> None:
        engine = open_engine(load_config(ready).database_path)
        definitions = await Container(ready).load_definitions()

        async def load() -> Any:
            return definitions

        operations = OperationStart(
            partial(BrokenUnitOfWork, engine), load, SystemClock(), RandomIdGenerator()
        )
        try:
            await operations.start(COMMAND, CALLER)
        finally:
            await engine.dispose()

    _run(ready, "project", "list")
    with pytest.raises(RuntimeError, match="disk full"):
        asyncio.run(run())
    assert _run(ready, "operation", "list") == "no operations\n"


def test_input_content_is_not_in_the_audit_log(ready: Path) -> None:
    operation = _start(ready, task="private words")
    _invoke(ready, "workflow", "run", "implement", "--input", "task=private words")
    records = _with_database(ready, lambda uow: uow.audit.list())
    assert len(records) >= 3
    assert "private" not in repr(records)
    assert "private" not in _run(ready, "audit", "show", operation)


def test_newest_operation_is_listed_first(ready: Path) -> None:
    older, newer = _start(ready), _start(ready)
    lines = _run(ready, "operation", "list").splitlines()
    assert [line.split()[0] for line in lines] == [newer, older]
    assert lines[0].split()[1:5] == ["queued", "example", "implement", "claude"]
    assert _run(ready, "operation", "list", "--state", "queued").splitlines() == lines
    assert _run(ready, "operation", "list", "--state", "running") == "no operations\n"
    assert _run(ready, "operation", "list", "--project", "other") == "no operations\n"


def test_list_stops_at_twenty(ready: Path) -> None:
    started = _handle(ready, *(replace(COMMAND, idempotency_key=f"key{n}") for n in range(21)))
    lines = _run(ready, "operation", "list").splitlines()
    assert [line.split()[0] for line in lines] == started[:0:-1]


@pytest.mark.parametrize("command", [("operation", "status"), ("audit", "show")])
def test_unknown_operation_is_reported(ready: Path, command: tuple[str, str]) -> None:
    result = _invoke(ready, *command, "op_absent")
    assert result.exit_code == 1
    assert result.stderr.startswith("OPERATION_NOT_FOUND: ")


@pytest.mark.parametrize(
    "arguments",
    [
        ("--input", "task"),
        ("--input", "=x"),
        ("--input", "task=x", "--input", "task=y"),
        ("--input-file", "task=/nonexistent/file"),
    ],
)
def test_malformed_option_is_a_usage_error(ready: Path, arguments: tuple[str, ...]) -> None:
    assert _invoke(ready, "workflow", "run", "implement", *arguments).exit_code == 2


@pytest.mark.parametrize("field", ["issue", "title", "body"])
def test_triage_needs_all_issue_fields(ready: Path, field: str) -> None:
    inputs = {"issue": "owner/app#12", "title": "Example", "body": "Text"}
    del inputs[field]
    with pytest.raises(MandorError) as caught:
        _handle(ready, replace(COMMAND, workflow="triage", inputs=inputs))
    assert caught.value.code == ErrorCode.PROMPT_CONTEXT_INCOMPLETE
    assert caught.value.details["fields"] == [field]
