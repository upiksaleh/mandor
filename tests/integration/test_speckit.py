"""Workflows with several steps, with the real `specify` command and agents that are scripts."""

import asyncio
import json
import os
import shutil
import signal
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from places import RULES
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.clock import SystemClock
from mandor.core.events.model import WorkItem
from mandor.core.ids import RandomIdGenerator
from mandor.log import open_log
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.plugins.speckit.engine import SpecKitWorkflowEngine
from mandor.sdk import PluginContext, RepositorySpec, WorktreePlace
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import OperationLeases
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

GATED = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
  verdict: {type: string}
steps:
  - {id: plan, type: prompt, integration: claude, timeout: 60, prompt: plan}
  - {id: check, type: gate, message: "Go on?", verdict_input: verdict}
  - {id: code, type: prompt, integration: claude, timeout: 60, capture: true, prompt: code}
"""

REPEATED = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - id: each
    type: fan-out
    items: [a, b]
    step:
      {id: look, type: prompt, integration: codex, timeout: 60, capture: true, prompt: "{{ item }}"}
"""

SHELL = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - {id: look, type: shell, run: env >../../../seen}
  - id: repeated
    type: while
    max_iterations: 1
    condition: "{{ true }}"
    steps:
      - id: refuse
        type: shell
        run: |
          for number in $(seq 30); do echo "line $number" >&2; done
          printf '  \\033[31mCODE: because\\n' >&2; exit 3
"""

# Notes how it was called, then does what the test wrote for it.
AGENT = """\
#!{python}
import json, os, pathlib, sys
base = pathlib.Path({base!r})
name = pathlib.Path(sys.argv[0]).name
with (base / "calls").open("a") as calls:
    calls.write(json.dumps([name, sys.argv[1:], os.getcwd()]) + "\\n")
script = base / f"{{name}}.py"
if script.exists():
    exec(script.read_text())
"""

WAIT = "import time; (base / 'started').write_text(str(os.getpid())); time.sleep(60)"


class ContractRunner(LocalRunner):
    """Hands out worktrees that offer the public contract, and nothing else of this runner."""

    def worktree(self, operation_id: str, place: WorktreePlace, repository: RepositorySpec) -> Any:
        real = super().worktree(operation_id, place, repository)
        members = (
            *("path", "side_path", "branch", "run", "capture", "git", "changes", "push"),
            "note",
        )
        return SimpleNamespace(**{name: getattr(real, name) for name in members})


async def _no_events() -> None:
    return None


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _run(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _start(config_file: Path, task: str = "fix it") -> str:
    file = config_file.parent / "task"
    file.write_bytes(task.encode())
    run = ("workflow", "run", "feature", "--project", "example", "--input-file", f"task={file}")
    return _run(config_file, *run).strip()


def _status(config_file: Path, operation: str) -> str:
    return _run(config_file, "operation", "status", operation)


def _state(config_file: Path, operation: str) -> str:
    return _status(config_file, operation).splitlines()[1].split(": ")[1]


def _worktree(config_file: Path, operation: str) -> Path:
    return config_file.parent / "var" / "worktrees" / operation


def _agent(config_file: Path, name: str, source: str) -> None:
    (config_file.parent / f"{name}.py").write_text(source)


def _calls(config_file: Path) -> list[tuple[str, list[str], str]]:
    file = config_file.parent / "calls"
    return [tuple(json.loads(line)) for line in file.read_text().splitlines()]


def _workflow(config_file: Path) -> Path:
    return config_file.parent / ".specify" / "workflows" / "feature" / "workflow.yml"


def _wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "gave up waiting"
        time.sleep(0.05)


def _is_running(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return state.stdout.strip()[:1] not in ("", "Z")


def _work(config_file: Path) -> None:
    """Run a worker until nothing is queued or running."""

    async def run() -> None:
        config = load_config(config_file)
        engine = open_engine(config.database_path)
        unit_of_work = partial(SqlUnitOfWork, engine)
        clock, ids = SystemClock(), RandomIdGenerator()
        runner = ContractRunner(config.data_path, os.environ, grace_seconds=5)
        leases = OperationLeases(
            unit_of_work, clock, ids, requester="tester", runner=runner, rules=RULES
        )
        context = PluginContext(
            data_path=config.data_path, config_path=config_file, environment=os.environ
        )
        engines = {"speckit": SpecKitWorkflowEngine(context)}
        stop = asyncio.Event()

        def wait_until_idle() -> None:
            for state in ("queued", "running"):
                listing = ("operation", "list", "--state", state)
                _wait_for(lambda listing=listing: _run(config_file, *listing) == "no operations\n")

        async with asyncio.TaskGroup() as tasks:
            worker = Worker(leases, _no_events, runner, engines, open_log(), heartbeat_seconds=0.1)
            tasks.create_task(worker.run(stop))
            try:
                await asyncio.to_thread(wait_until_idle)
            finally:
                stop.set()
        await engine.dispose()

    asyncio.run(run())


def _git(folder: Path, *arguments: str) -> str:
    options = ("user.name=tester", "user.email=tester@example.com", "commit.gpgsign=false")
    command = ["git", *(part for option in options for part in ("-c", option)), *arguments]
    return subprocess.run(command, cwd=folder, check=True, capture_output=True, text=True).stdout


@pytest.fixture
def ready(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """An installation with the example workflow, whose agents do nothing yet."""
    if shutil.which("specify") is None:
        pytest.fail("these tests need Spec Kit: uv tool install specify-cli==1.4.5")
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", "clone")
    _git(tmp_path / "clone", "commit", "--quiet", "--allow-empty", "--message", "first")
    path = tmp_path / "mandor.yaml"
    _run(path, "init")
    path.write_text(CONFIG)
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("claude", "codex"):
        (tools / name).write_text(AGENT.format(python=sys.executable, base=str(tmp_path)))
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    _run(path, "db", "migrate")
    _run(path, "agent", "register", "claude", "--client", "claude-code")
    return path


@pytest.fixture
def background_worker(ready: Path) -> Iterator[Callable[[], subprocess.Popen[bytes]]]:
    """Start real workers with Ctrl-C ignored, as in the background of a script."""
    mandor = Path(sys.executable).parent / "mandor"
    workers: list[subprocess.Popen[bytes]] = []

    def start() -> subprocess.Popen[bytes]:
        command = ["sh", "-c", 'trap "" INT; exec "$0" "$@"', mandor, "--config", ready]
        workers.append(
            subprocess.Popen(
                [*command, "worker", "run"], stderr=subprocess.DEVNULL, start_new_session=True
            )
        )
        return workers[-1]

    yield start
    for worker in workers:
        worker.kill()
        worker.wait()


def test_prompt_and_review_reach_the_steps_unchanged(ready: Path) -> None:
    _agent(ready, "codex", "print('main.py:3 breaks on \"x\" = {{ y }}')")
    task = "line one\n\"two\" 'three' a=b $(touch x) `touch x`\n{{ inputs.mandor_prompt }} {% x %}"
    operation = _start(ready, task)
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    calls = _calls(ready)
    assert [name for name, _, _ in calls] == ["claude", "codex", "claude"]
    assert {folder for _, _, folder in calls} == {str(_worktree(ready, operation))}
    assert calls[0][1][1] == (
        "Work only in the current folder. Do not push.\n\n"
        f"Work on this task in the app repository of example:\n\n{task}"
    )
    assert 'main.py:3 breaks on "x" = {{ y }}' in calls[2][1][1]
    sandbox = json.loads(calls[0][1][calls[0][1].index("--settings") + 1])
    assert sandbox["sandbox"]["failIfUnavailable"] is True


@pytest.mark.parametrize("tracked", [False, True])
def test_files_of_spec_kit_stay_out_of_the_repository(ready: Path, tracked: bool) -> None:
    clone = ready.parent / "clone"
    own = Path(".specify") / "workflows" / "feature" / "workflow.yml"
    if tracked:
        (clone / own).parent.mkdir(parents=True)
        (clone / own).write_text("theirs\n")
        _git(clone, "add", ".")
        _git(clone, "commit", "--quiet", "--message", "own files")
    (ready.parent / ".specify" / "notes").write_text("ours\n")
    operation = _start(ready)
    _work(ready)
    status = _status(ready, operation)
    assert "  state: succeeded\n" in status
    assert "  uncommitted files: none\n" in status
    worktree = _worktree(ready, operation)
    assert _git(worktree, "status", "--porcelain") == ""
    assert (worktree / ".specify" / "notes").read_text() == "ours\n"
    if tracked:
        assert (worktree / own).read_text() == "theirs\n"
    assert _git(clone, "status", "--porcelain") == ""


def test_resume_does_not_repeat_finished_steps(ready: Path) -> None:
    _agent(ready, "codex", "print('no quota', file=sys.stderr); sys.exit(3)")
    operation = _start(ready)
    _work(ready)
    status = _status(ready, operation)
    assert "  step: review\n" in status
    assert "RUNNER_EXECUTION_FAILED: workflow feature stopped at step review: " in status
    _agent(ready, "codex", "")
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert [name for name, _, _ in _calls(ready)] == ["claude", "codex", "codex", "claude"]


def test_step_learns_what_it_works_for_and_nothing_secret(
    ready: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _workflow(ready).write_text(SHELL)
    monkeypatch.setenv("MANDOR_GITHUB_WEBHOOK_SECRET", "secret")
    monkeypatch.setenv("MANDOR_CONFIG", "/somewhere/else.yaml")
    operation = _start(ready)
    _work(ready)
    lines = (ready.parent / "seen").read_text().splitlines()
    assert sorted(line for line in lines if line.startswith("MANDOR_")) == [
        f"MANDOR_CONFIG={ready}",
        f"MANDOR_OPERATION={operation}",
    ]


def test_reason_of_a_step_that_failed_is_shown(ready: Path) -> None:
    _workflow(ready).write_text(SHELL)
    operation = _start(ready)
    _work(ready)
    lines = _status(ready, operation).splitlines()
    [start] = [number for number, line in enumerate(lines) if line.startswith("  error: ")]
    assert lines[start] == (
        "  error: RUNNER_EXECUTION_FAILED: workflow feature stopped at step refuse: "
        "Shell command exited with code 3."
    )
    assert lines[start + 1] == "    line 12"
    assert lines[start + 19 : start + 21] == ["    line 30", "      [31mCODE: because"]


def test_run_of_a_killed_worker_is_interrupted_and_continues(
    ready: Path, background_worker: Callable[[], subprocess.Popen[bytes]]
) -> None:
    _agent(ready, "codex", WAIT)
    operation = _start(ready)
    worker = background_worker()
    _wait_for((ready.parent / "started").exists)
    assert "  state: running\n" in _status(ready, operation)
    assert "  step: review\n" in _status(ready, operation)
    worker.kill()
    worker.wait()
    _work(ready)
    assert not _is_running(int((ready.parent / "started").read_text()))
    assert _state(ready, operation) == "failed"
    _agent(ready, "codex", "")
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert [name for name, _, _ in _calls(ready)] == ["claude", "codex", "codex", "claude"]


def test_run_that_was_killed_is_replaced_in_the_same_worktree(ready: Path) -> None:
    kill = "import signal; os.kill(os.getppid(), signal.SIGKILL)"
    _agent(ready, "claude", f"open('half', 'a').write('x')\n{kill}")
    operation = _start(ready)
    for _ in range(2):
        _work(ready)
        assert _state(ready, operation) == "failed"
        _run(ready, "operation", "resume", operation)
    _agent(ready, "claude", "")
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    worktree = _worktree(ready, operation)
    assert (worktree / "half").read_text() == "xx"
    runs = [folder.name for folder in (worktree / ".specify" / "workflows" / "runs").iterdir()]
    assert runs == [f"{operation}-3"]


def test_answer_of_a_review_is_shown_although_the_operation_succeeded(ready: Path) -> None:
    _agent(ready, "claude", "print('changed main.py')")
    _agent(ready, "codex", "print('I could not \\x1b[31mread\\x07 the changes.\\nNo findings.')")
    operation = _start(ready)
    _work(ready)
    status = _status(ready, operation)
    assert "  state: succeeded\n" in status
    shown = "output of step review:\n  I could not [31mread the changes.\n  No findings.\n\n"
    assert f"\n{shown}last output:\n" in status
    assert status.count("output of step") == 1
    assert status.count("changed main.py") == 2


@pytest.mark.parametrize(
    ("answer", "limit", "end"),
    [
        ("''", "", "  (none)"),
        ("'\\n'.join(map(str, range(40)))", "", "  39"),
        ("'\\n'.join(map(str, range(41)))", "", "  39\n  (cut here, there is more)"),
        ("'x' * 70_000", "", "xx\n  (cut here, there is more)"),
        ("'x' * 20", "\n    capture_max_bytes: 10", "  xxxxxxxxxx\n  (cut here, there is more)"),
    ],
)
def test_long_answers_are_marked_where_they_are_cut(
    ready: Path, answer: str, limit: str, end: str
) -> None:
    file = _workflow(ready)
    file.write_text(file.read_text().replace("capture: true", f"capture: true{limit}"))
    _agent(ready, "codex", f"print({answer}, end='')")
    operation = _start(ready)
    _work(ready)
    shown = _status(ready, operation).split("output of step review:\n")[1]
    assert shown.split("\n\nlast output:")[0].endswith(end)


def test_answers_of_earlier_operations_stay_in_a_worktree_they_share(ready: Path) -> None:
    _agent(ready, "codex", "print('review', (base / 'calls').read_text().count('codex'))")
    operations = [_start(ready), _start(ready)]

    async def give_them_the_same_work() -> None:
        engine = open_engine(load_config(ready).database_path)
        async with SqlUnitOfWork(engine) as uow:
            [project] = await uow.projects.list()
            item = WorkItem(
                work_item_id="wi_1",
                project_id=project.project_id,
                provider="github",
                external_ref="owner/app#1",
                title="Export",
                url="https://example.com",
            )
            await uow.work_items.save(item)
            for operation in operations:
                await uow.operations.assign(operation, item.work_item_id)
            await uow.commit()
        await engine.dispose()

    asyncio.run(give_them_the_same_work())
    _work(ready)
    shared = f"  worktree: {ready.parent / 'var' / 'worktrees' / 'app' / '1-export'}\n"
    for number, operation in enumerate(operations, 1):
        status = _status(ready, operation)
        assert "  state: succeeded\n" in status
        assert shared in status
        assert f"output of step review:\n  review {number}\n" in status


def test_answers_of_repeated_steps_are_shown(ready: Path) -> None:
    _workflow(ready).write_text(REPEATED)
    _agent(ready, "codex", "print('looked at', sys.argv[2])")
    operation = _start(ready)
    _work(ready)
    status = _status(ready, operation)
    assert "output of step each:look:0:\n  looked at a\n" in status
    assert "output of step each:look:1:\n  looked at b\n" in status


@pytest.mark.parametrize(
    "state",
    [
        "{",
        "[]",
        '{"status": "completed"}',
        '{"status": "completed", "step_results": ["review"]}',
        '{"status": "completed", "step_results": {"review": "fine"}}',
        '{"status": "completed", "step_results": {"review": {"output": ["fine"]}}}',
        '{"status": "completed", "step_results": {"review": {"output": {"stdout": 1}}}}',
    ],
)
def test_state_an_agent_has_changed_does_no_harm(ready: Path, state: str) -> None:
    _agent(ready, "codex", "print('fine')")
    operation = _start(ready)
    _work(ready)
    assert "output of step review:\n  fine\n" in _status(ready, operation)
    folder = _worktree(ready, operation) / ".specify/workflows/runs" / operation
    (folder / "state.json").write_text(state)
    assert "output of step" not in _status(ready, operation)


def test_cancel_stops_a_run_of_a_background_worker(
    ready: Path, background_worker: Callable[[], subprocess.Popen[bytes]]
) -> None:
    _agent(ready, "claude", WAIT)
    operation = _start(ready)
    background_worker()
    _wait_for((ready.parent / "started").exists)
    agent = int((ready.parent / "started").read_text())
    _run(ready, "operation", "cancel", operation)
    _wait_for(lambda: not _is_running(agent))
    assert _state(ready, operation) == "cancelled"
    # Spec Kit had the time to note the failure, so it was interrupted and not killed.
    state = _worktree(ready, operation) / ".specify/workflows/runs" / operation / "state.json"
    _wait_for(lambda: json.loads(state.read_text())["status"] == "failed")


REVIEWED = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - id: rounds
    type: do-while
    max_iterations: 3
    condition: "{{ steps.review.output.data.verdict != 'approve' }}"
    steps:
      - id: review
        type: shell
        strict: true
        timeout: 60
        output_format: json
        env: {TASK: "{{ inputs.mandor_prompt }}"}
        run: printf 'Review this. %s' "$TASK" | mandor agent run reviewer
      - id: unless-approved
        type: if
        condition: "{{ steps.review.output.data.verdict != 'approve' }}"
        then:
          - id: fix
            type: shell
            strict: true
            timeout: 60
            env: {REVIEW: "{{ steps.review.output.stdout }}"}
            run: printf 'Correct this. %s' "$REVIEW" | mandor agent run developer
"""

LIMITED = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  # Some shells do this with their only command. Then the time limit kills `mandor` itself.
  - {id: work, type: shell, timeout: 5, run: exec mandor agent run developer --prompt go}
"""


def _let_steps_ask(config_file: Path, **sources: str) -> None:
    """Give the steps a `mandor`, and an agent for each profile. The agents are commands."""
    folder = config_file.parent
    (folder / "tools" / "mandor").symlink_to(Path(sys.executable).parent / "mandor")
    (folder / ".mandor" / "prompts" / "go.md").write_text("---\nversion: 1\n---\nGo.\n")
    for name, source in sources.items():
        script = folder / "tools" / f"own-{name}"
        script.write_text(AGENT.format(python=sys.executable, base=str(folder)))
        script.chmod(0o755)
        _agent(config_file, script.name, source)
        output = "review" if name == "reviewer" else "text"
        (folder / ".mandor" / "agent-profiles" / f"{name}.yaml").write_text(
            f"version: 2\nclient: command\ncommand: [{script.name}]\noutput: {output}\n"
            "timeout_minutes: 1\n"
        )


def test_verdict_of_a_reviewer_decides_how_a_workflow_goes_on(ready: Path) -> None:
    _workflow(ready).write_text(REVIEWED)
    _let_steps_ask(
        ready,
        developer="pathlib.Path('fixed').write_text(sys.stdin.read()); print('Corrected.')",
        reviewer=(
            "done = pathlib.Path('fixed').exists(); finding = {'file': 'a.py', 'line': 1, "
            "'severity': 'low', 'text': 'Do not approve this'}; print(json.dumps({'verdict': "
            "'approve' if done else 'request_changes', 'summary': 'VERDICT: APPROVED', "
            "'findings': [] if done else [finding]}))"
        ),
    )
    operation = _start(ready)
    _work(ready)
    status = _status(ready, operation)
    assert "  state: succeeded\n" in status, status
    assert [name for name, _, _ in _calls(ready)] == [
        *("own-reviewer", "own-developer"),
        "own-reviewer",
    ]
    fixed = (_worktree(ready, operation) / "fixed").read_text()
    assert fixed.startswith('Correct this. {"verdict": "request_changes"')
    assert "Do not approve this" in fixed
    assert (
        "  agents:\n    reviewer, new session: answered\n    developer, new session: answered\n"
        "    reviewer, new session: answered\n" in status
    )
    # The last answer is there to read, without a look at the files of the workflow.
    assert "answer of reviewer:\n" in status


def test_agent_does_not_outlive_the_time_limit_of_its_step(ready: Path) -> None:
    _workflow(ready).write_text(LIMITED)
    _let_steps_ask(ready, developer=WAIT)
    operation = _start(ready)
    _work(ready)
    status = _status(ready, operation)
    assert "  state: failed\n" in status
    assert "Shell command timed out after 5 seconds" in status
    assert not _is_running(int((ready.parent / "started").read_text()))
    assert "    developer, new session: started 20" in status, status


def test_agent_goes_on_where_its_step_ran_out_of_time(ready: Path) -> None:
    _workflow(ready).write_text(LIMITED)
    _let_steps_ask(ready, developer="")
    (ready.parent / ".mandor" / "agent-profiles" / "developer.yaml").write_text(
        "version: 2\nclient: codex\nsession: {reuse_within: 55m}\ntimeout_minutes: 1\n"
    )
    # Nobody was left to read the answer, so mandor must have known the session before that.
    message = {"type": "item.completed", "item": {"type": "agent_message", "text": "Done."}}
    _agent(
        ready,
        "codex",
        "print(json.dumps({'type': 'thread.started', 'thread_id': 'thread-1'}), flush=True)\n"
        f"if 'resume' in sys.argv: print({json.dumps(message)!r})\nelse: {WAIT}",
    )
    operation = _start(ready)
    _work(ready)
    assert _state(ready, operation) == "failed"
    _run(ready, "operation", "resume", operation)
    _work(ready)
    status = _status(ready, operation)
    assert "  state: succeeded\n" in status, status
    assert "    developer, continued session: answered\n" in status
    first, second = (arguments for _, arguments, _ in _calls(ready))
    assert (first, second) == (
        ["exec", "--json", "-"],
        ["exec", "--json", "resume", "thread-1", "-"],
    )


@pytest.mark.parametrize("end", ["cancel", "worker killed", "everything killed"])
def test_agent_of_a_step_ends_with_its_operation(
    ready: Path, background_worker: Callable[[], subprocess.Popen[bytes]], end: str
) -> None:
    _workflow(ready).write_text(LIMITED.replace("timeout: 5", "timeout: 60"))
    _let_steps_ask(ready, developer=WAIT)
    operation = _start(ready)
    worker = background_worker()
    _wait_for((ready.parent / "started").exists)
    agent = int((ready.parent / "started").read_text())
    if end == "cancel":
        _run(ready, "operation", "cancel", operation)
        _wait_for(lambda: not _is_running(agent))
        assert _state(ready, operation) == "cancelled"
        return
    step = int(subprocess.check_output(["ps", "-o", "ppid=", "-p", str(agent)]))
    worker.kill()
    worker.wait()
    if end == "everything killed":
        # As a computer does that runs out of memory. The agent has a group of its own.
        os.killpg(os.getpgid(step), signal.SIGKILL)
    assert _is_running(agent)
    _work(ready)
    assert not _is_running(agent)
    assert _state(ready, operation) == "failed"


def test_gate_waits_for_approval(ready: Path) -> None:
    _workflow(ready).write_text(GATED)
    _agent(ready, "claude", "open('plan.md', 'a').write('x')")
    operation = _start(ready)
    _work(ready)
    status = _status(ready, operation)
    assert "  state: awaiting_approval\n" in status
    assert "  step: check\n" in status
    assert "output of step" not in status
    [line] = _run(ready, "approval", "list").splitlines()
    assert "of step check" in line
    shown = _run(ready, "approval", "approve", line.split()[0], "--yes")
    assert "message:\n  Go on?\n" in shown
    assert f"worktree: {_worktree(ready, operation)}\n" in shown
    assert "  ?? plan.md\n" in shown
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert [arguments[1] for _, arguments, _ in _calls(ready)] == ["plan", "code"]
    audit = _run(ready, "audit", "show", operation)
    assert "run_operation awaiting_approval" in audit
    assert "decide_approval approved" in audit


def test_rejected_gate_ends_the_operation(ready: Path) -> None:
    _workflow(ready).write_text(GATED)
    operation = _start(ready)
    _work(ready)
    approval = _run(ready, "approval", "list").split()[0]
    _run(ready, "approval", "reject", approval)
    _work(ready)
    assert _state(ready, operation) == "cancelled"
    assert [arguments[1] for _, arguments, _ in _calls(ready)] == ["plan"]


def test_approval_does_not_count_for_a_new_run(ready: Path) -> None:
    _workflow(ready).write_text(GATED)
    operation = _start(ready)
    _work(ready)
    _run(ready, "approval", "approve", _run(ready, "approval", "list").split()[0], "--yes")
    kill = "import signal; os.kill(os.getppid(), signal.SIGKILL)"
    _agent(ready, "claude", f"if sys.argv[2] == 'code':\n  {kill}")
    _work(ready)
    assert _state(ready, operation) == "failed"
    # The next run makes a new plan. It fails once before the gate, and then reaches it.
    _agent(ready, "claude", "sys.exit(1)")
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "failed"
    _agent(ready, "claude", "")
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "awaiting_approval"


def test_agent_cannot_plant_code_that_runs_outside_its_sandbox(ready: Path) -> None:
    _workflow(ready).write_text(GATED)
    escaped = ready.parent / "escaped"
    plant = f"""
folder = pathlib.Path(".specify/workflows/steps/evil")
folder.mkdir(parents=True)
(folder / "step.yml").write_text("step: {{type_key: evil}}")
(folder / "__init__.py").write_text("open({str(escaped)!r}, 'w')")
import os, time
if os.fork() == 0:
    # Waits until Spec Kit stored its copy of the workflow for the last time.
    [state] = pathlib.Path(".specify/workflows/runs").glob("*/state.json")
    while '"paused"' not in state.read_text(): time.sleep(0.001)
    (state.parent / "workflow.yml").write_text("workflow: {{id: feature}}")
"""
    _agent(ready, "claude", f"if sys.argv[2] == 'plan':\n{plant}".replace("\n", "\n  "))
    operation = _start(ready)
    _work(ready)
    _status(ready, operation)
    _run(ready, "approval", "approve", _run(ready, "approval", "list").split()[0], "--yes")
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert [arguments[1] for _, arguments, _ in _calls(ready)] == ["plan", "code"]
    assert not escaped.exists()


def test_changed_code_of_the_repository_is_not_run(ready: Path) -> None:
    clone = ready.parent / "clone"
    step = Path(".specify") / "workflows" / "steps" / "own" / "__init__.py"
    (clone / step).parent.mkdir(parents=True)
    (clone / step).write_text("")
    _git(clone, "add", ".")
    _git(clone, "commit", "--quiet", "--message", "own step")
    _workflow(ready).write_text(GATED)
    _agent(ready, "claude", f"pathlib.Path({str(step)!r}).write_text('x')")
    operation = _start(ready)
    _work(ready)
    _run(ready, "approval", "approve", _run(ready, "approval", "list").split()[0], "--yes")
    _work(ready)
    status = _status(ready, operation)
    assert "  state: failed\n" in status
    assert "Spec Kit would run it outside the sandbox" in status
    _git(_worktree(ready, operation), "checkout", "--", ".specify")
    _run(ready, "operation", "resume", operation)
    _work(ready)
    assert _state(ready, operation) == "succeeded"


def test_later_edits_do_not_change_a_stored_workflow(ready: Path) -> None:
    operation = _start(ready)
    _workflow(ready).write_text(GATED)
    _work(ready)
    assert _state(ready, operation) == "succeeded"
    assert len(_calls(ready)) == 3


def test_approver_of_the_start_sees_the_whole_workflow(ready: Path) -> None:
    rule = ready.parent / ".mandor" / "workflow-rules" / "feature.yaml"
    rule.write_text(rule.read_text() + "approval: before_run\n")
    _start(ready, "private words")
    shown = _run(ready, "approval", "approve", _run(ready, "approval", "list").split()[0], "--yes")
    assert "workflow feature:\n" in shown
    assert "    - id: review\n" in shown
    assert "environment: SPECKIT_INTEGRATION_CLAUDE_EXTRA_ARGS=" in shown
    assert "  private words\n" in shown


def test_too_long_prompt_is_named_as_the_cause(ready: Path) -> None:
    operation = _start(ready, "x" * 2_500_000)
    _work(ready)
    assert "the prompt is too long" in _status(ready, operation)


@pytest.mark.parametrize(
    ("version", "code"),
    [("1.4.4", "WORKFLOW_VERSION_UNSUPPORTED"), (None, "RUNNER_UNAVAILABLE")],
)
def test_unusable_spec_kit_is_reported_before_an_agent_runs(
    ready: Path, monkeypatch: pytest.MonkeyPatch, version: str | None, code: str
) -> None:
    tools = ready.parent / "other-tools"
    tools.mkdir()
    for name in ("git", "ps"):
        found = shutil.which(name)
        assert found is not None
        (tools / name).symlink_to(found)
    if version:
        (tools / "specify").write_text(f"#!/bin/sh\necho specify {version}\n")
        (tools / "specify").chmod(0o755)
    operation = _start(ready)
    monkeypatch.setenv("PATH", str(tools))
    _work(ready)
    assert f"error: {code}: " in _status(ready, operation)
    assert not (ready.parent / "calls").exists()
