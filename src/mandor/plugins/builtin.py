"""The engine for a workflow of one prompt for one agent."""

from asyncio import Event
from collections.abc import Awaitable, Callable

from mandor.sdk import (
    API_VERSION,
    EngineJob,
    OnStart,
    Plugin,
    PluginContext,
    Probe,
    RunRequest,
    Worktree,
)


class BuiltinWorkflowEngine:
    """There are no steps, so nothing to continue either."""

    def __init__(self, context: PluginContext) -> None:
        pass

    def load(self, workflow: str | None) -> None:
        if workflow is not None:
            raise ValueError("not used by engine builtin")

    def check(self, probe: Probe) -> None:
        return None

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: OnStart,
        halt: Event,
    ) -> None:
        request = RunRequest(
            label="agent",
            command=job.command,
            env=job.env,
            stdin=job.prompt,
            timeout_seconds=job.timeout_seconds,
        )
        await job.worktree.run(request, on_start, halt)

    async def current_step(self, worktree: Worktree, run_id: str) -> None:
        return None

    async def step_outputs(
        self, worktree: Worktree, run_id: str, definition: str | None
    ) -> tuple[()]:
        return ()


plugin = Plugin(api_version=API_VERSION, workflow_engines={"builtin": BuiltinWorkflowEngine})
