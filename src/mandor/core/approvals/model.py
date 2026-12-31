from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime, timedelta
from enum import StrEnum
from typing import Protocol

from mandor.core.operations.model import (
    Operation,
)
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.workflow_engine import Gate

LIFETIME = timedelta(days=7)


class ApprovalState(StrEnum):
    PENDING = "pending"
    APPROVED = "approved"
    REJECTED = "rejected"
    EXPIRED = "expired"
    CANCELLED = "cancelled"


@dataclass(frozen=True, slots=True, kw_only=True)
class Approval:
    """A decision an operation waits for. It leaves `pending` exactly once.

    Without a `gate`, it is about starting the operation at all. `evidence` is the digest of
    what the approver was shown.
    """

    approval_id: str
    operation_id: str
    requester: str
    created_at: datetime
    expires_at: datetime
    reason: str | None = None
    """Why mandor asks, when the workflow alone does not say so."""
    gate: Gate | None = None
    state: ApprovalState = ApprovalState.PENDING
    approver: str | None = None
    channel: str | None = None
    decided_at: datetime | None = None
    evidence: str | None = None
    displayed_at: datetime | None = None


def request_approval(
    approval_id: str,
    operation: Operation,
    at: datetime,
    *,
    gate: Gate | None = None,
    reason: str | None = None,
) -> Approval:
    return Approval(
        approval_id=approval_id,
        operation_id=operation.operation_id,
        requester=operation.requester,
        created_at=at,
        expires_at=at + LIFETIME,
        reason=reason,
        gate=gate,
    )


def settle(
    approval: Approval,
    state: ApprovalState,
    at: datetime,
    *,
    approver: str | None = None,
    channel: str | None = None,
    evidence: str | None = None,
) -> Approval:
    """The only way to change an approval, and it works once."""
    if approval.state is not ApprovalState.PENDING:
        raise already_settled(approval)
    if state is ApprovalState.PENDING:
        raise ValueError("settling an approval needs a final state")
    return replace(
        approval,
        state=state,
        decided_at=at,
        approver=approver,
        channel=channel,
        evidence=evidence,
    )


def already_settled(approval: Approval) -> MandorError:
    return MandorError(
        ErrorCode.STATE_TRANSITION_INVALID,
        f"approval {approval.approval_id} is no longer pending",
        details={"approval": approval.approval_id},
    )


def approval_not_found(approval_id: str) -> MandorError:
    return MandorError(
        ErrorCode.APPROVAL_NOT_FOUND,
        f"no approval {approval_id}",
        details={"approval": approval_id},
    )


class ApprovalRepository(Protocol):
    def add(self, approval: Approval) -> None: ...

    async def find(self, approval_id: str) -> Approval | None: ...

    async def latest(self, operation_id: str) -> Approval | None:
        """Return the one asked for last. Only that one can be pending."""
        ...

    async def pending(self, expired_at: datetime | None = None) -> Sequence[Approval]:
        """Return the oldest first, or only those that are too old at `expired_at`."""
        ...

    async def save(self, approval: Approval) -> None:
        """Store a decision. Raises `STATE_TRANSITION_INVALID` when there already is one."""
        ...
