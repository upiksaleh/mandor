from collections.abc import Mapping
from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class StartOperation:
    """Start a workflow. `inputs` holds text, converted to the types the prompt declares."""

    workflow: str
    inputs: Mapping[str, str]
    idempotency_key: str
    requester: str
    correlation_id: str
    project: str | None = None
    repository: str | None = None
    agent: str | None = None
