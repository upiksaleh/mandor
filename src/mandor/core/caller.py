from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class Caller:
    """Who asks for something, and the ID that connects everything that follows from it."""

    requester: str
    correlation_id: str
    agent: str | None = None
    """Set when an agent asks, which may do less than an operator."""
    remote_account: str | None = None
    """Verified account that asked through remote MCP, if any."""


def agent_caller(agent: str, correlation_id: str) -> Caller:
    return Caller(f"agent:{agent}", correlation_id, agent)
