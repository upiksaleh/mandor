import os
import tempfile
from asyncio import Event
from collections.abc import Awaitable, Callable, Mapping
from io import FileIO
from pathlib import Path
from subprocess import STDOUT

from mandor.adapters.runners import process as processes
from mandor.adapters.runners.git import GitClone
from mandor.application.ports.runner import ProcessIdentity, RunReport, RunRequest
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.repositories.model import RepositorySpec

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


class LocalRunner:
    """Runs agents on this machine as the current user, each in a git worktree of its own."""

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
        path = self._worktree(operation_id)
        try:
            path.parent.mkdir(mode=0o700, exist_ok=True)
            clone = GitClone(repository, self._environment, self._fetch_seconds, halt)
            return await clone.add_worktree(path, _branch(operation_id))
        except OSError as error:
            raise _failed(f"cannot create the worktree {path}: {error.strerror}") from error

    async def run(
        self,
        request: RunRequest,
        on_start: Callable[[ProcessIdentity], Awaitable[None]],
        halt: Event,
    ) -> None:
        program = request.command[0]
        worktree = self._worktree(request.operation_id)
        if not worktree.is_dir():
            raise _failed(f"the worktree {worktree} is gone; start a new operation")
        try:
            # Files instead of pipes: a large output cannot block, and needs no memory here.
            with tempfile.TemporaryFile() as stdin, self._open_log(request.operation_id) as log:
                log.write(f"[mandor] {request.label}: {program}\n".encode())
                stdin.write(request.stdin.encode())
                stdin.seek(0)
                code = await processes.run_process(
                    request.command,
                    cwd=worktree,
                    env=agent_environment(request.env, self._environment),
                    stdin=stdin,
                    stdout=log,
                    stderr=STDOUT,
                    timeout_seconds=request.timeout_seconds,
                    grace_seconds=self._grace_seconds,
                    halt=halt,
                    on_start=on_start,
                )
        except TimeoutError:
            minutes = f"{request.timeout_seconds / 60:g} minutes"
            raise _failed(f"{request.label} {program} did not finish within {minutes}") from None
        except FileNotFoundError as error:
            raise _failed(f"{request.label} command {program} was not found") from error
        except OSError as error:
            raise _failed(f"cannot run {request.label} {program}: {error.strerror}") from error
        if code != 0:
            how = f"exit code {code}" if code > 0 else f"signal {-code}"
            raise _failed(f"{request.label} {program} ended with {how}")

    async def stop_leftover(self, process: ProcessIdentity) -> None:
        await processes.stop_leftover(process, self._grace_seconds)

    async def report(
        self, operation_id: str, repository: RepositorySpec, base_commit: str
    ) -> RunReport:
        path = self._worktree(operation_id)
        try:
            clone = GitClone(repository, self._environment, _REPORT_SECONDS, Event())
            changes = await clone.changes(path, base_commit) if path.is_dir() else None
        except MandorError:
            changes = None
        return RunReport(
            worktree=str(path),
            branch=_branch(operation_id),
            log=str(self._log(operation_id)),
            changes=changes,
            output=_tail(self._log(operation_id)),
        )

    def _worktree(self, operation_id: str) -> Path:
        return self._data_path / "worktrees" / operation_id

    def _log(self, operation_id: str) -> Path:
        return self._data_path / "logs" / f"{operation_id}.log"

    def _open_log(self, operation_id: str) -> FileIO:
        path = self._log(operation_id)
        path.parent.mkdir(mode=0o700, exist_ok=True)
        return FileIO(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab")


def _branch(operation_id: str) -> str:
    return f"mandor/{operation_id}"


def _tail(path: Path) -> tuple[str, ...]:
    try:
        with path.open("rb") as file:
            size = file.seek(0, os.SEEK_END)
            file.seek(max(0, size - _TAIL_BYTES))
            content = file.read()
    except OSError:
        return ()
    return tuple(content.decode(errors="replace").splitlines()[-_TAIL_LINES:])


def _failed(message: str) -> MandorError:
    return MandorError(ErrorCode.RUNNER_EXECUTION_FAILED, message)
