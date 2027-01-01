"""The HTTP side of mandor: webhooks from elsewhere, and requests of agents."""

import asyncio
import socket
from collections.abc import Callable, Mapping
from typing import Any

import fastmcp
import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from structlog.typing import FilteringBoundLogger

from mandor.app import Application
from mandor.core.agents.model import AgentManifest
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import EventSource
from mandor.server.agent_requests import AgentRequests
from mandor.server.api import agent_api, caller_of
from mandor.server.errors import answer_with
from mandor.server.gate import WEBHOOKS, TokenGate
from mandor.server.library_log import libraries_log_to
from mandor.server.mcp import add_tools
from mandor.server.poller import Poller
from mandor.server.remote import RemoteMCP, RemoteRoutes
from mandor.version import VERSION

BODY_LIMIT = 25 * 1024 * 1024
_SHUTDOWN_SECONDS = 10


def create_app(
    application: Application,
    sources: Mapping[str, EventSource],
    ids: IdGenerator,
    log: FilteringBoundLogger,
    read_manifest: Callable[[bytes], AgentManifest],
    manifest_schema: Mapping[str, Any],
    remote: RemoteMCP | None = None,
) -> FastAPI:
    # Neither MCP server changes tools while running. A subscription would delay shutdown.
    fastmcp.settings.enable_subscriptions_listen = False
    requests = AgentRequests(application, read_manifest, log)
    external = remote.serve(requests, application.agents, ids) if remote else None
    # What the server offers is not for everybody to read.
    app = FastAPI(
        title="mandor",
        version=VERSION,
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=external.lifespan if external else None,
    )
    app.add_middleware(TokenGate, agents=application.agents, ids=ids, log=log)
    if external and remote:
        app.add_middleware(RemoteRoutes, remote=external, origin=remote.origin)
    app.include_router(agent_api(requests))
    add_tools(app, requests, manifest_schema)

    @app.exception_handler(MandorError)
    async def refuse(request: Request, error: MandorError) -> JSONResponse:
        return answer_with(error, caller_of(request).correlation_id)

    @app.post(WEBHOOKS + "{source}")
    async def receive(source: str, request: Request) -> JSONResponse:
        """Store an event and answer. Deciding what comes of it is up to the worker."""
        if source not in sources:
            return JSONResponse({"detail": "Not Found"}, 404)
        correlation_id = ids.new(IdPrefix.CORRELATION)
        bound = log.bind(source=source, correlation_id=correlation_id)
        body = await _read(request)
        try:
            if body is None:
                raise MandorError(ErrorCode.EVENT_INVALID, "the body is larger than 25 MB")
            incoming = await sources[source].receive(request.headers, body)
        except MandorError as error:
            bound.warning("webhook_refused", error=error.code, reason=error.message)
            return answer_with(error, correlation_id, status=413 if body is None else None)
        if incoming is None:
            return JSONResponse({"event_id": None})
        event = await application.events.receive(source, incoming, correlation_id)
        if event is None:
            return JSONResponse({"event_id": None})
        bound.info("event_received", event_id=event.event_id, event_type=event.event_type)
        return JSONResponse({"event_id": event.event_id}, 202)

    return app


async def _read(request: Request) -> bytes | None:
    """Return the body, or `None` as soon as it is too large to be genuine."""
    body = bytearray()
    async for part in request.stream():
        body += part
        if len(body) > BODY_LIMIT:
            return None
    return bytes(body)


def listen(host: str, port: int) -> socket.socket:
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        return socket.create_server((host, port), family=family)
    except OSError as error:
        # Python adds the address in its own notation.
        reason = str(error.strerror).partition(" (while")[0]
        raise MandorError(
            ErrorCode.CONFIG_INVALID,
            f"cannot listen on {host}, port {port}: {reason}; change `server` in the configuration",
        ) from error


class HttpServer:
    def __init__(
        self, app: FastAPI, listener: socket.socket, poller: Poller, log: FilteringBoundLogger
    ) -> None:
        self._app = app
        self._listener = listener
        self._poller = poller
        self._log = log

    async def run(self) -> None:
        """Answer requests and ask for events until SIGINT or SIGTERM."""
        config = uvicorn.Config(
            self._app,
            log_config=None,
            access_log=False,
            # The other modes go on without MCP when it cannot start.
            lifespan="on",
            server_header=False,
            timeout_graceful_shutdown=_SHUTDOWN_SECONDS,
        )
        host, port = self._listener.getsockname()[:2]
        self._log.info("server_started", host=host, port=port)
        with libraries_log_to(self._log):
            async with asyncio.TaskGroup() as tasks:
                asking = tasks.create_task(self._poller.run())
                await uvicorn.Server(config).serve(sockets=[self._listener])
                asking.cancel()
        self._log.info("server_stopped")
