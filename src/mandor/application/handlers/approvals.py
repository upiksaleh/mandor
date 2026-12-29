from mandor.application.commands.approvals import DecideApproval
from mandor.application.ports.clock import Clock
from mandor.application.ports.ids import IdGenerator
from mandor.application.ports.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.domain.approvals.model import Approval, ApprovalState, approval_not_found, settle
from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.common.ids import IdPrefix
from mandor.domain.operations.model import Operation, OperationFailure, OperationState, transition


class DecideApprovalHandler:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def handle(self, command: DecideApproval) -> Operation:
        """Decide once, and move the operation on in the same transaction."""
        async with self._unit_of_work() as uow:
            approval = await uow.approvals.find(command.approval_id)
            if approval is None:
                raise approval_not_found(command.approval_id)
            now = self._clock.now()
            if approval.state is ApprovalState.PENDING and approval.expires_at <= now:
                await expire(uow, approval, self._clock, self._ids, command.requester)
                await uow.commit()
                raise MandorError(
                    ErrorCode.APPROVAL_REQUIRED,
                    f"approval {approval.approval_id} expired; ask for a new one with "
                    f"`mandor operation resume {approval.operation_id}`",
                    details={"approval": approval.approval_id, "operation": approval.operation_id},
                )
            decided = settle(
                approval,
                ApprovalState.APPROVED if command.approve else ApprovalState.REJECTED,
                now,
                approver=command.requester,
                channel=command.channel,
                evidence=command.evidence,
            )
            await uow.approvals.save(decided)
            to = OperationState.QUEUED if command.approve else OperationState.CANCELLED
            change = transition(await operation_of(uow, approval), to, now)
            await uow.operations.save(change)
            operation = change.operation
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=now,
                    requester=command.requester,
                    command="decide_approval",
                    result=decided.state,
                    correlation_id=command.correlation_id,
                    operation_id=operation.operation_id,
                    agent=operation.agent,
                    project=operation.project,
                    repository=operation.repository,
                    input_reference=command.evidence,
                    input_summary=f"approval {approval.approval_id} {subject(approval)}",
                )
            )
            await uow.commit()
        return operation


async def expire(
    uow: UnitOfWork, approval: Approval, clock: Clock, ids: IdGenerator, requester: str
) -> None:
    """End an approval nobody decided in time. Resuming the operation asks again."""
    now = clock.now()
    operation = await operation_of(uow, approval)
    failure = OperationFailure(
        ErrorCode.APPROVAL_REQUIRED,
        f"nobody decided on approval {approval.approval_id} in time",
        retryable=True,
    )
    await uow.approvals.save(settle(approval, ApprovalState.EXPIRED, now))
    await uow.operations.save(transition(operation, OperationState.FAILED, now, failure))
    uow.audit.add(
        AuditRecord(
            audit_id=ids.new(IdPrefix.AUDIT),
            occurred_at=now,
            requester=requester,
            command="expire_approval",
            result=ApprovalState.EXPIRED,
            correlation_id=operation.correlation_id,
            operation_id=operation.operation_id,
            agent=operation.agent,
            project=operation.project,
            repository=operation.repository,
            input_summary=f"approval {approval.approval_id} {subject(approval)}",
            error=failure.code,
        )
    )


def subject(approval: Approval) -> str:
    return f"of step {approval.gate.step}" if approval.gate else "to start"


async def operation_of(uow: UnitOfWork, approval: Approval) -> Operation:
    operation = await uow.operations.find(approval.operation_id)
    if operation is None:
        raise LookupError(f"{approval.approval_id} belongs to an operation that is not stored")
    return operation
