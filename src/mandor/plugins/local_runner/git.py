import asyncio
import hashlib
import os
import re
import shlex
import shutil
import tempfile
from asyncio import Event
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from subprocess import DEVNULL
from urllib.parse import urlsplit

from mandor.plugins.local_runner.process import run_process
from mandor.plugins.local_runner.user import AgentUser
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import Changes, GitAccess

_GRACE_SECONDS = 2
_CREDENTIALS = re.compile(r"(?<=://)[^/@\s]+@")
# The configuration of a clone may ask for more than the one branch.
_ONLY_THIS = ("--no-follow-tags", "--recurse-submodules=no")
_NO_HOOKS = ("-c", "core.hooksPath=/dev/null")
_TOKEN = "MANDOR_GIT_TOKEN"
_SHOWN_FILES = 20


@dataclass(frozen=True, slots=True)
class Location:
    """The folder of a worktree, and what git calls it inside of its repository."""

    path: Path
    git_name: str


class _Git:
    """Runs git for one repository. A failure names the repository."""

    def __init__(
        self,
        repository: RepositorySpec,
        environment: Mapping[str, str],
        timeout_seconds: float,
        halt: Event,
        user: AgentUser | None = None,
    ) -> None:
        self._name = repository.name
        # GIT_DIR and friends would point git at another repository.
        kept = {k: v for k, v in environment.items() if not k.startswith(("GIT_", "MANDOR_"))}
        self.environment = {**kept, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        self._timeout_seconds = timeout_seconds
        self._halt = halt
        self._user = user

    async def require(self, folder: Path, *arguments: str) -> str:
        code, output, errors = await self.run(folder, *arguments)
        if code != 0:
            reason = errors.strip().splitlines()[-1:] or [f"exit code {code}"]
            raise self.failed(f"git failed: {without_credentials(reason[0])}")
        return output.rstrip("\n")

    async def run(self, folder: Path, *arguments: str) -> tuple[int, str, str]:
        """Return the exit code, output, and errors of git."""
        return await self.run_program(folder, "git", *arguments)

    async def run_program(self, folder: Path, *command: str) -> tuple[int, str, str]:
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                code = await run_process(
                    command,
                    cwd=folder,
                    env=self.environment,
                    stdin=DEVNULL,
                    stdout=output,
                    stderr=errors,
                    timeout_seconds=self._timeout_seconds,
                    grace_seconds=_GRACE_SECONDS,
                    halt=self._halt,
                    user=self._user,
                )
            except TimeoutError:
                raise self.failed(
                    f"git did not finish within {self._timeout_seconds:g} seconds"
                ) from None
            except NotADirectoryError as error:
                raise self.failed(f"{folder} is gone") from error
            except OSError as error:
                raise self.failed(f"cannot run git: {error.strerror}") from error
            output.seek(0)
            errors.seek(0)
            return (
                code,
                output.read().decode(errors="replace"),
                errors.read().decode(errors="replace"),
            )

    def failed(self, reason: str) -> MandorError:
        return MandorError(
            ErrorCode.RUNNER_EXECUTION_FAILED,
            f"repository {self._name}: {reason}",
            details={"repository": self._name},
        )


class GitClone:
    """The clone of a repository, used as the user running mandor. Its worktrees share it."""

    def __init__(
        self,
        repository: RepositorySpec,
        environment: Mapping[str, str],
        timeout_seconds: float,
        halt: Event,
    ) -> None:
        self._git = _Git(repository, environment, timeout_seconds, halt)
        self._directory = Path(repository.working_directory)

    async def add_worktree(self, at: Location, branch: str, start: str) -> tuple[str, str]:
        """Create a worktree at the newest commit of `start`, another branch.

        Returns the name git gives it, and the commit.
        """
        commit = await self.newest_commit(start)
        # An interrupted attempt leaves half a checkout, which would look like deleted files.
        await self.remove_worktree(at)
        await self._require("worktree", "add", "--no-track", "-B", branch, str(at.path), commit)
        # Nobody else could write to the worktree yet, so this can be believed.
        folder = await self._git.require(at.path, "rev-parse", "--absolute-git-dir")
        return Path(folder).name, commit

    async def move_worktree(self, at: Location, start: str, saved: str) -> str:
        """Bring a worktree to the newest commit of `start`, unless that would lose something."""
        commit = await self.newest_commit(start)
        return await _move(self._git, at, await self._in(at), commit, saved)

    async def has_worktree(self, at: Location) -> bool:
        return at.path.is_dir()

    async def remove_worktree(self, at: Location) -> None:
        await asyncio.to_thread(_discard, at.path)
        await self.run("worktree", "remove", "--force", "--force", str(at.path))

    async def changes(self, at: Location, base_commit: str) -> Changes:
        """Compare a worktree with the commit it started from."""
        return await _changes(self._git, self._directory, await self._in(at), base_commit)

    async def run_in(self, at: Location, *arguments: str) -> tuple[int, str, str]:
        """Run git in a worktree and return its exit code, output, and errors."""
        return await self.run("-C", str(at.path), *await self._in(at), *arguments)

    async def push(
        self, at: Location, commit: str, branch: str, access: GitAccess | None
    ) -> tuple[int, str, str]:
        """Send a commit on. The hooks run in the worktree."""
        return await self.run_in(at, *await self._push_arguments(commit, branch, access))

    async def newest_commit(self, branch: str) -> str:
        """Fetch a branch and return its newest commit."""
        await self._require_clone()
        await self._require("check-ref-format", "--branch", branch)
        base = f"refs/heads/{branch}"
        if "origin" in (await self._require("remote")).splitlines():
            base = f"refs/remotes/origin/{branch}"
            await self._use_ssh_without_questions()
            refspec = f"+refs/heads/{branch}:{base}"
            await self._require("fetch", "--no-tags", "origin", refspec)
        return await self._require("rev-parse", "--verify", f"{base}^{{commit}}")

    async def identity(self) -> dict[str, str]:
        """Return who commits here, as far as it is configured."""
        found: dict[str, str] = {}
        for key in ("user.name", "user.email"):
            _, value, _ = await self.run("config", key)
            if value.strip():
                found[key] = value.strip()
        return found

    async def hand_over(self, commit: str, branch: str, folder: Path, receive_pack: str) -> None:
        """Push the newest commit of a branch into a repository only `receive_pack` can open."""
        target = f"+{commit}:refs/remotes/origin/{branch}"
        options = (*_ONLY_THIS, "--quiet", f"--receive-pack={receive_pack}")
        await self._require(*_NO_HOOKS, "push", *options, str(folder), target)

    async def push_from(
        self,
        folder: Path,
        ref: str,
        upload_pack: str,
        commit: str,
        branch: str,
        access: GitAccess | None,
    ) -> tuple[int, str, str]:
        """Take a commit from a repository only `upload_pack` has access to, and send it on."""
        options = (
            "--quiet",
            "--no-tags",
            "--no-recurse-submodules",
            f"--upload-pack={upload_pack}",
        )
        await self._require("fetch", *options, str(folder), ref)
        return await self.run(*await self._push_arguments(commit, branch, access))

    async def run(self, *arguments: str) -> tuple[int, str, str]:
        return await self._git.run(self._directory, *arguments)

    async def _require(self, *arguments: str) -> str:
        return await self._git.require(self._directory, *arguments)

    async def _in(self, at: Location) -> tuple[str, ...]:
        # The agent can write to the `.git` file of its worktree. Following it could lead to a
        # configuration that makes git run a program of the agent's choice.
        common = await self._require("rev-parse", "--path-format=absolute", "--git-common-dir")
        return _worktree_options(Path(common), at)

    async def _push_arguments(
        self, commit: str, branch: str, access: GitAccess | None
    ) -> tuple[str, ...]:
        options, place = (), "origin"
        if access:
            # In the environment of git, neither a list of processes nor a file shows it.
            self._git.environment[_TOKEN] = access.token.reveal()
            options, place = _signed_in(access), access.url
        else:
            await self._use_ssh_without_questions()
        refspec = f"{commit}:refs/heads/{branch}"
        return *options, "push", "--porcelain", *_ONLY_THIS, place, refspec

    async def _use_ssh_without_questions(self) -> None:
        """Let a missing key or unknown host fail, where nobody could answer."""
        _, ssh, _ = await self.run("config", "core.sshCommand")
        self._git.environment["GIT_SSH_COMMAND"] = f"{ssh.strip() or 'ssh'} -o BatchMode=yes"

    async def _require_clone(self) -> None:
        if not self._directory.is_dir():
            raise self._git.failed(f"{self._directory} is not an accessible folder")
        root = await self._require("rev-parse", "--show-toplevel")
        # A plain folder inside another clone also answers, with that other clone.
        if not _is_same_folder(root, self._directory):
            raise self._git.failed(f"{self._directory} is not the root of a git clone")


class AgentRepository:
    """A repository of the user that agents run as, filled from the clone of mandor.

    Agents can put hooks and configuration here, so git only runs as their user in it. Commits
    cross the border between two git processes, each run by the user who owns its side. That is
    also why agents need no credentials, and cannot use the ones of mandor.
    """

    def __init__(
        self,
        repository: RepositorySpec,
        clone: GitClone,
        user: AgentUser,
        folder: Path,
        timeout_seconds: float,
        halt: Event,
    ) -> None:
        self._clone = clone
        self._user = user
        # Not the name of the repository, because two projects can use the same one.
        directory = repository.working_directory
        name = f"{Path(directory).name}-{hashlib.sha256(directory.encode()).hexdigest()[:8]}.git"
        self._folder = folder / name
        self._git = _Git(repository, user.environment, timeout_seconds, halt, user)

    async def add_worktree(self, at: Location, branch: str, start: str) -> tuple[str, str]:
        """Create a worktree at the newest commit of `start`, another branch.

        Returns the name git gives it, and the commit.
        """
        commit = await self._receive(start)
        await self.remove_worktree(at)
        await self._require("worktree", "add", "--no-track", "-B", branch, str(at.path), commit)
        folder = await self._git.require(at.path, "rev-parse", "--absolute-git-dir")
        return Path(folder).name, commit

    async def move_worktree(self, at: Location, start: str, saved: str) -> str:
        """Bring a worktree to the newest commit of `start`, unless that would lose something."""
        commit = await self._receive(start)
        options = _worktree_options(self._folder, at)
        return await _move(self._git, at, options, commit, saved)

    async def has_worktree(self, at: Location) -> bool:
        await self._user.require()
        code, _, _ = await self._git.run_program(self._user.home, "test", "-d", str(at.path))
        return code == 0

    async def remove_worktree(self, at: Location) -> None:
        await self._git.run_program(self._user.home, "rm", "-rf", "--", str(at.path))
        await self._run("worktree", "remove", "--force", "--force", str(at.path))

    async def changes(self, at: Location, base_commit: str) -> Changes:
        """Compare a worktree with the commit it started from."""
        options = _worktree_options(self._folder, at)
        return await _changes(self._git, at.path, options, base_commit)

    async def run_in(self, at: Location, *arguments: str) -> tuple[int, str, str]:
        """Run git in a worktree and return its exit code, output, and errors."""
        return await self._git.run(at.path, *_worktree_options(self._folder, at), *arguments)

    async def _receive(self, branch: str) -> str:
        """Take over the newest commit of a branch from the clone, and return it."""
        await self._user.require()
        commit = await self._clone.newest_commit(branch)
        await self._require("init", "--quiet", "--bare", str(self._folder))
        for key, value in (await self._clone.identity()).items():
            await self._require("config", key, value)
        receive_pack = self._user.shell_command("git-receive-pack")
        await self._clone.hand_over(commit, branch, self._folder, receive_pack)
        return commit

    async def push(
        self, at: Location, commit: str, branch: str, access: GitAccess | None
    ) -> tuple[int, str, str]:
        """Send a commit on from the clone. The hooks are those of the clone, not these."""
        ref = f"refs/mandor/publish/{at.git_name}"
        await self._require("update-ref", ref, commit)
        upload_pack = self._user.shell_command("git-upload-pack")
        return await self._clone.push_from(self._folder, ref, upload_pack, commit, branch, access)

    async def _require(self, *arguments: str) -> str:
        return await self._git.require(self._user.home, *self._options(arguments), *arguments)

    async def _run(self, *arguments: str) -> tuple[int, str, str]:
        return await self._git.run(self._user.home, *self._options(arguments), *arguments)

    def _options(self, arguments: tuple[str, ...]) -> tuple[str, ...]:
        # Creating the repository names it by itself.
        return () if arguments[0] == "init" else (f"--git-dir={self._folder}",)


def _worktree_options(common_folder: Path, at: Location) -> tuple[str, ...]:
    return (
        f"--git-dir={common_folder}/worktrees/{at.git_name}",
        f"--work-tree={at.path}",
        *("-c", "core.fsmonitor=false"),
    )


async def _move(git: _Git, at: Location, options: tuple[str, ...], commit: str, saved: str) -> str:
    # What is in `commit` is in the repository as well, for example after a merge.
    unsaved = ("rev-list", "--count", "HEAD", f"^{saved}", f"^{commit}")
    commits = int(await git.require(at.path, *options, *unsaved))
    files = (await _changes(git, at.path, options, saved)).uncommitted
    if commits or files:
        listed = "".join(f"\n  {file}" for file in files[:_SHOWN_FILES])
        more = len(files) - _SHOWN_FILES
        listed += f"\n  and {more} more" if more > 0 else ""
        raise git.failed(
            f"{at.path} holds work that is not in the repository yet, from an earlier operation: "
            f"commits: {commits}, files not committed: {len(files)}; publish that "
            f"operation, or run `mandor worktree remove <name> --discard`{listed}"
        )
    await git.require(at.path, *options, "reset", "--quiet", "--hard", commit)
    return commit


async def _changes(git: _Git, folder: Path, options: tuple[str, ...], base_commit: str) -> Changes:
    commits = await git.require(folder, *options, "rev-list", "--count", f"{base_commit}..HEAD")
    status = await git.require(
        folder,
        *options,
        *("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=dirty"),
    )
    return Changes(commits=int(commits), uncommitted=tuple(status.splitlines()))


def _signed_in(access: GitAccess) -> tuple[str, ...]:
    """Make git use this token, whatever else it is told to use for the same address."""
    place = urlsplit(access.url)
    username = shlex.quote(access.username)
    settings = (
        # An operator who likes SSH may have told git to replace all addresses of the host.
        f"url.{access.url}.pushInsteadOf={access.url}",
        "credential.helper=",
        f"credential.{place.scheme}://{place.netloc}.helper="
        f"!printf 'username=%s\\npassword=%s\\n' {username} \"${_TOKEN}\"; :",
    )
    return tuple(part for setting in settings for part in ("-c", setting))


def without_credentials(text: str) -> str:
    return _CREDENTIALS.sub("***@", text)


def _is_same_folder(first: str, second: Path) -> bool:
    return os.path.samefile(first, second)


def _discard(folder: Path) -> None:
    if folder.exists():
        shutil.rmtree(folder)
