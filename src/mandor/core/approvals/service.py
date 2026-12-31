import shlex
from collections.abc import Sequence
from dataclasses import dataclass

from mandor.core.approvals.model import Approval, ApprovalState, approval_not_found, settle
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.digest import digest
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import (
    Operation,
    OperationFailure,
    OperationState,
    PromptSnapshot,
    transition,
)
from mandor.core.operations.queries import OperationQueries
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.workflow_engine import Gate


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


class ApprovalService:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        operations: OperationQueries,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._operations = operations
        self._clock = clock
        self._ids = ids

    async def pending(self) -> Sequence[PendingApproval]:
        """Return the oldest first."""
        async with self._unit_of_work() as uow:
            return [
                PendingApproval(approval, await operation_of(uow, approval))
                for approval in await uow.approvals.pending()
            ]

    async def review(self, approval_id: str, caller: Caller) -> ApprovalReview:
        async with self._unit_of_work() as uow:
            approval = await uow.approvals.find(approval_id)
            if approval is None:
                raise approval_not_found(approval_id)
            operation = await operation_of(uow, approval)
            snapshot = await uow.snapshots.find(operation.operation_id)
        if snapshot is None:
            raise LookupError(f"{operation.operation_id} waits for approval without a snapshot")
        if approval.gate:
            lines = await self._gate(approval.gate, operation.operation_id, caller)
        else:
            lines = _start(snapshot)
        if approval.reason:
            lines.insert(0, f"reason: {approval.reason}")
        return ApprovalReview(approval, operation, tuple(lines))

    async def decide(
        self,
        approval_id: str,
        approve: bool,
        caller: Caller,
        *,
        channel: str,
        evidence: str | None = None,
    ) -> Operation:
        """Decide once, and move the operation on in the same transaction.

        `evidence` is the digest of what the approver was shown, if anything.
        """
        if caller.agent is not None:
            # Whatever way it asks. Otherwise an agent could approve its own work.
            raise MandorError(
                ErrorCode.PROJECT_ACCESS_DENIED,
                "only an operator can decide on an approval",
                details={"agent": caller.agent},
            )
        async with self._unit_of_work() as uow:
            approval = await uow.approvals.find(approval_id)
            if approval is None:
                raise approval_not_found(approval_id)
            now = self._clock.now()
            if approval.state is ApprovalState.PENDING and approval.expires_at <= now:
                await expire(uow, approval, self._clock, self._ids, caller.requester)
                await uow.commit()
                raise MandorError(
                    ErrorCode.APPROVAL_REQUIRED,
                    f"approval {approval.approval_id} expired; ask for a new one with "
                    f"`mandor operation resume {approval.operation_id}`",
                    details={"approval": approval.approval_id, "operation": approval.operation_id},
                )
            decided = settle(
                approval,
                ApprovalState.APPROVED if approve else ApprovalState.REJECTED,
                now,
                approver=caller.requester,
                channel=channel,
                evidence=evidence,
            )
            await uow.approvals.save(decided)
            to = OperationState.QUEUED if approve else OperationState.CANCELLED
            change = transition(await operation_of(uow, approval), to, now)
            await uow.operations.save(change)
            operation = change.operation
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=now,
                    requester=caller.requester,
                    command="decide_approval",
                    result=decided.state,
                    correlation_id=caller.correlation_id,
                    operation_id=operation.operation_id,
                    agent=operation.agent,
                    project=operation.project,
                    repository=operation.repository,
                    input_reference=evidence,
                    input_summary=f"approval {approval.approval_id} {subject(approval)}",
                    policy_decision="decided by an operator"
                    + (" on github" if channel == "github" else ""),
                )
            )
            await uow.commit()
        return operation

    async def _gate(self, gate: Gate, operation_id: str, caller: Caller) -> list[str]:
        report = (await self._operations.status(operation_id, caller)).report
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
