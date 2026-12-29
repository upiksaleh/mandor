from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Caller:
    """Who asks for something, and the ID that connects everything that follows from it."""

    requester: str
    correlation_id: str
