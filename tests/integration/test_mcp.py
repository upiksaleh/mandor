"""The MCP side of the server, asked the way real clients do."""

import asyncio
import contextlib
import io
import json
import signal
import time
from collections.abc import AsyncGenerator, Awaitable
from typing import Any, cast

import httpx
import httpx2
import pytest
from fastapi import FastAPI
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.utilities.asgi_transport import StreamingASGITransport, run_asgi_lifespan
from mcp_types import TextContent

from mandor.app import Application, Container
from mandor.config.manifest import MANIFEST_SCHEMA, parse_manifest
from mandor.log import open_log
from mandor.server.http import create_app
from mandor.server.library_log import libraries_log_to

URL = "http://127.0.0.1"
CALL_STATUS = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "mandor_operation_status", "arguments": {}},
}
OLD_CLIENT = {
    "Accept": "application/json, text/event-stream",
    "MCP-Protocol-Version": "2025-06-18",
}


@pytest.fixture
def operations(site: Any) -> dict[str, str]:
    return {project: site.start(project) for project in ("one", "two")}


@pytest.fixture
def log() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
async def application(site: Any) -> AsyncGenerator[Application]:
    async with Container(site.config_file).application() as application:
        yield application


@pytest.fixture
async def server(site: Any, application: Application, log: io.StringIO) -> AsyncGenerator[FastAPI]:
    with contextlib.redirect_stderr(log):
        logger = open_log()
    ids = Container(site.config_file).ids
    app = create_app(application, {}, ids, logger, parse_manifest, MANIFEST_SCHEMA)
    with libraries_log_to(logger):
        async with run_asgi_lifespan(app):
            yield app


@pytest.fixture
async def http(site: Any, server: FastAPI) -> AsyncGenerator[httpx.AsyncClient]:
    """Speaks HTTP for the agent of project one."""
    transport = httpx.ASGITransport(app=server)
    headers = {"Authorization": f"Bearer {site.tokens['claude']}"}
    async with httpx.AsyncClient(transport=transport, base_url=URL, headers=headers) as client:
        yield client


@pytest.fixture
async def claude(site: Any, server: FastAPI) -> AsyncGenerator[Client[Any]]:
    """Speaks MCP for the same agent."""

    # Given more options than its declared type admits.
    def over_asgi(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=StreamingASGITransport(server), **options)

    transport = StreamableHttpTransport(
        f"{URL}/mcp", auth=site.tokens["claude"], httpx_client_factory=cast(Any, over_asgi)
    )
    async with Client(transport) as client:
        yield client


async def _call(client: Client[Any], tool: str, **arguments: Any) -> tuple[bool, Any]:
    """Return whether the tool failed, and its answer."""
    result = await client.call_tool(tool, arguments, raise_on_error=False)
    if result.structured_content is not None:
        # Clients that only read text get the same.
        [content] = result.content
        assert isinstance(content, TextContent)
        assert json.loads(content.text) == result.structured_content
    return result.is_error, result.structured_content


async def test_tools_answer_the_same_as_the_api(
    claude: Client[Any], http: httpx.AsyncClient, operations: dict[str, str]
) -> None:
    own = operations["one"]
    manifest = {"protocol_version": 1, "client": "claude-code", "default_project": "one"}
    same: list[tuple[Awaitable[tuple[bool, Any]], Awaitable[httpx.Response]]] = [
        (
            _call(claude, "mandor_bootstrap", manifest=manifest),
            http.post("/api/v1/bootstrap", json=manifest),
        ),
        (_call(claude, "mandor_project_context"), http.get("/api/v1/project-context")),
        (_call(claude, "mandor_operation_status"), http.get("/api/v1/operations")),
        (
            _call(claude, "mandor_prompt_context", operation_id=own),
            http.get(f"/api/v1/operations/{own}/prompt"),
        ),
        (
            _call(claude, "mandor_operation_result", operation_id=own),
            http.get(f"/api/v1/operations/{own}/result"),
        ),
    ]
    for call, request in same:
        assert await call == (False, (await request).json())
    one = (await http.get(f"/api/v1/operations/{own}")).json()
    found = await _call(claude, "mandor_operation_status", operation_id=own)
    assert found == (False, {"operations": [one]})


@pytest.mark.parametrize(
    ("tool", "arguments", "code"),
    [
        ("mandor_project_context", {}, "PROJECT_CONTEXT_REQUIRED"),
        ("mandor_project_context", {"project": "two"}, "PROJECT_ACCESS_DENIED"),
        ("mandor_project_context", {"project": "absent"}, "PROJECT_NOT_FOUND"),
        ("mandor_operation_status", {"operation_id": "op_absent"}, "OPERATION_NOT_FOUND"),
        ("mandor_operation_status", {"operation_id": "{two}"}, "PROJECT_ACCESS_DENIED"),
        ("mandor_prompt_context", {"operation_id": "{two}"}, "PROJECT_ACCESS_DENIED"),
        ("mandor_operation_result", {"operation_id": "{two}"}, "PROJECT_ACCESS_DENIED"),
        ("mandor_bootstrap", {"manifest": {"protocol_version": 2}}, "CLIENT_UPDATE_REQUIRED"),
        (
            "mandor_bootstrap",
            {"manifest": {"protocol_version": 1, "client": "x", "agent": "codex"}},
            "CLIENT_UPDATE_REQUIRED",
        ),
    ],
)
async def test_agent_learns_the_code_of_an_error(
    claude: Client[Any],
    operations: dict[str, str],
    log: io.StringIO,
    tool: str,
    arguments: dict[str, Any],
    code: str,
) -> None:
    filled = {k: v.format(**operations) if isinstance(v, str) else v for k, v in arguments.items()}
    failed, error = await _call(claude, tool, **filled)
    assert (failed, error["code"], error["retryable"]) == (True, code, False)
    assert set(error) == {"code", "message", "details", "retryable", "correlation_id"}
    # An expected error is one line for the operator as well, not a traceback.
    [entry] = [json.loads(line) for line in log.getvalue().splitlines()]
    assert (entry["error"], entry["correlation_id"]) == (code, error["correlation_id"])


@pytest.mark.parametrize(
    "tool", ["mandor_approval_approve", "mandor_operation_start", "mandor_operation_cancel"]
)
async def test_there_is_no_tool_to_change_an_operation(
    claude: Client[Any], operations: dict[str, str], tool: str
) -> None:
    failed, _ = await _call(claude, tool, operation_id=operations["one"])
    assert failed
    _, found = await _call(claude, "mandor_operation_status")
    assert [operation["state"] for operation in found["operations"]] == ["queued"]


async def test_unexpected_error_shows_nobody_what_was_in_it(
    claude: Client[Any],
    application: Application,
    log: io.StringIO,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    async def fail(*_: object) -> None:
        raise RuntimeError("private words")

    monkeypatch.setattr(type(application.operations), "list", fail)
    result = await claude.call_tool("mandor_operation_status", {}, raise_on_error=False)
    assert (result.is_error, result.structured_content) == (True, None)
    assert "private words" not in str(result.content)
    [entry] = [json.loads(line) for line in log.getvalue().splitlines()]
    assert (entry["event"], entry["error"]) == ("library_message", "RuntimeError")
    assert entry["at"].partition(":")[0] == __file__
    assert "private words" not in log.getvalue()


async def test_wrong_argument_is_not_logged(claude: Client[Any], log: io.StringIO) -> None:
    arguments = {"operation_id": ["private words"]}
    result = await claude.call_tool("mandor_operation_result", arguments, raise_on_error=False)
    assert result.is_error
    assert "private words" not in log.getvalue()


async def test_older_clients_are_served_too(
    http: httpx.AsyncClient, operations: dict[str, str]
) -> None:
    answer = await http.post("/mcp", json=CALL_STATUS, headers=OLD_CLIENT)
    assert answer.status_code == 200
    [data] = [line for line in answer.text.splitlines() if line.startswith("data: ")]
    found = json.loads(data.removeprefix("data: "))["result"]["structuredContent"]
    assert [operation["operation_id"] for operation in found["operations"]] == [operations["one"]]


@pytest.mark.parametrize(
    ("header", "value", "status"),
    [
        ("Authorization", "Bearer wrong", 401),
        ("Host", "mandor.example.com", 421),
        ("Origin", "https://example.com", 403),
    ],
)
async def test_requests_from_elsewhere_are_refused(
    http: httpx.AsyncClient, header: str, value: str, status: int
) -> None:
    answer = await http.post("/mcp", json=CALL_STATUS, headers={**OLD_CLIENT, header: value})
    assert answer.status_code == status
    assert "operations" not in answer.text


async def test_nobody_can_keep_a_connection_open(http: httpx.AsyncClient) -> None:
    # The server would wait for it each time it stops, and miss webhooks meanwhile.
    version = "2026-07-28"
    meta = {
        "io.modelcontextprotocol/protocolVersion": version,
        "io.modelcontextprotocol/clientCapabilities": {},
        "io.modelcontextprotocol/clientInfo": {"name": "test", "version": "1"},
    }
    listen = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "subscriptions/listen",
        "params": {"_meta": meta, "notifications": {"toolsListChanged": True}},
    }
    headers = {
        "Accept": "application/json, text/event-stream",
        "MCP-Protocol-Version": version,
        "Mcp-Method": "subscriptions/listen",
    }
    async with asyncio.timeout(5):
        assert (await http.post("/mcp", json=listen, headers=headers)).status_code == 404


def test_server_ends_at_once_although_a_client_is_connected(site: Any, start_server: Any) -> None:
    process, address = start_server(site.config_file)
    headers = {**OLD_CLIENT, "Authorization": f"Bearer {site.tokens['claude']}"}
    with httpx.Client(base_url=address, headers=headers, timeout=10) as client:
        assert client.post("/mcp", json=CALL_STATUS).status_code == 200
        # The connection stays open for the next request.
        start = time.monotonic()
        process.send_signal(signal.SIGTERM)
        _, log = process.communicate(timeout=20)
    assert time.monotonic() - start < 2
    assert process.returncode == 0
    events = [json.loads(line)["event"] for line in log.splitlines()]
    assert events == ["agent_request", "server_stopped"]
    assert not list((site.config_file.parent / "var").glob("mandor.db-*"))
