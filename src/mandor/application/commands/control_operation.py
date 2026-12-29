from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class CancelOperation:
    operation_id: str
    requester: str
    correlation_id: str


@dataclass(frozen=True, slots=True, kw_only=True)
class ResumeOperation:
    """Queue a failed operation again, with the same snapshot and worktree."""

    operation_id: str
    requester: str
    correlation_id: str
