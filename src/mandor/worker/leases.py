from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from typing import Any

from mandor.core.approvals.model import ApprovalState, request_approval
from mandor.core.approvals.service import expire
from mandor.core.audit import AuditRecord
from mandor.core.clock import Clock
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.model import (
    Operation,
    OperationFailure,
    OperationRun,
    OperationState,
    PromptSnapshot,
    transition,
)
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.core.worktrees.assignment import worktree_for
from mandor.core.worktrees.model import StoredWorktree, WorktreeRules
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import Prepared, ProcessIdentity, Runner
from mandor.sdk.workflow_engine import Gate

LEASE = timedelta(seconds=60)


class LeaseLost(Exception):
    """The operation was cancelled, or belongs to a later run by now."""


@dataclass(frozen=True, slots=True)
class Lease:
    operation_id: str
    token: str


@dataclass(frozen=True, slots=True, kw_only=True)
class Claim:
    """An operation this worker has to run, with everything needed for it."""

    lease: Lease
    operation: Operation
    run: OperationRun
    snapshot: PromptSnapshot
    repository: RepositorySpec
    worktree: StoredWorktree
    branch: str | None
    """Where the earlier work on the same task is, if it is somewhere."""
    approved_step: str | None
    """The gate approved last in the run that is continued."""


class OperationLeases:
    """Every write of a worker. Each one is refused unless the worker still owns the operation."""

    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        clock: Clock,
        ids: IdGenerator,
        *,
        requester: str,
        runner: Runner,
        rules: WorktreeRules,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids
        self._requester = requester
        self._runner = runner
        self._rules = rules

    async def claim(
        self, busy_agents: Sequence[str] = (), busy_items: Sequence[str] = ()
    ) -> Claim | None:
        """Take the oldest queued operation, if there is one. Approvals that expired end first."""
        async with self._unit_of_work() as uow:
            for approval in await uow.approvals.pending(expired_at=self._clock.now()):
                await expire(uow, approval, self._clock, self._ids, self._requester)
            operation = await uow.operations.oldest_queued(busy_agents, busy_items)
            if operation is None:
                retrying = await uow.operations.oldest_retryable(
                    self._clock.now(), busy_agents, busy_items
                )
                if retrying is not None:
                    queued = transition(retrying, OperationState.QUEUED, self._clock.now())
                    await uow.operations.save(queued)
                    operation = queued.operation
            if operation is None:
                await uow.commit()
                return None
            operation_id = operation.operation_id
            snapshot = await uow.snapshots.find(operation_id)
            project = await uow.projects.find(operation.project)
            item_id = operation.work_item_id
            work_item = await uow.work_items.find(item_id) if item_id else None
            if snapshot is None or project is None:
                raise LookupError(f"{operation_id} was queued without a snapshot or project")
            now = self._clock.now()
            lease = Lease(operation_id, self._ids.new(IdPrefix.LEASE))
            run = await uow.runs.find(operation_id) or OperationRun(operation_id=operation_id)
            worktree = await worktree_for(
                *(uow, operation, run, project, work_item),
                *(self._runner, self._rules, self._ids, now),
            )
            run = replace(
                run,
                worktree_id=worktree.worktree_id,
                lease_token=lease.token,
                lease_expires_at=now + LEASE,
                pid=None,
                process_started=None,
                retry_at=None,
            )
            approval = await uow.approvals.latest(operation_id)
            gate = approval.gate if approval else None
            # An approval only counts for the run it was asked for. A later run did other work.
            approved = (
                approval is not None
                and approval.state is ApprovalState.APPROVED
                and gate is not None
                and gate.run_id == run.engine_run_id
            )
            change = transition(operation, OperationState.RUNNING, now)
            await uow.operations.save(change)
            await uow.runs.save(run)
            await uow.commit()
        return Claim(
            lease=lease,
            operation=change.operation,
            run=run,
            snapshot=snapshot,
            repository=project.repository(operation.repository),
            worktree=worktree,
            branch=work_item.branch if work_item else None,
            approved_step=gate.step if gate and approved else None,
        )

    async def renew(self, lease: Lease) -> None:
        # An expired lease may be renewed: a computer that slept did not lose its work, and
        # nobody else takes over while this process lives.
        await self.record(lease, lease_expires_at=self._clock.now() + LEASE)

    async def prepared(self, lease: Lease, worktree: StoredWorktree, found: Prepared) -> bool:
        """Store what an operation starts from. Returns whether the setup still counts."""
        # Later commits of mandor itself do not call for it, as only the work changed then.
        is_set_up = worktree.is_set_up and worktree.saved_commit == found.commit
        await self.record(
            lease,
            worktree={
                "git_name": found.place.git_name,
                "saved_commit": found.commit,
                "is_set_up": is_set_up,
            },
            base_commit=found.commit,
            setup_done=is_set_up,
        )
        return is_set_up

    async def set_up(self, lease: Lease) -> None:
        """Store that the setup command worked, for this operation and for later ones."""
        await self.record(lease, worktree={"is_set_up": True}, setup_done=True)

    async def record(
        self, lease: Lease, *, worktree: Mapping[str, Any] | None = None, **changes: Any
    ) -> None:
        """Change fields of the stored run, and of its worktree, or raise `LeaseLost`."""
        async with self._unit_of_work() as uow:
            operation, run = await _load(uow, lease.operation_id)
            if not _owns(lease, operation, run):
                raise LeaseLost
            await uow.runs.save(replace(run, **changes))
            stored = await uow.worktrees.of_operation(lease.operation_id) if worktree else None
            if stored and worktree:
                # Read again, because somebody may have closed the work item meanwhile.
                await uow.worktrees.save(replace(stored, **worktree))
            await uow.commit()

    async def finish(self, lease: Lease, outcome: OperationFailure | Gate | None) -> Operation:
        """End the run, for good or until its gate is decided.

        A report that comes too late is audited and changes no state.
        """
        failure = outcome if isinstance(outcome, OperationFailure) else None
        gate = outcome if isinstance(outcome, Gate) else None
        ended = OperationState.FAILED if failure else OperationState.SUCCEEDED
        if gate:
            ended = OperationState.AWAITING_APPROVAL
        now = self._clock.now()
        async with self._unit_of_work() as uow:
            operation, run = await _load(uow, lease.operation_id)
            owned = _owns(lease, operation, run)
            summary = None
            if owned:
                if failure:
                    attempts = run.attempts + (0 if failure.quota_wait else 1)
                    retry_at = _next_retry(now, attempts, failure)
                    failure = replace(failure, retry_at=retry_at)
                    run = replace(run, attempts=attempts, retry_at=retry_at)
                else:
                    run = replace(run, retry_at=None)
                change = transition(operation, ended, now, failure)
                await uow.operations.save(change)
                operation = change.operation
                if gate:
                    approval_id = self._ids.new(IdPrefix.APPROVAL)
                    uow.approvals.add(request_approval(approval_id, operation, now, gate=gate))
            else:
                summary = f"a run ended as {ended}, but the operation was already {operation.state}"
            if run.lease_token == lease.token:
                await uow.runs.save(
                    replace(
                        run,
                        lease_token=None,
                        lease_expires_at=None,
                        pid=None,
                        process_started=None,
                        retry_at=run.retry_at,
                        attempts=run.attempts,
                    )
                )
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=now,
                    requester=self._requester,
                    command="run_operation",
                    result=ended if owned else "ignored",
                    correlation_id=operation.correlation_id,
                    operation_id=operation.operation_id,
                    agent=operation.agent,
                    runner=self._runner.name,
                    project=operation.project,
                    repository=operation.repository,
                    input_summary=summary,
                    policy_decision="the operation was queued",
                    error=failure.code if failure else None,
                )
            )
            await uow.commit()
        return operation

    async def agents_left(self, operation_id: str) -> Sequence[ProcessIdentity]:
        """Return agents that a step of the operation started, and nobody saw end."""
        async with self._unit_of_work() as uow:
            turns = await uow.turns.of_operation(operation_id)
        return [turn.process for turn in turns if turn.process and not turn.finished_at]

    async def held(self) -> Sequence[OperationRun]:
        """Return the runs whose worker never finished them, cancelled operations included."""
        async with self._unit_of_work() as uow:
            return await uow.runs.held()


async def _load(uow: UnitOfWork, operation_id: str) -> tuple[Operation, OperationRun]:
    operation = await uow.operations.find(operation_id)
    run = await uow.runs.find(operation_id)
    if operation is None or run is None:
        raise LookupError(f"{operation_id} has a lease but is not stored")
    return operation, run


def _owns(lease: Lease, operation: Operation, run: OperationRun) -> bool:
    return operation.state is OperationState.RUNNING and run.lease_token == lease.token


def _next_retry(now: datetime, attempts: int, failure: OperationFailure) -> datetime | None:
    """Return the next retry time, leaving the fourth failure terminal."""
    if failure.quota_wait and failure.retry_at is None:
        return now + timedelta(minutes=15)
    if failure.retry_at is not None:
        return failure.retry_at
    if not failure.retryable or attempts >= 4:
        return None
    delays = (timedelta(minutes=1), timedelta(minutes=5), timedelta(minutes=15))
    return now + delays[attempts - 1]
