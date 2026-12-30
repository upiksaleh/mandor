"""From an issue on GitHub to a pull request, with every process a user would run."""

import hashlib
import hmac
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from threading import Event
from typing import Any

import httpx
import pytest
from fake_github import CLIENT_ID, Access

from mandor.app import current_os_user

PAYLOAD = (Path(__file__).parents[1] / "fixtures" / "github" / "issues-labeled.json").read_bytes()
SECRET = "a long and random secret"
PULLS = "/repos/owner/app/pulls"

CONFIG = f"""\
version: 1
plugins:
  settings:
    github:
      client_id: {CLIENT_ID}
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
      claude:
        role: developer
"""

# Plans, writes a bug, and corrects it when a review mentions it.
CLAUDE = """\
#!{python}
import pathlib, sys
prompt, result = sys.argv[2], pathlib.Path("result")
with pathlib.Path({calls!r}).open("a") as calls:
    calls.write(prompt.splitlines()[0] + "\\n")
if "write a short plan" in prompt:
    print(pathlib.Path({plan!r}).read_text())
else:
    result.write_text("fixed" if "result:1 is wrong" in prompt else "wrong")
"""
CODEX = """\
#!{python}
import pathlib
result = pathlib.Path("result").read_text()
print("result:1 is", result)
print("VERDICT:", "APPROVED" if result == "fixed" else "NOT YET")
"""

PLAN = """\
Here is the plan.

**Branch:** `fix/12-empty-lists`
**Commit:** fix: export "empty" lists | $HOME

1. Handle the empty list. $(touch escaped)
"""

SMALL = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
steps:
  - {id: work, type: prompt, integration: claude, timeout: 60, prompt: "{{ inputs.mandor_prompt }}"}
  - id: tell
    type: shell
    run: echo "It is done." | mandor github comment 1 --body-file -
  - id: pull-request
    type: shell
    run: echo Done | mandor github pr --branch feat/1 --title result --body-file -
"""


def _git(folder: Path, *arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class Installation:
    """An installation as `mandor init` leaves it, with a GitHub and agents of its own."""

    def __init__(self, folder: Path, github: Any) -> None:
        self.folder = folder
        self.github = github
        self.clone = folder / "clone"
        self.origin = folder / "github" / "owner" / "app.git"
        self.workers: list[subprocess.Popen[bytes]] = []

    def run(self, *arguments: str) -> str:
        command = [self.folder / "tools" / "mandor", *arguments]
        done = subprocess.run(command, cwd=self.folder, capture_output=True, text=True)
        assert (done.returncode, done.stderr) == (0, "")
        return done.stdout

    def start_worker(self) -> subprocess.Popen[bytes]:
        command = [self.folder / "tools" / "mandor", "worker", "run"]
        worker = subprocess.Popen(command, cwd=self.folder, stderr=subprocess.DEVNULL)
        self.workers.append(worker)
        return worker

    def status_when(self, operation: str, state: str) -> str:
        deadline = time.monotonic() + 60
        while True:
            status = self.run("operation", "status", operation)
            if f"  state: {state}\n" in status:
                return status
            assert "  state: failed\n" not in status, status
            assert time.monotonic() < deadline, status
            time.sleep(0.2)

    def calls(self) -> list[str]:
        file = self.folder / "calls"
        return file.read_text().splitlines() if file.exists() else []


@pytest.fixture
def installation(
    tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Installation]:
    if shutil.which("specify") is None:
        pytest.fail("these tests need Spec Kit: uv tool install specify-cli==1.4.5")
    installation = Installation(tmp_path, github)
    github.repositories_folder = tmp_path / "github"
    for _ in range(12):
        github.add_issue("owner/app", Access("reporter"))
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", str(installation.origin))
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", "clone")
    clone = installation.clone
    _git(clone, "config", "user.name", "Ada")
    _git(clone, "config", "user.email", "ada@example.com")
    _git(clone, "config", "commit.gpgsign", "false")
    _git(clone, "commit", "--quiet", "--allow-empty", "--message", "first")
    _git(clone, "remote", "add", "origin", str(installation.origin))
    _git(clone, "push", "--quiet", "origin", "main")
    tools = tmp_path / "tools"
    tools.mkdir()
    given = {
        "python": sys.executable,
        "calls": str(tmp_path / "calls"),
        "plan": str(tmp_path / "plan"),
    }
    scripts = {
        "claude": CLAUDE.format(**given),
        "codex": CODEX.format(**given),
        # What a step of a workflow finds under this name.
        "mandor": f"#!{sys.executable}\n{github.source}\n",
    }
    for name, script in scripts.items():
        (tools / name).write_text(script)
        (tools / name).chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    (tmp_path / "plan").write_text(PLAN)
    (tmp_path / "github-app.pem").write_text(github.private_key)
    installation.run("init")
    (tmp_path / "mandor.yaml").write_text(CONFIG)
    installation.run("db", "migrate")
    installation.run("agent", "register", "claude", "--client", "claude-code")
    yield installation
    for worker in installation.workers:
        worker.terminate()
        worker.wait(timeout=30)


def _deliver(address: str) -> int:
    signature = hmac.new(SECRET.encode(), PAYLOAD, hashlib.sha256).hexdigest()
    headers = {
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
        "X-Hub-Signature-256": f"sha256={signature}",
    }
    return httpx.post(f"{address}/webhooks/github", content=PAYLOAD, headers=headers).status_code


def _wait_for_approval(installation: Installation) -> str:
    deadline = time.monotonic() + 60
    while "apr_" not in (found := installation.run("approval", "list")):
        assert time.monotonic() < deadline
        time.sleep(0.2)
    return found.split()[0]


def test_label_becomes_a_pull_request_with_the_approved_name(
    installation: Installation, github: Any, start_server: Any
) -> None:
    folder = installation.folder
    rule = folder / ".mandor" / "workflow-rules" / "issue-to-pr.yaml"
    head, trigger = rule.read_text().split("# trigger:")
    rule.write_text(f"{head}trigger:{trigger.replace('\n# ', '\n')}")
    installation.start_worker()
    _, address = start_server(folder / "mandor.yaml", MANDOR_GITHUB_WEBHOOK_SECRET=SECRET)
    assert _deliver(address) == 202

    approval = _wait_for_approval(installation)
    assert len(installation.calls()) == 1
    assert github.comments == {}
    shown = installation.run("approval", "approve", approval, "--yes")
    assert "**Branch:** `fix/12-empty-lists`\n" in shown
    operation = shown.split("operation: ")[1].split(",")[0]
    status = installation.status_when(operation, "succeeded")

    assert "  pull request: https://github.com/owner/app/pull/13\n" in status
    assert "  next: review the pull request\n" in status
    [comment] = github.comments["owner/app", 12]
    assert comment["user"]["login"] == "octoapp[bot]"
    assert comment["body"].startswith(
        f"Work on this has started, on the branch fix/12-empty-lists (operation {operation}).\n"
    )
    pull = github.items["owner/app"][-1]
    assert pull["user"]["login"] == "octoapp[bot]"
    assert pull["title"] == 'fix: export "empty" lists | $HOME'
    assert pull["head"]["ref"] == "fix/12-empty-lists"
    assert pull["draft"] is False
    assert pull["body"].startswith("Closes #12\n\n## Plan\n\nHere is the plan.\n")
    assert "1. Handle the empty list. $(touch escaped)\n" in pull["body"]
    assert "## Last review\n\nresult:1 is fixed\nVERDICT: APPROVED\n" in pull["body"]
    assert _git(installation.origin, "show", "fix/12-empty-lists:result") == "fixed"
    assert _git(installation.origin, "log", "--format=%an %s", "main..fix/12-empty-lists") == (
        'Ada fix: export "empty" lists | $HOME'
    )
    assert [call.split()[0] for call in installation.calls()] == ["Read", "Work", "Correct"]
    assert not list(folder.rglob("escaped"))

    audit = installation.run("audit", "show", operation)
    steps = re.findall(r"^\S+  (\w+ \w+), requested by (\S+)\n((?:    .*\n)*)", audit, re.M)
    operator = current_os_user()
    assert [(step, requester) for step, requester, _ in steps] == [
        ("receive_event succeeded", "github:maintainer"),
        ("start_operation succeeded", "github:maintainer"),
        ("run_operation awaiting_approval", operator),
        ("decide_approval approved", operator),
        ("create_comment started", operator),
        ("create_comment succeeded", operator),
        ("publish_operation succeeded", operator),
        ("create_pull_request started", operator),
        ("create_pull_request succeeded", operator),
        ("run_operation succeeded", operator),
    ]
    assert all("    policy: " in details for *_, details in steps)


def test_plan_without_a_branch_ends_before_anybody_writes_code(
    installation: Installation, github: Any
) -> None:
    (installation.folder / "plan").write_text("I would change the export.")
    inputs = ("issue=owner/app#12", "title=Export fails", "body=It does.")
    given = [part for text in inputs for part in ("--input", text)]
    run = ("workflow", "run", "issue-to-pr", "--project", "example", *given)
    operation = installation.run(*run).strip()
    installation.start_worker()
    status = installation.status_when(operation, "failed")
    assert "stopped at step names: Shell command exited with code 1.\n" in status
    assert "\n    the plan has no line like Branch: feat/12-short-title\n" in status
    assert len(installation.calls()) == 1
    assert installation.run("approval", "list") == "no pending approvals\n"
    assert github.comments == {}


@pytest.mark.parametrize("moment", ["commit", "push", "pull-request"])
def test_killed_worker_leads_to_one_commit_and_one_pull_request(
    installation: Installation, github: Any, moment: str
) -> None:
    folder = installation.folder
    (folder / ".specify" / "workflows" / "feature" / "workflow.yml").write_text(SMALL)
    reached, released = Event(), Event()

    def wait() -> None:
        reached.set()
        released.wait(60)

    is_reached: Callable[[], bool] = reached.is_set
    if moment == "commit":
        # The hook runs between the commit and the push, and hangs the first time.
        hook = installation.clone / ".git" / "hooks" / "pre-push"
        hook.parent.mkdir(exist_ok=True)
        marker = folder / "reached"
        hook.write_text(f"#!/bin/sh\n[ -e {marker} ] || {{ touch {marker}; sleep 60; }}\n")
        hook.chmod(0o755)
        is_reached = marker.exists
    elif moment == "push":
        github.before["GET", PULLS] = wait
    else:
        github.after["POST", PULLS] = wait

    start = ("workflow", "run", "feature", "--project", "example", "--input", "task=a result")
    operation = installation.run(*start).strip()
    worker = installation.start_worker()
    deadline = time.monotonic() + 60
    while not is_reached():
        assert time.monotonic() < deadline
        time.sleep(0.05)
    worker.kill()
    worker.wait()
    installation.start_worker()
    status = installation.status_when(operation, "failed")
    assert "the worker ended while the operation was running" in status
    released.set()
    installation.run("operation", "resume", operation)
    status = installation.status_when(operation, "succeeded")

    assert "  pull request: https://github.com/owner/app/pull/13\n" in status
    assert _git(installation.origin, "rev-list", "--count", "main..feat/1") == "1"
    assert _git(installation.origin, "show", "feat/1:result") == "wrong"
    assert len([item for item in github.items["owner/app"] if "head" in item]) == 1
    assert len(github.comments["owner/app", 1]) == 1
    assert len(installation.calls()) == 1
