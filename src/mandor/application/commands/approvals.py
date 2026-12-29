from dataclasses import dataclass


@dataclass(frozen=True, slots=True, kw_only=True)
class DecideApproval:
    """Approve or reject. `evidence` is the digest of what the approver was shown, if anything."""

    approval_id: str
    approve: bool
    channel: str
    requester: str
    correlation_id: str
    evidence: str | None = None
