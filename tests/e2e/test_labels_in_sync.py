"""From a label in `mandor.yaml` to GitHub and on to an agent, with the processes a user runs."""

import json
import os
import pty
import re
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest

MANDOR = Path(sys.executable).parent / "mandor"
TITLE = "example/app github label ready-dev"

CONFIG = """\
version: 1
plugins:
  settings:
    github:
      client_id: Iv23liExample
      credential_ref: file://github-app.pem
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
      fake:
        role: developer
resources:
  desired:
    - provider: github
      kind: label
      project: example
      name: ready-dev
      spec:
        color: "1D76DB"
        description: Work item is ready for development
"""

PROMPT = """\
---
version: 1
---
When you are done, add the label {{ resources.github.labels.ready_dev.name }}.
"""

AGENT = "import pathlib, sys; pathlib.Path('result').write_text(sys.stdin.read())"


class Installation:
    def __init__(self, folder: Path, github: Any) -> None:
        self.folder = folder
        self.github = github

    def run(self, *arguments: str) -> str:
        command = self.github.command(*arguments)
        done = subprocess.run(command, cwd=self.folder, capture_output=True, text=True)
        assert (done.returncode, done.stderr) == (0, "")
        return done.stdout

    def confirm(self, *arguments: str) -> str:
        """Run a command in a terminal and answer its question with yes."""
        ours, theirs = pty.openpty()
        os.write(ours, b"y\n")
        command = self.github.command(*arguments)
        done = subprocess.run(command, cwd=self.folder, stdin=theirs, stdout=subprocess.PIPE)
        os.close(ours)
        os.close(theirs)
        assert done.returncode == 0
        return done.stdout.decode()


@pytest.fixture
def installation(tmp_path: Path, github: Any) -> Iterator[Installation]:
    """An installation with a running worker and the key of a GitHub App."""
    options = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", clone], check=True)
    commit = ("commit", "--quiet", "--allow-empty", "--message", "first")
    subprocess.run(["git", *options, *commit], cwd=clone, check=True)
    installation = Installation(tmp_path, github)
    installation.run("init")
    (tmp_path / "mandor.yaml").write_text(CONFIG)
    (tmp_path / "github-app.pem").write_text(github.private_key)
    (tmp_path / ".mandor" / "prompts" / "implement.md").write_text(PROMPT)
    (tmp_path / ".mandor" / "agent-profiles" / "fake.yaml").write_text(
        f"version: 1\ncommand: {json.dumps([sys.executable, '-c', AGENT])}\ntimeout_minutes: 1\n"
    )
    installation.run("db", "migrate")
    installation.run("agent", "register", "fake", "--client", "fake")
    worker = subprocess.Popen([MANDOR, "worker", "run"], cwd=tmp_path, stderr=subprocess.DEVNULL)
    try:
        yield installation
    finally:
        worker.terminate()
        assert worker.wait(timeout=30) == 0


def test_label_goes_from_the_declaration_to_github_and_to_an_agent(
    installation: Installation, github: Any
) -> None:
    assert "ok    github: mandor acts as github:octoapp[bot]" in installation.run("doctor")
    start = ("workflow", "run", "implement", "--project", "example")
    refused = subprocess.run([MANDOR, *start], cwd=installation.folder, capture_output=True)
    assert b"RESOURCE_NOT_READY: " in refused.stderr

    assert installation.run("resource", "plan").startswith(f"create         {TITLE}\n")
    assert github.changes == []
    created = installation.confirm("resource", "apply")
    label = github.labels["owner/app"]["ready-dev"]
    assert (label["color"], label["description"]) == (
        "1d76db",
        "Work item is ready for development",
    )

    label.update(color="000000", archived_at="2026-01-01T00:00:00Z")
    assert installation.run("resource", "sync").startswith(f"drifted   {TITLE}\n")
    updated = installation.confirm("resource", "apply")
    assert (label["color"], label["archived_at"]) == ("1d76db", None)
    assert installation.run("resource", "status").startswith(f"in_sync   {TITLE}\n")

    for shown, what in ((created, "create color"), (updated, "update color")):
        [run] = re.findall("run_[a-z2-7]+", shown)
        audit = installation.run("audit", "show", run)
        assert audit.count("    actor: github:octoapp[bot]\n") == 2
        assert audit.count(f"    change: {what} ") == 2
        assert "apply_resource succeeded" in audit

    operation = installation.run(*start).strip()
    deadline = time.monotonic() + 30
    while "state: succeeded" not in installation.run("operation", "status", operation):
        assert time.monotonic() < deadline
        time.sleep(0.2)
    work = installation.folder / "var" / "worktrees" / operation / "result"
    assert work.read_text().endswith("add the label ready-dev.\n")
