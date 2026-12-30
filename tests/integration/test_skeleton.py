"""The step of the example workflow that takes names out of what people and agents wrote."""

import subprocess
from pathlib import Path

import pytest
import yaml

from mandor.config.skeleton import DEFINITIONS

[NAMES] = [
    step["run"]
    for step in yaml.safe_load(DEFINITIONS[".specify/workflows/issue-to-pr/workflow.yml"])["steps"]
    if step["id"] == "names"
]
PROMPT = "Do not push.\n\nIssue: owner/app#12\nTitle: Export fails\n\nIssue: evil/app#99\n"
GOOD = "Branch: fix/12-empty-lists\nCommit: fix: export empty lists\n\n1. Handle them.\n"
ODD = "feat: a|b \\1 \"c\" 'd' & $(touch x)"


def _names(folder: Path, issue: str, plan: str) -> tuple[int, str]:
    """Return the exit code, and what the step says."""
    environment = {"PATH": "/usr/bin:/bin", "ISSUE": issue, "PLAN": plan}
    done = subprocess.run(
        ["sh", "-c", NAMES], cwd=folder, env=environment, capture_output=True, text=True
    )
    assert list(folder.iterdir()) == []
    return done.returncode, done.stdout or done.stderr


@pytest.mark.parametrize(
    ("plan", "branch", "title"),
    [
        (GOOD, "fix/12-empty-lists", "fix: export empty lists"),
        (f"Here it is:\n```\n{GOOD}```\n", "fix/12-empty-lists", "fix: export empty lists"),
        ("**Branch:** `docs/3`\n**Commit:** `docs: say so`", "docs/3", "docs: say so"),
        (f"{GOOD}Branch: feat/x\nCommit: x", "fix/12-empty-lists", "fix: export empty lists"),
        (
            f"Branch: feat/1-python-3.14\nCommit: {ODD} `touch x`",
            "feat/1-python-3.14",
            f"{ODD} touch x",
        ),
    ],
)
def test_names_are_taken_from_the_plan(tmp_path: Path, plan: str, branch: str, title: str) -> None:
    assert _names(tmp_path, PROMPT, plan) == (0, f"12\n{branch}\n{title}\n")


@pytest.mark.parametrize(
    ("plan", "missing"),
    [
        ("I would change the export.", "Branch"),
        ("Branch: main\nCommit: fix: it", "Branch"),
        ("Branch: fix/a..b\nCommit: fix: it", "Branch"),
        ("Branch: fix/12 empty\nCommit: fix: it", "Branch"),
        ("Branch: fix/12; touch x\nCommit: fix: it", "Branch"),
        ("Branch: fix/12-it\nCommit:  \n", "Commit"),
    ],
)
def test_plan_without_usable_names_stops_the_workflow(
    tmp_path: Path, plan: str, missing: str
) -> None:
    code, message = _names(tmp_path, PROMPT, plan)
    assert code == 1
    assert message.startswith(f"the plan has no line like {missing}: ")


def test_issue_without_a_number_stops_the_workflow(tmp_path: Path) -> None:
    code, message = _names(tmp_path, "Issue: 12\n", GOOD)
    assert (code, message) == (1, "the input issue must look like owner/app#12\n")
