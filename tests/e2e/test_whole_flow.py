"""One issue on its way through all of mandor, with every process a user would run."""

import asyncio
import hashlib
import hmac
import os
import re
import shutil
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from mandor.app import current_os_user

MANDOR = Path(sys.executable).parent / "mandor"
PAYLOAD = (Path(__file__).parents[1] / "fixtures" / "github" / "issues-labeled.json").read_bytes()
SECRET = "a long and random secret"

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
      claude:
        role: developer
resources:
  desired:
    - provider: github
      kind: label
      project: example
      name: ready-dev
      spec:
        color: "1D76DB"
"""

RULE = """\
version: 1
engine: speckit
workflow: feature
prompt: implement
role: developer
approval: before_run
trigger:
  event: github.issues.labeled
  label: ready-dev
  input:
    task: "{{ work_item.title }}: {{ work_item.body }}"
"""

PROMPT = """\
---
version: 1
input:
  task: {type: string, required: true}
---
Use no label but {{ resources.github.labels.ready_dev.name }}. {{ input.task }}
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


def _git(folder: Path, *arguments: str) -> str:
    return subprocess.run(
        ["git", *arguments], cwd=folder, check=True, capture_output=True, text=True
    ).stdout


class Installation:
    def __init__(self, folder: Path, github: Any) -> None:
        self.folder = folder
        self.github = github

    def run(self, *arguments: str) -> str:
        command = self.github.command(*arguments)
        done = subprocess.run(command, cwd=self.folder, capture_output=True, text=True)
        assert (done.returncode, done.stderr) == (0, "")
        return done.stdout


@pytest.fixture
def installation(
    tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch
) -> Iterator[Installation]:
    """An installation with a running worker, a clone with an origin, and two agents."""
    if shutil.which("specify") is None:
        pytest.fail("this test needs Spec Kit: uv tool install specify-cli==1.4.5")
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
    (tmp_path / "github-app.pem").write_text(github.private_key)

    installation = Installation(tmp_path, github)
    installation.run("init")
    (tmp_path / "mandor.yaml").write_text(CONFIG)
    (tmp_path / ".mandor" / "workflow-rules" / "feature.yaml").write_text(RULE)
    (tmp_path / ".mandor" / "prompts" / "implement.md").write_text(PROMPT)
    installation.run("db", "migrate")
    worker = subprocess.Popen([MANDOR, "worker", "run"], cwd=tmp_path, stderr=subprocess.DEVNULL)
    try:
        yield installation
    finally:
        worker.terminate()
        assert worker.wait(timeout=30) == 0


class Agent:
    """Asks mandor over MCP, with nothing but its token."""

    def __init__(self, address: str, token: str) -> None:
        self._transport = StreamableHttpTransport(f"{address}/mcp", auth=token)

    async def ask(self, tool: str, **arguments: Any) -> dict[str, Any]:
        async with Client(self._transport) as client:
            result = await client.call_tool(tool, arguments)
            assert result.structured_content is not None
            return result.structured_content

    async def wait_for(self, state: str) -> dict[str, Any]:
        """Return the only operation once it is in this state."""
        deadline = time.monotonic() + 60
        while True:
            found = (await self.ask("mandor_operation_status"))["operations"]
            if found and found[0]["state"] == state:
                return found[0]
            assert time.monotonic() < deadline, found
            await asyncio.sleep(0.2)


def _deliver(address: str) -> int:
    signature = hmac.new(SECRET.encode(), PAYLOAD, hashlib.sha256).hexdigest()
    headers = {
        "X-GitHub-Event": "issues",
        "X-GitHub-Delivery": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
        "X-Hub-Signature-256": f"sha256={signature}",
    }
    return httpx.post(f"{address}/webhooks/github", content=PAYLOAD, headers=headers).status_code


async def test_issue_becomes_a_branch_with_nothing_but_an_approval(
    installation: Installation, github: Any, start_server: Any
) -> None:
    run, folder = installation.run, installation.folder
    run("resource", "apply", "--yes")
    assert list(github.labels["owner/app"]) == ["ready-dev"]
    token = run("agent", "register", "claude", "--client", "claude-code").split()[-1]
    _, address = start_server(folder / "mandor.yaml", MANDOR_GITHUB_WEBHOOK_SECRET=SECRET)
    agent = Agent(address, token)
    manifest = {"protocol_version": 1, "client": "claude-code", "default_project": "example"}
    await agent.ask("mandor_bootstrap", manifest=manifest)
    assert (await agent.ask("mandor_project_context"))["project"] == "example"

    assert _deliver(address) == 202
    waiting = await agent.wait_for("awaiting_approval")
    assert waiting["work_item"]["external_ref"] == "Owner/app#12"
    shown = run("approval", "approve", waiting["approval_id"], "--yes")
    assert "Use no label but ready-dev. Export fails for empty lists: Steps:" in shown
    operation = (await agent.wait_for("succeeded"))["operation_id"]
    result = await agent.ask("mandor_operation_result", operation_id=operation)
    assert result["uncommitted"] == ["?? result"]
    assert [(step["step"], step["text"]) for step in result["steps"]] == [
        ("review", "result:1 is wrong\n")
    ]

    run("operation", "publish", operation, "--message", "feat: add the result")
    assert _git(folder / "origin", "show", f"mandor/{operation}:result") == "fixed"

    # Who did what, from the label to the branch, and why each of them was allowed to.
    audit = run("audit", "show", operation)
    steps = re.findall(r"^\S+  (\w+ \w+), requested by (\S+)\n((?:    .*\n)*)", audit, re.M)
    operator = current_os_user()
    assert [(step, requester) for step, requester, _ in steps] == [
        ("receive_event succeeded", "github:maintainer"),
        ("start_operation succeeded", "github:maintainer"),
        ("decide_approval approved", operator),
        ("run_operation succeeded", operator),
        ("publish_operation succeeded", operator),
    ]
    assert all("    policy: " in details for *_, details in steps)
    # Nobody has chosen an agent yet when the event arrives.
    assert all("    agent: claude\n" in details for *_, details in steps[1:])
