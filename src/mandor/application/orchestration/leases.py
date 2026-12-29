from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import timedelta
from typing import Any

from mandor.application.ports.clock import Clock
from mandor.application.ports.ids import IdGenerator
from mandor.application.ports.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.ids import IdPrefix
from mandor.domain.operations.model import Operation, OperationFailure, OperationState, transition
from mandor.domain.operations.run import OperationRun
from mandor.domain.operations.snapshot import PromptSnapshot
from mandor.domain.repositories.model import RepositorySpec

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


class OperationLeases:
    """Every write of a worker. Each one is refused unless the worker still owns the operation."""

    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        clock: Clock,
        ids: IdGenerator,
        *,
        requester: str,
        runner: str,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids
        self._requester = requester
        self._runner = runner

    async def claim(self) -> Claim | None:
        """Take the oldest queued operation, if there is one."""
        async with self._unit_of_work() as uow:
            operation = await uow.operations.oldest_queued()
            if operation is None:
                return None
            operation_id = operation.operation_id
            snapshot = await uow.snapshots.find(operation_id)
            project = await uow.projects.find(operation.project)
            if snapshot is None or project is None:
                raise LookupError(f"{operation_id} was queued without a snapshot or project")
            now = self._clock.now()
            lease = Lease(operation_id, self._ids.new(IdPrefix.LEASE))
            run = replace(
                await uow.runs.find(operation_id) or OperationRun(operation_id=operation_id),
                lease_token=lease.token,
                lease_expires_at=now + LEASE,
                pid=None,
                process_started=None,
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
        )

    async def renew(self, lease: Lease) -> None:
        # An expired lease may be renewed: a computer that slept did not lose its work, and
        # nobody else takes over while this process lives.
        await self.record(lease, lease_expires_at=self._clock.now() + LEASE)

    async def record(self, lease: Lease, **changes: Any) -> None:
        """Change fields of the stored run, or raise `LeaseLost`."""
        async with self._unit_of_work() as uow:
            operation, run = await _load(uow, lease.operation_id)
            if not _owns(lease, operation, run):
                raise LeaseLost
            await uow.runs.save(replace(run, **changes))
            await uow.commit()

    async def finish(self, lease: Lease, failure: OperationFailure | None) -> Operation:
        """End the run. A report that comes too late is audited and changes no state."""
        ended = OperationState.FAILED if failure else OperationState.SUCCEEDED
        now = self._clock.now()
        async with self._unit_of_work() as uow:
            operation, run = await _load(uow, lease.operation_id)
            owned = _owns(lease, operation, run)
            summary = None
            if owned:
                change = transition(operation, ended, now, failure)
                await uow.operations.save(change)
                operation = change.operation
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
                    runner=self._runner,
                    project=operation.project,
                    repository=operation.repository,
                    input_summary=summary,
                    error=failure.code if failure else None,
                )
            )
            await uow.commit()
        return operation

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
