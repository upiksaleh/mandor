"""Labels and reviews on GitHub start work here, although GitHub cannot reach this computer."""

import json
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from itertools import pairwise
from pathlib import Path
from typing import Any

import pytest
from fake_github import TOKEN, Access

CONFIG = """\
version: 1
plugins:
  settings:
    github: {credential_ref: 'env://MANDOR_GITHUB_TOKEN', events: poll}
projects:
  example:
    repositories:
      app: {provider: github, external_ref: owner/app, role: public, default_branch: main,
        working_directory: clone}
    agents:
      fake: {role: developer}
"""
RULE = """\
version: 1
prompt: implement
role: developer
approval: none
trigger:
"""
LABEL = """\
  event: github.issues.labeled
  label: ready-dev
  input: {task: "{{ work_item.title }}"}
"""
REVIEW = """\
  event: github.pull_request.changes_requested
  input: {task: "{{ review.author }} {{ review.body }} {{ review.comments }}"}
"""
AGENT = "import pathlib, sys; pathlib.Path('result').write_text(sys.stdin.read())"


def _git(folder: Path, *arguments: str) -> str:
    options = ("user.name=t", "user.email=t@example.com", "commit.gpgsign=false")
    command = ["git", *(part for option in options for part in ("-c", option)), *arguments]
    done = subprocess.run(command, cwd=folder, check=True, capture_output=True, text=True)
    return done.stdout.strip()


class Installation:
    def __init__(self, folder: Path, github: Any) -> None:
        self.folder = folder
        self.github = github
        self._processes: list[subprocess.Popen[str]] = []

    def run(self, *arguments: str) -> str:
        command = self.github.command(*arguments)
        done = subprocess.run(command, cwd=self.folder, capture_output=True, text=True)
        assert (done.returncode, done.stderr) == (0, "")
        return done.stdout

    def start(self, *arguments: str) -> subprocess.Popen[str]:
        command = self.github.command(*arguments)
        process = subprocess.Popen(command, cwd=self.folder, stderr=subprocess.PIPE, text=True)
        self._processes.append(process)
        return process

    def stop(self) -> None:
        for process in self._processes:
            process.terminate()
        for process in self._processes:
            process.communicate(timeout=30)
            assert process.returncode == 0
        self._processes.clear()

    def wait_for[T](self, look: Callable[[], T | None]) -> T:
        deadline = time.monotonic() + 30
        while not (found := look()):
            assert time.monotonic() < deadline, self.run("event", "list")
            time.sleep(0.1)
        return found

    def asked(self) -> int:
        """Return how often somebody asked for the labels."""
        return len([r for r in self.github.requests if r.path.endswith("/issues/events")])

    def work_for(self, item: str) -> tuple[Path, str]:
        """Return the worktree and the status of the only operation for an item."""

        def look() -> tuple[Path, str] | None:
            lines = self.run("event", "list").splitlines()
            for head, result in pairwise(lines):
                if f"  {item}  " in head and "op_" in result:
                    operation = result.split()[-1]
                    status = self.run("operation", "status", operation)
                    if "  state: succeeded\n" in status:
                        return Path(status.split("  worktree: ")[1].splitlines()[0]), status
            return None

        return self.wait_for(look)


@pytest.fixture
def installation(
    tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Installation]:
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", TOKEN)
    with socket.create_server(("127.0.0.1", 0)) as listener:
        monkeypatch.setenv("MANDOR_SERVER__PORT", str(listener.getsockname()[1]))
    origin = tmp_path / "origin"
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", str(origin))
    _git(origin, "commit", "--quiet", "--allow-empty", "--message", "first")
    _git(tmp_path, "clone", "--quiet", str(origin), "clone")
    installation = Installation(tmp_path, github)
    installation.run("init")
    config = tmp_path / "mandor.yaml"
    config.write_text(CONFIG)
    rules = tmp_path / ".mandor" / "workflow-rules"
    (rules / "implement.yaml").write_text(RULE + LABEL)
    (rules / "revise.yaml").write_text(RULE + REVIEW)
    profile = f"version: 1\ncommand: {json.dumps([sys.executable, '-c', AGENT])}\n"
    (tmp_path / ".mandor" / "agent-profiles" / "fake.yaml").write_text(
        f"{profile}timeout_minutes: 1\n"
    )
    installation.run("db", "migrate")
    installation.run("agent", "register", "fake", "--client", "fake")
    yield installation
    installation.stop()


def test_nothing_is_missed_while_the_server_is_down(
    installation: Installation, github: Any
) -> None:
    # There is no secret of a webhook, although a workflow waits for a label.
    old = github.add_issue("owner/app", Access("ada"), title="From before mandor")["number"]
    new = github.add_issue("owner/app", Access("ada"), title="Export fails")["number"]
    github.label("owner/app", old, "ready-dev")
    installation.start("server", "run")
    installation.wait_for(lambda: installation.asked() > 1)
    installation.stop()

    github.label("owner/app", new, "ready-dev")
    assert installation.run("event", "list") == "no events\n"
    installation.start("server", "run")
    installation.start("worker", "run")
    folder, status = installation.work_for("owner/app#2")
    assert (folder / "result").read_text().endswith("Export fails\n")
    assert " by github:maintainer\n" in status
    # The loop goes on, and finds nothing twice.
    before = installation.asked()
    installation.wait_for(lambda: installation.asked() > before + 2)
    assert installation.run("event", "list").count("evt_") == 1
    assert "ok    events of owner/app: last asked at " in installation.run("doctor")


def test_review_continues_the_work_of_the_pull_request(
    installation: Installation, github: Any
) -> None:
    origin = installation.folder / "origin"
    _git(origin, "switch", "--quiet", "--create", "feat/1-export")
    (origin / "export.py").write_text("print()\n")
    _git(origin, "add", ".")
    _git(origin, "commit", "--quiet", "--message", "half of it")
    github.add_pull("owner/app", "feat/1-export", by="ada")
    installation.start("server", "run")
    installation.start("worker", "run")
    installation.wait_for(lambda: installation.asked() > 1)

    github.add_review("owner/app", 1, "Nobody asked", by="stranger", association="NONE")
    github.add_review(
        "owner/app", 1, "And the rest?", {"path": "export.py", "line": 1, "body": "?"}
    )
    folder, status = installation.work_for("owner/app#1")
    task = "github:maintainer And the rest? export.py:1: ?\n"
    assert (folder / "result").read_text().endswith(task)
    assert (folder / "export.py").exists()
    assert _git(folder, "rev-parse", "HEAD") == _git(origin, "rev-parse", "feat/1-export")
    assert "  work item: owner/app#1 Add it\n" in status
    refused = "  PROJECT_ACCESS_DENIED: github:stranger has no say in owner/app"
    assert refused in installation.run("event", "list")
    assert len(installation.run("operation", "list").splitlines()) == 1
