"""A workflow engine that writes the prompt to a file, and a provider that keeps notes in files."""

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
from mandor_echo.notes import Notes


class EchoEngine:
    def __init__(self, context: PluginContext) -> None:
        pass

    def load(self, workflow: str | None) -> None:
        if workflow is not None:
            raise ValueError("not used by engine echo")

    def check(self, probe: Probe) -> None:
        return None

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: OnStart,
        halt: Event,
    ) -> None:
        # A command, because the worktree can belong to a user whose files mandor cannot write.
        request = RunRequest(
            label="echo",
            command=("sh", "-c", "cat >ECHO.md"),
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


plugin = Plugin(
    api_version=API_VERSION,
    workflow_engines={"echo": EchoEngine},
    resource_providers={"echo": Notes},
)
