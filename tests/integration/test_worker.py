import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import Awaitable, Callable, Iterator
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from places import RULES
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.clock import SystemClock
from mandor.core.ids import RandomIdGenerator
from mandor.log import open_log
from mandor.plugins.builtin import BuiltinWorkflowEngine
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.sdk import ErrorCode, MandorError, PluginContext
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import LeaseLost, OperationLeases
from mandor.worker.lock import hold_worker_lock, is_worker_alive
from mandor.worker.loop import Worker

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

CONTEXT = PluginContext(data_path=Path(), config_path=Path(), environment={})
WRITE_RESULT = "import sys; open('result', 'w').write(sys.stdin.read())"
# Reports its process ID and how it treats Ctrl-C, then never ends by itself.
WAIT = """
import os, signal, time
default = signal.getsignal(signal.SIGINT) in (signal.SIG_DFL, signal.default_int_handler)
print(os.getpid(), default, flush=True)
open("started", "w").close()
time.sleep(60)
"""


class JumpingClock(SystemClock):
    offset = timedelta()

    def now(self) -> datetime:
        return super().now() + self.offset


async def _no_events() -> None:
    return None


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _run(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _start(config_file: Path, task: str = "fix it") -> str:
    run = ("workflow", "run", "implement", "--project", "example", "--input", f"task={task}")
    return _run(config_file, *run).strip()


def _state(config_file: Path, operation: str) -> str:
    return _run(config_file, "operation", "status", operation).splitlines()[1].split(": ")[1]


def _agent(config_file: Path, source: str) -> None:
    """Replace what the agent does, also for operations that are already queued."""
    (config_file.parent / "agent.py").write_text(source)


def _setup(config_file: Path, source: str) -> None:
    text = config_file.read_text().split("        setup:")[0].split("    agents:")[0]
    command = json.dumps([sys.executable, "-c", source])
    agents = "    agents:\n" + CONFIG.split("    agents:\n")[1]
    config_file.write_text(f"{text}        setup: {command}\n{agents}")


def _worktree(config_file: Path, operation: str) -> Path:
    return config_file.parent / "var" / "worktrees" / operation


def _wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "gave up waiting"
        time.sleep(0.05)


def _is_running(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return state.stdout.strip()[:1] not in ("", "Z")


def _with_leases[T](
    config_file: Path,
    use: Callable[[OperationLeases], Awaitable[T]],
    clock: SystemClock | None = None,
) -> T:
    async def run() -> T:
        engine = open_engine(load_config(config_file).database_path)
        try:
            unit_of_work = partial(SqlUnitOfWork, engine)
            clock_used = clock or SystemClock()
            ids = RandomIdGenerator()
            return await use(
                OperationLeases(
                    unit_of_work,
                    clock_used,
                    ids,
                    requester="tester",
                    runner=LocalRunner(load_config(config_file).data_path, os.environ),
                    rules=RULES,
                )
            )
        finally:
            await engine.dispose()

    return asyncio.run(run())


def _stored_pid(config_file: Path) -> int | None:
    """Return the process of the only operation that runs."""
    [run] = _with_leases(config_file, lambda leases: leases.held())
    return run.pid


def _work(
    config_file: Path,
    *,
    meanwhile: Callable[[], None] = lambda: None,
    clock: SystemClock | None = None,
) -> None:
    """Run a worker with short intervals until `meanwhile` returned and nothing is queued."""

    async def use(leases: OperationLeases) -> None:
        runner = LocalRunner(load_config(config_file).data_path, os.environ, grace_seconds=1)
        engines = {"builtin": BuiltinWorkflowEngine(CONTEXT)}
        worker = Worker(leases, _no_events, runner, engines, open_log(), heartbeat_seconds=0.1)
        stop = asyncio.Event()

        def wait_until_idle() -> None:
            meanwhile()
            for state in ("queued", "running"):
                listing = ("operation", "list", "--state", state)
                _wait_for(lambda listing=listing: _run(config_file, *listing) == "no operations\n")

        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(worker.run(stop))
            try:
                await asyncio.to_thread(wait_until_idle)
            finally:
                stop.set()

    _with_leases(config_file, use, clock)


@pytest.fixture
def ready(tmp_path: Path) -> Path:
    """An installation whose agent runs `agent.py` in a clone without `origin`."""
    clone = tmp_path / "clone"
    options = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", clone], check=True)
    commit = ("commit", "--quiet", "--allow-empty", "--message", "first")
    subprocess.run(["git", *options, *commit], cwd=clone, check=True)
    path = tmp_path / "mandor.yaml"
    _run(path, "init")
    path.write_text(CONFIG)
    command = json.dumps([sys.executable, str(tmp_path / "agent.py")])
    profile = f"version: 1\ncommand: {command}\ntimeout_minutes: 1\n"
    (tmp_path / ".mandor" / "agent-profiles" / "claude.yaml").write_text(profile)
    _agent(path, WRITE_RESULT)
    _run(path, "db", "migrate")
    _run(path, "agent", "register", "claude", "--client", "claude-code")
    return path


@pytest.fixture
def spawn(ready: Path) -> Iterator[Callable[[], subprocess.Popen[str]]]:
    """Start real worker processes, with Ctrl-C ignored as in the background of a script."""
    mandor = Path(sys.executable).parent / "mandor"
    processes: list[subprocess.Popen[str]] = []

    def start() -> subprocess.Popen[str]:
        command = ["sh", "-c", 'trap "" INT; exec "$0" "$@"', mandor, "--config", ready]
        worker = subprocess.Popen(
            [*command, "worker", "run"], stderr=subprocess.PIPE, text=True, start_new_session=True
        )
        processes.append(worker)
        return worker

    yield start
    for process in processes:
        process.kill()
        process.communicate()


def test_agent_works_in_the_worktree_and_status_shows_the_result(ready: Path) -> None:
    operation = _start(ready, "private words")
    _work(ready)
    worktree = _worktree(ready, operation)
    assert "private words" in (worktree / "result").read_text()
    status = _run(ready, "operation", "status", operation)
    assert "  state: succeeded\n" in status
    assert f"  worktree: {worktree}\n  branch: mandor/{operation}\n" in status
    assert "  commits: 0\n  uncommitted files: 1\n    ?? result\n" in status
    assert f"  log: {ready.parent / 'var' / 'logs' / operation}.log\n" in status
    assert "  next: the agent finished without an error; check its work" in status


def test_operations_run_in_the_order_they_were_started(ready: Path) -> None:
    order = ready.parent / "order"
    _agent(
        ready, f"import os; open({str(order)!r}, 'a').write(os.path.basename(os.getcwd()) + ' ')"
    )
    started = [_start(ready) for _ in range(3)]
    _work(ready)
    assert order.read_text().split() == started


def test_unreadable_workflows_are_reported_once(
    ready: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr("mandor.worker.loop._IDLE_SECONDS", 0)
    problems = iter(["broken", "broken", "still broken"])

    async def use(leases: OperationLeases) -> None:
        stop = asyncio.Event()

        async def dispatch() -> None:
            if problem := next(problems, None):
                raise MandorError(ErrorCode.WORKFLOW_INVALID, problem)
            stop.set()

        runner = LocalRunner(load_config(ready).data_path, os.environ)
        await Worker(leases, dispatch, runner, {}, open_log()).run(stop)

    _with_leases(ready, use)
    entries = [json.loads(line) for line in capsys.readouterr().err.splitlines()]
    waits = [entry["reason"] for entry in entries if entry["event"] == "event_waits"]
    assert waits == ["broken", "still broken"]


def test_second_worker_is_refused(ready: Path) -> None:
    operation = _start(ready)
    data = load_config(ready).data_path
    assert not is_worker_alive(data)
    with hold_worker_lock(data):
        assert is_worker_alive(data)
        result = _invoke(ready, "worker", "run")
    assert not is_worker_alive(data)
    assert result.exit_code == 1
    assert result.stderr.startswith("RUNNER_UNAVAILABLE: another worker is already running")
    assert _state(ready, operation) == "queued"


@pytest.mark.parametrize("cancelled", [False, True])
def test_next_worker_cleans_up_after_a_killed_one(
    ready: Path, spawn: Callable[[], subprocess.Popen[str]], cancelled: bool
) -> None:
    _agent(ready, WAIT)
    operation = _start(ready)
    worktree = _worktree(ready, operation)
    worker = spawn()
    # The agent can be faster than the worker, which stores the process it has to be found by.
    _wait_for(lambda: (worktree / "started").exists() and _stored_pid(ready) is not None)
    worker.kill()
    worker.wait()
    status = _run(ready, "operation", "status", operation)
    agent = int(status.splitlines()[-1].split()[0])
    assert "  state: running\n" in status
    assert _is_running(agent)
    if cancelled:
        _run(ready, "operation", "cancel", operation)
    _work(ready)
    assert not _is_running(agent)
    if cancelled:
        assert _state(ready, operation) == "cancelled"
        return
    status = _run(ready, "operation", "status", operation)
    assert "  state: failed\n" in status
    assert "error: RUNNER_UNAVAILABLE: " in status
    assert "(retryable)" in status
    _agent(ready, "import os; assert os.path.exists('started'); open('resumed', 'w')")
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert (worktree / "resumed").exists()


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_interrupted_worker_stops_the_agent_and_ends_cleanly(
    ready: Path, spawn: Callable[[], subprocess.Popen[str]], number: int
) -> None:
    _agent(ready, WAIT)
    operation = _start(ready, "private words")
    worker = spawn()
    _wait_for((_worktree(ready, operation) / "started").exists)
    worker.send_signal(number)
    _, log = worker.communicate(timeout=30)
    assert worker.returncode == 0
    status = _run(ready, "operation", "status", operation)
    agent, default_signals = status.splitlines()[-1].split()
    assert not _is_running(int(agent))
    assert default_signals == "True"
    assert "  state: failed\n" in status
    assert "(retryable)" in status
    assert not is_worker_alive(load_config(ready).data_path)
    entries = [json.loads(line) for line in log.splitlines()]
    assert [entry["event"] for entry in entries] == [
        "worker_started",
        "operation_started",
        "operation_ended",
        "worker_stopped",
    ]
    assert entries[1]["operation_id"] == operation
    assert entries[1]["correlation_id"].startswith("cor_")
    assert "private" not in log


def test_earlier_run_cannot_report_on_a_resumed_operation(ready: Path) -> None:
    operation = _start(ready)

    old = _with_leases(ready, lambda leases: leases.claim())
    assert old is not None
    _work(ready)  # Takes over, as the lease was never given back.
    assert _state(ready, operation) == "failed"
    _run(ready, "operation", "resume", operation)
    new = _with_leases(ready, lambda leases: leases.claim())
    assert new is not None

    async def report_with_the_old_lease(leases: OperationLeases) -> None:
        with pytest.raises(LeaseLost):
            await leases.renew(old.lease)
        await leases.finish(old.lease, None)
        await leases.renew(new.lease)

    _with_leases(ready, report_with_the_old_lease)
    assert _state(ready, operation) == "running"


def test_clock_that_jumps_does_not_end_a_run(ready: Path) -> None:
    source = (
        "import os, time\nopen('started', 'w')\nwhile not os.path.exists('go'): time.sleep(0.05)"
    )
    _agent(ready, source)
    operation = _start(ready)
    clock = JumpingClock()

    def jump() -> None:
        worktree = _worktree(ready, operation)
        _wait_for((worktree / "started").exists)
        clock.offset = timedelta(hours=1)
        time.sleep(0.5)  # Several heartbeats see the new time.
        (worktree / "go").touch()

    _work(ready, meanwhile=jump, clock=clock)
    assert _state(ready, operation) == "succeeded"


def test_cancel_stops_the_agent_at_the_next_heartbeat(ready: Path) -> None:
    _agent(ready, WAIT)
    operation = _start(ready)

    def cancel() -> None:
        _wait_for((_worktree(ready, operation) / "started").exists)
        output = _run(ready, "operation", "status", operation).splitlines()[-1]
        _run(ready, "operation", "cancel", operation)
        assert _state(ready, operation) == "cancelled"
        _wait_for(lambda: not _is_running(int(output.split()[0])))

    _work(ready, meanwhile=cancel)
    assert _state(ready, operation) == "cancelled"
    assert "cancel_operation succeeded" in _run(ready, "audit", "show", operation)


def test_success_reported_after_a_cancel_is_only_audited(ready: Path) -> None:
    operation = _start(ready)
    claim = _with_leases(ready, lambda leases: leases.claim())
    assert claim is not None
    _run(ready, "operation", "cancel", operation)
    _with_leases(ready, lambda leases: leases.finish(claim.lease, None))
    assert _state(ready, operation) == "cancelled"
    audit = _run(ready, "audit", "show", operation)
    assert "run_operation ignored" in audit
    assert "a run ended as succeeded, but the operation was already cancelled" in audit
    assert _with_leases(ready, lambda leases: leases.held()) == []


def test_only_a_failed_operation_can_be_resumed(ready: Path) -> None:
    def refuse(operation: str) -> None:
        result = _invoke(ready, "operation", "resume", operation)
        assert result.exit_code == 1
        assert result.stderr.startswith("STATE_TRANSITION_INVALID: ")

    succeeded = _start(ready)
    refuse(succeeded)
    _work(ready)
    refuse(succeeded)
    cancelled = _start(ready)
    _run(ready, "operation", "cancel", cancelled)
    refuse(cancelled)
    running = _start(ready)
    assert _with_leases(ready, lambda leases: leases.claim())
    refuse(running)
    assert [_state(ready, name) for name in (succeeded, cancelled, running)] == [
        "succeeded",
        "cancelled",
        "running",
    ]


@pytest.mark.parametrize("command", ["cancel", "resume"])
def test_unknown_operation_is_reported(ready: Path, command: str) -> None:
    result = _invoke(ready, "operation", command, "op_absent")
    assert result.stderr.startswith("OPERATION_NOT_FOUND: ")


def test_setup_runs_once_before_the_agent(ready: Path) -> None:
    _setup(ready, "open('prepared', 'a').write('x')")
    _agent(ready, "raise SystemExit(open('prepared').read() != 'done')")
    operation = _start(ready)
    _work(ready)
    assert _state(ready, operation) == "failed"
    prepared = _worktree(ready, operation) / "prepared"
    assert prepared.read_text() == "x"
    prepared.write_text("done")
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert prepared.read_text() == "done"


def test_failed_setup_keeps_the_agent_from_starting(ready: Path) -> None:
    _setup(ready, "import os; print('no compiler'); raise SystemExit(not os.path.exists('fixed'))")
    operation = _start(ready)
    _work(ready)
    status = _run(ready, "operation", "status", operation)
    assert "RUNNER_EXECUTION_FAILED: setup " in status
    assert "ended with exit code 1" in status
    assert status.endswith("  no compiler\n")
    worktree = _worktree(ready, operation)
    assert not (worktree / "result").exists()
    (worktree / "fixed").touch()
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert (worktree / "result").exists()


def test_setup_that_hangs_is_stopped(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("mandor.worker.loop.SETUP_SECONDS", 0.5)
    _setup(ready, "import time; time.sleep(60)")
    operation = _start(ready)
    _work(ready)
    assert "did not finish within" in _run(ready, "operation", "status", operation)
    assert not (_worktree(ready, operation) / "result").exists()


def test_output_cannot_control_the_terminal(ready: Path) -> None:
    _agent(ready, r"print('\x1b[31mred\x1b]0;title\x07 [bold]\u202e tab\tend')")
    operation = _start(ready)
    _work(ready)
    status = _run(ready, "operation", "status", operation)
    assert status.endswith("  [31mred]0;title [bold] tab\tend\n")


def test_failure_does_not_stop_the_worker(ready: Path) -> None:
    (ready.parent / "clone").rename(ready.parent / "moved")
    first, second = _start(ready), _start(ready)
    _work(ready)
    status = _run(ready, "operation", "status", first)
    assert "error: RUNNER_EXECUTION_FAILED: repository app: " in status
    assert "worktree:" not in status
    assert _state(ready, second) == "failed"


def test_parallel_worker_recovers_every_process(
    ready: Path, spawn: Callable[[], subprocess.Popen[str]]
) -> None:
    ready.write_text(CONFIG + "worker: {parallel: 3}\n")
    _agent(ready, WAIT)
    operations = [_start(ready) for _ in range(4)]
    worker = spawn()

    def running() -> set[int]:
        return {run.pid for run in _with_leases(ready, lambda leases: leases.held()) if run.pid}

    _wait_for(lambda: len(running()) == 3)
    pids = running()
    listing = _run(ready, "operation", "list", "--state", "running")
    assert {line.split()[0] for line in listing.splitlines()} == set(operations[:3])
    _run(ready, "operation", "cancel", operations[0])
    worker.kill()
    worker.wait()
    _agent(ready, WRITE_RESULT)
    _work(ready)
    assert not any(_is_running(pid) for pid in pids)
    assert [_state(ready, op) for op in operations] == [
        "cancelled",
        "failed",
        "failed",
        "succeeded",
    ]
    for op in operations[1:3]:
        _run(ready, "operation", "resume", op)
    _work(ready)
    assert all((_worktree(ready, op) / "result").exists() for op in operations[1:])


def test_parallel_worker_skips_a_busy_agent(
    ready: Path, spawn: Callable[[], subprocess.Popen[str]]
) -> None:
    _agent(ready, WAIT)
    first, second = _start(ready), _start(ready)
    ready.write_text(
        CONFIG + "      codex: {role: developer}\nworker: {parallel: 3, per_agent: {claude: 1}}\n"
    )
    profiles = ready.parent / ".mandor" / "agent-profiles"
    (profiles / "codex.yaml").write_text((profiles / "claude.yaml").read_text())
    _run(ready, "agent", "register", "codex", "--client", "codex")
    third = _run(
        ready,
        "workflow",
        "run",
        "implement",
        "--project",
        "example",
        "--agent",
        "codex",
        "--input",
        "task=x",
    ).strip()
    worker = spawn()
    try:
        for op in (first, third):
            _wait_for((_worktree(ready, op) / "started").exists)
        assert _state(ready, second) == "queued"
    finally:
        worker.terminate()
        worker.wait(timeout=30)
