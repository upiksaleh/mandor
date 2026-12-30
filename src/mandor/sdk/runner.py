"""Where the work of an operation happens: a runner, and the worktrees it prepares."""

from asyncio import Event
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

from mandor.sdk.check import CheckResult
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.secret import Secret


class Halted(Exception):
    """The caller asked to stop, and nothing that was started is running any more."""


@dataclass(frozen=True, slots=True)
class ProcessIdentity:
    """A process. The start time tells it apart from a later one that got the same number."""

    pid: int
    started: str


OnStart = Callable[[ProcessIdentity], Awaitable[None]]
Probe = Callable[[tuple[str, ...]], tuple[int, str]]
"""Runs a harmless command the way an agent is run. See `Runner.probe`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunRequest:
    """One command to run in a worktree. `label` names it in errors."""

    label: str
    command: tuple[str, ...]
    env: tuple[str, ...]
    stdin: str | bytes
    timeout_seconds: float
    is_work: bool = True
    """False for a command that only looks after files. The log of the operation leaves it out."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Changes:
    commits: int
    uncommitted: tuple[str, ...]
    """One line per file, starting with the two status letters of git."""


@dataclass(frozen=True, slots=True, kw_only=True)
class RunReport:
    """What an operation left behind. `changes` is missing when git cannot read the worktree."""

    worktree: str
    branch: str
    log: str
    changes: Changes | None
    output: tuple[str, ...]
    """The last lines, exactly as the agent wrote them, so not safe for a terminal."""


@dataclass(frozen=True, slots=True, kw_only=True)
class GitAccess:
    """Lets git commit and push as somebody else than the user running mandor."""

    actor: str
    """Who the code host sees, such as `github:octocat`."""
    url: str
    """Where to push to. `origin` may lead to a key of the operator."""
    username: str
    token: Secret
    author: tuple[str, str] | None
    """Name and email address for commits, unless they stay those of the operator."""


class Worktree(Protocol):
    """The folder of one operation, with a branch of its own.

    It may belong to another system user, the one agents run as. Then mandor can neither read
    nor write it, so work on files with commands. Failures are `RUNNER_EXECUTION_FAILED`;
    setting `halt` ends a call early.
    """

    @property
    def path(self) -> Path: ...

    @property
    def side_path(self) -> Path:
        """A folder next to the worktree, for files that the sandbox keeps agents from changing.

        It belongs to the same user and may not exist yet.
        """
        ...

    @property
    def branch(self) -> str: ...

    async def run(self, request: RunRequest, on_start: OnStart, halt: Event) -> None:
        """Run a command to the end. No process it started survives this call."""
        ...

    async def capture(
        self, request: RunRequest, on_start: OnStart | None, halt: Event
    ) -> tuple[int, str]:
        """Return the exit code and standard output, for a command that reports in a format.

        To end it early, it is interrupted like with Ctrl-C. An unknown command raises
        `FileNotFoundError`.
        """
        ...

    async def git(
        self, *arguments: str, timeout_seconds: float, halt: Event | None = None
    ) -> tuple[int, str, str]:
        """Run git and return its exit code, output, and errors.

        Always use this instead of starting git: an agent can write to the `.git` file here.
        """
        ...

    async def push(
        self, commit: str, branch: str, access: GitAccess | None, *, timeout_seconds: float
    ) -> tuple[int, str, str]:
        """Send a commit to `origin` as this branch, and nothing else. It is never forced.

        Without `access`, git uses the credentials of mandor, which agents never get. Returns
        what `git push --porcelain` does.
        """
        ...

    async def changes(self, base_commit: str, *, timeout_seconds: float) -> Changes: ...


class Runner(Protocol):
    """Runs commands for operations. Failures and `halt` are those of `Worktree`."""

    @property
    def name(self) -> str: ...

    def check(self) -> CheckResult | None:
        """Tell whether this machine has what the runner needs, without changing anything."""
        ...

    async def prepare(self, operation_id: str, repository: RepositorySpec, halt: Event) -> str:
        """Create a clean worktree and return the commit it starts from.

        Anything an interrupted attempt left there is thrown away.
        """
        ...

    def worktree(self, operation_id: str, repository: RepositorySpec) -> Worktree: ...

    def probe(self, command: tuple[str, ...], env: tuple[str, ...] = ()) -> tuple[int, str]:
        """Run a harmless command the way an agent would be run, outside any worktree.

        Returns its exit code and output. The code is not 0 either when it cannot be run.
        """
        ...

    async def stop_leftover(self, process: ProcessIdentity, *, interrupt: bool) -> None:
        """Stop what an earlier worker left running. Another process is never touched.

        `interrupt` asks it to end the way Ctrl-C does.
        """
        ...

    async def report(
        self, operation_id: str, repository: RepositorySpec, base_commit: str
    ) -> RunReport: ...
