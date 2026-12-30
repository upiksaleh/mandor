"""Publishes the work of an operation as a branch of its repository."""

import asyncio
import re

from mandor.sdk import (
    API_VERSION,
    ErrorCode,
    GitAccess,
    MandorError,
    Plugin,
    PluginContext,
    Published,
    Worktree,
)

# Hooks of the repository may run its tests.
_SECONDS = 15 * 60
_SHOWN_LINES = 20
_PAUSES = (1, 2, 4)
"""Seconds before each new attempt when a connection broke."""
_NOT_REACHED = 128
"""What git ends with when it did not get to the repository. A refusal ends with 1."""
_CREDENTIALS = re.compile(r"(?<=://)[^/@\s]+@")


class PushBranchPublisher:
    def __init__(self, context: PluginContext) -> None:
        pass

    async def publish(
        self,
        worktree: Worktree,
        base_commit: str,
        message: str | None,
        branch: str,
        access: GitAccess | None,
    ) -> Published:
        try:
            changes = await worktree.changes(base_commit, timeout_seconds=_SECONDS)
        except MandorError as error:
            if error.code is ErrorCode.RUNNER_EXECUTION_FAILED:
                raise blocked(error.message) from error
            raise
        code, name, _ = await worktree.git(
            "check-ref-format", "--branch", branch, timeout_seconds=_SECONDS
        )
        # Git also understands abbreviations for branches here, and then prints another name.
        if code != 0 or name.strip() != branch:
            raise blocked(f"{branch or 'an empty text'} is not a name for a branch")
        if changes.uncommitted:
            if not message:
                raise blocked(
                    f"{len(changes.uncommitted)} files are not committed; "
                    "pass --message to commit them"
                )
            await _git(worktree, "add", "--all")
            commit = ("commit", "--quiet", f"--message={message}")
            await _git(worktree, *commit, options=_as_author(access))
            changes = await worktree.changes(base_commit, timeout_seconds=_SECONDS)
        if changes.commits == 0:
            raise blocked("the operation changed nothing")
        commit = (await _git(worktree, "rev-parse", "HEAD")).strip()
        output = await _push(worktree, commit, branch, access)
        is_new = not any(line.startswith("=") for line in output.splitlines())
        return Published(branch=branch, commit=commit, commits=changes.commits, is_new=is_new)


def blocked(reason: str) -> MandorError:
    return MandorError(ErrorCode.PUBLISH_POLICY_BLOCKED, f"nothing was published: {reason}")


async def _push(worktree: Worktree, commit: str, branch: str, access: GitAccess | None) -> str:
    """Push, and do it again when the connection breaks, which changes nothing twice."""
    attempt = 0
    while True:
        code, output, errors = await worktree.push(commit, branch, access, timeout_seconds=_SECONDS)
        if code != _NOT_REACHED or attempt == len(_PAUSES):
            return _checked("push", code, output, errors)
        await asyncio.sleep(_PAUSES[attempt])
        attempt += 1


def _as_author(access: GitAccess | None) -> tuple[str, ...]:
    if access is None or access.author is None:
        return ()
    name, address = access.author
    settings = [
        f"{role}.{key}={value}"
        for role in ("author", "committer")
        for key, value in (("name", name), ("email", address))
    ]
    # The key of the operator cannot sign for somebody else.
    settings.append("commit.gpgSign=false")
    return tuple(part for setting in settings for part in ("-c", setting))


async def _git(worktree: Worktree, *arguments: str, options: tuple[str, ...] = ()) -> str:
    result = await worktree.git(*options, *arguments, timeout_seconds=_SECONDS)
    return _checked(arguments[0], *result)


def _checked(command: str, code: int, output: str, errors: str) -> str:
    if code != 0:
        # A hook explains itself in several lines, on either stream.
        text = _CREDENTIALS.sub("***@", f"{output}\n{errors}")
        lines = text.strip().splitlines()[-_SHOWN_LINES:]
        raise blocked("\n  ".join((f"git {command} failed", *lines)))
    return output


plugin = Plugin(api_version=API_VERSION, publishers={"push_branch": PushBranchPublisher})
