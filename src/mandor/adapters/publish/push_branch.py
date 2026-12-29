from asyncio import Event
from pathlib import Path

from mandor.adapters.runners.git import GitClone, without_credentials
from mandor.adapters.runners.local import LocalRunner, branch_of
from mandor.application.ports.publisher import Published
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.repositories.model import RepositorySpec

# Hooks of the repository may run its tests.
_SECONDS = 15 * 60
_SHOWN_LINES = 20


class PushBranchPublisher:
    """Commits and pushes with the git identity and credentials of the user running mandor."""

    def __init__(self, runner: LocalRunner) -> None:
        self._runner = runner

    async def publish(
        self,
        operation_id: str,
        repository: RepositorySpec,
        base_commit: str,
        message: str | None,
    ) -> Published:
        worktree = self._runner.worktree(operation_id)
        if not worktree.is_dir():
            raise blocked(f"the worktree {worktree} is gone")
        clone = self._runner.clone(repository, _SECONDS, Event())
        changes = await clone.changes(worktree, base_commit)
        if changes.uncommitted:
            if not message:
                raise blocked(
                    f"{len(changes.uncommitted)} files are not committed; "
                    "pass --message to commit them"
                )
            await _git(clone, worktree, "add", "--all")
            await _git(clone, worktree, "commit", "--quiet", f"--message={message}")
            changes = await clone.changes(worktree, base_commit)
        if changes.commits == 0:
            raise blocked("the operation changed nothing")
        commit = (await _git(clone, worktree, "rev-parse", "HEAD")).strip()
        branch = branch_of(operation_id)
        await clone.use_ssh_without_questions()
        # The options keep the configuration of the clone from sending anything else.
        options = ("--porcelain", "--no-follow-tags", "--recurse-submodules=no")
        refspec = f"{commit}:refs/heads/{branch}"
        output = await _git(clone, worktree, "push", *options, "origin", refspec)
        is_new = not any(line.startswith("=") for line in output.splitlines())
        return Published(branch=branch, commit=commit, commits=changes.commits, is_new=is_new)


def blocked(reason: str) -> MandorError:
    return MandorError(ErrorCode.PUBLISH_POLICY_BLOCKED, f"nothing was published: {reason}")


async def _git(clone: GitClone, worktree: Path, *arguments: str) -> str:
    code, output, errors = await clone.run_in(worktree, *arguments)
    if code != 0:
        # A hook explains itself in several lines, on either stream.
        lines = without_credentials(f"{output}\n{errors}").strip().splitlines()[-_SHOWN_LINES:]
        raise blocked("\n  ".join((f"git {arguments[0]} failed", *lines)))
    return output
