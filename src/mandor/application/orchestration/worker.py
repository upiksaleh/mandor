import asyncio
from asyncio import Event

from structlog.typing import FilteringBoundLogger

from mandor.application.orchestration.leases import Claim, Lease, LeaseLost, OperationLeases
from mandor.application.ports.runner import Halted, ProcessIdentity, Runner, RunRequest
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.operations.model import OperationFailure

HEARTBEAT_SECONDS = 15
SETUP_SECONDS = 10 * 60
_IDLE_SECONDS = 2


class Worker:
    """Runs queued operations one at a time. Only one worker may exist per database."""

    def __init__(
        self,
        leases: OperationLeases,
        runner: Runner,
        log: FilteringBoundLogger,
        *,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
    ) -> None:
        self._leases = leases
        self._runner = runner
        self._log = log
        self._heartbeat_seconds = heartbeat_seconds

    async def run(self, stop: Event) -> None:
        """Work until `stop` is set. An agent that is running then is stopped, not awaited."""
        self._log.info("worker_started")
        await self._recover()
        while not stop.is_set():
            claim = await self._leases.claim()
            if claim is None:
                await _is_set_within(stop, _IDLE_SECONDS)
            else:
                await self._run(claim, stop)
        self._log.info("worker_stopped")

    async def _recover(self) -> None:
        """End what an earlier worker left behind. It is dead, or this one would not be here."""
        for run in await self._leases.held():
            if run.lease_token is None:
                continue
            if run.pid is not None and run.process_started is not None:
                await self._runner.stop_leftover(ProcessIdentity(run.pid, run.process_started))
            operation = await self._leases.finish(
                Lease(run.operation_id, run.lease_token),
                _unavailable("the worker ended while the operation was running"),
            )
            self._log.warning(
                "operation_recovered", operation_id=run.operation_id, state=operation.state
            )

    async def _run(self, claim: Claim, stop: Event) -> None:
        operation = claim.operation
        log = self._log.bind(
            operation_id=operation.operation_id, correlation_id=operation.correlation_id
        )
        log.info("operation_started", project=operation.project, agent=operation.agent)
        halt = Event()
        lease_kept = asyncio.create_task(self._keep_lease(claim.lease, stop))
        lease_kept.add_done_callback(lambda _: halt.set())
        failure = None
        try:
            await self._execute(claim, halt)
        except MandorError as error:
            failure = OperationFailure(error.code, error.message, error.retryable)
        except (Halted, LeaseLost):
            failure = _unavailable("the worker was stopped before the agent finished")
        finally:
            lease_kept.cancel()
            await asyncio.wait({lease_kept})
        ended = await self._leases.finish(claim.lease, failure)
        log.info("operation_ended", state=ended.state, error=failure.code if failure else None)
        if not lease_kept.cancelled():
            error = lease_kept.exception()
            if error and not isinstance(error, LeaseLost):
                raise error

    async def _execute(self, claim: Claim, halt: Event) -> None:
        lease, snapshot = claim.lease, claim.snapshot

        async def on_start(process: ProcessIdentity) -> None:
            await self._leases.record(lease, pid=process.pid, process_started=process.started)

        if claim.run.base_commit is None:
            base = await self._runner.prepare(lease.operation_id, claim.repository, halt)
            await self._leases.record(lease, base_commit=base)
        if claim.repository.setup and not claim.run.setup_done:
            setup = RunRequest(
                operation_id=lease.operation_id,
                label="setup",
                command=claim.repository.setup,
                env=snapshot.env,
                stdin="",
                timeout_seconds=SETUP_SECONDS,
            )
            await self._runner.run(setup, on_start, halt)
            await self._leases.record(lease, setup_done=True)
        agent = RunRequest(
            operation_id=lease.operation_id,
            label="agent",
            command=snapshot.command,
            env=snapshot.env,
            stdin=snapshot.prompt,
            timeout_seconds=snapshot.timeout_minutes * 60,
        )
        await self._runner.run(agent, on_start, halt)

    async def _keep_lease(self, lease: Lease, stop: Event) -> None:
        """Return when the worker has to stop. Raise `LeaseLost` once the operation is not ours."""
        while not await _is_set_within(stop, self._heartbeat_seconds):
            await self._leases.renew(lease)


def _unavailable(message: str) -> OperationFailure:
    return OperationFailure(ErrorCode.RUNNER_UNAVAILABLE, message, retryable=True)


async def _is_set_within(event: Event, seconds: float) -> bool:
    try:
        async with asyncio.timeout(seconds):
            return await event.wait()
    except TimeoutError:
        return False
