from datetime import UTC, datetime, timedelta
from itertools import product

import pytest

from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.operations.model import (
    Operation,
    OperationFailure,
    OperationState,
    request,
    transition,
)

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
LATER = NOW + timedelta(seconds=1)
FAILURE = OperationFailure(ErrorCode.RUNNER_UNAVAILABLE, "the worker stopped", retryable=True)

# Written out again on purpose: this is the contract, not a copy of the code.
ALLOWED = {
    ("requested", "authorized"),
    ("requested", "cancelled"),
    ("authorized", "planned"),
    ("authorized", "failed"),
    ("authorized", "cancelled"),
    ("planned", "awaiting_approval"),
    ("planned", "queued"),
    ("planned", "cancelled"),
    ("awaiting_approval", "queued"),
    ("awaiting_approval", "failed"),
    ("awaiting_approval", "cancelled"),
    ("queued", "running"),
    ("queued", "cancelled"),
    ("running", "succeeded"),
    ("running", "failed"),
    ("running", "awaiting_approval"),
    ("running", "cancelled"),
    ("failed", "queued"),
    ("failed", "awaiting_approval"),
}


def _operation(state: OperationState = OperationState.REQUESTED) -> Operation:
    return Operation(
        operation_id="op_1",
        project="example",
        repository="app",
        agent="claude",
        workflow="implement",
        requester="tester",
        correlation_id="cor_1",
        created_at=NOW,
        state=state,
        failure=FAILURE if state is OperationState.FAILED else None,
    )


@pytest.mark.parametrize(("start", "end"), list(product(OperationState, repeat=2)))
def test_only_listed_transitions_are_possible(start: OperationState, end: OperationState) -> None:
    operation = _operation(start)
    failure = FAILURE if end is OperationState.FAILED else None
    if (start.value, end.value) in ALLOWED:
        change = transition(operation, end, LATER, failure)
        assert (change.operation.state, change.operation.failure) == (end, failure)
        assert (change.event.from_state, change.event.to_state) == (start, end)
        assert (change.operation.revision, change.event.revision) == (2, 2)
        assert change.event.occurred_at == LATER
    else:
        with pytest.raises(MandorError) as caught:
            transition(operation, end, LATER, failure)
        assert caught.value.code is ErrorCode.STATE_TRANSITION_INVALID
    assert operation == _operation(start)


def test_first_event_has_no_previous_state() -> None:
    event = request(_operation()).event
    assert (event.from_state, event.to_state, event.revision) == (None, "requested", 1)


def test_failure_and_state_failed_come_together() -> None:
    running = _operation(OperationState.RUNNING)
    with pytest.raises(ValueError, match="failure"):
        transition(running, OperationState.FAILED, LATER)
    with pytest.raises(ValueError, match="failure"):
        transition(running, OperationState.SUCCEEDED, LATER, FAILURE)
