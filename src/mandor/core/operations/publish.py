from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import (
    Operation,
    OperationRun,
    OperationState,
    operation_not_found,
)
from mandor.core.projects.model import Project
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.publisher import Published, Publisher
from mandor.sdk.runner import Runner


class OperationPublish:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        runner: Runner,
        publisher: Publisher,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._runner = runner
        self._publisher = publisher
        self._clock = clock
        self._ids = ids

    async def publish(self, operation_id: str, message: str | None, caller: Caller) -> Published:
        """Send the work of a succeeded operation. Asking for it is the approval.

        Repeating it sends nothing twice.
        """
        async with self._unit_of_work() as uow:
            operation = await uow.operations.find(operation_id)
            if operation is None:
                raise operation_not_found(operation_id)
            run = await uow.runs.find(operation.operation_id)
            project = await uow.projects.find(operation.project)
        try:
            published = await self._publish(message, operation, run, project)
        except MandorError as error:
            await self._record(caller, operation, "refused", error=error.code)
            raise
        summary = f"branch {published.branch} at {published.commit}, commits: {published.commits}"
        policy = "asked for by an operator, after the operation succeeded"
        await self._record(caller, operation, "succeeded", summary=summary, policy=policy)
        return published

    async def _publish(
        self,
        message: str | None,
        operation: Operation,
        run: OperationRun | None,
        project: Project | None,
    ) -> Published:
        if operation.state is not OperationState.SUCCEEDED:
            raise MandorError(
                ErrorCode.PUBLISH_POLICY_BLOCKED,
                f"only a succeeded operation can be published, and {operation.operation_id} "
                f"is {operation.state}",
                details={"operation": operation.operation_id, "state": str(operation.state)},
            )
        if run is None or run.base_commit is None or project is None:
            raise LookupError(f"{operation.operation_id} succeeded without a run or project")
        repository = project.repository(operation.repository)
        worktree = self._runner.worktree(operation.operation_id, repository)
        return await self._publisher.publish(worktree, run.base_commit, message)

    async def _record(
        self,
        caller: Caller,
        operation: Operation,
        result: str,
        *,
        summary: str | None = None,
        policy: str | None = None,
        error: ErrorCode | None = None,
    ) -> None:
        async with self._unit_of_work() as uow:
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
                    input_summary=summary,
                    policy_decision=policy,
                    error=error,
                )
            )
            await uow.commit()
