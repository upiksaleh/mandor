from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class PublishOperation:
    """Push the work of an operation. Asking for it is the approval."""

    operation_id: str
    message: str | None
    requester: str
    correlation_id: str
