from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime

InputValue = str | int | float | bool


@dataclass(frozen=True, slots=True, kw_only=True)
class PromptSnapshot:
    """Everything a runner needs, fixed at the start. Later edits of the files do not matter."""

    operation_id: str
    prompt: str
    prompt_digest: str
    inputs: Mapping[str, InputValue]
    workflow_version: int
    workflow_digest: str
    template: str
    template_version: int
    template_digest: str
    profile_version: int
    profile_digest: str
    command: tuple[str, ...]
    env: tuple[str, ...]
    timeout_minutes: int
    engine: str
    engine_workflow: str | None = None
    engine_definition: str | None = None
    """What the engine runs instead of `command`, when it has workflows of its own."""


@dataclass(frozen=True, slots=True, kw_only=True)
class IdempotencyRecord:
    """Remembers which operation a key started, and for which request."""

    key: str
    request_digest: str
    operation_id: str
    created_at: datetime
