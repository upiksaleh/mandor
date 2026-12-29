from asyncio import Event
from collections.abc import Awaitable, Callable

from mandor.application.ports.runner import ProcessIdentity, Runner, RunRequest
from mandor.application.ports.workflow_engine import EngineJob


class BuiltinWorkflowEngine:
    """Gives one prompt to one agent. There are no steps, so nothing to continue either."""

    def __init__(self, runner: Runner) -> None:
        self._runner = runner

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: Callable[[ProcessIdentity], Awaitable[None]],
        halt: Event,
    ) -> None:
        snapshot = job.snapshot
        request = RunRequest(
            operation_id=job.operation_id,
            label="agent",
            command=snapshot.command,
            env=snapshot.env,
            stdin=snapshot.prompt,
            timeout_seconds=snapshot.timeout_minutes * 60,
        )
        await self._runner.run(request, on_start, halt)

    async def current_step(self, operation_id: str, run_id: str) -> None:
        return None
