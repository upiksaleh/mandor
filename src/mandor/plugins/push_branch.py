"""Publishes the work of an operation as a branch of its repository."""

import re

from mandor.sdk import (
    API_VERSION,
    ErrorCode,
    MandorError,
    Plugin,
    PluginContext,
    Published,
    Worktree,
)

# Hooks of the repository may run its tests.
_SECONDS = 15 * 60
_SHOWN_LINES = 20
_CREDENTIALS = re.compile(r"(?<=://)[^/@\s]+@")


class PushBranchPublisher:
    """Commits and pushes with the git identity and credentials of the user running mandor."""

    def __init__(self, context: PluginContext) -> None:
        pass

    async def publish(self, worktree: Worktree, base_commit: str, message: str | None) -> Published:
        if not worktree.path.is_dir():
            raise blocked(f"the worktree {worktree.path} is gone")
        changes = await worktree.changes(base_commit, timeout_seconds=_SECONDS)
        if changes.uncommitted:
            if not message:
                raise blocked(
                    f"{len(changes.uncommitted)} files are not committed; "
                    "pass --message to commit them"
                )
            await _git(worktree, "add", "--all")
            await _git(worktree, "commit", "--quiet", f"--message={message}")
            changes = await worktree.changes(base_commit, timeout_seconds=_SECONDS)
        if changes.commits == 0:
            raise blocked("the operation changed nothing")
        commit = (await _git(worktree, "rev-parse", "HEAD")).strip()
        # The options keep the configuration of the clone from sending anything else.
        options = ("--porcelain", "--no-follow-tags", "--recurse-submodules=no")
        refspec = f"{commit}:refs/heads/{worktree.branch}"
        output = await _git(worktree, "push", *options, "origin", refspec)
        is_new = not any(line.startswith("=") for line in output.splitlines())
        return Published(
            branch=worktree.branch, commit=commit, commits=changes.commits, is_new=is_new
        )


def blocked(reason: str) -> MandorError:
    return MandorError(ErrorCode.PUBLISH_POLICY_BLOCKED, f"nothing was published: {reason}")


async def _git(worktree: Worktree, *arguments: str) -> str:
    code, output, errors = await worktree.git(*arguments, timeout_seconds=_SECONDS)
    if code != 0:
        # A hook explains itself in several lines, on either stream.
        text = _CREDENTIALS.sub("***@", f"{output}\n{errors}")
        lines = text.strip().splitlines()[-_SHOWN_LINES:]
        raise blocked("\n  ".join((f"git {arguments[0]} failed", *lines)))
    return output


plugin = Plugin(api_version=API_VERSION, publishers={"push_branch": PushBranchPublisher})
