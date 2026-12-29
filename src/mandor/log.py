import sys

import structlog
from structlog.typing import FilteringBoundLogger


def open_log() -> FilteringBoundLogger:
    """Return a logger that writes one JSON object per line to standard error."""
    return structlog.wrap_logger(
        structlog.PrintLogger(sys.stderr),
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger("info"),
    )
