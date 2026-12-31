from collections.abc import Mapping, Sequence
from dataclasses import replace

from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.events.model import WorkItem
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import Operation, OperationState, operation_not_found
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.code_host import CodeHost
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.publisher import Published, Publisher
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import GitAccess, Runner


class OperationPublish:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        runner: Runner,
        publisher: Publisher,
        hosts: Mapping[str, CodeHost],
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._runner = runner
        self._publisher = publisher
        self._hosts = hosts
        self._clock = clock
        self._ids = ids

    async def publish(
        self,
        operation_id: str,
        message: str | None,
        caller: Caller,
        *,
        branch: str | None = None,
        identity: str | None = None,
        in_workflow: bool = False,
    ) -> Published:
        """Send the work of an operation, as `branch` or else as one named after the operation.

        For an operator, asking for it once the operation succeeded is the approval. A step of
        the workflow asks while the operation runs. Repeating it sends nothing twice.
        """
        async with self._unit_of_work() as uow:
            operation = await uow.operations.find(operation_id)
            if operation is None:
                raise operation_not_found(operation_id)
            run = await uow.runs.find(operation.operation_id)
            project = await uow.projects.find(operation.project)
            stored = await uow.worktrees.of_operation(operation_id)
            item_id = operation.work_item_id
            item = await uow.work_items.find(item_id) if item_id else None
            others = await uow.operations.unfinished(item_id)
        actor = None
        try:
            _require_state(operation, in_workflow=in_workflow)
            _require_nobody_at_work(operation, others)
            if run is None or run.base_commit is None or project is None or stored is None:
                raise LookupError(f"{operation_id} has no worktree or project")
            repository, base_commit = project.repository(operation.repository), run.base_commit
            branch = branch or branch_of(operation, item)
            require_other_branch(branch, repository)
            access = await self._access(repository, identity)
            # Whose the credentials of git are is up to the operator, and git does not tell.
            actor = access.actor if access else f"the git credentials of {caller.requester}"
            worktree = self._runner.worktree(operation_id, stored.place, repository)
            published = await self._publisher.publish(
                worktree, base_commit, message, branch, access
            )
        except MandorError as error:
            await self._record(caller, operation, "refused", actor, error=error.code)
            raise
        summary = f"branch {published.branch} at {published.commit}, commits: {published.commits}"
        policy = "asked for by an operator, after the operation succeeded"
        if in_workflow:
            policy = "a step of its workflow asked for it"
        await self._record(
            *(caller, operation, "succeeded", actor),
            summary=summary,
            policy=policy,
            published=published,
        )
        return published

    async def _access(self, repository: RepositorySpec, identity: str | None) -> GitAccess | None:
        host = self._hosts.get(repository.provider)
        return await host.git_access(repository.external_ref, identity) if host else None

    async def _record(
        self,
        caller: Caller,
        operation: Operation,
        result: str,
        actor: str | None,
        *,
        summary: str | None = None,
        policy: str | None = None,
        error: ErrorCode | None = None,
        published: Published | None = None,
    ) -> None:
        async with self._unit_of_work() as uow:
            if published:
                await _remember(uow, operation, published)
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command="publish_operation",
                    result=result,
                    correlation_id=caller.correlation_id,
                    operation_id=operation.operation_id,
                    agent=operation.agent,
                    project=operation.project,
                    repository=operation.repository,
                    effective_actor=actor,
                    input_summary=summary,
                    policy_decision=policy,
                    error=error,
                )
            )
            await uow.commit()


async def _remember(uow: UnitOfWork, operation: Operation, published: Published) -> None:
    """Store where the work is now, for whoever goes on with it."""
    worktree = await uow.worktrees.of_operation(operation.operation_id)
    if worktree:
        await uow.worktrees.save(replace(worktree, saved_commit=published.commit))
    if operation.work_item_id and (item := await uow.work_items.find(operation.work_item_id)):
        await uow.work_items.save(replace(item, branch=published.branch))


def branch_of(operation: Operation, item: WorkItem | None) -> str:
    """Name the branch for the work of an operation: the one its work item has already, if any."""
    return (item.branch if item else None) or f"mandor/{operation.operation_id}"


def require_other_branch(name: str, repository: RepositorySpec) -> None:
    """Keep work out of the default branch. Its name in other letters could only confuse."""
    if name.casefold() == repository.default_branch.casefold():
        raise MandorError(
            ErrorCode.PUBLISH_POLICY_BLOCKED,
            f"nothing was published: {name} is the default branch of {repository.name}; "
            "name another one",
            details={"branch": name},
        )


def _require_state(operation: Operation, *, in_workflow: bool) -> None:
    if operation.state is (OperationState.RUNNING if in_workflow else OperationState.SUCCEEDED):
        return
    rule = "a workflow can only publish while its operation is running"
    if not in_workflow:
        rule = "only a succeeded operation can be published"
    raise MandorError(
        ErrorCode.PUBLISH_POLICY_BLOCKED,
        f"{rule}, and {operation.operation_id} is {operation.state}",
        details={"operation": operation.operation_id, "state": str(operation.state)},
    )


def _require_nobody_at_work(operation: Operation, others: Sequence[Operation]) -> None:
    """Keep half of the work of a later operation out of the repository."""
    for other in others:
        is_later = other.operation_id != operation.operation_id
        if is_later and other.state is not OperationState.QUEUED:
            raise MandorError(
                ErrorCode.PUBLISH_POLICY_BLOCKED,
                f"nothing was published: {other.operation_id} is {other.state}, and it works in "
                "the same worktree",
                details={"operation": other.operation_id, "state": str(other.state)},
            )
