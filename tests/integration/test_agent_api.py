"""The HTTP API, asked by agents of two projects and by others."""

import contextlib
import io
import json
from collections.abc import AsyncGenerator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI

from mandor.app import Container
from mandor.config.manifest import MANIFEST_SCHEMA, parse_manifest
from mandor.core.digest import digest
from mandor.log import open_log
from mandor.server.http import create_app

API = "/api/v1"


@pytest.fixture
def operations(site: Any) -> dict[str, str]:
    return {project: site.start(project) for project in ("one", "two")}


@pytest.fixture
def long_task(site: Any) -> str:
    """What an operation of project one works on."""
    task = "é {{ x }} " * 20_000
    site.start("one", task)
    return task


@pytest.fixture
def removed_repository(site: Any) -> None:
    """Project one used another repository before."""
    now = site.config_file.read_text()
    app = "      app: {provider: github, external_ref: owner/one,"
    old = (
        app.replace("app:", "old:") + " role: public, default_branch: main, working_directory: old}"
    )
    assert app in now
    site.config_file.write_text(now.replace(app, f"{old}\n{app}"))
    assert "repository old (active)" in site.run("project", "show", "one")
    site.config_file.write_text(now)
    assert "repository old (inactive)" in site.run("project", "show", "one")


@pytest.fixture
def log() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
async def server(site: Any, log: io.StringIO) -> AsyncGenerator[FastAPI]:
    container = Container(site.config_file)
    async with container.application() as application:
        with contextlib.redirect_stderr(log):
            logger = open_log()
        yield create_app(application, {}, container.ids, logger, parse_manifest, MANIFEST_SCHEMA)


@pytest.fixture
async def client(server: FastAPI) -> AsyncGenerator[httpx.AsyncClient]:
    """Somebody without a token."""
    transport = httpx.ASGITransport(app=server)
    async with httpx.AsyncClient(transport=transport, base_url="http://127.0.0.1") as client:
        yield client


@pytest.fixture
def claude(site: Any, client: httpx.AsyncClient) -> httpx.AsyncClient:
    """The agent with a role in project one."""
    client.headers["Authorization"] = f"Bearer {site.tokens['claude']}"
    return client


def _entries(log: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.getvalue().splitlines()]


@pytest.mark.parametrize(
    "header",
    [None, "", "Bearer", "Bearer ", "Bearer wrong", "Basic {token}", "{token}", "Bearer {token} x"],
)
@pytest.mark.parametrize("path", [f"{API}/operations", "/mcp", "/absent"])
async def test_nobody_gets_in_without_a_valid_token(
    site: Any, client: httpx.AsyncClient, log: io.StringIO, header: str | None, path: str
) -> None:
    token = site.tokens["claude"]
    headers = {} if header is None else {"Authorization": header.format(token=token)}
    answer = await client.get(path, headers=headers)
    assert (answer.status_code, answer.headers["WWW-Authenticate"]) == (401, "Bearer")
    error = answer.json()
    assert (error["code"], error["retryable"]) == ("AUTHENTICATION_REQUIRED", False)
    assert "mandor agent register" in error["message"]
    [entry] = _entries(log)
    assert (entry["event"], entry["path"]) == ("agent_refused", path)
    assert entry["correlation_id"] == error["correlation_id"]
    assert token not in log.getvalue() + answer.text


@pytest.mark.parametrize(
    "path",
    [
        "/webhooks/../api/v1/operations",
        "/webhooks/../mcp",
        "/webhooks//../api/v1/operations",
        "//api/v1/operations",
        "/Webhooks/../api/v1/operations",
        "/api/v1/operations/",
    ],
)
async def test_no_way_leads_around_the_gate(server: FastAPI, path: str) -> None:
    # Built by hand, because a client would tidy up the path. This is what is left of it after
    # the server has decoded sequences like %2e.
    sent: list[Any] = []

    async def receive() -> dict[str, Any]:
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message: Any) -> None:
        sent.append(message)

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": path,
        "raw_path": path.encode(),
        "root_path": "",
        "query_string": b"",
        "headers": [(b"host", b"127.0.0.1")],
        "client": ("127.0.0.1", 1),
        "server": ("127.0.0.1", 80),
    }
    await server(scope, receive, send)
    assert sent[0]["status"] in (401, 404)
    assert b"operation" not in b"".join(message.get("body", b"") for message in sent)


async def test_agent_follows_its_operations(
    claude: httpx.AsyncClient, operations: dict[str, str], log: io.StringIO
) -> None:
    listed = (await claude.get(f"{API}/operations")).json()
    [found] = listed["operations"]
    created_at = found.pop("created_at")
    assert created_at.endswith("Z")
    assert found == {
        "operation_id": operations["one"],
        "state": "queued",
        "project": "one",
        "repository": "app",
        "agent": "claude",
        "workflow": "implement",
        "work_item": None,
        "failure": None,
        "approval_id": None,
    }
    one = await claude.get(f"{API}/operations/{operations['one']}")
    assert one.json() == {**found, "created_at": created_at}
    assert [(entry["event"], entry["request"], entry["agent"]) for entry in _entries(log)] == [
        ("agent_request", "operations", "claude"),
        ("agent_request", "operation", "claude"),
    ]


async def test_prompt_arrives_whole(long_task: str, claude: httpx.AsyncClient) -> None:
    [operation] = (await claude.get(f"{API}/operations")).json()["operations"]
    answer = await claude.get(f"{API}/operations/{operation['operation_id']}/prompt")
    found = answer.json()
    assert found["prompt"].endswith(f"{long_task}\n")
    assert found["prompt_digest"] == digest(found["prompt"].encode())
    assert {name: found[name] for name in ("project", "repository", "agent", "workflow")} == {
        "project": "one",
        "repository": "app",
        "agent": "claude",
        "workflow": "implement",
    }


async def test_result_of_waiting_work_is_empty(
    claude: httpx.AsyncClient, operations: dict[str, str]
) -> None:
    answer = (await claude.get(f"{API}/operations/{operations['one']}/result")).json()
    assert (answer["state"], answer["worktree"], answer["steps"]) == ("queued", None, [])


async def test_project_context_describes_the_project(
    removed_repository: None, claude: httpx.AsyncClient
) -> None:
    answer = await claude.get(f"{API}/project-context", params={"project": "one"})
    assert answer.json() == {
        "project": "one",
        "role": "developer",
        "repositories": [
            {
                "name": "app",
                "provider": "github",
                "external_ref": "owner/one",
                "role": "public",
                "default_branch": "main",
            }
        ],
    }


async def test_bootstrap_describes_the_agent_of_the_token(claude: httpx.AsyncClient) -> None:
    manifest = {"protocol_version": 1, "client": "claude-code", "default_project": "one"}
    for _ in range(2):
        answer = await claude.post(f"{API}/bootstrap", json=manifest)
        assert (answer.status_code, answer.json()) == (
            200,
            {
                "agent": "claude",
                "default_project": "one",
                "projects": [{"project": "one", "role": "developer"}],
            },
        )
    assert (await claude.get(f"{API}/project-context")).json()["project"] == "one"


@pytest.mark.parametrize(
    ("path", "status", "code", "details"),
    [
        ("/project-context", 400, "PROJECT_CONTEXT_REQUIRED", {"projects": ["one"]}),
        ("/project-context?project=two", 403, "PROJECT_ACCESS_DENIED", {"agent": "claude"}),
        ("/project-context?project=absent", 404, "PROJECT_NOT_FOUND", {"project": "absent"}),
        ("/operations/op_absent", 404, "OPERATION_NOT_FOUND", {"operation": "op_absent"}),
        ("/operations/{two}", 403, "PROJECT_ACCESS_DENIED", {"agent": "claude"}),
        ("/operations/{two}/prompt", 403, "PROJECT_ACCESS_DENIED", {"agent": "claude"}),
        ("/operations/{two}/result", 403, "PROJECT_ACCESS_DENIED", {"agent": "claude"}),
    ],
)
async def test_each_refusal_has_its_status(
    claude: httpx.AsyncClient,
    operations: dict[str, str],
    log: io.StringIO,
    path: str,
    status: int,
    code: str,
    details: dict[str, Any],
) -> None:
    answer = await claude.get(API + path.format(**operations))
    error = answer.json()
    assert (answer.status_code, error["code"], error["details"]) == (status, code, details)
    assert "private words" not in answer.text
    [entry] = _entries(log)
    assert (entry["event"], entry["error"]) == ("agent_request_refused", code)
    assert entry["correlation_id"] == error["correlation_id"]


@pytest.mark.parametrize(
    "manifest",
    [
        b'{"protocol_version": 1, "client": "x", "agent": "codex"}',
        b'{"protocol_version": 2, "client": "x"}',
        b"no json",
        b"",
    ],
)
async def test_agent_cannot_speak_for_another_one(
    site: Any, claude: httpx.AsyncClient, manifest: bytes
) -> None:
    answer = await claude.post(f"{API}/bootstrap", content=manifest)
    assert (answer.status_code, answer.json()["code"]) == (400, "CLIENT_UPDATE_REQUIRED")
    async with Container(site.config_file).application() as application:
        clients = {agent.name: agent.manifest.client for agent in await application.agents.list()}
    assert clients == {"claude": "claude", "codex": "codex"}


async def test_there_is_no_way_to_change_an_operation(
    site: Any, claude: httpx.AsyncClient, operations: dict[str, str]
) -> None:
    own = operations["one"]
    for method in ("POST", "PUT", "PATCH", "DELETE"):
        for path in (
            f"{API}/operations",
            f"{API}/operations/{own}",
            f"{API}/operations/{own}/cancel",
            f"{API}/operations/{own}/resume",
            f"{API}/operations/{own}/publish",
            f"{API}/approvals",
            f"{API}/approvals/apr_1/approve",
        ):
            answer = await claude.request(method, path, json={"approve": True})
            assert answer.status_code in (404, 405)
    [found] = (await claude.get(f"{API}/operations")).json()["operations"]
    assert (found["operation_id"], found["state"]) == (own, "queued")


async def test_manifest_that_is_too_large_is_not_read(claude: httpx.AsyncClient) -> None:
    answer = await claude.post(f"{API}/bootstrap", content=b"x" * (5 * 1024 * 1024))
    assert answer.status_code == 413
