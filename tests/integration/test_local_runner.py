import asyncio
import os
import pwd
import shutil
import signal
import subprocess
import sys
import time
from asyncio import Event
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
from places import place_of

from mandor.plugins.local_runner import process as process
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.plugins.local_runner.user import AgentUser
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import Halted, Prepared, ProcessIdentity, RunRequest, WorktreePlace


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
    await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())
    await runner.worktree("op_1", place_of("op_1"), _repository(clone)).run(
        request, _ignore, Event()
    )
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
    base = (
        await _runner(clone).prepare(place_of("op_1"), _repository(clone), None, None, Event())
    ).commit
    worktree = clone.parent / "worktrees" / "op_1"
    assert base == _git(clone.parent / "origin", "rev-parse", "HEAD")
    assert (worktree / "second").exists()
    assert _git(worktree, "status", "--porcelain", "--branch") == "## mandor/op_1"
    assert _git(clone, "branch", "--show-current") == "main"
    assert _git(clone, "rev-parse", "HEAD") == before[1]
    assert _git(clone, "status", "--porcelain") == "M first"
    assert (clone / "first").read_text() == "edited by the owner\n"


async def test_worktree_can_start_from_the_branch_of_a_pull_request(clone: Path) -> None:
    origin = clone.parent / "origin"
    _git(origin, "switch", "--quiet", "--create", "feat/12-export", "HEAD~1")
    pushed = _commit(origin, "third")
    base = (
        await _runner(clone).prepare(
            place_of("op_1"), _repository(clone), "feat/12-export", None, Event()
        )
    ).commit
    worktree = clone.parent / "worktrees" / "op_1"
    assert base == pushed
    assert ((worktree / "third").exists(), (worktree / "second").exists()) == (True, False)
    assert _git(worktree, "status", "--porcelain", "--branch") == "## mandor/op_1"
    # The clone of the owner gets no branch from it.
    assert _git(clone, "branch", "--format=%(refname:short)", "--list", "feat/*") == ""


async def test_branch_that_is_gone_is_named(clone: Path) -> None:
    with pytest.raises(MandorError, match="feat/12-export") as caught:
        await _runner(clone).prepare(
            place_of("op_1"), _repository(clone), "feat/12-export", None, Event()
        )
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED


async def test_operations_do_not_share_a_worktree(clone: Path) -> None:
    runner = _runner(clone)
    for operation in ("op_1", "op_2"):
        await runner.prepare(place_of(operation), _repository(clone), None, None, Event())
        await runner.worktree(operation, place_of(operation), _repository(clone)).run(
            _python("open(input(), 'w')", stdin=f"{operation}\n"),
            _ignore,
            Event(),
        )
    worktrees = clone.parent / "worktrees"
    assert not (worktrees / "op_1" / "op_2").exists()
    assert not (worktrees / "op_2" / "op_1").exists()


async def test_clone_without_origin_uses_its_own_branch(clone: Path) -> None:
    _git(clone, "remote", "remove", "origin")
    base = (
        await _runner(clone).prepare(place_of("op_1"), _repository(clone), None, None, Event())
    ).commit
    assert base == _git(clone, "rev-parse", "main")


async def test_interrupted_worktree_is_replaced(clone: Path) -> None:
    runner = _runner(clone)
    await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())
    worktree = clone.parent / "worktrees" / "op_1"
    (worktree / "second").unlink()
    (clone / ".git" / "worktrees" / "op_1" / "locked").write_text("initializing")
    await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())
    assert _git(worktree, "status", "--porcelain") == ""


async def _again(
    runner: LocalRunner, clone: Path, found: Prepared, branch: str | None = None
) -> Prepared:
    """Get a worktree ready for another operation, after the first one published its work."""
    return await runner.prepare(found.place, _repository(clone), branch, found.commit, Event())


@pytest.fixture
async def used(clone: Path) -> Prepared:
    """A worktree in which an operation has worked."""
    place = WorktreePlace(
        path=str(clone.parent / "work" / "app" / "12-export"), git_name="", branch="mandor/op_1"
    )
    return await _runner(clone).prepare(place, _repository(clone), None, None, Event())


async def test_next_operation_goes_on_in_the_same_worktree(clone: Path, used: Prepared) -> None:
    folder = clone.parent / "work" / "app" / "12-export"
    assert (used.place.path, used.place.git_name) == (str(folder), "12-export")
    (clone / ".git" / "info" / "exclude").write_text("cache\n")
    (folder / "cache").write_text("took an hour\n")
    third = _commit(clone.parent / "origin", "third")
    again = await _again(_runner(clone), clone, used)
    assert (again.place, again.commit) == (used.place, third)
    assert (folder / "third").exists()
    assert (folder / "cache").read_text() == "took an hour\n"
    assert _git(folder, "status", "--porcelain", "--branch") == "## mandor/op_1"


async def test_worktree_moves_to_the_branch_of_its_pull_request(
    clone: Path, used: Prepared
) -> None:
    folder, origin = Path(used.place.path or ""), clone.parent / "origin"
    own = _commit(folder, "own")
    _git(folder, "push", "--quiet", str(origin), "HEAD:refs/heads/feat/12-export")
    saved = replace(used, commit=own)
    # Nothing to do, and nothing done.
    assert (await _again(_runner(clone), clone, saved, "feat/12-export")).commit == own
    _git(origin, "switch", "--quiet", "feat/12-export")
    theirs = _commit(origin, "theirs")
    again = await _again(_runner(clone), clone, saved, "feat/12-export")
    assert again.commit == theirs == _git(folder, "rev-parse", "HEAD")
    assert (folder / "own").exists()


async def test_work_that_is_nowhere_else_is_never_thrown_away(clone: Path, used: Prepared) -> None:
    folder = Path(used.place.path or "")
    _commit(clone.parent / "origin", "third")
    (folder / "first").write_text("half of it\n")
    (folder / "new").write_text("new\n")
    with pytest.raises(MandorError, match="commits: 0, files not committed: 2") as caught:
        await _again(_runner(clone), clone, used)
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED
    assert caught.value.message.endswith("\n   M first\n  ?? new")
    assert ((folder / "first").read_text(), (folder / "new").read_text()) == (
        "half of it\n",
        "new\n",
    )
    _git(folder, "add", "--all")
    _git(folder, "commit", "--quiet", "--message", "own")
    own = _git(folder, "rev-parse", "HEAD")
    with pytest.raises(MandorError, match="commits: 1, files not committed: 0"):
        await _again(_runner(clone), clone, used)
    assert _git(folder, "rev-parse", "HEAD") == own
    # Once somebody has merged it, it is somewhere else.
    origin = clone.parent / "origin"
    _git(origin, "pull", "--quiet", "--no-rebase", "--no-edit", str(folder), "HEAD")
    merged = _git(origin, "rev-parse", "HEAD")
    assert (await _again(_runner(clone), clone, used)).commit == merged


async def test_history_that_somebody_rewrote_is_followed(clone: Path, used: Prepared) -> None:
    folder, origin = Path(used.place.path or ""), clone.parent / "origin"
    own = _commit(folder, "own")
    _git(folder, "push", "--quiet", str(origin), "HEAD:refs/heads/feat/12-export")
    _git(origin, "switch", "--quiet", "feat/12-export")
    _git(origin, "commit", "--quiet", "--amend", "--message", "better words")
    rewritten = _git(origin, "rev-parse", "HEAD")
    again = await _again(_runner(clone), clone, replace(used, commit=own), "feat/12-export")
    assert again.commit == rewritten == _git(folder, "rev-parse", "HEAD")


async def test_worktree_that_somebody_deleted_is_made_again(clone: Path, used: Prepared) -> None:
    folder = Path(used.place.path or "")
    shutil.rmtree(folder)
    again = await _again(_runner(clone), clone, used)
    assert again.place == used.place
    assert (folder / "second").exists()


async def test_folder_of_the_operator_is_left_alone(clone: Path) -> None:
    projects = clone.parent / "projects"
    (projects / "app").mkdir(parents=True)
    runner = LocalRunner(clone.parent, os.environ, worktrees_path=projects)
    assert runner.path_for("app/12-export") == str(projects / "app" / "12-export")
    (projects / "app" / "12-export").mkdir()
    (projects / "app" / "13-other").symlink_to("nowhere")
    assert runner.path_for("app/12-export") is None
    assert runner.path_for("app/13-other") is None


async def test_worktrees_with_the_same_last_name_are_kept_apart(clone: Path) -> None:
    runner, repository = _runner(clone), _repository(clone)
    # Somebody made one of their own in the same clone.
    _git(clone, "worktree", "add", "--quiet", "-b", "mine", str(clone.parent / "12-export"))
    own = _commit(clone.parent / "12-export", "mine")
    found: list[Prepared] = []
    for number in (1, 2):
        path = clone.parent / "work" / str(number) / "12-export"
        place = WorktreePlace(path=str(path), git_name="", branch=f"mandor/op_{number}")
        found.append(await runner.prepare(place, repository, None, None, Event()))
        _commit(path, f"commit-{number}")
    assert len({"12-export", *(prepared.place.git_name for prepared in found)}) == 3
    for number, prepared in enumerate(found, 1):
        code, output, _ = await runner.worktree("op", prepared.place, repository).git(
            "log", "-1", "--format=%s", timeout_seconds=10
        )
        assert (code, output.strip()) == (0, f"commit-{number}")
        unsaved = await runner.unsaved(prepared.place, repository, prepared.commit)
        assert (unsaved.commits, unsaved.uncommitted) == (1, ())
        await runner.remove(prepared.place, repository)
    assert _git(clone.parent / "12-export", "rev-parse", "HEAD") == own
    assert len(_git(clone, "worktree", "list").splitlines()) == 2


async def test_removed_worktree_is_gone_for_git_as_well(clone: Path, used: Prepared) -> None:
    runner, repository = _runner(clone), _repository(clone)
    (Path(used.place.path or "") / "new").write_text("new\n")
    assert (await runner.unsaved(used.place, repository, used.commit)).uncommitted == ("?? new",)
    for _ in range(2):
        await runner.remove(used.place, repository)
        assert len(_git(clone, "worktree", "list").splitlines()) == 1
    unsaved = await runner.unsaved(used.place, repository, used.commit)
    assert (unsaved.commits, unsaved.uncommitted) == (0, ())


async def test_unreachable_origin_fails_in_time(clone: Path) -> None:
    # The helper of this transport never answers, and its child holds on to the output.
    _git(clone, "remote", "set-url", "origin", "ext::sh -c sleep% 60")
    _git(clone, "config", "protocol.ext.allow", "always")
    start = time.monotonic()
    with pytest.raises(MandorError, match="repository app: git did not finish") as caught:
        await _runner(clone, fetch_seconds=0.5).prepare(
            place_of("op_1"), _repository(clone), None, None, Event()
        )
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED
    assert time.monotonic() - start < 10


async def test_credentials_of_the_remote_are_not_in_the_error(clone: Path) -> None:
    _git(clone, "remote", "set-url", "origin", "http://user:hunter2@127.0.0.1:1/app.git")
    with pytest.raises(MandorError, match=r"127\.0\.0\.1") as caught:
        await _runner(clone).prepare(place_of("op_1"), _repository(clone), None, None, Event())
    assert "hunter2" not in caught.value.message


@pytest.mark.parametrize("problem", ["missing", "plain folder", "folder inside another clone"])
async def test_folder_that_is_no_clone_is_refused(clone: Path, problem: str) -> None:
    folder = clone / "inner" if problem == "folder inside another clone" else clone.parent / "x"
    if problem != "missing":
        folder.mkdir()
    with pytest.raises(MandorError, match="repository app: ") as caught:
        await _runner(clone).prepare(place_of("op_1"), _repository(folder), None, None, Event())
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED


async def test_branch_that_looks_like_an_option_is_refused(clone: Path) -> None:
    with pytest.raises(MandorError, match="not a valid branch name"):
        await _runner(clone).prepare(
            place_of("op_1"), _repository(clone, "--detach"), None, None, Event()
        )


async def test_uncommitted_and_new_files_are_reported(clone: Path) -> None:
    runner = _runner(clone)
    base = (await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())).commit
    worktree = clone.parent / "worktrees" / "op_1"
    _commit(worktree, "third")
    (worktree / "first").write_text("changed\n")
    (worktree / "new").write_text("new\n")
    report = await runner.report("op_1", place_of("op_1"), _repository(clone), base)
    assert report.changes is not None
    assert report.changes.commits == 1
    assert report.changes.uncommitted == (" M first", "?? new")
    assert (report.worktree, report.branch) == (str(worktree), "mandor/op_1")


async def test_report_runs_no_program_chosen_by_the_agent(clone: Path) -> None:
    runner = _runner(clone)
    base = (await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())).commit
    worktree = clone.parent / "worktrees" / "op_1"
    fake = worktree / "fake"
    _git(worktree, "init", "--quiet", "--bare", str(fake))
    _git(fake, "config", "core.bare", "false")
    _git(fake, "config", "core.fsmonitor", f"touch {clone.parent / 'escaped'}; false")
    (worktree / ".git").write_text(f"gitdir: {fake}\n")
    _git(worktree, "status")
    assert (clone.parent / "escaped").exists(), "the trap itself does not work"
    (clone.parent / "escaped").unlink()
    report = await runner.report("op_1", place_of("op_1"), _repository(clone), base)
    assert report.changes is not None
    assert report.changes.uncommitted == ("?? fake/",)
    assert not (clone.parent / "escaped").exists()


async def test_removed_worktree_is_reported_without_changes(clone: Path) -> None:
    runner = _runner(clone)
    base = (await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())).commit
    (clone.parent / "worktrees" / "op_1").rename(clone.parent / "moved")
    report = await runner.report("op_1", place_of("op_1"), _repository(clone), base)
    assert (report.changes, report.output) == (None, ())
    with pytest.raises(MandorError, match="is gone"):
        await runner.worktree("op_1", place_of("op_1"), _repository(clone)).run(
            _python(""), _ignore, Event()
        )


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
    report = await _runner(clone).report("op_1", place_of("op_1"), _repository(clone), "main")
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
    await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())
    with pytest.raises(Halted):
        await runner.worktree("op_1", place_of("op_1"), _repository(clone)).run(
            _python("import time; time.sleep(60)"), on_start, halt
        )
    with pytest.raises(Halted):
        await runner.worktree("op_1", place_of("op_1"), _repository(clone)).run(
            _python("open('x', 'w')"), _ignore, halt
        )
    assert not (clone.parent / "worktrees" / "op_1" / "x").exists()


async def test_output_is_passed_on_while_the_command_still_works(clone: Path) -> None:
    halt, lines = Event(), list[str]()

    async def on_line(line: str) -> None:
        lines.append(line)
        if line == "second":
            # The command waits for ever, so this comes before its end.
            halt.set()

    runner = _runner(clone)
    await runner.prepare(place_of("op_1"), _repository(clone), None, None, Event())
    worktree = runner.worktree("op_1", place_of("op_1"), _repository(clone))
    source = "print('first\\nsecond\\nthi', end='', flush=True); import time; time.sleep(60)"
    with pytest.raises(Halted):
        await worktree.capture(_python(source), None, halt, on_line)
    assert lines == ["first", "second", "thi"]
    lines.clear()
    # Longer than what is read at once, and over before anybody looks.
    source = "print('x' * 3_000_000); print('\\nend')"
    code, output = await worktree.capture(_python(source), None, Event(), on_line)
    assert (code, output) == (0, "\n".join(lines) + "\n")
    assert [len(line) for line in lines] == [3_000_000, 0, 3]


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


async def test_trial_merge_leaves_the_clone_alone_even_on_conflict(clone: Path) -> None:
    origin = clone.parent / "origin"
    base = _git(origin, "rev-parse", "HEAD")
    _git(origin, "switch", "-c", "topic", "HEAD~1")
    head = _commit(origin, "other")
    (clone / "first").write_text("local edit")
    runner = _runner(clone)
    tree = await runner.merge_tree(_repository(clone), "topic", head, base)
    assert tree and _git(clone, "ls-tree", "--name-only", tree).splitlines() == [
        "first",
        "other",
        "second",
    ]
    (origin / "second").write_text("different")
    _git(origin, "add", "second")
    _git(origin, "commit", "-m", "conflict")
    with pytest.raises(MandorError):
        await runner.merge_tree(_repository(clone), "topic", head, base)
    assert (
        await runner.merge_tree(
            _repository(clone), "topic", _git(origin, "rev-parse", "HEAD"), base
        )
        is None
    )
    assert (clone / "first").read_text() == "local edit"
    assert _git(clone, "branch", "--show-current") == "main"
