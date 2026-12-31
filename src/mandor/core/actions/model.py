import hashlib
import json
from dataclasses import asdict, dataclass
from datetime import datetime
from enum import StrEnum
from typing import Protocol

from mandor.core.ids import ENTROPY_BYTES, IdPrefix, format_id
from mandor.sdk.code_host import NewComment, NewIssue, NewItem, NewReview, ReviewRequest, RiskLabel


class ActionKind(StrEnum):
    ISSUE = "issue"
    RISK_LABEL = "risk_label"
    COMMENT = "comment"
    PULL_REQUEST = "pull_request"
    REVIEW = "review"
    REVIEW_REQUEST = "review_request"


class ActionState(StrEnum):
    STARTED = "started"
    """About to be sent. When it stays like this, mandor ended before it knew the outcome."""
    SUCCEEDED = "succeeded"
    FAILED = "failed"


@dataclass(frozen=True, slots=True, kw_only=True)
class ExternalAction:
    """One item at a code host. It is stored before anything is sent there."""

    key: str
    """The same whenever a workflow asks for the same, and hidden in the text of the item."""
    operation_id: str | None
    """The operation whose workflow asked for it, if one did."""
    kind: ActionKind
    repository_id: str
    started_at: datetime
    actor: str | None = None
    """Who the code host shows as the author. Missing when mandor could not even sign in."""
    state: ActionState = ActionState.STARTED
    number: int | None = None
    url: str | None = None


def kind_of(item: NewItem) -> ActionKind:
    if isinstance(item, RiskLabel):
        return ActionKind.RISK_LABEL
    if isinstance(item, ReviewRequest):
        return ActionKind.REVIEW_REQUEST
    if isinstance(item, NewReview):
        return ActionKind.REVIEW
    if isinstance(item, NewIssue):
        return ActionKind.ISSUE
    return ActionKind.COMMENT if isinstance(item, NewComment) else ActionKind.PULL_REQUEST


def action_key(asker: str, repository_id: str, item: NewItem) -> str:
    """Name what an operation asks for, so that asking again finds it instead of making it twice."""
    fields = asdict(item)
    if isinstance(item, NewIssue) and item.parent is None:
        # Keep the keys of issues made before sub-issues were supported.
        del fields["parent"]
    asked = [asker, repository_id, kind_of(item), fields]
    content = hashlib.sha256(json.dumps(asked, sort_keys=True).encode()).digest()
    return format_id(IdPrefix.ACTION, content[:ENTROPY_BYTES])


class ActionRepository(Protocol):
    async def find(self, key: str) -> ExternalAction | None: ...

    async def pull_request_of(self, operation_id: str) -> ExternalAction | None:
        """Return the pull request the workflow of an operation opened last."""
        ...

    async def save(self, action: ExternalAction) -> None: ...
