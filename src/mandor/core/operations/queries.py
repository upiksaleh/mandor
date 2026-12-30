from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from mandor.core.approvals.model import Approval
from mandor.core.audit import AuditRecord
from mandor.core.events.model import WorkItem
from mandor.core.operations.model import (
    Operation,
    OperationEvent,
    OperationState,
    operation_not_found,
)
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.runner import Runner, RunReport
from mandor.sdk.workflow_engine import StepOutput, WorkflowEngine

LIST_LIMIT = 20


@dataclass(frozen=True, slots=True)
class OperationStatus:
    operation: Operation
    report: RunReport | None
    """Missing until the operation has a worktree."""
    approval: Approval | None = None
    """The one the operation waits for."""
    step: str | None = None
    """The step a workflow with several is at."""
    work_item: WorkItem | None = None
    step_outputs: tuple[StepOutput, ...] = ()


@dataclass(frozen=True, slots=True)
class OperationHistory:
    operation: Operation
    entries: tuple[OperationEvent | AuditRecord, ...]
    """Oldest first."""


class OperationQueries:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        runner: Runner,
        engines: Mapping[str, WorkflowEngine],
    ) -> None:
        self._unit_of_work = unit_of_work
        self._runner = runner
        self._engines = engines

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
            snapshot = await uow.snapshots.find(operation_id)
            project = await uow.projects.find(operation.project)
            waits = operation.state is OperationState.AWAITING_APPROVAL
            approval = await uow.approvals.latest(operation_id) if waits else None
            work_item = await uow.work_items.find(operation.work_item_id or "")
        if run is None or run.base_commit is None or project is None:
            return OperationStatus(operation, None, approval, work_item=work_item)
        repository = project.repository(operation.repository)
        report = await self._runner.report(operation_id, repository, run.base_commit)
        step, outputs = None, ()
        if snapshot and run.engine_run_id:
            engine = self._engines[snapshot.engine]
            worktree = self._runner.worktree(operation_id, repository)
            step = await engine.current_step(worktree, run.engine_run_id)
            outputs = await engine.step_outputs(
                worktree, run.engine_run_id, snapshot.engine_definition
            )
        return OperationStatus(operation, report, approval, step, work_item, outputs)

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
