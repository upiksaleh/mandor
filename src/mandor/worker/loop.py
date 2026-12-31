import asyncio
from asyncio import Event
from collections import Counter
from collections.abc import Awaitable, Callable, Mapping, Sequence
from datetime import datetime, timedelta

from structlog.typing import FilteringBoundLogger

from mandor.core.clock import Clock, SystemClock
from mandor.core.events.model import Event as DispatchedEvent
from mandor.core.operations.model import OperationFailure
from mandor.core.worktrees.service import Tidied
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.runner import Halted, ProcessIdentity, Runner, RunRequest
from mandor.sdk.workflow_engine import EngineJob, Gate, WorkflowEngine
from mandor.worker.leases import Claim, Lease, LeaseLost, OperationLeases

HEARTBEAT_SECONDS = 15
SETUP_SECONDS = 10 * 60
_IDLE_SECONDS = 2
_TIDY_SECONDS = 5 * 60


class Worker:
    """Runs queued operations up to the configured limits, and starts new ones for events meanwhile.

    Only one worker may exist per database.
    """

    def __init__(
        self,
        leases: OperationLeases,
        dispatch: Callable[[], Awaitable[DispatchedEvent | None]],
        runner: Runner,
        engines: Mapping[str, WorkflowEngine],
        log: FilteringBoundLogger,
        *,
        tidy: Callable[[], Awaitable[Sequence[Tidied]]] | None = None,
        status: Callable[[], Awaitable[None]] | None = None,
        cleanup_logs: Callable[[], Awaitable[None]] | None = None,
        queues: Mapping[str, Callable[[], Awaitable[None]]] | None = None,
        parallel: int = 1,
        per_agent: Mapping[str, int] | None = None,
        heartbeat_seconds: float = HEARTBEAT_SECONDS,
        clock: Clock | None = None,
    ) -> None:
        self._queues = queues or {}
        self._parallel = parallel
        self._per_agent = per_agent or {}
        self._leases = leases
        self._dispatch = dispatch
        self._runner = runner
        self._engines = engines
        self._log = log
        self._tidy = tidy
        self._status = status
        self._cleanup_logs = cleanup_logs
        self._heartbeat_seconds = heartbeat_seconds
        self._clock = clock or SystemClock()

    async def run(self, stop: Event) -> None:
        """Work until `stop` is set. An agent that is running then is stopped, not awaited."""
        self._log.info("worker_started")
        await self._recover()
        async with asyncio.TaskGroup() as tasks:
            tasks.create_task(self._dispatch_events(stop))
            tasks.create_task(self._tidy_worktrees(stop))
            if self._cleanup_logs:
                tasks.create_task(self._tidy_logs(stop))
            if self._status:
                tasks.create_task(self._send_status(stop))
            for ref, advance in self._queues.items():
                tasks.create_task(self._merge_queue(ref, advance, stop))
            await self._run_operations(stop, tasks)
        self._log.info("worker_stopped")

    async def _merge_queue(
        self, ref: str, advance: Callable[[], Awaitable[None]], stop: Event
    ) -> None:
        while not stop.is_set():
            try:
                await advance()
            except MandorError as error:
                self._log.warning(
                    "merge_waits", repository=ref, error=error.code, reason=error.message
                )
            await _is_set_within(stop, 30)

    async def _send_status(self, stop: Event) -> None:
        while self._status and not stop.is_set():
            await self._status()
            await _is_set_within(stop, _IDLE_SECONDS)

    async def _dispatch_events(self, stop: Event) -> None:
        """Look at every event soon, because an agent can keep the operations waiting for hours."""
        reported = None
        while not stop.is_set():
            try:
                event = await self._dispatch()
            except MandorError as error:
                # Somebody is editing the workflows. The event waits until they can be read.
                if error.message != reported:
                    self._log.warning("event_waits", error=error.code, reason=error.message)
                reported, event = error.message, None
            if event is None:
                await _is_set_within(stop, _IDLE_SECONDS)
                continue
            reported = None
            outcomes = event.outcomes or ()
            self._log.info(
                "event_dispatched",
                event_id=event.event_id,
                correlation_id=event.correlation_id,
                operations=[found.operation_id for found in outcomes if found.operation_id],
                errors=[found.error for found in outcomes if found.error],
            )

    async def _tidy_worktrees(self, stop: Event) -> None:
        """Remove worktrees that nobody needs any more, and say once why one had to stay."""
        reported: dict[str, str] = {}
        while self._tidy and not stop.is_set():
            for found in await self._tidy():
                if found.kept_because is None:
                    self._log.info("worktree_removed", worktree=found.name)
                elif reported.get(found.name) != found.kept_because:
                    self._log.warning(
                        "worktree_kept", worktree=found.name, reason=found.kept_because
                    )
                    reported[found.name] = found.kept_because
            await _is_set_within(stop, _TIDY_SECONDS)

    async def _tidy_logs(self, stop: Event) -> None:
        while self._cleanup_logs and not stop.is_set():
            await self._cleanup_logs()
            await _is_set_within(stop, _TIDY_SECONDS)

    async def _run_operations(self, stop: Event, tasks: asyncio.TaskGroup) -> None:
        # A cancelled operation can still have a live process until the next heartbeat.
        active: dict[asyncio.Task[None], Claim] = {}
        while not stop.is_set():
            active = {task: work for task, work in active.items() if not task.done()}
            if len(active) < self._parallel:
                counts = Counter(work.operation.agent for work in active.values())
                busy = [name for name, limit in self._per_agent.items() if counts[name] >= limit]
                items = [item for work in active.values() if (item := work.operation.work_item_id)]
                claim = await self._leases.claim(busy, items)
                if claim:
                    active[tasks.create_task(self._run(claim, stop))] = claim
                    continue
            if active:
                await asyncio.wait(
                    active, timeout=_IDLE_SECONDS, return_when=asyncio.FIRST_COMPLETED
                )
            else:
                await _is_set_within(stop, _IDLE_SECONDS)

    async def _recover(self) -> None:
        """End what an earlier worker left behind. It is dead, or this one would not be here."""
        for run in await self._leases.held():
            if run.lease_token is None:
                continue
            if run.pid is not None and run.process_started is not None:
                await self._runner.stop_leftover(
                    ProcessIdentity(run.pid, run.process_started),
                    interrupt=run.engine_run_id is not None,
                )
            await self._stop_agents(run.operation_id)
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
        outcome: OperationFailure | Gate | None = None
        try:
            outcome = await self._execute(claim, halt)
        except MandorError as error:
            outcome = _failure(error, self._clock.now())
        except (Halted, LeaseLost):
            outcome = _unavailable("the worker was stopped before the agent finished")
        finally:
            lease_kept.cancel()
            await asyncio.wait({lease_kept})
            await self._stop_agents(operation.operation_id)
        ended = await self._leases.finish(claim.lease, outcome)
        error = outcome.code if isinstance(outcome, OperationFailure) else None
        log.info("operation_ended", state=ended.state, error=error)
        if not lease_kept.cancelled():
            error = lease_kept.exception()
            if error and not isinstance(error, LeaseLost):
                raise error

    async def _execute(self, claim: Claim, halt: Event) -> Gate | None:
        lease, snapshot, base = claim.lease, claim.snapshot, claim.run.base_commit
        place, is_set_up = claim.worktree.place, claim.run.setup_done

        async def on_start(process: ProcessIdentity) -> None:
            await self._leases.record(lease, pid=process.pid, process_started=process.started)

        async def on_run(run_id: str) -> None:
            await self._leases.record(lease, engine_run_id=run_id)

        if base is None:
            prepared = await self._runner.prepare(
                place, claim.repository, claim.branch, claim.worktree.saved_commit, halt
            )
            place, base = prepared.place, prepared.commit
            is_set_up = await self._leases.prepared(lease, claim.worktree, prepared)
        worktree = self._runner.worktree(lease.operation_id, place, claim.repository)
        if claim.repository.setup and not is_set_up:
            setup = RunRequest(
                label="setup",
                command=claim.repository.setup,
                env=snapshot.env,
                stdin="",
                timeout_seconds=SETUP_SECONDS,
            )
            await worktree.run(setup, on_start, halt)
            await self._leases.set_up(lease)
        job = EngineJob(
            operation_id=lease.operation_id,
            repository=claim.repository,
            worktree=worktree,
            base_commit=base,
            prompt=snapshot.prompt,
            command=snapshot.command,
            env=(*snapshot.env, f"TRIAGE_AUTO_START={int(snapshot.auto_start)}")
            if snapshot.engine_workflow == "triage"
            else snapshot.env,
            timeout_seconds=snapshot.timeout_minutes * 60,
            workflow=snapshot.engine_workflow,
            definition=snapshot.engine_definition,
            run_id=claim.run.engine_run_id,
            approved_step=claim.approved_step,
        )
        return await self._engines[snapshot.engine].run(job, on_run, on_start, halt)

    async def _stop_agents(self, operation_id: str) -> None:
        """Stop agents that outlived the step that started them, such as after its time limit.

        They have a process group of their own, which nothing else would end.
        """
        for process in await self._leases.agents_left(operation_id):
            await self._runner.stop_leftover(process, interrupt=True)

    async def _keep_lease(self, lease: Lease, stop: Event) -> None:
        """Return when the worker has to stop. Raise `LeaseLost` once the operation is not ours."""
        while not await _is_set_within(stop, self._heartbeat_seconds):
            await self._leases.renew(lease)


def _unavailable(message: str) -> OperationFailure:
    return OperationFailure(ErrorCode.RUNNER_UNAVAILABLE, message, retryable=True)


def _failure(error: MandorError, now: datetime) -> OperationFailure:
    reset = error.details.get("reset")
    retry_at = _reset_at(str(reset), now) if reset else None
    return OperationFailure(
        error.code,
        error.message,
        error.retryable,
        retry_at=retry_at,
        quota_wait=bool(error.details.get("wait_for_quota")),
    )


def _reset_at(value: str, now: datetime) -> datetime:
    """Parse vendor reset clocks, falling back to the documented 15-minute poll."""
    for pattern in ("%I:%M %p", "%I %p", "%H:%M"):
        try:
            parsed = datetime.strptime(value.strip().replace("·", ""), pattern)
        except ValueError:
            continue
        result = now.replace(hour=parsed.hour, minute=parsed.minute, second=0, microsecond=0)
        if result <= now:
            result += timedelta(days=1)
        return result
    return now + timedelta(minutes=15)


async def _is_set_within(event: Event, seconds: float) -> bool:
    try:
        async with asyncio.timeout(seconds):
            return await event.wait()
    except TimeoutError:
        return False
