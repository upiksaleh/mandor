import asyncio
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
from mandor.config.loader import load_config
from mandor.sdk.errors import ErrorCode, MandorError


@pytest.fixture
def enabled(site: Any, monkeypatch: pytest.MonkeyPatch) -> Path:
    config: Path = site.config_file
    fake_github(monkeypatch, config.parent)
    config.write_text(config.read_text() + CONFIG)
    return config


@pytest.fixture
async def remote(enabled: Path) -> AsyncIterator[tuple[ASGIApp, httpx.AsyncClient, str]]:
    async with (
        server(enabled) as app,
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as browser,
    ):
        yield app, browser, await login(browser)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        (ORIGIN, "http://mcp.example.org"),
        (ORIGIN, f"https://name:{SECRET}@mcp.example.org"),
        (ORIGIN, f"{ORIGIN}?key={SECRET}"),
        ("env://MANDOR_OAUTH_SECRET", SECRET),
        ("123: claude", "login: claude"),
    ],
)
def test_invalid_remote_configuration(enabled: Path, old: str, new: str) -> None:
    enabled.write_text(enabled.read_text().replace(old, new))
    with pytest.raises(MandorError) as refused:
        load_config(enabled)
    assert refused.value.code == ErrorCode.CONFIG_INVALID
    assert "server.remote_mcp" in refused.value.message
    assert SECRET not in str(refused.value)


def test_environment_cannot_grant_access(enabled: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("MANDOR_SERVER__REMOTE_MCP__ACCOUNTS__999", "codex")
    with pytest.raises(MandorError) as refused:
        load_config(enabled)
    assert refused.value.code == ErrorCode.CONFIG_INVALID


async def test_only_the_server_reads_the_secret(
    enabled: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MANDOR_OAUTH_SECRET")
    await Container(enabled).load_definitions()
    with pytest.raises(MandorError) as refused:
        async with Container(enabled).server():
            pytest.fail("started without the OAuth secret")
    assert refused.value.code == ErrorCode.ACTOR_NOT_AVAILABLE


async def test_without_remote_access_the_local_gate_covers_every_path(site: Any) -> None:
    async with (
        server(site.config_file) as app,
        httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=ORIGIN) as http,
    ):
        for path in (
            "/remote/mcp",
            "/authorize",
            "/token",
            "/.well-known/oauth-authorization-server",
        ):
            assert (await http.get(path)).status_code == 401
            headers = {"Authorization": f"Bearer {site.tokens['claude']}"}
            assert (await http.get(path, headers=headers)).status_code == 404


async def test_only_the_mapped_agent_can_read_its_project(
    remote: Any, enabled: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    app, http, token = remote
    async with connected(app, token) as client:
        names = {tool.name for tool in await client.list_tools()}
        assert names == {
            "mandor_project_context",
            "mandor_operation_status",
            "mandor_operation_start",
        }
        answer = await client.call_tool("mandor_project_context", {"project": "one"})
        assert answer.data.project == "one"
        denied = await client.call_tool(
            "mandor_project_context", {"project": "two"}, raise_on_error=False
        )
        assert denied.is_error and denied.structured_content
        assert denied.structured_content["code"] == "PROJECT_ACCESS_DENIED"
        forged = await client.call_tool(
            "mandor_project_context", {"agent": "codex", "project": "two"}, raise_on_error=False
        )
        assert forged.is_error
    text = await asyncio.to_thread(enabled.read_text)
    for entry in ("456: claude", "123: unregistered"):
        await asyncio.to_thread(enabled.write_text, text.replace("123: claude", entry))
        response = await http.post(ENDPOINT, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 403
        assert response.json()["code"] == "PROJECT_ACCESS_DENIED"
    captured = capsys.readouterr()
    for secret in (token, UPSTREAM, SECRET):
        assert secret not in captured.err + captured.out + str(answer) + response.text


async def test_status_checks_membership_on_every_call(
    site: Any, remote: Any, enabled: Path
) -> None:
    app, _, token = remote
    own = await asyncio.to_thread(site.start, "one")
    other = await asyncio.to_thread(site.start, "two")
    async with connected(app, token) as client:
        status = "mandor_operation_status"
        listed = await client.call_tool(status, {})
        assert [item.operation_id for item in listed.data.operations] == [own]
        denied = await client.call_tool(status, {"operation_id": other}, raise_on_error=False)
        assert denied.is_error and denied.structured_content
        assert denied.structured_content["code"] == "PROJECT_ACCESS_DENIED"
        text = await asyncio.to_thread(enabled.read_text)
        await asyncio.to_thread(
            enabled.write_text,
            text.replace("claude: {role: developer}", "agents-gone: {role: developer}"),
        )
        async with Container(enabled).application():
            pass
        denied = await client.call_tool(status, {"operation_id": own}, raise_on_error=False)
        assert denied.is_error and denied.structured_content
        assert denied.structured_content["code"] == "PROJECT_ACCESS_DENIED"
        assert not (await client.call_tool(status, {})).data.operations


async def test_start_tool_accepts_only_the_public_fields_and_text_inputs(
    remote: Any, enabled: Path
) -> None:
    app, _, token = remote
    request = {
        "workflow": "implement",
        "project": "one",
        "repository": "app",
        "inputs": {"task": "private words"},
        "idempotency_key": "first",
    }
    async with connected(app, token) as client:
        tool = "mandor_operation_start"
        denied = await client.call_tool(tool, request, raise_on_error=False)
        assert denied.is_error and denied.structured_content
        assert denied.structured_content["code"] == "PROJECT_ACCESS_DENIED"
        text = await asyncio.to_thread(enabled.read_text)
        await asyncio.to_thread(
            enabled.write_text,
            text.replace(
                "claude: {role: developer}", "claude: {role: developer, mcp_workflows: [implement]}"
            ),
        )
        async with Container(enabled).application() as services:
            for extra in (
                {"inputs": {"task": 4}},
                {"agent": "codex"},
                {"approval": "none"},
                {"idempotency_key": ""},
                {"parent_operation_id": "op_test"},
            ):
                invalid = await client.call_tool(tool, {**request, **extra}, raise_on_error=False)
                assert invalid.is_error
            assert not await services.approvals.pending()
            result = await client.call_tool(tool, request)
            assert result.structured_content and set(result.structured_content) == {
                "operation_id",
                "state",
                "approval_id",
            }
            assert result.data.state == "awaiting_approval"
            [pending] = await services.approvals.pending()
            assert result.data.approval_id == pending.approval.approval_id
            assert result.data.operation_id == pending.operation.operation_id


async def test_authentication_is_separate_for_local_and_remote(site: Any, remote: Any) -> None:
    _, http, token = remote
    valid = {"Authorization": f"Bearer {token}"}
    for path in ("/mcp", "/api/v1/operations", "/unknown"):
        assert (await http.post(path, headers=valid)).status_code == 401
    for wrong in (site.tokens["claude"], UPSTREAM, token + "wrong"):
        response = await http.post(ENDPOINT, headers={"Authorization": f"Bearer {wrong}"})
        assert response.status_code == 401
    for header, value, expected in [
        ("Host", "other.test", 421),
        ("Origin", "https://other.test", 403),
    ]:
        headers = {**valid, header: value}
        assert (await http.post(ENDPOINT, headers=headers)).status_code == expected
        assert (await http.get("/authorize", headers=headers)).status_code == expected
