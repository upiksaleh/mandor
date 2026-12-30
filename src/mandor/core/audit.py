from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from typing import Protocol


@dataclass(frozen=True, slots=True, kw_only=True)
class AuditRecord:
    """Who did what, and why it was allowed.

    Raw input is never stored: `input_reference` is its digest and `input_summary` a
    short description that is safe to show.
    """

    audit_id: str
    occurred_at: datetime
    requester: str
    command: str
    result: str
    correlation_id: str
    operation_id: str | None = None
    agent: str | None = None
    runner: str | None = None
    project: str | None = None
    repository: str | None = None
    effective_actor: str | None = None
    input_reference: str | None = None
    input_summary: str | None = None
    policy_decision: str | None = None
    prompt_version: str | None = None
    workflow_version: str | None = None
    resource_provider: str | None = None
    resource_kind: str | None = None
    desired_digest: str | None = None
    observed_digest: str | None = None
    change_plan: str | None = None
    error: str | None = None


class AuditLog(Protocol):
    """Append-only: there is deliberately no way to change or remove a record."""

    def add(self, record: AuditRecord) -> None: ...

    async def list(self) -> Sequence[AuditRecord]:
        """Return every record, oldest first."""
        ...

    async def of_operation(self, operation_id: str) -> Sequence[AuditRecord]: ...

    async def of_request(self, correlation_id: str) -> Sequence[AuditRecord]: ...
