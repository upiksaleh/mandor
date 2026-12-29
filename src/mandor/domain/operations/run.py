from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True, kw_only=True)
class OperationRun:
    """How far running an operation got. Resuming it continues from here.

    The worker that holds `lease_token` is the only one that may report on the operation. The
    token is only removed once nothing of the run is left, so a leftover can always be found.
    """

    operation_id: str
    lease_token: str | None = None
    lease_expires_at: datetime | None = None
    base_commit: str | None = None
    """Commit the worktree started from. The agent never runs before this is stored."""
    setup_done: bool = False
    pid: int | None = None
    process_started: str | None = None
    engine_run_id: str | None = None
    """The run of the workflow engine. A new one replaces it when it cannot be continued."""
