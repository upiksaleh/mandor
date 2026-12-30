"""A task that several agents work on, from its start to a branch in the repository."""

import os
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

MANDOR = Path(sys.executable).parent / "mandor"

PROJECT = """
projects:
  example:
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: clone
    agents:
      claude:
        role: developer
"""

# Writes a bug, and corrects it when a review mentions it.
CLAUDE = """\
#!{python}
import pathlib, sys
prompt, result = sys.argv[2], pathlib.Path("result")
result.write_text("fixed" if "result:1 is wrong" in prompt else "wrong")
"""
CODEX = """\
#!{python}
import pathlib
print("result:1 is", pathlib.Path("result").read_text())
"""

GATED = """\
schema_version: "1.0"
workflow: {id: planned, name: Planned, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
  verdict: {type: string}
steps:
  - {id: plan, type: prompt, integration: claude, timeout: 60, prompt: "Plan first"}
  - {id: check, type: gate, message: "Follow this plan?", verdict_input: verdict}
  - {id: code, type: prompt, integration: claude, timeout: 60, prompt: "result:1 is wrong"}
"""


def _mandor(folder: Path, *arguments: str) -> str:
    done = subprocess.run([MANDOR, *arguments], cwd=folder, capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


def _git(folder: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=folder, check=True, capture_output=True, text=True
    ).stdout


def _start(folder: Path, workflow: str) -> str:
    run = ("workflow", "run", workflow, "--project", "example", "--input", "task=write the result")
    return _mandor(folder, *run).strip()


def _status_when(folder: Path, operation: str, state: str) -> str:
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline:
        status = _mandor(folder, "operation", "status", operation)
        if f"  state: {state}\n" in status:
            return status
        assert "  state: failed\n" not in status, status
        time.sleep(0.2)
    raise AssertionError(f"the operation did not become {state}")


def _states(folder: Path, operation: str) -> list[str]:
    audit = _mandor(folder, "audit", "show", operation).splitlines()
    return [line.split(" -> ")[1] for line in audit if "  state " in line]


@pytest.fixture
def folder(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Path]:
    if shutil.which("specify") is None:
        pytest.fail("these tests need Spec Kit: uv tool install specify-cli==1.4.5")
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", "origin")
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", "clone")
    clone = tmp_path / "clone"
    _git(clone, "config", "user.name", "tester")
    _git(clone, "config", "user.email", "tester@example.com")
    _git(clone, "config", "commit.gpgsign", "false")
    _git(clone, "commit", "--quiet", "--allow-empty", "--message", "first")
    _git(clone, "remote", "add", "origin", str(tmp_path / "origin"))
    _git(clone, "push", "--quiet", "origin", "main")

    tools = tmp_path / "tools"
    tools.mkdir()
    for name, script in (("claude", CLAUDE), ("codex", CODEX)):
        (tools / name).write_text(script.format(python=sys.executable))
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")

    _mandor(tmp_path, "init")
    with (tmp_path / "mandor.yaml").open("a") as config:
        config.write(PROJECT)
    _mandor(tmp_path, "db", "migrate")
    _mandor(tmp_path, "agent", "register", "claude", "--client", "claude-code")
    worker = subprocess.Popen([MANDOR, "worker", "run"], cwd=tmp_path, stderr=subprocess.DEVNULL)
    try:
        yield tmp_path
    finally:
        worker.terminate()
        assert worker.wait(timeout=30) == 0


def test_reviewed_and_corrected_work_becomes_a_branch(folder: Path) -> None:
    operation = _start(folder, "feature")
    status = _status_when(folder, operation, "succeeded")
    assert "  uncommitted files: 1\n    ?? result\n" in status
    assert f"mandor operation publish {operation}" in status
    assert "output of step review:\n  result:1 is wrong\n" in status
    _mandor(folder, "operation", "publish", operation, "--message", "feat: add the result")
    branch = f"mandor/{operation}"
    assert _git(folder / "origin", "show", f"{branch}:result") == "fixed"
    assert _git(folder / "origin", "diff", "--name-only", "main", branch) == "result\n"
    assert _states(folder, operation)[-3:] == ["queued", "running", "succeeded"]
    assert "publish_operation succeeded" in _mandor(folder, "audit", "show", operation)


def test_plan_waits_for_approval_before_the_coding(folder: Path) -> None:
    file = folder / ".specify" / "workflows" / "planned" / "workflow.yml"
    file.parent.mkdir()
    file.write_text(GATED)
    rules = folder / ".mandor" / "workflow-rules"
    feature = (rules / "feature.yaml").read_text()
    (rules / "planned.yaml").write_text(feature.replace("workflow: feature", "workflow: planned"))
    operation = _start(folder, "planned")
    _status_when(folder, operation, "awaiting_approval")
    result = folder / "var" / "worktrees" / operation / "result"
    assert result.read_text() == "wrong"
    approval = _mandor(folder, "approval", "list").split()[0]
    assert "Follow this plan?" in _mandor(folder, "approval", "approve", approval, "--yes")
    _status_when(folder, operation, "succeeded")
    assert result.read_text() == "fixed"
    assert _states(folder, operation)[-5:] == [
        "running",
        "awaiting_approval",
        "queued",
        "running",
        "succeeded",
    ]
    assert "decide_approval approved" in _mandor(folder, "audit", "show", operation)
