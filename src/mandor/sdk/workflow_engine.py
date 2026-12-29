from asyncio import Event
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from mandor.core.operations.model import PromptSnapshot
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.runner import ProcessIdentity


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
class EngineJob:
    """The work of one operation, in a worktree that is ready for it."""

    operation_id: str
    snapshot: PromptSnapshot
    repository: RepositorySpec
    base_commit: str
    run_id: str | None
    """The run an earlier attempt recorded, if it got that far."""
    approved_step: str | None
    """The gate of that run which was approved last."""


class WorkflowEngine(Protocol):
    """Does the work of an operation. Failures and `halt` are those of `Runner`."""

    async def run(
        self,
        job: EngineJob,
        on_run: Callable[[str], Awaitable[None]],
        on_start: Callable[[ProcessIdentity], Awaitable[None]],
        halt: Event,
    ) -> Gate | None:
        """Work until the end, or return the gate that needs a decision first.

        `on_run` stores the ID of a run before it starts, so a later call can continue it.
        """
        ...

    async def current_step(self, operation_id: str, run_id: str) -> str | None:
        """Name the step a run is at, without running anything. The name may come from an agent."""
        ...
