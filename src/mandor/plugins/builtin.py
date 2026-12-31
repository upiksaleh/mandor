"""What needs no other program: a workflow of one prompt, and an agent that is any command."""

from asyncio import Event
from collections.abc import Awaitable, Callable

from mandor.sdk import (
    API_VERSION,
    AgentAnswer,
    AgentSettings,
    AgentTurn,
    EngineJob,
    ErrorCode,
    MandorError,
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


class CommandClient:
    """Runs any program that reads a prompt and prints the answer."""

    remembers = False

    def __init__(self, context: PluginContext) -> None:
        pass

    def check(self, settings: AgentSettings) -> None:
        if not settings.command:
            raise ValueError("command: Field required, because client command runs nothing else")
        for name in ("model", "effort", "args"):
            if getattr(settings, name):
                raise ValueError(f"{name}: not used by client command; put it in the command")

    def command(self, turn: AgentTurn) -> tuple[str, ...]:
        return turn.settings.command

    def session_in(self, line: str) -> None:
        return None

    def read(self, exit_code: int, output: str) -> AgentAnswer:
        if exit_code != 0:
            raise MandorError(
                ErrorCode.RUNNER_EXECUTION_FAILED, f"the agent ended with exit code {exit_code}"
            )
        return AgentAnswer(text=output.strip())


plugin = Plugin(
    api_version=API_VERSION,
    workflow_engines={"builtin": BuiltinWorkflowEngine},
    agent_clients={"command": CommandClient},
)
