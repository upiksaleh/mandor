from dataclasses import replace

import pytest

from mandor.core.merging.model import Condition, Queue, decide
from mandor.sdk import PullFacts

QUEUE = Queue(
    project="example",
    repository="app",
    ref="owner/app",
    base="main",
    operators=("github:ada",),
    enter_when=(Condition(approved_by=1), Condition(label="ready")),
    method="squash",
    checks="all",
)
PR = PullFacts(
    number=1,
    head="one",
    base="base",
    target="main",
    branch="topic",
    title="change",
    url="url",
    author="bob",
    bot="app[bot]",
    checks=(("tests", "success"),),
    reviews=(("Ada", "APPROVED", "one", 1),),
)


def test_approvals_are_per_commit_and_count_each_operator_once():
    assert decide(QUEUE, PR).allowed
    new = replace(PR, head="two")
    assert not decide(QUEUE, new).allowed
    assert decide(QUEUE, new, inherited=("one",)).allowed
    assert not decide(
        QUEUE,
        replace(
            PR, reviews=(("outsider", "APPROVED", "one", 1),), labels=(("ready", "outsider", 1),)
        ),
    ).allowed
    assert decide(QUEUE, replace(new, labels=(("ready", "app[bot]", 1),))).allowed
    assert not decide(
        replace(QUEUE, enter_when=(Condition(approved_by=2),)), replace(PR, reviews=PR.reviews * 2)
    ).allowed


def test_every_path_and_both_sides_of_a_move_must_match():
    queue = replace(QUEUE, enter_when=(Condition(approved_by=("reviewer",), paths=("docs/**",)),))
    pr = replace(
        PR, bots=(("reviewer", "reader[bot]"),), reviews=(("reader[bot]", "APPROVED", "one", 2),)
    )
    assert decide(queue, replace(pr, files=("docs/README", "docs/sub/intro"))).allowed
    for files in ((), ("docs/README", "app.py"), ("docs/intro", "intro"), ("other/docs/x",)):
        assert not decide(queue, replace(pr, files=files)).allowed
    assert not decide(queue, replace(PR, files=("docs/README",))).allowed


@pytest.mark.parametrize(
    "pull",
    [
        replace(PR, draft=True),
        replace(PR, fork=True),
        replace(PR, target="other"),
        replace(PR, reviews=(*PR.reviews, ("bob", "CHANGES_REQUESTED", "old", 2))),
        replace(PR, checks=(("lint", "failure"),)),
    ],
)
def test_even_manual_requests_cannot_bypass_safety(pull):
    assert not decide(QUEUE, pull, manual=True).allowed


def test_an_empty_or_incomplete_check_list_is_not_green():
    no_ci = replace(PR, checks=())
    assert decide(QUEUE, no_ci).pending
    assert decide(replace(QUEUE, checks=("missing",)), PR).pending
    assert not decide(replace(QUEUE, checks=()), no_ci).pending


def test_bot_risk_label_cannot_let_code_through_a_docs_rule():
    queue = replace(QUEUE, enter_when=(Condition(label="risk:low", paths=("docs/**",)),))
    pr = replace(PR, labels=(("risk:low", "app[bot]", 1),), reviews=())
    assert decide(queue, replace(pr, files=("docs/usage.md",))).allowed
    assert not decide(queue, replace(pr, files=("docs/usage.md", "src/main.py"))).allowed
