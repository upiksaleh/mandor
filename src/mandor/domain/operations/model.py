from collections.abc import Mapping
from dataclasses import dataclass, replace
from datetime import datetime
from enum import StrEnum

from mandor.domain.common.errors import ErrorCode, MandorError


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
