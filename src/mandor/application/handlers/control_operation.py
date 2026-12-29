from mandor.application.commands.control_operation import CancelOperation, ResumeOperation
from mandor.application.ports.clock import Clock
from mandor.application.ports.ids import IdGenerator
from mandor.application.ports.unit_of_work import UnitOfWorkFactory
from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.ids import IdPrefix
from mandor.domain.operations.model import (
    Operation,
    OperationState,
    operation_not_found,
    transition,
    transition_invalid,
)


class ControlOperationHandler:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def cancel(self, command: CancelOperation) -> Operation:
        """Cancel at once. A worker that runs the operation notices later and stops the agent."""
        return await self._change(command, "cancel_operation", OperationState.CANCELLED)

    async def resume(self, command: ResumeOperation) -> Operation:
        return await self._change(command, "resume_operation", OperationState.QUEUED)

    async def _change(
        self, command: CancelOperation | ResumeOperation, name: str, to: OperationState
    ) -> Operation:
        async with self._unit_of_work() as uow:
            operation = await uow.operations.find(command.operation_id)
            if operation is None:
                raise operation_not_found(command.operation_id)
            # Other states may become queued as well, but not by resuming.
            if to is OperationState.QUEUED and (
                operation.state is not OperationState.FAILED
                or await uow.snapshots.find(operation.operation_id) is None
            ):
                raise transition_invalid(operation.operation_id, operation.state, to)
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
