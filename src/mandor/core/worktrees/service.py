from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime

from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import Operation
from mandor.core.projects.model import Project
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.core.worktrees.model import StoredWorktree, WorktreeRules
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import Changes, Runner


@dataclass(frozen=True, slots=True, kw_only=True)
class ListedWorktree:
    worktree: StoredWorktree
    path: str
    project: str
    external_ref: str | None
    """The work item it belongs to, if it belongs to one."""
    user: Operation | None
    """The operation that works there, or will next."""
    unsaved: Changes | None
    """What is only there. Missing when nobody can tell."""


@dataclass(frozen=True, slots=True)
class Tidied:
    """What became of a worktree that nobody needs any more."""

    name: str
    kept_because: str | None
    """Missing when it was removed."""


class WorktreeService:
    """Shows and removes worktrees. What is only there is never lost unless somebody says so."""

    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        runner: Runner,
        rules: WorktreeRules,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._runner = runner
        self._rules = rules
        self._clock = clock
        self._ids = ids

    async def list(self) -> Sequence[ListedWorktree]:
        """Return the one used last first."""
        async with self._unit_of_work() as uow:
            projects = await uow.projects.list()
            found = [
                (worktree, await _user(uow, worktree), await _reference(uow, worktree))
                for worktree in await uow.worktrees.present()
            ]
        listed: list[ListedWorktree] = []
        for worktree, user, reference in found:
            project, repository = _repository(projects, worktree)
            try:
                unsaved = await self._unsaved(worktree, repository)
            except MandorError:
                unsaved = None
            listed.append(
                ListedWorktree(
                    worktree=worktree,
                    path=str(self._runner.worktree("", worktree.place, repository).path),
                    project=project.name,
                    external_ref=reference,
                    user=user,
                    unsaved=unsaved,
                )
            )
        return listed

    async def remove(self, name: str, caller: Caller, *, discard: bool) -> None:
        """Remove a worktree, and with `discard` also what is only there."""
        async with self._unit_of_work() as uow:
            present = {worktree.name: worktree for worktree in await uow.worktrees.present()}
            projects = await uow.projects.list()
        worktree = present.get(name)
        if worktree is None:
            raise MandorError(
                ErrorCode.RESOURCE_NOT_FOUND,
                f"there is no worktree {name}; `mandor worktree list` shows all of them",
                details={"worktree": name},
            )
        project, repository = _repository(projects, worktree)
        unsaved = await self._unsaved(worktree, repository)
        if not discard and (unsaved.commits or unsaved.uncommitted):
            raise MandorError(
                ErrorCode.RUNNER_EXECUTION_FAILED,
                f"{name} was not removed, because this is only there: {describe(unsaved)}; "
                "publish it, or give up on it with --discard",
                details={"worktree": name},
            )
        policy = "asked for by an operator" + (", with everything in it" if discard else "")
        await self._remove(worktree, project, repository, caller, policy)

    async def tidy(self, caller: Caller) -> Sequence[Tidied]:
        """Remove what the rules no longer keep, unless something in it would be lost."""
        now = self._clock.now()
        async with self._unit_of_work() as uow:
            projects = await uow.projects.list()
            due = [
                (worktree, reason)
                for worktree in await uow.worktrees.present()
                if (reason := self._why_now(worktree, now)) and not await _user(uow, worktree)
            ]
        results: list[Tidied] = []
        for worktree, reason in due:
            project, repository = _repository(projects, worktree)
            problem = None
            try:
                unsaved = await self._unsaved(worktree, repository)
                if unsaved.commits or unsaved.uncommitted:
                    problem = f"this is only there: {describe(unsaved)}"
                else:
                    await self._remove(worktree, project, repository, caller, reason)
            except MandorError as error:
                problem = error.message
            results.append(Tidied(worktree.name, problem))
        return results

    def _why_now(self, worktree: StoredWorktree, now: datetime) -> str | None:
        """Return the reason why a worktree is no longer kept, if there is one."""
        if worktree.is_given_up:
            return "its removal was interrupted"
        keep_for = self._rules.keep_for
        if keep_for is None:
            return "its work item was closed" if worktree.closed_at else None
        is_old = worktree.last_used_at + keep_for <= now
        return f"nobody used it for {keep_for.days} days" if is_old else None

    async def _unsaved(self, worktree: StoredWorktree, repository: RepositorySpec) -> Changes:
        if worktree.saved_commit is None:
            # Nobody has worked there yet.
            return Changes(commits=0, uncommitted=())
        return await self._runner.unsaved(worktree.place, repository, worktree.saved_commit)

    async def _remove(
        self,
        worktree: StoredWorktree,
        project: Project,
        repository: RepositorySpec,
        caller: Caller,
        policy: str,
    ) -> None:
        async with self._unit_of_work() as uow:
            user = await _user(uow, worktree)
            if user:
                raise MandorError(
                    ErrorCode.STATE_TRANSITION_INVALID,
                    f"{worktree.name} was not removed, because operation {user.operation_id} is "
                    f"{user.state} and works there",
                    details={"operation": user.operation_id, "state": str(user.state)},
                )
            # From now on nobody takes it up again, also when this ends before the folder is gone.
            given_up = replace(
                await uow.worktrees.find(worktree.worktree_id) or worktree,
                work_item_id=None,
                closed_at=self._clock.now(),
            )
            await uow.worktrees.save(given_up)
            await uow.commit()
        await self._runner.remove(worktree.place, repository)
        now = self._clock.now()
        async with self._unit_of_work() as uow:
            await uow.worktrees.save(replace(given_up, removed_at=now))
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=now,
                    requester=caller.requester,
                    command="remove_worktree",
                    result="succeeded",
                    correlation_id=caller.correlation_id,
                    operation_id=worktree.worktree_id,
                    runner=self._runner.name,
                    project=project.name,
                    repository=repository.name,
                    input_summary=f"worktree {worktree.name}",
                    policy_decision=policy,
                )
            )
            await uow.commit()


def describe(unsaved: Changes) -> str:
    """Tell how much is only in a worktree."""
    files = len(unsaved.uncommitted)
    parts = [
        f"{number} {name}{'' if number == 1 else 's'}{more}"
        for number, name, more in (
            (unsaved.commits, "commit", ""),
            (files, "file", " that nobody has committed"),
        )
        if number
    ]
    return " and ".join(parts)


async def _user(uow: UnitOfWork, worktree: StoredWorktree) -> Operation | None:
    users = await uow.operations.unfinished(worktree.work_item_id, worktree.worktree_id)
    return next(iter(users), None)


async def _reference(uow: UnitOfWork, worktree: StoredWorktree) -> str | None:
    item = await uow.work_items.find(worktree.work_item_id) if worktree.work_item_id else None
    return item.external_ref if item else None


def _repository(
    projects: Sequence[Project], worktree: StoredWorktree
) -> tuple[Project, RepositorySpec]:
    return next(
        (project, binding.spec)
        for project in projects
        for binding in project.repositories
        if binding.repository_id == worktree.repository_id
    )
