"""A workflow engine that writes the prompt to a file, and nothing else."""

from asyncio import Event
from collections.abc import Awaitable, Callable

from mandor.sdk import API_VERSION, EngineJob, OnStart, Plugin, PluginContext, Worktree


class EchoEngine:
    def __init__(self, context: PluginContext) -> None:
        pass

    def load(self, workflow: str | None) -> None:
        if workflow is not None:
            raise ValueError("not used by engine echo")

    def check(self) -> None:
        return None

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: OnStart,
        halt: Event,
    ) -> None:
        (job.worktree.path / "ECHO.md").write_text(job.prompt, encoding="utf-8")

    async def current_step(self, worktree: Worktree, run_id: str) -> None:
        return None


plugin = Plugin(api_version=API_VERSION, workflow_engines={"echo": EchoEngine})
