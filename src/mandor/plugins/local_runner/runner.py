import contextlib
import errno
import os
import signal
import subprocess
import tempfile
from asyncio import Event, Lock, create_task, timeout, to_thread
from collections.abc import Callable, Mapping
from dataclasses import replace
from functools import partial
from io import FileIO
from pathlib import Path
from typing import IO

from mandor.plugins.local_runner import process as processes
from mandor.plugins.local_runner.git import AgentRepository, GitClone, Location
from mandor.plugins.local_runner.user import AgentUser
from mandor.sdk import (
    CONFIG_VARIABLE,
    OPERATION_VARIABLE,
    Changes,
    CheckResult,
    CheckStatus,
    ErrorCode,
    GitAccess,
    MandorError,
    OnLine,
    OnStart,
    Prepared,
    ProcessIdentity,
    RepositorySpec,
    RunReport,
    RunRequest,
    WorktreePlace,
)

_BASE_ENVIRONMENT = (
    "HOME",
    "PATH",
    "USER",
    "LOGNAME",
    "SHELL",
    "LANG",
    "LC_ALL",
    "TMPDIR",
    "TERM",
)
_FETCH_SECONDS = 120
_REPORT_SECONDS = 10
_PROBE_SECONDS = 10
_FOLLOW_SECONDS = 0.5
_FOLLOW_BYTES = 1024 * 1024
_TAIL_LINES = 40
_TAIL_BYTES = 64 * 1024


def agent_environment(
    entries: tuple[str, ...], environment: Mapping[str, str], user: AgentUser | None
) -> dict[str, str]:
    """Build what an agent may see. `entries` holds `NAME` to pass on, or `NAME=value`."""
    if user:
        result = dict(user.environment)
    else:
        result = {name: environment[name] for name in _BASE_ENVIRONMENT if name in environment}
    for entry in entries:
        name, given, value = entry.partition("=")
        if given:
            result[name] = value
        elif name in environment:
            result[name] = environment[name]
    # Settings and secrets of mandor stay here, even when a profile asks for them.
    return {
        name: value
        for name, value in result.items()
        if not name.upper().startswith("MANDOR_") or name in (CONFIG_VARIABLE, OPERATION_VARIABLE)
    }


class LocalWorktree:
    """A git worktree on this machine.

    Commands in it run as `user`, or as the current user when there is none.
    """

    def __init__(
        self,
        at: Location,
        side_path: Path,
        branch: str,
        log: Path,
        open_git: Callable[[float, Event], GitClone | AgentRepository],
        environment: Mapping[str, str],
        grace_seconds: float,
        user: AgentUser | None,
    ) -> None:
        self.path = at.path
        self._at = at
        self.side_path = side_path
        self.branch = branch
        self._log = log
        self._open_git = open_git
        self._environment = environment
        self._grace_seconds = grace_seconds
        self._user = user

    async def run(self, request: RunRequest, on_start: OnStart, halt: Event) -> None:
        program = request.command[0]
        try:
            code = await self._run(request, on_start, halt, None)
        except FileNotFoundError as error:
            raise failed(f"{request.label} command {program} was not found") from error
        if code != 0:
            how = f"exit code {code}" if code > 0 else f"signal {-code}"
            raise failed(f"{request.label} {program} ended with {how}")

    async def capture(
        self,
        request: RunRequest,
        on_start: OnStart | None,
        halt: Event,
        on_line: OnLine | None = None,
    ) -> tuple[int, str]:
        with tempfile.TemporaryFile() as output:
            ended = Event()
            follower = create_task(_follow(output, on_line, ended)) if on_line else None
            try:
                code = await self._run(request, on_start, halt, output)
            finally:
                ended.set()
                if follower:
                    await follower
            output.seek(0)
            return code, output.read().decode(errors="replace")

    async def git(
        self, *arguments: str, timeout_seconds: float, halt: Event | None = None
    ) -> tuple[int, str, str]:
        git = self._open_git(timeout_seconds, halt or Event())
        return await git.run_in(self._at, *arguments)

    async def changes(self, base_commit: str, *, timeout_seconds: float) -> Changes:
        if self._is_gone():
            raise self._gone()
        return await self._open_git(timeout_seconds, Event()).changes(self._at, base_commit)

    async def push(
        self, commit: str, branch: str, access: GitAccess | None, *, timeout_seconds: float
    ) -> tuple[int, str, str]:
        git = self._open_git(timeout_seconds, Event())
        return await git.push(self._at, commit, branch, access)

    def note(self, title: str, text: str) -> None:
        with _open_log(self._log) as log:
            log.write(f"[mandor] {title}:\n{text.rstrip()}\n".encode())

    def _is_gone(self) -> bool:
        # The folder of another user cannot be looked at. Entering it tells the same later.
        return self._user is None and not self.path.is_dir()

    def _gone(self) -> MandorError:
        return failed(f"the worktree {self.path} is gone; start a new operation")

    async def _run(
        self,
        request: RunRequest,
        on_start: OnStart | None,
        halt: Event,
        output: IO[bytes] | None,
    ) -> int:
        program = request.command[0]
        if self._is_gone():
            raise self._gone()
        given = request.stdin
        try:
            # Files instead of pipes: a large output cannot block, and needs no memory here.
            with (
                tempfile.TemporaryFile() as stdin,
                _open_log(self._log if request.is_work else Path(os.devnull)) as log,
            ):
                log.write(f"[mandor] {request.label}: {program}\n".encode())
                stdin.write(given.encode() if isinstance(given, str) else given)
                stdin.seek(0)
                return await processes.run_process(
                    request.command,
                    cwd=self.path,
                    env=agent_environment(request.env, self._environment, self._user),
                    stdin=stdin,
                    stdout=output or log,
                    stderr=log,
                    timeout_seconds=request.timeout_seconds,
                    grace_seconds=self._grace_seconds,
                    halt=halt,
                    on_start=on_start,
                    stop_signal=signal.SIGINT if output else signal.SIGTERM,
                    user=self._user,
                )
        except TimeoutError:
            minutes = f"{request.timeout_seconds / 60:g} minutes"
            raise failed(f"{request.label} {program} did not finish within {minutes}") from None
        except FileNotFoundError:
            raise
        except NotADirectoryError as error:
            raise self._gone() from error
        except OSError as error:
            reason = error.strerror
            if error.errno == errno.E2BIG:
                reason = "the prompt is too long to be passed as an argument"
            raise failed(f"cannot run {request.label} {program}: {reason}") from error


class LocalRunner:
    """Runs agents on this machine, in git worktrees.

    With `run_as`, everything about them belongs to that system user and is kept in its home.
    """

    name = "local"

    def __init__(
        self,
        data_path: Path,
        environment: Mapping[str, str],
        *,
        run_as: str | None = None,
        worktrees_path: Path | None = None,
        grace_seconds: float = 10,
        fetch_seconds: float = _FETCH_SECONDS,
    ) -> None:
        self._data_path = data_path
        self._environment = environment
        self._grace_seconds = grace_seconds
        self._fetch_seconds = fetch_seconds
        self._preparing: dict[str, Lock] = {}
        self._user = AgentUser(run_as, environment) if run_as else None
        self._base = self._user.home / "mandor" if self._user else data_path
        self._worktrees = self._base / "worktrees"
        if worktrees_path and self._user is None:
            self._worktrees = worktrees_path

    def path_for(self, name: str) -> str | None:
        path = self._worktrees / name
        # Nobody but mandor puts anything in the folder it has in the home of another user.
        if self._user is None and os.path.lexists(path):
            return None
        return str(path)

    async def _clone_lock(self, repository: RepositorySpec) -> Lock:
        key = await to_thread(os.path.realpath, repository.working_directory)
        return self._preparing.setdefault(key, Lock())

    async def merge_tree(
        self, repository: RepositorySpec, branch: str, head: str, base: str
    ) -> str | None:
        git = GitClone(repository, self._environment, self._fetch_seconds, Event())
        async with await self._clone_lock(repository):
            if (
                await git.newest_commit(branch) != head
                or await git.newest_commit(repository.default_branch) != base
            ):
                raise failed("the pull request or its base changed during the trial merge")
            code, output, _ = await git.run("merge-tree", "--write-tree", head, base)
            if code == 1:
                return None
            if code or not output.strip():
                raise failed("git merge-tree could not compute the trial merge")
            return output.strip()

    async def prepare(
        self,
        place: WorktreePlace,
        repository: RepositorySpec,
        branch: str | None,
        saved: str | None,
        halt: Event,
    ) -> Prepared:
        at, start = self._locate(place), branch or repository.default_branch
        git = self._open_git(repository, self._fetch_seconds, halt)
        try:
            async with await self._clone_lock(repository):
                if saved and await git.has_worktree(at):
                    return Prepared(place=place, commit=await git.move_worktree(at, start, saved))
                if self._user is None:
                    at.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                git_name, commit = await git.add_worktree(at, place.branch, start)
        except OSError as error:
            raise failed(f"cannot create the worktree {at.path}: {error.strerror}") from error
        return Prepared(place=replace(place, git_name=git_name), commit=commit)

    async def unsaved(
        self, place: WorktreePlace, repository: RepositorySpec, saved: str
    ) -> Changes:
        at = self._locate(place)
        git = self._open_git(repository, _REPORT_SECONDS, Event())
        if not await git.has_worktree(at):
            return Changes(commits=0, uncommitted=())
        return await git.changes(at, saved)

    async def remove(self, place: WorktreePlace, repository: RepositorySpec) -> None:
        at = self._locate(place)
        try:
            await self._open_git(repository, self._fetch_seconds, Event()).remove_worktree(at)
        except OSError as error:
            raise failed(f"cannot delete the worktree {at.path}: {error.strerror}") from error

    def _locate(self, place: WorktreePlace) -> Location:
        # Before mandor remembered the place, every worktree was in this folder.
        path = Path(place.path) if place.path else self._base / "worktrees" / place.git_name
        return Location(path, place.git_name)

    def worktree(
        self, operation_id: str, place: WorktreePlace, repository: RepositorySpec
    ) -> LocalWorktree:
        return LocalWorktree(
            self._locate(place),
            self._base / "workflows" / operation_id,
            place.branch,
            self._log(operation_id),
            partial(self._open_git, repository),
            self._environment,
            self._grace_seconds,
            self._user,
        )

    def _open_git(
        self, repository: RepositorySpec, timeout_seconds: float, halt: Event
    ) -> GitClone | AgentRepository:
        clone = GitClone(repository, self._environment, timeout_seconds, halt)
        if self._user is None:
            return clone
        folder = self._base / "repos"
        return AgentRepository(repository, clone, self._user, folder, timeout_seconds, halt)

    def check(self) -> CheckResult | None:
        if self._user is None:
            return None
        if self.probe(("true",))[0] != 0:
            return CheckResult("runner", CheckStatus.FAIL, self._user.refusal().message)
        return CheckResult("runner", CheckStatus.OK, f"agents run as {self._user.name}")

    def probe(self, command: tuple[str, ...], env: tuple[str, ...] = ()) -> tuple[int, str]:
        values = agent_environment(env, self._environment, self._user)
        try:
            done = subprocess.run(
                self._user.command(command, "/", values) if self._user else command,
                cwd="/",
                env=values,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=_PROBE_SECONDS,
            )
        except (OSError, subprocess.SubprocessError) as error:
            return -1, str(error)
        return done.returncode, done.stdout.strip()

    async def stop_leftover(self, process: ProcessIdentity, *, interrupt: bool) -> None:
        stop_signal = signal.SIGINT if interrupt else signal.SIGTERM
        await processes.stop_leftover(process, stop_signal, self._grace_seconds, self._user)

    async def report(
        self,
        operation_id: str,
        place: WorktreePlace,
        repository: RepositorySpec,
        base_commit: str,
    ) -> RunReport:
        worktree, log = self.worktree(operation_id, place, repository), self._log(operation_id)
        changes = None
        with contextlib.suppress(MandorError):
            changes = await worktree.changes(base_commit, timeout_seconds=_REPORT_SECONDS)
        return RunReport(
            worktree=str(worktree.path),
            branch=worktree.branch,
            log=str(log),
            changes=changes,
            output=_tail(log),
        )

    def _log(self, operation_id: str) -> Path:
        return self._data_path / "logs" / f"{operation_id}.log"


async def _follow(output: IO[bytes], on_line: OnLine, ended: Event) -> None:
    """Pass on the lines of a command while it writes them, and the rest once it has ended."""
    position, rest = 0, b""
    while not ended.is_set():
        with contextlib.suppress(TimeoutError):
            async with timeout(_FOLLOW_SECONDS):
                await ended.wait()
        # Moving in the file would also move the place where the command goes on writing.
        while found := os.pread(output.fileno(), _FOLLOW_BYTES, position):
            position += len(found)
            *lines, rest = (rest + found).split(b"\n")
            for line in lines:
                await on_line(line.decode(errors="replace"))
    if rest:
        await on_line(rest.decode(errors="replace"))


def _open_log(path: Path) -> FileIO:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    return FileIO(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab")


def _tail(path: Path) -> tuple[str, ...]:
    try:
        with path.open("rb") as file:
            size = file.seek(0, os.SEEK_END)
            file.seek(max(0, size - _TAIL_BYTES))
            content = file.read()
    except OSError:
        return ()
    return tuple(content.decode(errors="replace").splitlines()[-_TAIL_LINES:])


def failed(message: str) -> MandorError:
    return MandorError(ErrorCode.RUNNER_EXECUTION_FAILED, message)
