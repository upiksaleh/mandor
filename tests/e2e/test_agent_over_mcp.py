"""An agent finds out by itself what became of the work, with every process a user would run."""

import asyncio
import json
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
      fake:
        role: developer
"""

AGENT = "import pathlib, sys; pathlib.Path('result').write_text(sys.stdin.read()); print('done')"


def _mandor(folder: Path, *arguments: str) -> str:
    done = subprocess.run([MANDOR, *arguments], cwd=folder, capture_output=True, text=True)
    assert (done.returncode, done.stderr) == (0, "")
    return done.stdout


async def _call(address: str, token: str, tool: str, **arguments: Any) -> dict[str, Any]:
    async with Client(StreamableHttpTransport(f"{address}/mcp", auth=token)) as client:
        result = await client.call_tool(tool, arguments, raise_on_error=False)
        assert result.structured_content is not None
        return result.structured_content


def _status(address: str, token: str) -> int:
    headers = {"Authorization": f"Bearer {token}"}
    return httpx.get(f"{address}/api/v1/operations", headers=headers).status_code


@pytest.fixture
def folder(tmp_path: Path) -> Iterator[Path]:
    """An installation with a running worker."""
    options = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    clone = tmp_path / "clone"
    subprocess.run(["git", "init", "--quiet", "--initial-branch=main", clone], check=True)
    commit = ("commit", "--quiet", "--allow-empty", "--message", "first")
    subprocess.run(["git", *options, *commit], cwd=clone, check=True)
    _mandor(tmp_path, "init")
    with (tmp_path / "mandor.yaml").open("a") as config:
        config.write(PROJECT)
    profile = f"version: 1\ncommand: {json.dumps([sys.executable, '-c', AGENT])}\n"
    (tmp_path / ".mandor" / "agent-profiles" / "fake.yaml").write_text(
        f"{profile}timeout_minutes: 1\n"
    )
    _mandor(tmp_path, "db", "migrate")
    worker = subprocess.Popen([MANDOR, "worker", "run"], cwd=tmp_path, stderr=subprocess.DEVNULL)
    try:
        yield tmp_path
    finally:
        worker.terminate()
        assert worker.wait(timeout=30) == 0


async def test_agent_follows_the_work_with_nothing_but_its_token(
    folder: Path, start_server: Any
) -> None:
    token = _mandor(folder, "agent", "register", "fake", "--client", "unknown").split()[-1]
    # No workflow waits for a label here, so there is no secret to set.
    _, address = start_server(folder / "mandor.yaml")

    manifest = {"protocol_version": 1, "client": "fake", "models": ["small"]}
    [found] = (await _call(address, token, "mandor_bootstrap", manifest=manifest))["projects"]
    assert "  client: fake\n  protocol version: 1\n  models: small\n" in _mandor(
        folder, "agent", "inspect", "fake"
    )
    context = await _call(address, token, "mandor_project_context", project=found["project"])
    assert [repository["name"] for repository in context["repositories"]] == ["app"]

    run = ("workflow", "run", "implement", "--project", "example", "--input", "task=write it")
    _mandor(folder, *run)
    deadline = time.monotonic() + 30
    while True:
        [operation] = (await _call(address, token, "mandor_operation_status"))["operations"]
        if operation["state"] not in ("queued", "running"):
            break
        assert time.monotonic() < deadline
        await asyncio.sleep(0.1)
    assert (operation["state"], operation["failure"]) == ("succeeded", None)

    about = {"operation_id": operation["operation_id"]}
    prompt = (await _call(address, token, "mandor_prompt_context", **about))["prompt"]
    result = await _call(address, token, "mandor_operation_result", **about)
    assert result["output"].endswith("done")
    assert (result["commits"], result["uncommitted"]) == (0, ["?? result"])
    assert (Path(result["worktree"]) / "result").read_text() == prompt
    assert "write it" in prompt


async def test_access_ends_with_the_token_and_with_the_role(
    folder: Path, start_server: Any
) -> None:
    old = _mandor(folder, "agent", "register", "fake", "--client", "fake").split()[-1]
    process, address = start_server(folder / "mandor.yaml")
    assert _status(address, old) == 200
    new = _mandor(folder, "agent", "register", "fake", "--new-token").split()[-1]
    assert (_status(address, old), _status(address, new)) == (401, 200)
    assert (await _call(address, new, "mandor_project_context", project="example"))["role"]

    process.terminate()
    assert process.wait(timeout=20) == 0
    config = folder / "mandor.yaml"
    config.write_text(config.read_text().replace("      fake:\n", "      other:\n"))
    _, address = start_server(config)
    refused = await _call(address, new, "mandor_project_context", project="example")
    assert refused["code"] == "PROJECT_ACCESS_DENIED"
