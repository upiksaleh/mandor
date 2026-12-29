import asyncio
import os
import re
import shutil
import tempfile
from asyncio import Event
from collections.abc import Mapping
from pathlib import Path
from subprocess import DEVNULL

from mandor.plugins.local_runner.process import run_process
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import Changes

_GRACE_SECONDS = 2
_CREDENTIALS = re.compile(r"(?<=://)[^/@\s]+@")


class GitClone:
    """Git commands in the clone of one repository. A failure names the repository."""

    def __init__(
        self,
        repository: RepositorySpec,
        environment: Mapping[str, str],
        timeout_seconds: float,
        halt: Event,
    ) -> None:
        self._repository = repository
        self._directory = Path(repository.working_directory)
        # GIT_DIR and friends would point git at another repository.
        kept = {k: v for k, v in environment.items() if not k.startswith(("GIT_", "MANDOR_"))}
        self._environment = {**kept, "GIT_TERMINAL_PROMPT": "0", "LC_ALL": "C"}
        self._timeout_seconds = timeout_seconds
        self._halt = halt

    async def add_worktree(self, path: Path, branch: str) -> str:
        """Create a worktree of the newest default branch and return the commit it starts from."""
        await self._require_clone()
        default = self._repository.default_branch
        await self._git("check-ref-format", "--branch", default)
        base = f"refs/heads/{default}"
        if "origin" in (await self._git("remote")).splitlines():
            base = f"refs/remotes/origin/{default}"
            await self._fetch(f"+refs/heads/{default}:{base}")
        commit = await self._git("rev-parse", "--verify", f"{base}^{{commit}}")

        # An interrupted attempt leaves half a checkout, which would look like deleted files.
        await asyncio.to_thread(_discard, path)
        await self._run("worktree", "remove", "--force", "--force", str(path))
        await self._git("worktree", "add", "--no-track", "-B", branch, str(path), commit)
        return commit

    async def changes(self, path: Path, base_commit: str) -> Changes:
        """Compare a worktree with the commit it started from."""
        worktree = await self._in(path)
        commits = await self._git(*worktree, "rev-list", "--count", f"{base_commit}..HEAD")
        status = await self._git(
            *worktree,
            *("status", "--porcelain", "--untracked-files=normal", "--ignore-submodules=dirty"),
        )
        return Changes(commits=int(commits), uncommitted=tuple(status.splitlines()))

    async def run_in(self, path: Path, *arguments: str) -> tuple[int, str, str]:
        """Run git in a worktree and return its exit code, output, and errors."""
        return await self._run("-C", str(path), *await self._in(path), *arguments)

    async def use_ssh_without_questions(self) -> None:
        """Let a missing key or unknown host fail, where nobody could answer."""
        _, ssh, _ = await self._run("config", "core.sshCommand")
        self._environment["GIT_SSH_COMMAND"] = f"{ssh.strip() or 'ssh'} -o BatchMode=yes"

    async def _common_folder(self) -> str:
        return await self._git("rev-parse", "--path-format=absolute", "--git-common-dir")

    async def _in(self, path: Path) -> tuple[str, ...]:
        # The agent can write to the `.git` file of its worktree. Following it could lead to a
        # configuration that makes git run a program of the agent's choice.
        return (
            f"--git-dir={await self._common_folder()}/worktrees/{path.name}",
            f"--work-tree={path}",
            *("-c", "core.fsmonitor=false"),
        )

    async def _require_clone(self) -> None:
        if not self._directory.is_dir():
            raise self._failed(f"{self._directory} is not an accessible folder")
        root = await self._git("rev-parse", "--show-toplevel")
        # A plain folder inside another clone also answers, with that other clone.
        if not _is_same_folder(root, self._directory):
            raise self._failed(f"{self._directory} is not the root of a git clone")

    async def _fetch(self, refspec: str) -> None:
        await self.use_ssh_without_questions()
        await self._git("fetch", "--no-tags", "origin", refspec)

    async def _git(self, *arguments: str) -> str:
        code, output, errors = await self._run(*arguments)
        if code != 0:
            reason = errors.strip().splitlines()[-1:] or [f"exit code {code}"]
            raise self._failed(f"git failed: {without_credentials(reason[0])}")
        return output.rstrip("\n")

    async def _run(self, *arguments: str) -> tuple[int, str, str]:
        with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as errors:
            try:
                code = await run_process(
                    ("git", *arguments),
                    cwd=self._directory,
                    env=self._environment,
                    stdin=DEVNULL,
                    stdout=output,
                    stderr=errors,
                    timeout_seconds=self._timeout_seconds,
                    grace_seconds=_GRACE_SECONDS,
                    halt=self._halt,
                )
            except TimeoutError:
                raise self._failed(
                    f"git did not finish within {self._timeout_seconds:g} seconds"
                ) from None
            except OSError as error:
                raise self._failed(f"cannot run git: {error.strerror}") from error
            output.seek(0)
            errors.seek(0)
            return (
                code,
                output.read().decode(errors="replace"),
                errors.read().decode(errors="replace"),
            )

    def _failed(self, reason: str) -> MandorError:
        return MandorError(
            ErrorCode.RUNNER_EXECUTION_FAILED,
            f"repository {self._repository.name}: {reason}",
            details={"repository": self._repository.name},
        )


def without_credentials(text: str) -> str:
    return _CREDENTIALS.sub("***@", text)


def _discard(folder: Path) -> None:
    if folder.exists():
        shutil.rmtree(folder)


def _is_same_folder(first: str, second: Path) -> bool:
    return os.path.samefile(first, second)
