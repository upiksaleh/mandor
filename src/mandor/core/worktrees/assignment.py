"""Which worktree an operation gets."""

from dataclasses import replace
from datetime import datetime

from mandor.core.events.model import WorkItem
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import Operation, OperationRun
from mandor.core.projects.model import Project
from mandor.core.unit_of_work import UnitOfWork
from mandor.core.worktrees.model import StoredWorktree, WorktreeRules
from mandor.core.worktrees.naming import numbered, work_item_name
from mandor.sdk.runner import Runner


async def worktree_for(
    uow: UnitOfWork,
    operation: Operation,
    run: OperationRun,
    project: Project,
    item: WorkItem | None,
    runner: Runner,
    rules: WorktreeRules,
    ids: IdGenerator,
    now: datetime,
) -> StoredWorktree:
    """Return where an operation works, in the transaction of the caller.

    It stays where it was. Otherwise it goes on where the last one for its work item ended, or
    gets a place that nothing else has.
    """
    known = await uow.worktrees.find(run.worktree_id) if run.worktree_id else None
    if known is None and item:
        known = await uow.worktrees.of_work_item(item.work_item_id)
    if known:
        worktree = replace(known, last_used_at=now, closed_at=None)
    else:
        wanted = operation.operation_id
        if item:
            wanted = work_item_name(
                rules.name,
                project=project.name,
                repository=operation.repository,
                external_ref=item.external_ref,
                title=item.title,
            )
        name, path = await _free_place(uow, runner, wanted)
        [repository] = [b for b in project.repositories if b.spec.name == operation.repository]
        worktree = StoredWorktree(
            worktree_id=ids.new(IdPrefix.WORKTREE),
            repository_id=repository.repository_id,
            name=name,
            work_item_id=item.work_item_id if item else None,
            path=path,
            git_name="",
            branch=f"mandor/{operation.operation_id}",
            created_at=now,
            last_used_at=now,
        )
    await uow.worktrees.save(worktree)
    return worktree


async def _free_place(uow: UnitOfWork, runner: Runner, wanted: str) -> tuple[str, str]:
    taken = {worktree.name for worktree in await uow.worktrees.present()}
    for name in numbered(wanted, taken):
        path = runner.path_for(name)
        if path is not None:
            return name, path
    raise AssertionError("there is always another number")
