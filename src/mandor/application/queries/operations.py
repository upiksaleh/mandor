from collections.abc import Sequence
from dataclasses import dataclass

from mandor.application.ports.runner import Runner, RunReport
from mandor.application.ports.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.domain.audit.model import AuditRecord
from mandor.domain.operations.model import (
    Operation,
    OperationEvent,
    OperationState,
    operation_not_found,
)

LIST_LIMIT = 20


@dataclass(frozen=True, slots=True)
class OperationStatus:
    operation: Operation
    report: RunReport | None
    """Missing until the operation has a worktree."""


@dataclass(frozen=True, slots=True)
class OperationHistory:
    operation: Operation
    entries: tuple[OperationEvent | AuditRecord, ...]
    """Oldest first."""


class OperationQueries:
    def __init__(self, unit_of_work: UnitOfWorkFactory, runner: Runner) -> None:
        self._unit_of_work = unit_of_work
        self._runner = runner

    async def list(
        self, project: str | None = None, state: OperationState | None = None
    ) -> Sequence[Operation]:
        """Return the newest operations first."""
        async with self._unit_of_work() as uow:
            return await uow.operations.latest(LIST_LIMIT, project=project, state=state)

    async def status(self, operation_id: str) -> OperationStatus:
        async with self._unit_of_work() as uow:
            operation = await _find(uow, operation_id)
            run = await uow.runs.find(operation_id)
            project = await uow.projects.find(operation.project)
        if run is None or run.base_commit is None or project is None:
            return OperationStatus(operation, None)
        repository = project.repository(operation.repository)
        report = await self._runner.report(operation_id, repository, run.base_commit)
        return OperationStatus(operation, report)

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
        raise operation_not_found(operation_id)
    return operation
