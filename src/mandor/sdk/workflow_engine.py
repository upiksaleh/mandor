"""How the work of an operation is divided: one prompt, or a workflow with steps."""

from asyncio import Event
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from mandor.sdk.check import CheckResult
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import OnStart, Probe, Worktree

CONFIG_VARIABLE = "MANDOR_CONFIG"
"""Names the configuration file in use, for steps that run a command of mandor."""
OPERATION_VARIABLE = "MANDOR_OPERATION"
"""Names the operation such a command works for."""


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowStep:
    """One step of a workflow with several. Steps in a branch or loop have a higher `depth`."""

    name: str
    type: str
    depth: int
    agent: str | None
    verdict_input: str | None


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineWorkflow:
    """The workflow an engine runs for a rule. `definition` is the text of its file."""

    name: str
    definition: str
    steps: tuple[WorkflowStep, ...]
    warnings: tuple[str, ...]


@dataclass(frozen=True, slots=True, kw_only=True)
class Gate:
    """A step of a workflow run that waits for a decision."""

    run_id: str
    step: str
    message: str


@dataclass(frozen=True, slots=True, kw_only=True)
class StepOutput:
    """What one step of a run wrote for others to read, such as the findings of a review."""

    step: str
    text: str
    """Exactly as the agent wrote it, so not safe for a terminal."""
    is_cut: bool
    """Whether the engine itself kept only a part."""


@dataclass(frozen=True, slots=True, kw_only=True)
class EngineJob:
    """The work of one operation. All of it was fixed when the operation was started."""

    operation_id: str
    repository: RepositorySpec
    worktree: Worktree
    base_commit: str
    prompt: str
    command: tuple[str, ...]
    """How the profile of the agent starts it. An engine with steps may start others instead."""
    env: tuple[str, ...]
    timeout_seconds: float
    workflow: str | None
    definition: str | None
    """Name and text of the `EngineWorkflow`, when the engine has loaded one."""
    run_id: str | None
    """The run an earlier attempt recorded, if it got that far."""
    approved_step: str | None
    """The gate of that run which was approved last."""


class WorkflowEngine(Protocol):
    """Does the work of an operation. Failures and `halt` are those of `Worktree`."""

    def load(self, workflow: str | None) -> EngineWorkflow | None:
        """Read and check the workflow a rule names, long before it runs.

        Raises `ValueError` when the rule may not name this one, and `WORKFLOW_INVALID` when
        the workflow itself is wrong.
        """
        ...

    def check(self, probe: Probe) -> CheckResult | None:
        """Tell whether this machine has what the engine needs, without changing anything.

        Look for commands with `probe`: agents may run as a user who has other ones installed.
        """
        ...

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: OnStart,
        halt: Event,
    ) -> Gate | None:
        """Work until the end, or return the gate that needs a decision first.

        `on_run` stores the ID of a run before it starts, so a later call can continue it. The
        process of such a run is interrupted like with Ctrl-C when a worker died meanwhile.
        """
        ...

    async def current_step(self, worktree: Worktree, run_id: str) -> str | None:
        """Name the step a run is at, without running anything. The name may come from an agent."""
        ...

    async def step_outputs(
        self, worktree: Worktree, run_id: str, definition: str | None
    ) -> tuple[StepOutput, ...]:
        """Return the output a run kept of its steps, without running anything.

        This is for output that the log of the operation lacks. `definition` is that of the
        `EngineJob`. An agent may have changed the rest, so leave out what cannot be read.
        """
        ...
