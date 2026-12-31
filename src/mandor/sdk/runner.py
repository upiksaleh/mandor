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
OnLine = Callable[[str], Awaitable[None]]
Probe = Callable[[tuple[str, ...]], tuple[int, str]]
"""Runs a harmless command the way an agent is run. See `Runner.probe`."""


@dataclass(frozen=True, slots=True, kw_only=True)
class WorktreePlace:
    """Where a worktree is. It stays there, whatever becomes of the configuration."""

    path: str | None
    """Missing for one from before mandor remembered this. The runner still knows the place."""
    git_name: str
    """What git calls the worktree inside of the repository. Empty until there is one."""
    branch: str
    """A branch that only this worktree has."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Prepared:
    place: WorktreePlace
    commit: str
    """What the operation starts from."""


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
    """A folder with a branch of its own, for one operation after the other.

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
        self,
        request: RunRequest,
        on_start: OnStart | None,
        halt: Event,
        on_line: OnLine | None = None,
    ) -> tuple[int, str]:
        """Return the exit code and standard output, for a command that reports in a format.

        `on_line` gets every line soon after it was written, also of a command that never gets to
        its end. To end it early, it is interrupted like with Ctrl-C. An unknown command raises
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

    def note(self, title: str, text: str) -> None:
        """Add something to the log of the operation that no command has written there."""
        ...


class Runner(Protocol):
    """Runs commands for operations. Failures and `halt` are those of `Worktree`."""

    @property
    def name(self) -> str: ...

    def check(self) -> CheckResult | None:
        """Tell whether this machine has what the runner needs, without changing anything."""
        ...

    def path_for(self, name: str) -> str | None:
        """Return where a new worktree with this name belongs. The name can have folders.

        Returns `None` when something is there already. It could be work of the operator.
        """
        ...

    async def merge_tree(
        self, repository: RepositorySpec, branch: str, head: str, base: str
    ) -> str | None:
        """Compute a trial merge without a checkout. Return None on conflict."""
        ...

    async def prepare(
        self,
        place: WorktreePlace,
        repository: RepositorySpec,
        branch: str | None,
        saved: str | None,
        halt: Event,
    ) -> Prepared:
        """Get a worktree ready at the newest commit of a branch in the repository.

        Without a `branch`, that is the default one. `saved` is the newest commit of the worktree
        that is known to be in the repository. If there is more, in commits or in files, this
        raises `RUNNER_EXECUTION_FAILED` and changes nothing. Without `saved`, no operation has
        worked there yet, so whatever an interrupted attempt left is thrown away.
        """
        ...

    def worktree(
        self, operation_id: str, place: WorktreePlace, repository: RepositorySpec
    ) -> Worktree: ...

    async def unsaved(
        self, place: WorktreePlace, repository: RepositorySpec, saved: str
    ) -> Changes:
        """Return what is in a worktree beyond the commit `saved`. In one that is gone, nothing."""
        ...

    async def remove(self, place: WorktreePlace, repository: RepositorySpec) -> None:
        """Delete a worktree with everything in it. It does not matter if it is gone already."""
        ...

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
        self,
        operation_id: str,
        place: WorktreePlace,
        repository: RepositorySpec,
        base_commit: str,
    ) -> RunReport: ...
