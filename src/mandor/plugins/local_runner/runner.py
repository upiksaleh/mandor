import errno
import os
import signal
import tempfile
from asyncio import Event
from collections.abc import Mapping
from io import FileIO
from pathlib import Path
from typing import IO

from mandor.plugins.local_runner import process as processes
from mandor.plugins.local_runner.git import GitClone
from mandor.sdk import (
    Changes,
    ErrorCode,
    MandorError,
    OnStart,
    ProcessIdentity,
    RepositorySpec,
    RunReport,
    RunRequest,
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
_TAIL_LINES = 40
_TAIL_BYTES = 64 * 1024


def agent_environment(entries: tuple[str, ...], environment: Mapping[str, str]) -> dict[str, str]:
    """Build what an agent may see. `entries` holds `NAME` to pass on, or `NAME=value`."""
    result = {name: environment[name] for name in _BASE_ENVIRONMENT if name in environment}
    for entry in entries:
        name, given, value = entry.partition("=")
        if given:
            result[name] = value
        elif name in environment:
            result[name] = environment[name]
    # Settings and secrets of mandor stay here, even when a profile asks for them.
    return {name: value for name, value in result.items() if not name.upper().startswith("MANDOR_")}


class LocalWorktree:
    """A git worktree on this machine. Commands in it run as the current user."""

    def __init__(
        self,
        path: Path,
        branch: str,
        log: Path,
        repository: RepositorySpec,
        environment: Mapping[str, str],
        grace_seconds: float,
    ) -> None:
        self.path = path
        self.branch = branch
        self._log = log
        self._repository = repository
        self._environment = environment
        self._grace_seconds = grace_seconds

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
        self, request: RunRequest, on_start: OnStart | None, halt: Event
    ) -> tuple[int, str]:
        with tempfile.TemporaryFile() as output:
            code = await self._run(request, on_start, halt, output)
            output.seek(0)
            return code, output.read().decode(errors="replace")

    async def git(
        self, *arguments: str, timeout_seconds: float, halt: Event | None = None
    ) -> tuple[int, str, str]:
        clone = GitClone(self._repository, self._environment, timeout_seconds, halt or Event())
        if arguments[0] in ("fetch", "push"):
            await clone.use_ssh_without_questions()
        return await clone.run_in(self.path, *arguments)

    async def changes(self, base_commit: str, *, timeout_seconds: float) -> Changes:
        clone = GitClone(self._repository, self._environment, timeout_seconds, Event())
        return await clone.changes(self.path, base_commit)

    async def _run(
        self,
        request: RunRequest,
        on_start: OnStart | None,
        halt: Event,
        output: IO[bytes] | None,
    ) -> int:
        program = request.command[0]
        if not self.path.is_dir():
            raise failed(f"the worktree {self.path} is gone; start a new operation")
        try:
            # Files instead of pipes: a large output cannot block, and needs no memory here.
            with tempfile.TemporaryFile() as stdin, _open_log(self._log) as log:
                log.write(f"[mandor] {request.label}: {program}\n".encode())
                stdin.write(request.stdin.encode())
                stdin.seek(0)
                return await processes.run_process(
                    request.command,
                    cwd=self.path,
                    env=agent_environment(request.env, self._environment),
                    stdin=stdin,
                    stdout=output or log,
                    stderr=log,
                    timeout_seconds=request.timeout_seconds,
                    grace_seconds=self._grace_seconds,
                    halt=halt,
                    on_start=on_start,
                    stop_signal=signal.SIGINT if output else signal.SIGTERM,
                )
        except TimeoutError:
            minutes = f"{request.timeout_seconds / 60:g} minutes"
            raise failed(f"{request.label} {program} did not finish within {minutes}") from None
        except FileNotFoundError:
            raise
        except OSError as error:
            reason = error.strerror
            if error.errno == errno.E2BIG:
                reason = "the prompt is too long to be passed as an argument"
            raise failed(f"cannot run {request.label} {program}: {reason}") from error


class LocalRunner:
    """Runs agents on this machine, each in a git worktree of its own."""

    name = "local"

    def __init__(
        self,
        data_path: Path,
        environment: Mapping[str, str],
        *,
        grace_seconds: float = 10,
        fetch_seconds: float = _FETCH_SECONDS,
    ) -> None:
        self._data_path = data_path
        self._environment = environment
        self._grace_seconds = grace_seconds
        self._fetch_seconds = fetch_seconds

    async def prepare(self, operation_id: str, repository: RepositorySpec, halt: Event) -> str:
        worktree = self.worktree(operation_id, repository)
        try:
            worktree.path.parent.mkdir(mode=0o700, exist_ok=True)
            clone = GitClone(repository, self._environment, self._fetch_seconds, halt)
            return await clone.add_worktree(worktree.path, worktree.branch)
        except OSError as error:
            raise failed(f"cannot create the worktree {worktree.path}: {error.strerror}") from error

    def worktree(self, operation_id: str, repository: RepositorySpec) -> LocalWorktree:
        return LocalWorktree(
            self._data_path / "worktrees" / operation_id,
            f"mandor/{operation_id}",
            self._log(operation_id),
            repository,
            self._environment,
            self._grace_seconds,
        )

    async def stop_leftover(self, process: ProcessIdentity, *, interrupt: bool) -> None:
        stop_signal = signal.SIGINT if interrupt else signal.SIGTERM
        await processes.stop_leftover(process, stop_signal, self._grace_seconds)

    async def report(
        self, operation_id: str, repository: RepositorySpec, base_commit: str
    ) -> RunReport:
        worktree, log = self.worktree(operation_id, repository), self._log(operation_id)
        changes = None
        try:
            if worktree.path.is_dir():
                changes = await worktree.changes(base_commit, timeout_seconds=_REPORT_SECONDS)
        except MandorError:
            pass
        return RunReport(
            worktree=str(worktree.path),
            branch=worktree.branch,
            log=str(log),
            changes=changes,
            output=_tail(log),
        )

    def _log(self, operation_id: str) -> Path:
        return self._data_path / "logs" / f"{operation_id}.log"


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
