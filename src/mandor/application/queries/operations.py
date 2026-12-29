from collections.abc import Sequence
from dataclasses import dataclass

from mandor.application.ports.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.operations.model import Operation, OperationEvent, OperationState

LIST_LIMIT = 20


@dataclass(frozen=True, slots=True)
class OperationHistory:
    operation: Operation
    entries: tuple[OperationEvent | AuditRecord, ...]
    """Oldest first."""


class OperationQueries:
    def __init__(self, unit_of_work: UnitOfWorkFactory) -> None:
        self._unit_of_work = unit_of_work

    async def list(
        self, project: str | None = None, state: OperationState | None = None
    ) -> Sequence[Operation]:
        """Return the newest operations first."""
        async with self._unit_of_work() as uow:
            return await uow.operations.latest(LIST_LIMIT, project=project, state=state)

    async def status(self, operation_id: str) -> Operation:
        async with self._unit_of_work() as uow:
            return await _find(uow, operation_id)

    async def history(self, operation_id: str) -> OperationHistory:
        async with self._unit_of_work() as uow:
            operation = await _find(uow, operation_id)
            events = await uow.operations.events(operation_id)
            records = await uow.audit.of_operation(operation_id)
        entries = sorted([*events, *records], key=lambda entry: entry.occurred_at)
        return OperationHistory(operation, tuple(entries))


async def _find(uow: UnitOfWork, operation_id: str) -> Operation:
    operation = await uow.operations.find(operation_id)
    if operation is None:
        raise MandorError(
            ErrorCode.OPERATION_NOT_FOUND,
            f"no operation {operation_id}",
            details={"operation": operation_id},
        )
    return operation
