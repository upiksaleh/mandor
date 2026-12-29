"""The HTTP server, with the real event source of GitHub behind it."""

import contextlib
import hashlib
import hmac
import io
import json
import os
import signal
import socket
import subprocess
import sys
import urllib.error
import urllib.request
from collections.abc import AsyncGenerator, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.log import open_log
from mandor.plugins.github.webhooks import GitHubWebhooks
from mandor.sdk import PluginContext
from mandor.server.http import BODY_LIMIT, create_app

MANDOR = Path(sys.executable).parent / "mandor"
PAYLOAD = (Path(__file__).parents[1] / "fixtures" / "github" / "issues-labeled.json").read_bytes()
SECRET = "a long and random secret"


def _signed(body: bytes, *, delivery: str = "delivery-1", event: str = "issues") -> dict[str, str]:
    return {
        "X-GitHub-Event": event,
        "X-GitHub-Delivery": delivery,
        "X-Hub-Signature-256": "sha256="
        + hmac.new(SECRET.encode(), body, hashlib.sha256).hexdigest(),
    }


def _run(config_file: Path, *arguments: str) -> str:
    result = CliRunner().invoke(app, ["--config", str(config_file), *arguments])
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


@pytest.fixture
def ready(config_file: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("MANDOR_GITHUB_WEBHOOK_SECRET", SECRET)
    _run(config_file, "db", "migrate")
    return config_file


@pytest.fixture
def log() -> io.StringIO:
    return io.StringIO()


@pytest.fixture
async def client(ready: Path, log: io.StringIO) -> AsyncGenerator[httpx.AsyncClient]:
    """Talks to the server without a network."""
    container = Container(ready)
    async with container.application() as application:
        context = PluginContext(
            data_path=ready.parent, project_path=ready.parent, environment=os.environ
        )
        sources = {"github": GitHubWebhooks(context)}
        with contextlib.redirect_stderr(log):
            logger = open_log()
        server = create_app(application.events, sources, container.ids, logger)
        transport = httpx.ASGITransport(app=server)
        async with httpx.AsyncClient(transport=transport, base_url="http://mandor") as client:
            yield client


async def _stored(config_file: Path) -> int:
    async with Container(config_file).application() as application:
        return len(await application.events.list())


async def test_genuine_event_is_stored_once(ready: Path, client: httpx.AsyncClient) -> None:
    first = await client.post("/webhooks/github", content=PAYLOAD, headers=_signed(PAYLOAD))
    again = await client.post("/webhooks/github", content=PAYLOAD, headers=_signed(PAYLOAD))
    assert (first.status_code, again.status_code) == (202, 200)
    assert first.json()["event_id"].startswith("evt_")
    assert again.json() == {"event_id": None}
    assert await _stored(ready) == 1


async def test_event_of_an_unknown_repository_is_accepted(
    ready: Path, client: httpx.AsyncClient
) -> None:
    body = PAYLOAD.replace(b"Owner/app", b"Owner/other")
    answer = await client.post("/webhooks/github", content=body, headers=_signed(body))
    assert answer.status_code == 202
    assert await _stored(ready) == 1


async def test_event_without_a_use_is_answered_and_forgotten(
    ready: Path, client: httpx.AsyncClient
) -> None:
    for event in ("ping", "push"):
        headers = _signed(PAYLOAD, event=event)
        answer = await client.post("/webhooks/github", content=PAYLOAD, headers=headers)
        assert (answer.status_code, answer.json()) == (200, {"event_id": None})
    assert await _stored(ready) == 0


async def test_forged_request_is_refused_and_leaves_nothing(
    ready: Path, client: httpx.AsyncClient, log: io.StringIO
) -> None:
    altered = PAYLOAD.replace(b"Export fails", b"Export works")
    for headers in (_signed(PAYLOAD), {"X-GitHub-Event": "issues"}):
        answer = await client.post("/webhooks/github", content=altered, headers=headers)
        assert answer.status_code == 401
        error = answer.json()
        assert error["code"] == "AUTHENTICATION_REQUIRED"
        assert error["retryable"] is False
        assert error["details"] == {}
        assert error["correlation_id"] in log.getvalue()
    assert await _stored(ready) == 0


@pytest.mark.parametrize(("body", "status"), [(b"{", 400), (b"x" * (BODY_LIMIT + 1), 413)])
async def test_unreadable_event_is_refused(
    ready: Path, client: httpx.AsyncClient, body: bytes, status: int
) -> None:
    answer = await client.post("/webhooks/github", content=body, headers=_signed(body))
    assert (answer.status_code, answer.json()["code"]) == (status, "EVENT_INVALID")
    assert await _stored(ready) == 0


async def test_nothing_else_is_offered(client: httpx.AsyncClient) -> None:
    for method, path in (
        ("POST", "/webhooks/gitlab"),
        ("GET", "/docs"),
        ("GET", "/openapi.json"),
        ("GET", "/"),
    ):
        assert (await client.request(method, path)).status_code == 404
    assert (await client.get("/webhooks/github")).status_code == 405


async def test_secret_and_content_stay_out_of_logs_and_answers(
    ready: Path, client: httpx.AsyncClient, log: io.StringIO
) -> None:
    good = await client.post("/webhooks/github", content=PAYLOAD, headers=_signed(PAYLOAD))
    bad = await client.post("/webhooks/github", content=b"{}", headers=_signed(PAYLOAD))
    assert good.json()["event_id"] in log.getvalue()
    for text in (good.text, bad.text, log.getvalue()):
        assert SECRET not in text
        assert "Export fails" not in text
    for file in (ready.parent / "var").iterdir():
        assert SECRET.encode() not in file.read_bytes()


def _free_port() -> int:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        return listener.getsockname()[1]


@pytest.fixture
def server(ready: Path) -> Iterator[tuple[subprocess.Popen[str], str]]:
    """A server in a process of its own, and its address."""
    port = _free_port()
    environment = {
        **os.environ,
        "MANDOR_GITHUB_WEBHOOK_SECRET": SECRET,
        "MANDOR_SERVER__PORT": str(port),
    }
    command = [MANDOR, "--config", ready, "server", "run"]
    process = subprocess.Popen(command, env=environment, stderr=subprocess.PIPE, text=True)
    assert process.stderr is not None
    assert json.loads(process.stderr.readline())["event"] == "server_started"
    yield process, f"http://127.0.0.1:{port}"
    process.kill()
    process.communicate()


def _post(address: str) -> int:
    headers = {**_signed(PAYLOAD), "Content-Type": "application/json"}
    request = urllib.request.Request(f"{address}/webhooks/github", PAYLOAD, headers)
    try:
        return urllib.request.urlopen(request, timeout=10).status
    except urllib.error.HTTPError as error:
        return error.code


@pytest.mark.parametrize("number", [signal.SIGTERM, signal.SIGINT])
def test_server_ends_cleanly(
    ready: Path, server: tuple[subprocess.Popen[str], str], number: int
) -> None:
    process, address = server
    assert _post(address) == 202
    process.send_signal(number)
    _, log = process.communicate(timeout=20)
    assert process.returncode == 0
    entries: list[dict[str, Any]] = [json.loads(line) for line in log.splitlines()]
    assert [entry["event"] for entry in entries] == ["event_received", "server_stopped"]
    # The last connection removes these files when it is closed.
    assert not list((ready.parent / "var").glob("mandor.db-*"))


def test_server_refuses_to_start_without_a_secret(
    ready: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("MANDOR_GITHUB_WEBHOOK_SECRET")
    result = CliRunner().invoke(app, ["--config", str(ready), "server", "run"])
    assert result.exit_code == 1
    assert result.stderr.startswith("CONFIG_INVALID: MANDOR_GITHUB_WEBHOOK_SECRET is not set")


def test_occupied_port_is_named(ready: Path) -> None:
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        ready.write_text(ready.read_text().replace("port: 8000", f"port: {port}"))
        result = CliRunner().invoke(app, ["--config", str(ready), "server", "run"])
    assert result.exit_code == 1
    assert result.stderr.startswith(f"CONFIG_INVALID: cannot listen on 127.0.0.1, port {port}: ")


def test_other_commands_do_not_load_the_server() -> None:
    source = (
        "import sys; from mandor.cli.main import app; import mandor.app; "
        "print([name for name in ('fastapi', 'uvicorn') if name in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True)
    assert done.stdout == "[]\n"
