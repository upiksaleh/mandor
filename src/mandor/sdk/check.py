from dataclasses import dataclass
from enum import StrEnum


class CheckStatus(StrEnum):
    OK = "ok"
    WARN = "warn"
    FAIL = "fail"


@dataclass(frozen=True, slots=True)
class CheckResult:
    """One finding. The message of anything but `OK` also says how to fix it."""

    name: str
    status: CheckStatus
    message: str
