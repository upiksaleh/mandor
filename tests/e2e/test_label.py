"""From a label on GitHub to the work of an agent, with every process a user would run."""

import hashlib
import hmac
import json
import os
import socket
import subprocess
import sys
import time
import urllib.error
import urllib.request
from collections.abc import Iterator
from pathlib import Path

import pytest

MANDOR = Path(sys.executable).parent / "mandor"
PAYLOAD = (Path(__file__).parents[1] / "fixtures" / "github" / "issues-labeled.json").read_bytes()
SECRET = "a long and random secret"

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
      fake:
        role: developer
"""

# Somebody without a say wrote the issue, and here that does not matter.
TRIGGER = """
approval: none
trigger:
  event: github.issues.labeled
  label: ready-dev
  input:
    task: "{{ work_item.title }}: {{ work_item.body }}"
"""

AGENT = "import pathlib, sys; pathlib.Path('result').write_text(sys.stdin.read())"


def _mandor(folder: Path, *arguments: str) -> str:
    done = subprocess.run([MANDOR, *arguments], cwd=folder, capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


def _deliver(port: int) -> int | None:
    """Send the webhook the way GitHub does. Returns `None` when nobody answers."""
    signature = hmac.new(SECRET.encode(), PAYLOAD, hashlib.sha256).hexdigest()
    headers = {
        "Content-Type": "application/json",
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
        "X-Hub-Signature-256": f"sha256={signature}",
    }
    address = f"http://127.0.0.1:{port}/webhooks/github"
    try:
        request = urllib.request.Request(address, PAYLOAD, headers)
        return urllib.request.urlopen(request, timeout=10).status
    except urllib.error.HTTPError as error:
        return error.code
    except urllib.error.URLError:
        return None


def _wait_for_result(folder: Path) -> list[str]:
    """Return what `event list` says about the only event once its operation has ended."""
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        lines = _mandor(folder, "event", "list").splitlines()
        if "waiting" not in lines[-1]:
            status = _mandor(folder, "operation", "status", lines[-1].split()[-1])
            if "state: queued" not in status and "state: running" not in status:
                return lines
        time.sleep(0.2)
    raise AssertionError("the event led to nothing")


@pytest.fixture
def port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return listener.getsockname()[1]


@pytest.fixture
def folder(tmp_path: Path, port: int) -> Iterator[Path]:
    """An installation with a running worker, but no server yet."""
    options = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", clone], check=True)
    commit = ("commit", "--quiet", "--allow-empty", "--message", "first")
    subprocess.run(["git", *options, *commit], cwd=clone, check=True)
    _mandor(tmp_path, "init")
    config = tmp_path / "mandor.yaml"
    config.write_text(config.read_text().replace("port: 8000", f"port: {port}") + PROJECT)
    with (tmp_path / ".mandor" / "workflow-rules" / "implement.yaml").open("a") as rule:
        rule.write(TRIGGER)
    profile = f"version: 1\ncommand: {json.dumps([sys.executable, '-c', AGENT])}\n"
    (tmp_path / ".mandor" / "agent-profiles" / "fake.yaml").write_text(
        f"{profile}timeout_minutes: 1\n"
    )
    _mandor(tmp_path, "db", "migrate")
    _mandor(tmp_path, "agent", "register", "fake", "--client", "fake")
    worker = subprocess.Popen([MANDOR, "worker", "run"], cwd=tmp_path, stderr=subprocess.DEVNULL)
    try:
        yield tmp_path
    finally:
        worker.terminate()
        assert worker.wait(timeout=30) == 0


@pytest.fixture
def server(folder: Path) -> Iterator[None]:
    environment = {**os.environ, "MANDOR_GITHUB_WEBHOOK_SECRET": SECRET}
    process = subprocess.Popen(
        [MANDOR, "server", "run"], cwd=folder, env=environment, stderr=subprocess.PIPE
    )
    assert process.stderr is not None
    assert b"server_started" in process.stderr.readline()
    yield
    process.terminate()
    process.communicate(timeout=30)
    assert process.returncode == 0


def test_label_becomes_work_in_a_worktree(folder: Path, port: int, server: None) -> None:
    assert _deliver(port) == 202
    head, result = _wait_for_result(folder)
    assert head.endswith("  Owner/app#12  Ready-Dev  example")
    operation = result.removeprefix("  implement: ")
    status = _mandor(folder, "operation", "status", operation)
    assert "  state: succeeded\n" in status
    worktree = Path(status.split("  worktree: ")[1].splitlines()[0])
    assert worktree == folder / "var" / "worktrees" / "app" / "12-export-fails-for-empty-lists"
    work = (worktree / "result").read_text()
    assert "Export fails for empty lists: Steps:\n1. Open an empty list\n2. Export it" in work
    assert "  work item: Owner/app#12 Export fails for empty lists\n" in status
    audit = _mandor(folder, "audit", "show", operation)
    assert "start_operation succeeded, requested by github:maintainer" in audit


def test_webhook_sent_again_after_an_outage_starts_one_operation(
    folder: Path, port: int, request: pytest.FixtureRequest
) -> None:
    assert _deliver(port) is None
    request.getfixturevalue("server")
    assert [_deliver(port), _deliver(port)] == [202, 200]
    _wait_for_result(folder)
    assert len(_mandor(folder, "operation", "list").splitlines()) == 1
