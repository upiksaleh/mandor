from dataclasses import dataclass

from mandor.core.approvals.model import ApprovalState, request_approval, settle
from mandor.core.audit import AuditRecord
from mandor.core.clock import Clock
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import (
    Operation,
    OperationState,
    operation_not_found,
    transition,
    transition_invalid,
)
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError


@dataclass(frozen=True, slots=True, kw_only=True)
class CancelOperation:
    operation_id: str
    requester: str
    correlation_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ResumeOperation:
    """Queue a failed operation again, with the same snapshot and worktree."""

    operation_id: str
    requester: str
    correlation_id: str


class ControlOperationHandler:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def cancel(self, command: CancelOperation) -> Operation:
        """Cancel at once. A worker that runs the operation notices later and stops the agent."""
        async with self._unit_of_work() as uow:
            operation = await _find(uow, command.operation_id)
            approval = await uow.approvals.latest(operation.operation_id)
            if operation.state is OperationState.AWAITING_APPROVAL and approval:
                await uow.approvals.save(
                    settle(approval, ApprovalState.CANCELLED, self._clock.now())
                )
            return await self._change(
                uow, operation, OperationState.CANCELLED, command, "cancel_operation"
            )

    async def resume(self, command: ResumeOperation) -> Operation:
        """Queue a failed operation again, or ask again when its approval expired."""
        async with self._unit_of_work() as uow:
            operation = await _find(uow, command.operation_id)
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
            if approval and approval.state is ApprovalState.EXPIRED:
                to = OperationState.AWAITING_APPROVAL
                uow.approvals.add(
                    request_approval(
                        self._ids.new(IdPrefix.APPROVAL),
                        operation,
                        self._clock.now(),
                        approval.gate,
                    )
                )
            return await self._change(uow, operation, to, command, "resume_operation")

    async def _change(
        self,
        uow: UnitOfWork,
        operation: Operation,
        to: OperationState,
        command: CancelOperation | ResumeOperation,
        name: str,
    ) -> Operation:
        now = self._clock.now()
        change = transition(operation, to, now)
        await uow.operations.save(change)
        uow.audit.add(
            AuditRecord(
                audit_id=self._ids.new(IdPrefix.AUDIT),
                occurred_at=now,
                requester=command.requester,
                command=name,
                result="succeeded",
                correlation_id=command.correlation_id,
                operation_id=operation.operation_id,
                agent=operation.agent,
                project=operation.project,
                repository=operation.repository,
            )
        )
        await uow.commit()
        return change.operation


async def _find(uow: UnitOfWork, operation_id: str) -> Operation:
    operation = await uow.operations.find(operation_id)
    if operation is None:
        raise operation_not_found(operation_id)
    return operation
