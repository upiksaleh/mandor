from dataclasses import replace

from mandor.core.approvals.model import ApprovalState, request_approval, settle
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import (
    Operation,
    OperationState,
    cancel_retry,
    operation_not_found,
    transition,
    transition_invalid,
)
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError


class OperationControl:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def cancel(self, operation_id: str, caller: Caller) -> Operation:
        """Cancel at once. A worker that runs the operation notices later and stops the agent."""
        async with self._unit_of_work() as uow:
            operation = await _find(uow, operation_id)
            cancelled = await self.cancel_in(uow, operation, caller)
            await uow.commit()
            return cancelled

    async def cancel_in(self, uow: UnitOfWork, operation: Operation, caller: Caller) -> Operation:
        if operation.state is OperationState.AWAITING_APPROVAL:
            approval = await uow.approvals.latest(operation.operation_id)
            if approval:
                await uow.approvals.save(
                    settle(approval, ApprovalState.CANCELLED, self._clock.now())
                )
        run = await uow.runs.find(operation.operation_id)
        cancelled = await self._change(
            uow, operation, OperationState.CANCELLED, "cancel_operation", caller
        )
        if run:
            await uow.runs.save(replace(run, retry_at=None))
        return cancelled

    async def resume(self, operation_id: str, caller: Caller) -> Operation:
        """Queue a failed operation again, or ask again when its approval expired."""
        async with self._unit_of_work() as uow:
            operation = await _find(uow, operation_id)
            approval = await uow.approvals.latest(operation.operation_id)
            if operation.state is OperationState.AWAITING_APPROVAL and approval:
                raise MandorError(
                    ErrorCode.APPROVAL_REQUIRED,
                    f"operation {operation.operation_id} waits for a decision on approval "
                    f"{approval.approval_id}",
                    details={"approval": approval.approval_id},
                )
            to = OperationState.QUEUED
            # Other states may become queued as well, but not by resuming.
            if (
                operation.state is not OperationState.FAILED
                or await uow.snapshots.find(operation.operation_id) is None
            ):
                raise transition_invalid(operation.operation_id, operation.state, to)
            worktree = await uow.worktrees.of_operation(operation.operation_id)
            if worktree and worktree.is_given_up:
                raise MandorError(
                    ErrorCode.STATE_TRANSITION_INVALID,
                    f"operation {operation.operation_id} cannot go on, because its worktree "
                    f"{worktree.name} was removed; start a new operation",
                    details={"operation": operation.operation_id, "worktree": worktree.name},
                )
            if approval and approval.state is ApprovalState.EXPIRED:
                to = OperationState.AWAITING_APPROVAL
                uow.approvals.add(
                    request_approval(
                        self._ids.new(IdPrefix.APPROVAL),
                        operation,
                        self._clock.now(),
                        gate=approval.gate,
                        reason=approval.reason,
                    )
                )
            resumed = await self._change(uow, operation, to, "resume_operation", caller)
            run = await uow.runs.find(operation.operation_id)
            if run:
                await uow.runs.save(replace(run, retry_at=None, attempts=0))
            await uow.commit()
            return resumed

    async def _change(
        self,
        uow: UnitOfWork,
        operation: Operation,
        to: OperationState,
        name: str,
        caller: Caller,
    ) -> Operation:
        now = self._clock.now()
        run = await uow.runs.find(operation.operation_id)
        change = (
            cancel_retry(operation, now)
            if to is OperationState.CANCELLED and run and run.retry_at
            else transition(operation, to, now)
        )
        await uow.operations.save(change)
        uow.audit.add(
            AuditRecord(
                audit_id=self._ids.new(IdPrefix.AUDIT),
                occurred_at=now,
                requester=caller.requester,
                command=name,
                result="succeeded",
                correlation_id=caller.correlation_id,
                operation_id=operation.operation_id,
                agent=operation.agent,
                project=operation.project,
                repository=operation.repository,
                policy_decision="asked for by an operator",
            )
        )
        return change.operation


async def _find(uow: UnitOfWork, operation_id: str) -> Operation:
    operation = await uow.operations.find(operation_id)
    if operation is None:
        raise operation_not_found(operation_id)
    return operation
