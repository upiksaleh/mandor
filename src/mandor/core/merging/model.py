from collections.abc import Sequence
from dataclasses import dataclass, replace
from datetime import datetime
from fnmatch import fnmatchcase
from typing import Literal, Protocol

from mandor.sdk.merging import PullFacts


@dataclass(frozen=True, slots=True)
class Condition:
    approved_by: int | tuple[str, ...] | None = None
    label: str | None = None
    paths: tuple[str, ...] = ()


@dataclass(frozen=True, slots=True, kw_only=True)
class Queue:
    project: str
    repository: str
    ref: str
    base: str
    operators: tuple[str, ...]
    enter_when: tuple[Condition, ...]
    method: str
    checks: Literal["all"] | tuple[str, ...]
    on_conflict: str | None = None
    on_failure: str | None = None


@dataclass(frozen=True, slots=True, kw_only=True)
class Entry:
    ref: str
    number: int
    operation_id: str
    entered: datetime
    head: str
    reason: str
    state: str = "waiting"
    manual: bool = False
    evidence: str = ""
    since: datetime | None = None
    base: str = ""
    expected_tree: str = ""
    inherited: tuple[str, ...] = ()
    notify: bool = False
    workflow: str | None = None


class MergeRepository(Protocol):
    async def entries(self, ref: str) -> Sequence[Entry]: ...
    async def find(self, ref: str, number: int) -> Entry | None: ...
    async def save(self, entry: Entry) -> None: ...
    async def paused(self, ref: str) -> bool: ...
    async def pause(self, ref: str, paused: bool) -> None: ...


@dataclass(frozen=True, slots=True)
class Decision:
    reason: str
    allowed: bool = False
    pending: bool = False
    failed: bool = False
    evidence: str = ""


def _matches(path: str, pattern: str) -> bool:
    part, _, rest = pattern.partition("/")
    name, _, tail = path.partition("/")
    if part == "**":
        return not rest or _matches(path, rest) or bool(tail and _matches(tail, pattern))
    return fnmatchcase(name, part) and (
        (not tail and not rest) or bool(tail and rest and _matches(tail, rest))
    )


def _login(name: str) -> str:
    return name.casefold().removeprefix("github:")


def decide(
    queue: Queue, pull: PullFacts, *, manual: bool = False, inherited: tuple[str, ...] = ()
) -> Decision:
    if pull.closed or pull.merged:
        return Decision("already merged" if pull.merged else "closed")
    if pull.target != queue.base:
        return Decision(f"does not target {queue.base}")
    if pull.fork:
        return Decision("branch is in a fork")
    if pull.draft:
        return Decision("draft pull request")

    latest = {
        _login(who): (state, sha, key)
        for who, state, sha, key in pull.reviews
        if state in ("APPROVED", "CHANGES_REQUESTED", "DISMISSED")
    }
    if any(state == "CHANGES_REQUESTED" for state, _, _ in latest.values()):
        return Decision("changes requested")
    approvals = {
        who: key
        for who, (state, sha, key) in latest.items()
        if state == "APPROVED" and sha in (pull.head, *inherited)
    }
    operators = {_login(name) for name in queue.operators}
    bots = {name: _login(login) for name, login in pull.bots}
    trusted = operators | {_login(pull.bot), *bots.values()}
    labels = {name.casefold(): key for name, who, key in pull.labels if _login(who) in trusted}
    reasons: list[str] = []
    evidence: list[str] = []
    reason = "manual request"
    if not manual:
        for index, rule in enumerate(queue.enter_when, 1):
            evidence = []
            met: list[str] = []
            required = rule.approved_by
            if required:
                names = (
                    operators
                    if isinstance(required, int)
                    else {bots.get(name, _login(name)) for name in required}
                )
                count = required if isinstance(required, int) else len(names)
                approved = names.intersection(approvals)
                if len(approved) < count:
                    needed = (
                        f"{count} operator(s)"
                        if isinstance(required, int)
                        else ", ".join(sorted(names))
                    )
                    reasons.append(f"need approvals from {needed} for this commit")
                    continue
                met.append("approved by " + ", ".join(sorted(approved)))
                evidence.extend(f"review {approvals[name]}" for name in sorted(approved))
            if rule.label:
                label = labels.get(rule.label.casefold())
                if label is None:
                    reasons.append(f"need trusted label {rule.label}")
                    continue
                met.append(f"trusted label {rule.label}")
                evidence.append(f"label {label}")
            if rule.paths:
                if not pull.files or not all(
                    any(_matches(path, pat) for pat in rule.paths) for path in pull.files
                ):
                    reasons.append(f"files outside {rule.paths} or incomplete file list")
                    continue
                met.append("only " + ", ".join(rule.paths))
                evidence.append(pull.head)
            reason = f"enter_when[{index}] " + " and ".join(met)
            break
        else:
            return Decision(" or ".join(reasons) or "manual request required")

    proof = ", ".join(evidence)
    failed = [
        name
        for name, result in pull.checks
        if result not in ("success", "pending", "neutral", "skipped")
    ]
    if failed:
        return Decision(f"failed checks: {', '.join(failed)}", failed=True, evidence=proof)
    required_checks = queue.checks
    names_seen = {name for name, result in pull.checks if result == "success"}
    missing = not names_seen if required_checks == "all" else not set(required_checks) <= names_seen
    if missing or any(
        result == "pending" or (required_checks == "all" and result != "success")
        for _, result in pull.checks
    ):
        return Decision(f"{reason}, waiting for checks", True, pending=True, evidence=proof)
    return Decision(reason, True, evidence=proof)


def updated(entry: Entry, pull: PullFacts) -> Entry:
    """Only an outstanding queue update may carry approval across a change of head."""
    if pull.head == entry.head:
        return entry
    ours = (
        entry.state == "updating"
        and entry.expected_tree
        and pull.parents == (entry.head, entry.base)
        and pull.tree == entry.expected_tree
    )
    return replace(
        entry,
        head=pull.head,
        state="waiting",
        since=None,
        expected_tree="",
        manual=bool(ours and entry.manual),
        inherited=(*entry.inherited, entry.head) if ours else (),
    )
