"""What agents are told, and how much of it."""

from dataclasses import replace
from datetime import UTC, datetime

from mandor.core.actions.model import ActionKind, ExternalAction
from mandor.core.operations.model import Operation, OperationFailure, OperationState
from mandor.core.operations.queries import OperationStatus
from mandor.sdk.errors import ErrorCode
from mandor.sdk.runner import Changes, RunReport
from mandor.sdk.workflow_engine import StepOutput
from mandor.server.answers import LONGEST_TEXT, MOST_FILES, ResultAnswer

OPERATION = Operation(
    operation_id="op_1",
    project="example",
    repository="app",
    agent="claude",
    workflow="implement",
    requester="ada",
    correlation_id="cor_1",
    created_at=datetime(2026, 1, 1, tzinfo=UTC),
    state=OperationState.SUCCEEDED,
)


def _report(changes: Changes | None, *output: str) -> RunReport:
    return RunReport(
        worktree="/w/op_1", branch="mandor/op_1", log="/l/op_1", changes=changes, output=output
    )


def test_result_of_finished_work_is_complete() -> None:
    changes = Changes(commits=1, uncommitted=("?? hello.txt",))
    review = StepOutput(step="review", text="two bugs", is_cut=False)
    pull_request = ExternalAction(
        key="act_1",
        operation_id="op_1",
        kind=ActionKind.PULL_REQUEST,
        repository_id="repo_1",
        started_at=OPERATION.created_at,
        url="https://github.com/owner/app/pull/7",
    )
    found = OperationStatus(
        OPERATION,
        _report(changes, "one", "two"),
        step_outputs=(review,),
        pull_request=pull_request,
    )
    assert ResultAnswer.of(found).model_dump(mode="json") == {
        "operation_id": "op_1",
        "state": "succeeded",
        "failure": None,
        "worktree": "/w/op_1",
        "branch": "mandor/op_1",
        "commits": 1,
        "uncommitted": ["?? hello.txt"],
        "uncommitted_total": 1,
        "output": "one\ntwo",
        "steps": [{"step": "review", "text": "two bugs", "is_cut": False}],
        "pull_request": "https://github.com/owner/app/pull/7",
    }


def test_result_without_a_worktree_says_only_why() -> None:
    failure = OperationFailure(ErrorCode.RUNNER_UNAVAILABLE, "no runner", retryable=True)
    failed = replace(OPERATION, state=OperationState.FAILED, failure=failure)
    answer = ResultAnswer.of(OperationStatus(failed, None)).model_dump(mode="json")
    assert answer["failure"] == {
        "code": "RUNNER_UNAVAILABLE",
        "message": "no runner",
        "retryable": True,
    }
    assert {name for name, value in answer.items() if value is None} == {
        "worktree",
        "branch",
        "commits",
        "uncommitted_total",
        "output",
        "pull_request",
    }


def test_worktree_git_cannot_read_has_an_unknown_number_of_changes() -> None:
    answer = ResultAnswer.of(OperationStatus(OPERATION, _report(None, "text")))
    assert (answer.commits, answer.uncommitted, answer.uncommitted_total) == (None, (), None)
    assert (answer.worktree, answer.output) == ("/w/op_1", "text")


def test_long_texts_are_cut_at_their_less_important_end() -> None:
    long = "a" * 1_000_000
    changes = Changes(commits=0, uncommitted=tuple(f"?? {n}" for n in range(300)))
    steps = (
        StepOutput(step="long", text=f"first{long}", is_cut=False),
        StepOutput(step="cut before", text="short", is_cut=True),
    )
    answer = ResultAnswer.of(
        OperationStatus(OPERATION, _report(changes, f"{long}last"), step_outputs=steps)
    )
    assert answer.output is not None
    assert (len(answer.output), answer.output[-4:]) == (LONGEST_TEXT, "last")
    assert (len(answer.uncommitted), answer.uncommitted_total) == (MOST_FILES, 300)
    assert (len(answer.steps[0].text), answer.steps[0].text[:5]) == (LONGEST_TEXT, "first")
    assert [step.is_cut for step in answer.steps] == [True, True]
