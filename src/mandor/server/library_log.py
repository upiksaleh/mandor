import logging
import traceback
from collections.abc import Generator
from contextlib import contextmanager

from structlog.typing import FilteringBoundLogger


class _Forward(logging.Handler):
    """Passes on where an exception came from, but not its text, which may quote a request."""

    def __init__(self, log: FilteringBoundLogger) -> None:
        super().__init__(logging.WARNING)
        self._log = log

    def emit(self, record: logging.LogRecord) -> None:
        kind, _, trace = record.exc_info or (None, None, None)
        frames = traceback.extract_tb(trace)
        # OAuth libraries can quote upstream responses, including credentials.
        auth = record.name.startswith(("fastmcp.server.auth", "mcp.server.auth", "authlib"))
        self._log.log(
            record.levelno,
            "library_message",
            logger=record.name,
            message="authentication warning" if auth else record.getMessage().strip(),
            error=kind.__name__ if kind else None,
            at=f"{frames[-1].filename}:{frames[-1].lineno}" if frames else None,
        )


@contextmanager
def libraries_log_to(log: FilteringBoundLogger) -> Generator[None]:
    """Write warnings and errors of the libraries in the format of mandor, one per line."""
    # FastMCP brings handlers that draw boxes for people.
    own = logging.getLogger("fastmcp")
    own.handlers.clear()
    own.propagate = True
    handler = _Forward(log)
    logging.getLogger().addHandler(handler)
    try:
        yield
    finally:
        logging.getLogger().removeHandler(handler)
