from collections.abc import Mapping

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
        actor = None
        try:
            _require_state(operation, in_workflow=in_workflow)
            repository, base_commit = _place(operation, run, project)
            branch = branch or self._runner.worktree(operation_id, repository).branch
            require_other_branch(branch, repository)
            access = await self._access(repository, identity)
            # Whose the credentials of git are is up to the operator, and git does not tell.
            actor = access.actor if access else f"the git credentials of {caller.requester}"
            worktree = self._runner.worktree(operation_id, repository)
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
        await self._record(caller, operation, "succeeded", actor, summary=summary, policy=policy)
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
                    effective_actor=actor,
                    input_summary=summary,
                    policy_decision=policy,
                    error=error,
                )
            )
            await uow.commit()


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


def _place(
    operation: Operation, run: OperationRun | None, project: Project | None
) -> tuple[RepositorySpec, str]:
    if run is None or run.base_commit is None or project is None:
        raise LookupError(f"{operation.operation_id} has no worktree or project")
    return project.repository(operation.repository), run.base_commit
