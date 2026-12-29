import asyncio
import os
import pwd
import signal
import subprocess
import sys
import time
from asyncio import Event
from pathlib import Path
from types import SimpleNamespace

import pytest

from mandor.plugins.local_runner import process as process
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.plugins.local_runner.user import AgentUser
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import Halted, ProcessIdentity, RunRequest


def _git(folder: Path, *arguments: str) -> str:
    options = ("user.name=tester", "user.email=tester@example.com", "commit.gpgsign=false")
    command = ["git", *(part for option in options for part in ("-c", option)), *arguments]
    return subprocess.run(
        command, cwd=folder, check=True, capture_output=True, text=True
    ).stdout.strip()


def _commit(folder: Path, name: str) -> str:
    (folder / name).write_text(f"{name}\n")
    _git(folder, "add", name)
    _git(folder, "commit", "--quiet", "--message", name)
    return _git(folder, "rev-parse", "HEAD")


@pytest.fixture
def clone(tmp_path: Path) -> Path:
    """A clone whose `origin` is a folder with one newer commit."""
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--quiet", "--initial-branch=main")
    _commit(origin, "first")
    _git(tmp_path, "clone", "--quiet", str(origin), "clone")
    _commit(origin, "second")
    return tmp_path / "clone"


def _repository(clone: Path, default_branch: str = "main") -> RepositorySpec:
    return RepositorySpec("app", "github", "owner/app", "public", default_branch, str(clone))


def _runner(clone: Path, grace_seconds: float = 10, fetch_seconds: float = 120) -> LocalRunner:
    environment = {**os.environ, "MANDOR_TOKEN": "secret", "OTHER_SECRET": "secret"}
    return LocalRunner(
        clone.parent, environment, grace_seconds=grace_seconds, fetch_seconds=fetch_seconds
    )


def _python(source: str, **changes: object) -> RunRequest:
    values: dict[str, object] = {
        "label": "agent",
        "command": (sys.executable, "-c", source),
        "env": (),
        "stdin": "",
        "timeout_seconds": 30,
    }
    return RunRequest(**{**values, **changes})  # pyright: ignore[reportArgumentType]


async def _ignore(_: ProcessIdentity) -> None:
    pass


async def _run(clone: Path, request: RunRequest, **options: float) -> str:
    """Run in a new worktree and return the log without the line mandor adds."""
    runner = _runner(clone, **options)
    await runner.prepare("op_1", _repository(clone), Event())
    await runner.worktree("op_1", _repository(clone)).run(request, _ignore, Event())
    return _log(clone)


def _log(clone: Path) -> str:
    return (clone.parent / "logs" / "op_1.log").read_text().split("\n", 1)[1]


def _is_running(pid: int) -> bool:
    # A finished process stays visible as Z until its parent, here init, has noticed.
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return state.stdout.strip()[:1] not in ("", "Z")


async def test_worktree_starts_from_the_newest_default_branch(clone: Path) -> None:
    before = _git(clone, "status", "--porcelain", "--branch"), _git(clone, "rev-parse", "HEAD")
    (clone / "first").write_text("edited by the owner\n")
    base = await _runner(clone).prepare("op_1", _repository(clone), Event())
    worktree = clone.parent / "worktrees" / "op_1"
    assert base == _git(clone.parent / "origin", "rev-parse", "HEAD")
    assert (worktree / "second").exists()
    assert _git(worktree, "status", "--porcelain", "--branch") == "## mandor/op_1"
    assert _git(clone, "branch", "--show-current") == "main"
    assert _git(clone, "rev-parse", "HEAD") == before[1]
    assert _git(clone, "status", "--porcelain") == "M first"
    assert (clone / "first").read_text() == "edited by the owner\n"


async def test_operations_do_not_share_a_worktree(clone: Path) -> None:
    runner = _runner(clone)
    for operation in ("op_1", "op_2"):
        await runner.prepare(operation, _repository(clone), Event())
        await runner.worktree(operation, _repository(clone)).run(
            _python("open(input(), 'w')", stdin=f"{operation}\n"),
            _ignore,
            Event(),
        )
    worktrees = clone.parent / "worktrees"
    assert not (worktrees / "op_1" / "op_2").exists()
    assert not (worktrees / "op_2" / "op_1").exists()


async def test_clone_without_origin_uses_its_own_branch(clone: Path) -> None:
    _git(clone, "remote", "remove", "origin")
    base = await _runner(clone).prepare("op_1", _repository(clone), Event())
    assert base == _git(clone, "rev-parse", "main")


async def test_interrupted_worktree_is_replaced(clone: Path) -> None:
    runner = _runner(clone)
    await runner.prepare("op_1", _repository(clone), Event())
    worktree = clone.parent / "worktrees" / "op_1"
    (worktree / "second").unlink()
    (clone / ".git" / "worktrees" / "op_1" / "locked").write_text("initializing")
    await runner.prepare("op_1", _repository(clone), Event())
    assert _git(worktree, "status", "--porcelain") == ""


async def test_unreachable_origin_fails_in_time(clone: Path) -> None:
    # The helper of this transport never answers, and its child holds on to the output.
    _git(clone, "remote", "set-url", "origin", "ext::sh -c sleep% 60")
    _git(clone, "config", "protocol.ext.allow", "always")
    start = time.monotonic()
    with pytest.raises(MandorError, match="repository app: git did not finish") as caught:
        await _runner(clone, fetch_seconds=0.5).prepare("op_1", _repository(clone), Event())
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED
    assert time.monotonic() - start < 10


async def test_credentials_of_the_remote_are_not_in_the_error(clone: Path) -> None:
    _git(clone, "remote", "set-url", "origin", "http://user:hunter2@127.0.0.1:1/app.git")
    with pytest.raises(MandorError, match=r"127\.0\.0\.1") as caught:
        await _runner(clone).prepare("op_1", _repository(clone), Event())
    assert "hunter2" not in caught.value.message


@pytest.mark.parametrize("problem", ["missing", "plain folder", "folder inside another clone"])
async def test_folder_that_is_no_clone_is_refused(clone: Path, problem: str) -> None:
    folder = clone / "inner" if problem == "folder inside another clone" else clone.parent / "x"
    if problem != "missing":
        folder.mkdir()
    with pytest.raises(MandorError, match="repository app: ") as caught:
        await _runner(clone).prepare("op_1", _repository(folder), Event())
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED


async def test_branch_that_looks_like_an_option_is_refused(clone: Path) -> None:
    with pytest.raises(MandorError, match="not a valid branch name"):
        await _runner(clone).prepare("op_1", _repository(clone, "--detach"), Event())


async def test_uncommitted_and_new_files_are_reported(clone: Path) -> None:
    runner = _runner(clone)
    base = await runner.prepare("op_1", _repository(clone), Event())
    worktree = clone.parent / "worktrees" / "op_1"
    _commit(worktree, "third")
    (worktree / "first").write_text("changed\n")
    (worktree / "new").write_text("new\n")
    report = await runner.report("op_1", _repository(clone), base)
    assert report.changes is not None
    assert report.changes.commits == 1
    assert report.changes.uncommitted == (" M first", "?? new")
    assert (report.worktree, report.branch) == (str(worktree), "mandor/op_1")


async def test_report_runs_no_program_chosen_by_the_agent(clone: Path) -> None:
    runner = _runner(clone)
    base = await runner.prepare("op_1", _repository(clone), Event())
    worktree = clone.parent / "worktrees" / "op_1"
    fake = worktree / "fake"
    _git(worktree, "init", "--quiet", "--bare", str(fake))
    _git(fake, "config", "core.bare", "false")
    _git(fake, "config", "core.fsmonitor", f"touch {clone.parent / 'escaped'}; false")
    (worktree / ".git").write_text(f"gitdir: {fake}\n")
    _git(worktree, "status")
    assert (clone.parent / "escaped").exists(), "the trap itself does not work"
    (clone.parent / "escaped").unlink()
    report = await runner.report("op_1", _repository(clone), base)
    assert report.changes is not None
    assert report.changes.uncommitted == ("?? fake/",)
    assert not (clone.parent / "escaped").exists()


async def test_removed_worktree_is_reported_without_changes(clone: Path) -> None:
    runner = _runner(clone)
    base = await runner.prepare("op_1", _repository(clone), Event())
    (clone.parent / "worktrees" / "op_1").rename(clone.parent / "moved")
    report = await runner.report("op_1", _repository(clone), base)
    assert (report.changes, report.output) == (None, ())
    with pytest.raises(MandorError, match="is gone"):
        await runner.worktree("op_1", _repository(clone)).run(_python(""), _ignore, Event())


async def test_prompt_arrives_unchanged_and_is_not_executed(clone: Path) -> None:
    prompt = "$(touch x) `touch x` 'one' \"two\"\r\n; touch x\n\té"
    source = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    await _run(clone, _python(source, stdin=prompt))
    log = (clone.parent / "logs" / "op_1.log").read_bytes()
    assert log.split(b"\n", 1)[1] == prompt.encode()
    assert not (clone.parent / "worktrees" / "op_1" / "x").exists()


async def test_agent_sees_only_the_allowed_environment(
    clone: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("WANTED", "yes")
    source = "import os; print('\\n'.join(f'{k}={v}' for k, v in os.environ.items()))"
    env = ("WANTED", "GIVEN=a=b", "ABSENT", "MANDOR_TOKEN", "MANDOR_OTHER=x", "mandor_low=x")
    seen = dict(
        line.split("=", 1) for line in (await _run(clone, _python(source, env=env))).splitlines()
    )
    assert (seen["WANTED"], seen["GIVEN"], seen["PATH"]) == ("yes", "a=b", os.environ["PATH"])
    assert "ABSENT" not in seen
    assert "OTHER_SECRET" not in seen
    assert not [name for name in seen if name.upper().startswith("MANDOR")]


async def test_large_output_and_unread_prompt_are_no_problem(clone: Path) -> None:
    source = "import sys\nfor _ in range(50): sys.stdout.write('x' * 1024 * 1024)"
    await _run(clone, _python(source, stdin="y" * 10_000_000))
    log = clone.parent / "logs" / "op_1.log"
    assert log.stat().st_size > 50 * 1024 * 1024
    assert log.stat().st_mode & 0o777 == 0o600
    report = await _runner(clone).report("op_1", _repository(clone), "main")
    assert sum(len(line) for line in report.output) <= 64 * 1024


@pytest.mark.parametrize(
    ("source", "message"),
    [
        ("raise SystemExit(3)", "ended with exit code 3"),
        ("import os; os.kill(os.getpid(), 9)", "ended with signal 9"),
    ],
)
async def test_unsuccessful_end_is_a_failure(clone: Path, source: str, message: str) -> None:
    with pytest.raises(MandorError, match=message) as caught:
        await _run(clone, _python(source))
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED


async def test_unknown_command_is_named(clone: Path) -> None:
    with pytest.raises(MandorError, match="absent-agent was not found"):
        await _run(clone, _python("", command=("absent-agent", "-p")))


# Starts a child that ignores SIGTERM, tells its process ID, and then does what is asked.
_WITH_CHILD = """
import subprocess, sys, time
child = "import signal, time; signal.signal(signal.SIGTERM, signal.SIG_IGN)\\n"
child += "print('ready', flush=True); time.sleep(60)"
process = subprocess.Popen([sys.executable, "-c", child], stdout=subprocess.PIPE)
process.stdout.readline()
print(process.pid, flush=True)
"""


async def test_timeout_stops_the_agent_and_its_children(clone: Path) -> None:
    with pytest.raises(MandorError, match="did not finish within"):
        request = _python(f"{_WITH_CHILD}time.sleep(60)", timeout_seconds=1)
        await _run(clone, request, grace_seconds=0.2)
    assert not _is_running(int(_log(clone)))


async def test_children_do_not_outlive_a_finished_agent(clone: Path) -> None:
    child = await _run(clone, _python(_WITH_CHILD), grace_seconds=0.2)
    assert not _is_running(int(child))


async def test_halt_stops_the_agent(clone: Path) -> None:
    halt = Event()

    async def on_start(_: ProcessIdentity) -> None:
        halt.set()

    runner = _runner(clone)
    await runner.prepare("op_1", _repository(clone), Event())
    with pytest.raises(Halted):
        await runner.worktree("op_1", _repository(clone)).run(
            _python("import time; time.sleep(60)"), on_start, halt
        )
    with pytest.raises(Halted):
        await runner.worktree("op_1", _repository(clone)).run(
            _python("open('x', 'w')"), _ignore, halt
        )
    assert not (clone.parent / "worktrees" / "op_1" / "x").exists()


async def test_only_the_recorded_process_is_stopped(clone: Path) -> None:
    other = await asyncio.create_subprocess_exec("sleep", "60", start_new_session=True)
    started = await process.started_at(other.pid)
    assert started
    runner = _runner(clone, grace_seconds=5)
    await runner.stop_leftover(ProcessIdentity(other.pid, "another time"), interrupt=False)
    assert other.returncode is None
    await runner.stop_leftover(ProcessIdentity(other.pid, started), interrupt=False)
    assert await other.wait() == -signal.SIGTERM
    assert await process.started_at(other.pid) is None


def test_command_for_another_user_shows_no_value_and_trusts_no_folder_of_agents(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Both systems the tests run on have this user, and nobody runs the tests as it.
    account = pwd.getpwnam("daemon")
    home = tmp_path / "home"
    monkeypatch.setattr(
        pwd, "getpwnam", lambda name: SimpleNamespace(pw_dir=home, pw_uid=account.pw_uid)
    )
    tools = {folder: tmp_path / folder for folder in ("home/.local/bin", "real")}
    for folder in tools.values():
        folder.mkdir(parents=True)
        (folder / "sudo").write_text("#!/bin/sh\n")
        (folder / "sudo").chmod(0o755)
    user = AgentUser("daemon", {"PATH": str(tools["real"]), "LANG": "C", "OTHER": "x"})
    assert user.environment == {
        "PATH": f"{tools['home/.local/bin']}:{tools['real']}",
        "LANG": "C",
    }
    env = {**user.environment, "API_KEY": "hunter2", "HOME": "/elsewhere"}
    command = user.command(("claude", "-p"), "/work", env)
    assert command[:6] == (
        str(tools["real"] / "sudo"),
        "-n",
        "-H",
        "-u",
        "daemon",
        "--preserve-env=API_KEY,LANG,PATH",
    )
    assert command[-3:] == ("/work", "claude", "-p")
    assert "hunter2" not in " ".join(command)


async def test_start_time_from_ps_identifies_a_process() -> None:
    first = await process.started_from_ps(os.getpid())
    assert first
    assert await process.started_from_ps(os.getpid()) == first
    assert await process.started_from_ps(2**22 + 1) is None
