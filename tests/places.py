"""What tests need to put an operation to work without running a whole worker."""

import asyncio

from mandor.core.worktrees.model import WorktreeRules
from mandor.sdk import Runner, WorktreePlace
from mandor.worker.leases import Claim, OperationLeases

RULES = WorktreeRules("{{ repository.name }}/{{ work_item.number }}-{{ work_item.slug }}", None)


def place_of(operation_id: str) -> WorktreePlace:
    """Return where a worktree is that belongs to a single operation."""
    return WorktreePlace(path=None, git_name=operation_id, branch=f"mandor/{operation_id}")


async def begin(leases: OperationLeases, runner: Runner) -> Claim:
    """Take the next operation and get its worktree ready, the way a worker does."""
    claim = await leases.claim()
    assert claim is not None
    worktree = claim.worktree
    prepared = await runner.prepare(
        worktree.place, claim.repository, claim.branch, worktree.saved_commit, asyncio.Event()
    )
    await leases.prepared(claim.lease, worktree, prepared)
    return claim
