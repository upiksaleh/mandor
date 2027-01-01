"""Exercise the OAuth proxy with an in-process browser and a stand-in for GitHub."""

import asyncio
import base64
import hashlib
import re
import socket
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any, cast
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

import fastmcp
import httpx
import httpx2
import pytest
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport
from fastmcp.utilities.asgi_transport import StreamingASGITransport, run_asgi_lifespan
from starlette.types import ASGIApp

from mandor.app import Container
from mandor.log import open_log
from mandor.server.library_log import libraries_log_to

ORIGIN = "https://mcp.example.org"
ENDPOINT = f"{ORIGIN}/remote/mcp"
SECRET = "test-only-github-client-secret"
UPSTREAM = "test-only-github-access-token"
CALLBACK = "https://client.example.org/callback"
CONFIG = f"""\
server:
  remote_mcp:
    base_url: {ORIGIN}
    client_id: test-client
    credential_ref: env://MANDOR_OAUTH_SECRET
    accounts: {{123: claude}}
"""


def fake_github(monkeypatch: pytest.MonkeyPatch, folder: Path) -> None:
    monkeypatch.setattr(fastmcp.settings, "home", folder / "fastmcp")
    monkeypatch.setenv("MANDOR_OAUTH_SECRET", SECRET)

    async def reply(_: object, request: httpx2.Request) -> httpx2.Response:
        url = str(request.url)
        if url == "https://github.com/login/oauth/access_token":
            assert request.method == "POST" and b"code=test-code" in request.content
            return httpx2.Response(
                200, json={"access_token": UPSTREAM, "scope": "read:user", "token_type": "bearer"}
            )
        assert request.headers["Authorization"] == f"Bearer {UPSTREAM}"
        if url == "https://api.github.com/user":
            return httpx2.Response(200, json={"id": 123, "login": "codex"})
        assert url == "https://api.github.com/user/repos"
        return httpx2.Response(200, headers={"X-OAuth-Scopes": "read:user"}, json=[])

    monkeypatch.setattr(httpx2.AsyncHTTPTransport, "handle_async_request", reply)


@asynccontextmanager
async def server(config: Path) -> AsyncIterator[ASGIApp]:
    """Use the command's wiring and lifespan with no network traffic."""
    # Parallel test servers do not need to bind the configured TCP port.
    with patch("mandor.server.http.listen", side_effect=lambda *_: socket.socket()):
        async with Container(config).server() as running:
            with libraries_log_to(open_log()):
                async with run_asgi_lifespan(running._app):
                    yield running._app


async def login(browser: httpx.AsyncClient) -> str:
    challenge = await browser.post(ENDPOINT)
    assert challenge.status_code == 401
    metadata = f"{ORIGIN}/.well-known/oauth-protected-resource/remote/mcp"
    assert metadata in challenge.headers["www-authenticate"]
    resource = (await browser.get(metadata)).json()
    assert resource["resource"] == ENDPOINT
    assert resource["authorization_servers"][0].rstrip("/") == ORIGIN
    auth = (await browser.get("/.well-known/oauth-authorization-server")).json()
    registered = await browser.post(
        auth["registration_endpoint"],
        json={"redirect_uris": [CALLBACK], "token_endpoint_auth_method": "none"},
    )
    assert registered.status_code == 201, registered.text
    client_id = registered.json()["client_id"]
    verifier = "v" * 64
    proof = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=")
    common = {"client_id": client_id, "redirect_uri": CALLBACK, "resource": ENDPOINT}
    consent = await browser.get(
        auth["authorization_endpoint"],
        params={
            **common,
            "response_type": "code",
            "scope": "read:user",
            "state": "test-state",
            "code_challenge": proof.decode(),
            "code_challenge_method": "S256",
        },
    )
    page = await browser.get(consent.headers["location"])
    fields = dict(re.findall(r'name="(txn_id|csrf_token)" value="([^"]+)"', page.text))
    assert set(fields) == {"txn_id", "csrf_token"}
    decision = await browser.post("/consent", data={**fields, "action": "approve"})
    github = urlsplit(decision.headers["location"])
    assert github.hostname == "github.com"
    params = parse_qs(github.query)
    assert params["redirect_uri"] == [f"{ORIGIN}/auth/callback"]
    returned = await browser.get(
        "/auth/callback", params={"state": params["state"][0], "code": "test-code"}
    )
    assert returned.is_redirect, returned.text
    target = returned.headers["location"]
    assert target.startswith(CALLBACK + "?")
    result = parse_qs(urlsplit(target).query)
    assert result["state"] == ["test-state"]
    token = await browser.post(
        auth["token_endpoint"],
        data={
            **common,
            "grant_type": "authorization_code",
            "code": result["code"][0],
            "code_verifier": verifier,
        },
    )
    assert token.status_code == 200, token.text
    assert SECRET not in token.text and UPSTREAM not in token.text
    return token.json()["access_token"]


@asynccontextmanager
async def connected(
    app: ASGIApp, token: str, *, endpoint: str = ENDPOINT
) -> AsyncIterator[Client[Any]]:
    def over_asgi(**options: Any) -> httpx2.AsyncClient:
        return httpx2.AsyncClient(transport=StreamingASGITransport(app), **options)

    transport = StreamableHttpTransport(
        endpoint, auth=token, httpx_client_factory=cast(Any, over_asgi)
    )
    async with asyncio.timeout(15), Client(transport) as client:
        yield client
