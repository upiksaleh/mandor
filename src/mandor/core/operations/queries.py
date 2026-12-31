from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime

from mandor.core.actions.model import ExternalAction
from mandor.core.approvals.model import Approval
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.events.model import WorkItem
from mandor.core.operations.model import (
    Operation,
    OperationEvent,
    OperationRun,
    OperationState,
    PromptSnapshot,
    operation_not_found,
)
from mandor.core.projects.resolution import require_role
from mandor.core.turns.model import Turn
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.runner import Runner, RunReport
from mandor.sdk.workflow_engine import StepOutput, WorkflowEngine

LIST_LIMIT = 20


@dataclass(frozen=True, slots=True)
class OperationOverview:
    """What is known about an operation without looking at its worktree."""

    operation: Operation
    approval: Approval | None
    """The one the operation waits for."""
    work_item: WorkItem | None
    run: OperationRun | None = None


@dataclass(frozen=True, slots=True)
class OperationPrompt:
    operation: Operation
    snapshot: PromptSnapshot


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
    pull_request: ExternalAction | None = None
    """The one its workflow opened."""
    turns: Sequence[Turn] = ()
    """What the steps of its workflow asked agents, oldest first."""
    worktree_removed_at: datetime | None = None
    retry_at: datetime | None = None
    attempts: int = 0
    children: Sequence[Operation] = ()


@dataclass(frozen=True, slots=True)
class OperationHistory:
    operation: Operation | None
    """Missing for a change of a resource, which has an operation ID but no agent."""
    entries: tuple[OperationEvent | AuditRecord, ...]
    """Oldest first."""


class OperationQueries:
    """Answers operators about every operation, and agents about those of their projects."""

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
        self, caller: Caller, project: str | None = None, state: OperationState | None = None
    ) -> Sequence[OperationOverview]:
        """Return the newest operations first."""
        async with self._unit_of_work() as uow:
            names = None if project is None else {project}
            if caller.agent is not None:
                own = {p.name for p in await uow.projects.list() if p.role_of(caller.agent)}
                names = own if names is None else names & own
            found = await uow.operations.latest(LIST_LIMIT, projects=names, state=state)
            return [await _overview(uow, operation) for operation in found]

    async def overview(self, operation_id: str, caller: Caller) -> OperationOverview:
        async with self._unit_of_work() as uow:
            return await _overview(uow, await _find(uow, operation_id, caller))

    async def prompt(self, operation_id: str, caller: Caller) -> OperationPrompt:
        async with self._unit_of_work() as uow:
            operation = await _find(uow, operation_id, caller)
            snapshot = await uow.snapshots.find(operation_id)
        if snapshot is None:
            raise LookupError(f"{operation_id} was started without a snapshot")
        return OperationPrompt(operation, snapshot)

    async def status(self, operation_id: str, caller: Caller) -> OperationStatus:
        """Look at the worktree as well, which takes longer than an overview."""
        async with self._unit_of_work() as uow:
            operation = await _find(uow, operation_id, caller)
            overview = await _overview(uow, operation)
            run = await uow.runs.find(operation_id)
            snapshot = await uow.snapshots.find(operation_id)
            project = await uow.projects.find(operation.project)
            stored = await uow.worktrees.of_operation(operation_id)
            pull_request = await uow.actions.pull_request_of(operation_id)
            turns = await uow.turns.of_operation(operation_id)
            children = await uow.operations.children_of(operation_id)
        approval, work_item = overview.approval, overview.work_item
        if run is None or run.base_commit is None or project is None or stored is None:
            return OperationStatus(
                operation,
                None,
                approval,
                work_item=work_item,
                retry_at=run.retry_at if run else None,
                attempts=run.attempts if run else 0,
                children=children,
            )
        repository, place = project.repository(operation.repository), stored.place
        report = await self._runner.report(operation_id, place, repository, run.base_commit)
        step, outputs = None, ()
        if snapshot and run.engine_run_id:
            engine = self._engines[snapshot.engine]
            worktree = self._runner.worktree(operation_id, place, repository)
            step = await engine.current_step(worktree, run.engine_run_id)
            outputs = await engine.step_outputs(
                worktree, run.engine_run_id, snapshot.engine_definition
            )
        return OperationStatus(
            *(operation, report, approval, step, work_item, outputs, pull_request, turns),
            worktree_removed_at=stored.removed_at,
            retry_at=run.retry_at,
            attempts=run.attempts,
            children=children,
        )

    async def history(self, operation_id: str, caller: Caller) -> OperationHistory:
        async with self._unit_of_work() as uow:
            records = await uow.audit.of_operation(operation_id)
            is_operation = await uow.operations.find(operation_id) is not None
            if records and not is_operation and caller.agent is None:
                return OperationHistory(None, tuple(records))
            operation = await _find(uow, operation_id, caller)
            events = await uow.operations.events(operation_id)
            request = await uow.audit.of_request(operation.correlation_id)
        # The event that asked for the operation was there before the operation had an ID.
        received = [record for record in request if record.command == "receive_event"]
        entries = sorted([*received, *events, *records], key=lambda entry: entry.occurred_at)
        return OperationHistory(operation, tuple(entries))


async def _find(uow: UnitOfWork, operation_id: str, caller: Caller) -> Operation:
    operation = await uow.operations.find(operation_id)
    if operation is None:
        raise operation_not_found(operation_id)
    require_role(await uow.projects.find(operation.project), caller)
    return operation


async def _overview(uow: UnitOfWork, operation: Operation) -> OperationOverview:
    waits = operation.state is OperationState.AWAITING_APPROVAL
    return OperationOverview(
        operation,
        await uow.approvals.latest(operation.operation_id) if waits else None,
        await uow.work_items.find(operation.work_item_id) if operation.work_item_id else None,
        await uow.runs.find(operation.operation_id),
    )
