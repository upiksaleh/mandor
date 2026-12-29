"""The HTTP side of mandor. So far it only receives webhooks."""

import socket
from collections.abc import Mapping

import uvicorn
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from structlog.typing import FilteringBoundLogger

from mandor.core.events.service import EventService
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import EventSource

BODY_LIMIT = 25 * 1024 * 1024
_SHUTDOWN_SECONDS = 10
_STATUS = {ErrorCode.AUTHENTICATION_REQUIRED: 401, ErrorCode.EVENT_INVALID: 400}


def create_app(
    events: EventService,
    sources: Mapping[str, EventSource],
    ids: IdGenerator,
    log: FilteringBoundLogger,
) -> FastAPI:
    # What the server offers is not for everybody to read.
    app = FastAPI(docs_url=None, redoc_url=None, openapi_url=None)

    @app.post("/webhooks/{source}")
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
            incoming = sources[source].receive(request.headers, body)
        except MandorError as error:
            bound.warning("webhook_refused", error=error.code, reason=error.message)
            status = 413 if body is None else _STATUS.get(error.code, 500)
            return JSONResponse(_describe(error, correlation_id), status)
        if incoming is None:
            return JSONResponse({"event_id": None})
        event = await events.receive(source, incoming, correlation_id)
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


def _describe(error: MandorError, correlation_id: str) -> dict[str, object]:
    return {
        "code": error.code,
        "message": error.message,
        "details": error.details,
        "retryable": error.retryable,
        "correlation_id": correlation_id,
    }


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
    def __init__(self, app: FastAPI, listener: socket.socket, log: FilteringBoundLogger) -> None:
        self._app = app
        self._listener = listener
        self._log = log

    async def run(self) -> None:
        """Answer requests until SIGINT or SIGTERM."""
        config = uvicorn.Config(
            self._app,
            log_config=None,
            access_log=False,
            lifespan="off",
            server_header=False,
            timeout_graceful_shutdown=_SHUTDOWN_SECONDS,
        )
        host, port = self._listener.getsockname()[:2]
        self._log.info("server_started", host=host, port=port)
        await uvicorn.Server(config).serve(sockets=[self._listener])
        self._log.info("server_stopped")
