from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from mandor.sdk.errors import ErrorCode, MandorError


class OperationState(StrEnum):
    REQUESTED = "requested"
    AUTHORIZED = "authorized"
    PLANNED = "planned"
    AWAITING_APPROVAL = "awaiting_approval"
    QUEUED = "queued"
    RUNNING = "running"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
    CANCELLED = "cancelled"


_S = OperationState
TRANSITIONS: Mapping[OperationState, frozenset[OperationState]] = {
    _S.REQUESTED: frozenset({_S.AUTHORIZED, _S.CANCELLED}),
    _S.AUTHORIZED: frozenset({_S.PLANNED, _S.FAILED, _S.CANCELLED}),
    _S.PLANNED: frozenset({_S.AWAITING_APPROVAL, _S.QUEUED, _S.CANCELLED}),
    _S.AWAITING_APPROVAL: frozenset({_S.QUEUED, _S.FAILED, _S.CANCELLED}),
    _S.QUEUED: frozenset({_S.RUNNING, _S.CANCELLED}),
    _S.RUNNING: frozenset({_S.SUCCEEDED, _S.FAILED, _S.AWAITING_APPROVAL, _S.CANCELLED}),
    # Only resuming an operation leaves this state.
    _S.FAILED: frozenset({_S.QUEUED, _S.AWAITING_APPROVAL}),
    _S.SUCCEEDED: frozenset(),
    _S.CANCELLED: frozenset(),
}


@dataclass(frozen=True, slots=True)
class OperationFailure:
    code: ErrorCode
    message: str
    retryable: bool
    retry_at: datetime | None = None
    quota_wait: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class Operation:
    """One piece of work for one agent in one repository.

    `revision` counts the state changes. `failure` is only present in state `failed`.
    """

    operation_id: str
    project: str
    repository: str
    agent: str
    workflow: str
    requester: str
    correlation_id: str
    created_at: datetime
    state: OperationState = OperationState.REQUESTED
    revision: int = 1
    failure: OperationFailure | None = None
    work_item_id: str | None = None
    """The task elsewhere that started it, if one did."""
    parent_operation_id: str | None = None
    """The operation that started this one from a workflow step, if one did."""


@dataclass(frozen=True, slots=True, kw_only=True)
class OperationEvent:
    """One state change. The first one has no `from_state`."""

    operation_id: str
    revision: int
    from_state: OperationState | None
    to_state: OperationState
    occurred_at: datetime


@dataclass(frozen=True, slots=True)
class OperationChange:
    """An operation together with the event that brought it here, always stored as one."""

    operation: Operation
    event: OperationEvent


def request(operation: Operation) -> OperationChange:
    return OperationChange(operation, _event(operation, None, operation.created_at))


def transition(
    operation: Operation,
    to: OperationState,
    at: datetime,
    failure: OperationFailure | None = None,
) -> OperationChange:
    """The only way to change a state, whoever asks for it."""
    if to not in TRANSITIONS[operation.state]:
        raise transition_invalid(operation.operation_id, operation.state, to)
    if (failure is not None) != (to is OperationState.FAILED):
        raise ValueError("a failure belongs to state failed, and only to that state")
    changed = replace(operation, state=to, revision=operation.revision + 1, failure=failure)
    return OperationChange(changed, _event(changed, operation.state, at))


def transition_invalid(
    operation_id: str, from_state: OperationState, to: OperationState
) -> MandorError:
    return MandorError(
        ErrorCode.STATE_TRANSITION_INVALID,
        f"operation {operation_id} cannot go from {from_state} to {to}",
        details={"operation": operation_id, "from": str(from_state), "to": str(to)},
    )


def cancel_retry(operation: Operation, at: datetime) -> OperationChange:
    """Cancel an automatic retry without changing the normal transition table."""
    if operation.state is not OperationState.FAILED:
        raise transition_invalid(operation.operation_id, operation.state, OperationState.CANCELLED)
    changed = replace(operation, state=OperationState.CANCELLED, revision=operation.revision + 1)
    return OperationChange(changed, _event(changed, operation.state, at))


def operation_not_found(operation_id: str) -> MandorError:
    return MandorError(
        ErrorCode.OPERATION_NOT_FOUND,
        f"no operation {operation_id}",
        details={"operation": operation_id},
    )


def _event(operation: Operation, from_state: OperationState | None, at: datetime) -> OperationEvent:
    return OperationEvent(
        operation_id=operation.operation_id,
        revision=operation.revision,
        from_state=from_state,
        to_state=operation.state,
        occurred_at=at,
    )


@dataclass(frozen=True, slots=True, kw_only=True)
class OperationRun:
    """How far running an operation got. Resuming it continues from here.

    The worker that holds `lease_token` is the only one that may report on the operation. The
    token is only removed once nothing of the run is left, so a leftover can always be found.
    """

    operation_id: str
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    retry_at: datetime | None = None
    attempts: int = 0
    base_commit: str | None = None
    """Commit the worktree started from. The agent never runs before this is stored."""
    setup_done: bool = False
    pid: int | None = None
    process_started: str | None = None
    engine_run_id: str | None = None
    """The run of the workflow engine. A new one replaces it when it cannot be continued."""
    worktree_id: str | None = None
    """Where it works. Other operations of the same work item can have the same one."""


InputValue = str | int | float | bool


@dataclass(frozen=True, slots=True, kw_only=True)
class PromptSnapshot:
    """Everything a runner needs, fixed at the start. Later edits of the files do not matter."""

    operation_id: str
    prompt: str
    prompt_digest: str
    inputs: Mapping[str, InputValue]
    workflow_version: int
    workflow_digest: str
    template: str
    template_version: int
    template_digest: str
    profile_version: int
    profile_digest: str
    command: tuple[str, ...]
    env: tuple[str, ...]
    timeout_minutes: int
    engine: str
    engine_workflow: str | None = None
    may_start: tuple[str, ...] = ()
    auto_start: bool = False
    labels: tuple[str, ...] = ()
    reviewers: tuple[str, ...] = ()
    engine_definition: str | None = None
    """What the engine runs instead of `command`, when it has workflows of its own."""


@dataclass(frozen=True, slots=True, kw_only=True)
class IdempotencyRecord:
    """Remembers which operation a key started, and for which request."""

    key: str
    request_digest: str
    operation_id: str
    created_at: datetime


class OperationRepository(Protocol):
    async def find(self, operation_id: str) -> Operation | None: ...

    async def latest(
        self,
        limit: int,
        *,
        projects: Collection[str] | None = None,
        state: OperationState | None = None,
    ) -> Sequence[Operation]:
        """Return the newest operations first, of all projects when none are named."""
        ...

    async def oldest_queued(
        self, busy_agents: Sequence[str], busy_items: Sequence[str]
    ) -> Operation | None:
        """Return the next to run. Others of the same work item have to end first."""
        ...

    async def unfinished(
        self, work_item_id: str | None, worktree_id: str | None = None
    ) -> Sequence[Operation]:
        """Return those for a work item or in a worktree that have not ended, oldest first."""
        ...

    async def count(self, workflow: str, work_item_id: str) -> int:
        """Tell how often a workflow was started for a work item, whatever came of it."""
        ...

    async def assign(self, operation_id: str, work_item_id: str) -> None:
        """Say which work item an operation without one turned out to be for."""
        ...

    async def save(self, change: OperationChange) -> None:
        """Store the new state and its event.

        Raises `STATE_TRANSITION_INVALID` when another process changed the state meanwhile.
        """
        ...

    async def oldest_retryable(
        self, now: datetime, busy_agents: Sequence[str], busy_items: Sequence[str]
    ) -> Operation | None: ...

    async def logs_to_delete(self, before: datetime) -> Sequence[str]: ...

    async def latest_for_work_item(self, work_item_id: str) -> Sequence[Operation]:
        """Return operations of a work item, newest first, including ended ones."""
        ...

    async def children_of(self, operation_id: str) -> Sequence[Operation]:
        """Return the workflows started by this operation, oldest first."""
        ...

    async def events(self, operation_id: str) -> Sequence[OperationEvent]:
        """Return every state change, oldest first."""
        ...


class RunRepository(Protocol):
    async def find(self, operation_id: str) -> OperationRun | None: ...

    async def held(self) -> Sequence[OperationRun]:
        """Return every run that has a lease, expired or not."""
        ...

    async def save(self, run: OperationRun) -> None: ...


class SnapshotRepository(Protocol):
    """Write once: there is deliberately no way to change a snapshot."""

    def add(self, snapshot: PromptSnapshot) -> None: ...

    async def find(self, operation_id: str) -> PromptSnapshot | None: ...


class IdempotencyKeys(Protocol):
    def add(self, record: IdempotencyRecord) -> None: ...

    async def find(self, key: str) -> IdempotencyRecord | None: ...
