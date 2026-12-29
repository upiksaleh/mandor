import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from mandor.application.handlers.approvals import operation_of
from mandor.application.ports.unit_of_work import UnitOfWorkFactory
from mandor.application.queries.operations import OperationQueries
from mandor.domain.approvals.model import Approval, Gate, approval_not_found
from mandor.domain.common.digest import digest
from mandor.domain.operations.model import Operation
from mandor.domain.operations.snapshot import PromptSnapshot


@dataclass(frozen=True, slots=True)
class PendingApproval:
    approval: Approval
    operation: Operation


@dataclass(frozen=True, slots=True)
class ApprovalReview:
    """What an approver has to see. The lines hold text of agents, so not safe for a terminal."""

    approval: Approval
    operation: Operation
    lines: tuple[str, ...]

    @property
    def evidence(self) -> str:
        return digest("\n".join(self.lines).encode())


class ApprovalQueries:
    def __init__(self, unit_of_work: UnitOfWorkFactory, operations: OperationQueries) -> None:
        self._unit_of_work = unit_of_work
        self._operations = operations

    async def pending(self) -> Sequence[PendingApproval]:
        """Return the oldest first."""
        async with self._unit_of_work() as uow:
            return [
                PendingApproval(approval, await operation_of(uow, approval))
                for approval in await uow.approvals.pending()
            ]

    async def review(self, approval_id: str) -> ApprovalReview:
        async with self._unit_of_work() as uow:
            approval = await uow.approvals.find(approval_id)
            if approval is None:
                raise approval_not_found(approval_id)
            operation = await operation_of(uow, approval)
            snapshot = await uow.snapshots.find(operation.operation_id)
        if snapshot is None:
            raise LookupError(f"{operation.operation_id} waits for approval without a snapshot")
        if approval.gate:
            lines = await self._gate(approval.gate, operation.operation_id)
        else:
            lines = _start(snapshot)
        return ApprovalReview(approval, operation, tuple(lines))

    async def _gate(self, gate: Gate, operation_id: str) -> list[str]:
        report = (await self._operations.status(operation_id)).report
        lines = [f"step: {gate.step}", "message:", *_indented(gate.message)]
        if report is None or report.changes is None:
            return [*lines, "changes: unknown, because git cannot read the worktree"]
        return [
            *lines,
            f"worktree: {report.worktree}",
            f"commits: {report.changes.commits}",
            f"uncommitted files: {len(report.changes.uncommitted) or 'none'}",
            *(f"  {file}" for file in report.changes.uncommitted),
        ]


def _start(snapshot: PromptSnapshot) -> list[str]:
    if snapshot.engine_definition:
        work = [f"workflow {snapshot.engine_workflow}:", *_indented(snapshot.engine_definition)]
    else:
        work = [f"command: {shlex.join(snapshot.command)}"]
    return [
        *work,
        *(f"environment: {entry}" for entry in snapshot.env),
        "prompt:",
        *_indented(snapshot.prompt),
    ]


def _indented(text: str) -> list[str]:
    return [f"  {line}" for line in text.splitlines()]
