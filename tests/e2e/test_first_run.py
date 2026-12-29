"""The way from an empty folder to checked work, through the installed command only."""

import json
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
        setup: [cp, greeting, prepared]
    agents:
      fake:
        role: developer
"""

# Fails the first time, and finds what it left behind the second time.
AGENT = """
import pathlib, sys
task = sys.stdin.read()
notes = pathlib.Path("notes")
if "unreliable" in task and not notes.exists():
    notes.write_text("half done")
    sys.exit("lost the connection")
pathlib.Path("result").write_text(pathlib.Path("prepared").read_text() + task)
"""


def _mandor(folder: Path, *arguments: str) -> str:
    done = subprocess.run([MANDOR, *arguments], cwd=folder, capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


def _git(folder: Path, *arguments: str) -> None:
    options = ("user.name=tester", "user.email=tester@example.com", "commit.gpgsign=false")
    command = ["git", *(part for option in options for part in ("-c", option)), *arguments]
    subprocess.run(command, cwd=folder, check=True, capture_output=True)


def _start(folder: Path, task: str) -> str:
    (folder / "task.md").write_text(task)
    run = ("workflow", "run", "implement", "--project", "example", "--input-file", "task=task.md")
    return _mandor(folder, *run).strip()


def _finished_status(folder: Path, operation: str) -> str:
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        status = _mandor(folder, "operation", "status", operation)
        if "state: queued" not in status and "state: running" not in status:
            return status
        time.sleep(0.1)
    raise AssertionError("the operation did not end")


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    origin = tmp_path / "origin"
    origin.mkdir()
    _git(origin, "init", "--quiet", "--initial-branch=main")
    (origin / "greeting").write_text("hello\n")
    _git(origin, "add", "greeting")
    _git(origin, "commit", "--quiet", "--message", "first")
    _git(tmp_path, "clone", "--quiet", str(origin), "clone")

    _mandor(tmp_path, "init")
    with (tmp_path / "mandor.yaml").open("a") as config:
        config.write(PROJECT)
    (tmp_path / "agent.py").write_text(AGENT)
    command = json.dumps([sys.executable, str(tmp_path / "agent.py")])
    profile = f"version: 1\ncommand: {command}\ntimeout_minutes: 1\n"
    (tmp_path / ".mandor" / "agent-profiles" / "fake.yaml").write_text(profile)
    _mandor(tmp_path, "db", "migrate")
    _mandor(tmp_path, "agent", "register", "fake", "--client", "fake")
    worker = subprocess.Popen([MANDOR, "worker", "run"], cwd=tmp_path, stderr=subprocess.DEVNULL)
    try:
        yield tmp_path
    finally:
        worker.terminate()
        assert worker.wait(timeout=30) == 0


def test_task_becomes_work_in_a_worktree(folder: Path) -> None:
    operation = _start(folder, "write the result")
    status = _finished_status(folder, operation)
    assert "  state: succeeded\n" in status
    result = (folder / "var" / "worktrees" / operation / "result").read_text()
    assert result.startswith("hello\n")
    assert "write the result" in result
    assert "?? result\n" in status
    assert not (folder / "clone" / "result").exists()
    audit = _mandor(folder, "audit", "show", operation).splitlines()
    assert [line.split("  state ")[1] for line in audit if "  state " in line] == [
        "- -> requested",
        "requested -> authorized",
        "authorized -> planned",
        "planned -> queued",
        "queued -> running",
        "running -> succeeded",
    ]
    assert "worker: running" in _mandor(folder, "doctor")


def test_failed_operation_continues_where_it_stopped(folder: Path) -> None:
    operation = _start(folder, "an unreliable task")
    status = _finished_status(folder, operation)
    assert "  state: failed\n" in status
    assert "ended with exit code 1" in status
    assert status.endswith("  lost the connection\n")
    assert f"mandor operation resume {operation}" in status
    _mandor(folder, "operation", "resume", operation)
    assert "  state: succeeded\n" in _finished_status(folder, operation)
    worktree = folder / "var" / "worktrees" / operation
    assert (worktree / "notes").read_text() == "half done"
    assert (worktree / "result").exists()
