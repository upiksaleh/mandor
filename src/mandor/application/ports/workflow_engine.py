from asyncio import Event
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Protocol

from mandor.application.ports.runner import ProcessIdentity
from mandor.domain.approvals.model import Gate
from mandor.domain.operations.snapshot import PromptSnapshot
from mandor.domain.repositories.model import RepositorySpec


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
