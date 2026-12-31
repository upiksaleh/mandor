from dataclasses import replace
from datetime import timedelta

from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.events.model import WorkItem
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.merging.model import Decision, Entry, Queue, decide, updated
from mandor.core.operations.start import OperationStart, StartOperation
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.core.workflows.model import DefinitionLoader
from mandor.sdk.code_host import CodeHost
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.merging import PullFacts
from mandor.sdk.runner import Runner


class MergeService:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        clock: Clock,
        ids: IdGenerator,
        queues: tuple[Queue, ...],
        host: CodeHost,
        runner: Runner,
        start: OperationStart,
        definitions: DefinitionLoader,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids
        self.queues = queues
        self._host = host
        self._runner = runner
        self._start = start
        self._definitions = definitions

    def queue(self, project: str | None, repository: str | None) -> Queue:
        matches = [
            q
            for q in self.queues
            if (not project or q.project == project)
            and (not repository or q.repository == repository)
        ]
        if not matches:
            raise MandorError(
                ErrorCode.PUBLISH_POLICY_BLOCKED, "no merge queue configured for this repository"
            )
        if len(matches) != 1:
            raise MandorError(
                ErrorCode.REPOSITORY_REQUIRED,
                "choose a merge queue with --project and --repository",
            )
        return matches[0]

    async def summary(self) -> list[dict[str, object]]:
        """Read the local merge queue without contacting the code host."""
        async with self._unit_of_work() as uow:
            result: list[dict[str, object]] = []
            for queue in self.queues:
                for entry in await uow.merges.entries(queue.ref):
                    if entry.state not in ("merged", "removed"):
                        result.append(
                            {"repository": queue.ref, "number": entry.number, "state": entry.state}
                        )
            return result

    async def _read(self, queue: Queue, number: int) -> PullFacts:
        return await self._host.pull_facts(
            queue.ref,
            number,
            files=any(r.paths for r in queue.enter_when),
            labels=any(r.label for r in queue.enter_when),
        )

    async def list(self, queue: Queue) -> tuple[bool, list[str]]:
        async with self._unit_of_work() as uow:
            entries = {e.number: e for e in await uow.merges.entries(queue.ref)}
            paused = await uow.merges.paused(queue.ref)
        lines: list[str] = []
        numbers = await self._host.open_pulls(queue.ref, queue.base)
        for number in dict.fromkeys([*entries, *numbers]):
            entry = entries.get(number)
            if entry and (entry.state == "merged" or number not in numbers):
                reason = entry.reason
            else:
                pull = await self._read(queue, number)
                current = updated(entry, pull) if entry and entry.state != "removed" else None
                result = decide(
                    queue,
                    pull,
                    manual=bool(current and current.manual),
                    inherited=current.inherited if current else (),
                )
                reason = result.reason
                if entry and entry.state == "removed":
                    reason = f"{entry.reason}. Current head: {reason}"
            status = f"{entry.state}  {entry.operation_id}" if entry else "outside"
            lines.append(f"#{number}  {status}  {reason}")
        return paused, lines

    async def pause(self, queue: Queue, paused: bool, caller: Caller) -> None:
        async with self._unit_of_work() as uow:
            await uow.merges.pause(queue.ref, paused)
            self._audit(uow, queue, caller, "pause_merge", "paused" if paused else "resumed")
            await uow.commit()

    async def remove(self, queue: Queue, number: int, caller: Caller) -> Entry:
        async with self._unit_of_work() as uow:
            entry = await uow.merges.find(queue.ref, number)
            if not entry or entry.state in ("removed", "merged"):
                raise MandorError(ErrorCode.RESOURCE_NOT_FOUND, f"#{number} is not queued")
            entry = replace(entry, state="removed", reason="removed by operator")
            await uow.merges.save(entry)
            self._audit(uow, queue, caller, "remove_merge", "removed", entry)
            await uow.commit()
            return entry

    async def add(self, queue: Queue, number: int, caller: Caller) -> Entry:
        pull = await self._read(queue, number)
        result = decide(queue, pull, manual=True)
        if not result.allowed:
            raise MandorError(ErrorCode.PUBLISH_POLICY_BLOCKED, result.reason)
        result = replace(result, evidence=decide(queue, pull).evidence)
        entry = await self._enter(queue, pull, result, caller, manual=True)
        if not entry:
            raise MandorError(
                ErrorCode.PUBLISH_POLICY_BLOCKED, "the previous attempt is still being settled"
            )
        return entry

    async def discover(self, queue: Queue, caller: Caller) -> None:
        """Consider open pull requests again, including reviews and labels that changed."""
        if not queue.enter_when:
            return
        async with self._unit_of_work() as uow:
            active = {e.number for e in await uow.merges.entries(queue.ref) if e.state != "removed"}
        for number in await self._host.open_pulls(queue.ref, queue.base):
            if number not in active:
                pull = await self._read(queue, number)
                result = decide(queue, pull)
                if result.allowed:
                    await self._enter(queue, pull, result, caller)

    async def _enter(
        self,
        queue: Queue,
        pull: PullFacts,
        result: Decision,
        caller: Caller,
        *,
        manual: bool = False,
    ) -> Entry | None:
        async with self._unit_of_work() as uow:
            old = await uow.merges.find(queue.ref, pull.number)
            if old:
                if old.state == "merged" or old.notify:
                    return None
                if old.state != "removed":
                    return old
                if not manual and (old.evidence == result.evidence and old.head == pull.head):
                    return None
            entry = Entry(
                ref=queue.ref,
                number=pull.number,
                head=pull.head,
                entered=self._clock.now(),
                operation_id=self._ids.new(IdPrefix.ACTION),
                reason=result.reason,
                manual=manual,
                evidence=result.evidence,
            )
            await uow.merges.save(entry)
            self._audit(uow, queue, caller, "add_merge", "waiting", entry)
            await uow.commit()
            return entry

    def _audit(
        self,
        uow: UnitOfWork,
        queue: Queue,
        caller: Caller,
        command: str,
        result: str,
        entry: Entry | None = None,
        actor: str | None = None,
    ) -> None:
        uow.audit.add(
            AuditRecord(
                audit_id=self._ids.new(IdPrefix.AUDIT),
                occurred_at=self._clock.now(),
                requester=caller.requester,
                correlation_id=caller.correlation_id,
                project=queue.project,
                repository=queue.repository,
                command=command,
                result=result,
                operation_id=entry.operation_id if entry else self._ids.new(IdPrefix.ACTION),
                policy_decision=entry.reason if entry else "operator request",
                input_summary=f"{queue.ref}#{entry.number}" if entry else queue.ref,
                input_reference=entry.head if entry else None,
                effective_actor=actor,
            )
        )

    async def advance(self, queue: Queue, caller: Caller) -> None:
        """Do at most one branch update or merge. No network call holds a transaction."""
        async with self._unit_of_work() as uow:
            if await uow.merges.paused(queue.ref):
                return
            entries = await uow.merges.entries(queue.ref)
        entry = next((e for e in entries if e.state not in ("removed", "merged")), None)
        if not entry:
            await self.discover(queue, caller)
            async with self._unit_of_work() as uow:
                entries = await uow.merges.entries(queue.ref)
            entry = next((e for e in entries if e.state not in ("removed", "merged")), None)
        if entry:
            await self._advance_one(queue, entry, caller)
        # A broken notification must not hold up the next pull request.
        for old in entries:
            if old.notify:
                await self._report(queue, old, await self._read(queue, old.number), caller)

    async def _advance_one(self, queue: Queue, entry: Entry, caller: Caller) -> None:
        pull = await self._read(queue, entry.number)
        actor = f"github:{pull.bot}"
        if pull.merged:
            await self._save(queue, entry, replace(entry, state="merged"), caller, "merge", actor)
            return
        current = updated(entry, pull)
        decision = decide(queue, pull, manual=current.manual, inherited=current.inherited)
        now = self._clock.now()
        reason = decision.reason
        workflow = None
        if decision.failed:
            workflow = queue.on_failure
        elif decision.allowed:
            current = replace(
                current, reason=reason, evidence=decision.evidence or current.evidence
            )
            if pull.behind and pull.mergeable and not pull.expected_tree:
                # The host's trial merge can lag behind the base ref too.
                async with self._unit_of_work() as uow:
                    project = await uow.projects.find(queue.project)
                if not project or not project.active:
                    return
                tree = await self._runner.merge_tree(
                    project.repository(queue.repository), pull.branch, pull.head, pull.base
                )
                pull = replace(pull, mergeable=tree is not None, expected_tree=tree or "")
            if pull.mergeable is False:
                reason, workflow = f"conflict with {queue.base}", queue.on_conflict
            elif (
                current.since
                and now - current.since >= timedelta(minutes=60)
                and (decision.pending or pull.mergeable is None)
            ):
                reason, workflow = "checks did not finish within 60 minutes", queue.on_failure
            elif pull.mergeable is None:
                waiting = replace(
                    current, since=current.since or now, reason="waiting for the trial merge"
                )
                await self._save(queue, entry, waiting, caller, "check_merge", actor)
                return
            elif pull.behind:
                if (
                    current.state == "updating"
                    and current.since
                    and now - current.since < timedelta(minutes=1)
                ):
                    return
                updating = replace(
                    current,
                    state="updating",
                    since=now,
                    base=pull.base,
                    expected_tree=pull.expected_tree,
                )
                if await self._save(queue, entry, updating, caller, "update_branch", actor):
                    await self._host.update_branch(queue.ref, pull.number, pull.head)
                return
            else:
                checking = replace(
                    current, state="checking", since=current.since or now, base=pull.base
                )
                if (
                    not await self._save(queue, entry, checking, caller, "check_merge", actor)
                    or decision.pending
                ):
                    return
                await self._merge(queue, checking, pull, caller)
                return
        removed = replace(
            current, state="removed", reason=reason, notify=not pull.closed, workflow=workflow
        )
        if (
            await self._save(queue, entry, removed, caller, "remove_merge", actor)
            and removed.notify
        ):
            await self._report(queue, removed, pull, caller)

    async def _merge(self, queue: Queue, entry: Entry, checked: PullFacts, caller: Caller) -> None:
        pull = await self._read(queue, entry.number)
        if (
            (pull.head, pull.base) != (checked.head, checked.base)
            or pull.behind
            or not pull.mergeable
        ):
            return
        result = decide(queue, pull, manual=entry.manual, inherited=entry.inherited)
        if not result.allowed or result.pending:
            return
        actor = f"github:{pull.bot}"
        attempt = replace(entry, reason=result.reason, evidence=result.evidence)
        if not await self._save(queue, entry, attempt, caller, "merge", actor, started=True):
            return
        if await self._host.merge(queue.ref, pull, queue.method):
            await self._save(
                queue, attempt, replace(attempt, state="merged"), caller, "merge", actor
            )

    async def _save(
        self,
        queue: Queue,
        old: Entry,
        new: Entry,
        caller: Caller,
        command: str,
        actor: str,
        *,
        started: bool = False,
    ) -> bool:
        async with self._unit_of_work() as uow:
            if await uow.merges.find(queue.ref, old.number) != old:
                return False
            if new.state != "merged" and await uow.merges.paused(queue.ref):
                return False
            if new != old or started:
                await uow.merges.save(new)
                self._audit(
                    uow, queue, caller, command, "started" if started else new.state, new, actor
                )
                await uow.commit()
            return True

    async def _report(self, queue: Queue, entry: Entry, pull: PullFacts, caller: Caller) -> None:
        actor = f"github:{pull.bot}"
        await self._host.status_comment(
            queue.ref,
            pull.number,
            entry.operation_id,
            f"Removed from the merge queue: {entry.reason}.",
            "bot",
        )
        if entry.workflow and not pull.closed and not pull.fork and pull.head == entry.head:
            await self._repair(queue, entry, pull, caller, entry.workflow)
        await self._save(queue, entry, replace(entry, notify=False), caller, "merge_status", actor)

    async def _repair(
        self, queue: Queue, entry: Entry, pull: PullFacts, caller: Caller, workflow: str
    ) -> None:
        reference = f"{queue.ref}#{pull.number}"
        async with self._unit_of_work() as uow:
            project = await uow.projects.find(queue.project)
            if not project or not project.active:
                return
            item = await uow.work_items.find_by_ref(project.project_id, "github", reference)
            if not item:
                item = WorkItem(
                    work_item_id=self._ids.new(IdPrefix.WORK_ITEM),
                    project_id=project.project_id,
                    provider="github",
                    external_ref=reference,
                    title=pull.title,
                    url=pull.url,
                )
            await uow.work_items.save(replace(item, branch=pull.branch))
            await uow.commit()
        definitions = await self._definitions()
        prompt = definitions.prompts[definitions.workflow(workflow).prompt]
        inputs = {
            "pull_request": reference,
            "title": pull.title,
            "checks": entry.reason,
            "task": f"{reference}: {entry.reason}",
            "default_branch": queue.base,
        }
        command = StartOperation(
            project=queue.project,
            repository=queue.repository,
            workflow=workflow,
            inputs={f.name: inputs[f.name] for f in prompt.inputs if f.name in inputs},
            work_item_id=item.work_item_id,
            idempotency_key=f"merge:{entry.operation_id}/{workflow}",
            outsider=None if pull.author == pull.bot or pull.trusted else f"github:{pull.author}",
        )
        await self._start.start(command, caller)
