"""A remote client requests work and a local operator decides what runs."""

import asyncio
import json
import subprocess
import sys
from collections.abc import AsyncIterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from remote_client import (
    CONFIG,
    ENDPOINT,
    ORIGIN,
    SECRET,
    UPSTREAM,
    connected,
    fake_github,
    login,
    server,
)
from starlette.types import ASGIApp

from mandor.app import Container

START = "mandor_operation_start"
JOB = {"workflow": "implement", "inputs": {"task": "write a greeting"}, "idempotency_key": "greet"}
GATED = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
  verdict: {type: string}
steps:
  - {id: plan, type: shell, run: "echo plan > plan.txt"}
  - {id: check, type: gate, message: "Continue?", verdict_input: verdict}
  - {id: work, type: shell, run: "echo work > work.txt"}
"""


@pytest.fixture
def installation(site: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    fake_github(monkeypatch, tmp_path)
    clone = tmp_path / "one"
    subprocess.run(["git", "init", "-q", "--initial-branch=main", clone], check=True)
    options = ("-c", "user.name=t", "-c", "user.email=t@example.org", "-c", "commit.gpgsign=false")
    subprocess.run(
        ["git", *options, "commit", "-q", "--allow-empty", "-m", "first"], cwd=clone, check=True
    )
    config: Path = site.config_file
    projects = config.read_text().replace(
        "      claude:",
        "      cloud: {role: reader, mcp_workflows: [implement, feature]}\n      claude:",
    )
    config.write_text(projects + CONFIG.replace("123: claude", "123: cloud"))
    site.run("agent", "register", "cloud", "--client", "remote")
    site.run("project", "set-default", "cloud", "one")
    agent = tmp_path / "agent.py"
    agent.write_text(
        "import pathlib, sys\n"
        "with pathlib.Path(__file__).with_name('calls').open('a') as output:\n"
        "    output.write(sys.stdin.read())\n"
    )
    command = json.dumps([sys.executable, str(agent)])
    (tmp_path / ".mandor/agent-profiles/claude.yaml").write_text(
        f"version: 1\ncommand: {command}\ntimeout_minutes: 1\n"
    )
    (tmp_path / ".specify/workflows/feature/workflow.yml").write_text(GATED)
    return config


@pytest.fixture
async def running(installation: Path) -> AsyncIterator[tuple[ASGIApp, str]]:
    stop = asyncio.Event()
    async with (
        server(installation) as app,
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as browser,
        Container(installation).worker() as worker,
        asyncio.TaskGroup() as tasks,
    ):
        tasks.create_task(worker.run(stop))
        try:
            yield app, await login(browser)
        finally:
            stop.set()


class LostResponse(httpx.ASGITransport):
    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        response = await super().handle_async_request(request)
        assert response.status_code == 200
        await response.aclose()
        raise httpx.ReadError("connection lost after the server answered")


async def _decide(config: Path, approval: str, approve: bool) -> str:
    decision = ["approve", approval, "--yes"] if approve else ["reject", approval]
    cli = Path(sys.executable).parent / "mandor"
    process = await asyncio.create_subprocess_exec(
        cli,
        "--config",
        config,
        "approval",
        *decision,
        cwd=config.parent,
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.PIPE,
    )
    output, error = await process.communicate()
    assert (process.returncode, error) == (0, b"")
    return output.decode()


async def _settled(app: ASGIApp, token: str, operation: str) -> Any:
    async with connected(app, token) as client:
        while True:
            result = await client.call_tool("mandor_operation_status", {"operation_id": operation})
            [current] = result.data.operations
            if current.state not in ("queued", "running"):
                return current
            await asyncio.sleep(0.1)


async def test_lost_response_and_retry_run_one_job(
    running: tuple[ASGIApp, str], installation: Path, tmp_path: Path, site: Any
) -> None:
    app, token = running
    headers = {
        "Authorization": f"Bearer {token}",
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": "2025-06-18",
    }
    call = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {"name": START, "arguments": JOB},
    }
    async with httpx.AsyncClient(transport=LostResponse(app)) as lost:
        with pytest.raises(httpx.ReadError):
            await lost.post(ENDPOINT, headers=headers, json=call)
    async with Container(installation).application() as services:
        [pending] = await services.approvals.pending()
    async with connected(app, token) as client:
        again = (await client.call_tool(START, JOB)).data
        assert again.state == "awaiting_approval"
        assert again.approval_id == pending.approval.approval_id
        assert again.operation_id == pending.operation.operation_id
    calls = tmp_path / "calls"
    assert not await asyncio.to_thread(calls.exists)
    shown = await _decide(installation, again.approval_id, True)
    assert "write a greeting" in shown and "agent:cloud" in shown
    result = await _settled(app, token, again.operation_id)
    assert (result.agent, result.state) == ("claude", "succeeded")
    async with connected(app, token) as client:
        replay = (await client.call_tool(START, JOB)).data
        assert (replay.state, replay.approval_id) == ("succeeded", None)
        assert len((await client.call_tool("mandor_operation_status", {})).data.operations) == 1
    prompt = await asyncio.to_thread(calls.read_text)
    assert prompt.count("write a greeting") == 1
    audit = await asyncio.to_thread(site.run, "audit", "show", again.operation_id)
    for secret in (SECRET, UPSTREAM, token):
        assert secret not in shown + prompt + audit

    text = await asyncio.to_thread(installation.read_text)
    await asyncio.to_thread(installation.write_text, text.replace("123: cloud", "456: cloud"))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app)) as http:
        assert (await http.post(ENDPOINT, headers=headers, json=call)).status_code == 403
        local = {"Authorization": f"Bearer {site.tokens['claude']}"}
        response = await http.get("http://127.0.0.1/api/v1/operations", headers=local)
        assert response.json()["operations"][0]["operation_id"] == again.operation_id
    async with connected(app, site.tokens["claude"], endpoint="http://127.0.0.1/mcp") as client:
        tools = {tool.name for tool in await client.list_tools()}
        assert len(tools) == 5 and START not in tools
        [finished] = (await client.call_tool("mandor_operation_status", {})).data.operations
        assert (finished.operation_id, finished.state) == (again.operation_id, "succeeded")


async def test_rejection_cancels_the_request_without_running_the_agent(
    running: tuple[ASGIApp, str], installation: Path, tmp_path: Path
) -> None:
    app, token = running
    async with connected(app, token) as client:
        request = (await client.call_tool(START, JOB)).data
    await _decide(installation, request.approval_id, False)
    assert (await _settled(app, token, request.operation_id)).state == "cancelled"
    assert not await asyncio.to_thread((tmp_path / "calls").exists)


async def test_the_first_approval_does_not_open_a_later_gate(
    running: tuple[ASGIApp, str], installation: Path
) -> None:
    app, token = running
    async with connected(app, token) as client:
        request = (await client.call_tool(START, {**JOB, "workflow": "feature"})).data
    await _decide(installation, request.approval_id, True)
    gate = await _settled(app, token, request.operation_id)
    assert gate.state == "awaiting_approval" and gate.approval_id != request.approval_id
    shown = await _decide(installation, gate.approval_id, True)
    assert "Continue?" in shown and "plan.txt" in shown and "work.txt" not in shown
    assert (await _settled(app, token, request.operation_id)).state == "succeeded"
