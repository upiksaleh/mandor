import json
from collections.abc import Sequence
from contextlib import suppress
from dataclasses import asdict, dataclass, replace

from mandor.core.actions.service import ActionService, Place
from mandor.core.approvals.model import Approval, ApprovalState
from mandor.core.approvals.service import ApprovalService
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.digest import digest
from mandor.core.events.model import Event, EventOutcome, WorkItem
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.merging.service import MergeService
from mandor.core.operations.control import OperationControl
from mandor.core.operations.model import Operation, OperationChange, OperationState
from mandor.core.operations.start import OperationStart, StartOperation
from mandor.core.projects.model import Project, RepositoryBinding
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.core.workflows.model import DefinitionLoader, Trigger
from mandor.core.workflows.prompts import render
from mandor.sdk.code_host import NewComment
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import IncomingEvent

LIST_LIMIT = 20


@dataclass(frozen=True, slots=True)
class ListedEvent:
    event: Event
    project: str | None


class EventService:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        operation_start: OperationStart,
        actions: ActionService,
        definitions: DefinitionLoader,
        clock: Clock,
        ids: IdGenerator,
        approvals: ApprovalService,
        control: OperationControl,
        merges: MergeService,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._operation_start = operation_start
        self._actions = actions
        self._definitions = definitions
        self._clock = clock
        self._ids = ids
        self._approvals = approvals
        self._control = control
        self._merges = merges

    async def list(self) -> Sequence[ListedEvent]:
        """Return the newest events first."""
        async with self._unit_of_work() as uow:
            names = {project.project_id: project.name for project in await uow.projects.list()}
            return [
                ListedEvent(event, names[event.project_id] if event.project_id else None)
                for event in await uow.events.latest(LIST_LIMIT)
            ]

    async def receive(
        self, source: str, incoming: IncomingEvent, correlation_id: str
    ) -> Event | None:
        """Store an event for the worker. Returns `None` when it was delivered before.

        An event nothing can come of is stored as well, so the operator can find out why.
        """
        async with self._unit_of_work() as uow:
            event = await self.store(uow, source, incoming, correlation_id)
            await uow.commit()
        return event

    async def store(
        self, uow: UnitOfWork, source: str, incoming: IncomingEvent, correlation_id: str
    ) -> Event | None:
        """Do what `receive` does, as a part of the transaction of the caller."""
        if await uow.events.is_known(source, incoming.delivery_id):
            return None
        found = _bindings(await uow.projects.list(), source, incoming.repository_ref)
        projects = {project.name: project for project, _ in found}
        project = next(iter(projects.values())) if len(projects) == 1 else None
        refusal = work_item = policy = None
        if incoming.closes:
            work_item = await self._close(uow, project, source, incoming)
            if work_item is None:
                # Most of what is closed in a repository was never work of mandor.
                return None
        else:
            refusal = _refusal(incoming, list(projects))
        if project and not refusal and not work_item:
            if incoming.event_type != "github.issue_comment.created":
                policy = f"{incoming.actor_ref} has a say in {incoming.repository_ref}"
            elif _command(incoming) and _operator(source, incoming.actor_ref, project):
                policy = f"{incoming.actor_ref} is a project operator"
            if policy:
                work_item = await self._save_work_item(uow, project, source, incoming)
        outcomes = (refusal,) if refusal else None if project and not incoming.closes else ()
        event = Event(
            event_id=self._ids.new(IdPrefix.EVENT),
            source=source,
            event_type=incoming.event_type,
            delivery_id=incoming.delivery_id,
            project_id=project.project_id if project else None,
            repository=found[0][1].spec.name if len(found) == 1 else None,
            work_item_id=work_item.work_item_id if work_item else None,
            external_ref=incoming.external_ref,
            actor_ref=incoming.actor_ref,
            occurred_at=incoming.occurred_at,
            received_at=self._clock.now(),
            correlation_id=correlation_id,
            payload=incoming.payload,
            before=incoming.before,
            after=incoming.after,
            details=incoming.details,
            outsider=None if incoming.author_is_trusted else incoming.author_ref,
            outcomes=outcomes,
        )
        uow.events.add(event)
        uow.audit.add(
            AuditRecord(
                audit_id=self._ids.new(IdPrefix.AUDIT),
                occurred_at=event.received_at,
                requester=event.actor_ref,
                command="receive_event",
                result="refused" if refusal else "succeeded",
                correlation_id=correlation_id,
                project=project.name if project else None,
                repository=event.repository,
                input_reference=_digest(incoming),
                input_summary=f"event {event.event_id} {event.event_type} {event.external_ref}",
                policy_decision=policy,
                error=refusal.error if refusal else None,
            )
        )
        return event

    async def dispatch(self) -> Event | None:
        """Start what the oldest waiting event asks for. Returns `None` when none waits.

        Raises when the workflows cannot be read, and leaves the event waiting. One that was
        dispatched before, by a worker that died meanwhile, starts nothing twice.
        """
        async with self._unit_of_work() as uow:
            event = await uow.events.oldest_waiting()
            projects = await uow.projects.list() if event else ()
        if event is None:
            return None
        project = next(found for found in projects if found.project_id == event.project_id)
        if event.event_type == "github.issue_comment.created":
            outcomes = (await self._comment(event, project),)
        else:
            definitions = await self._definitions()
            outcomes = tuple(
                [
                    await self._start(event, project, rule.name, rule.trigger)
                    for rule in definitions.workflows.values()
                    if rule.trigger and _is_met(rule.trigger, event)
                ]
            )
        for outcome in outcomes:
            if outcome.error is ErrorCode.RUN_LIMIT_REACHED:
                await self._announce(event, project.name, outcome)
        async with self._unit_of_work() as uow:
            await uow.events.settle(event.event_id, outcomes)
            await uow.commit()
        return replace(event, outcomes=outcomes)

    async def _comment(self, event: Event, project: Project) -> EventOutcome:
        """Apply the first `/mandor` line from an authorized GitHub comment."""
        words = _command(event)
        if not words:
            return EventOutcome(reason="not a mandor command")
        if not _operator(event.source, event.actor_ref, project):
            return EventOutcome(
                error=ErrorCode.PROJECT_ACCESS_DENIED, reason="not a project operator"
            )
        if not event.work_item_id:
            return EventOutcome(
                error=ErrorCode.RESOURCE_NOT_FOUND, reason="the work item is unknown"
            )
        caller = Caller(event.actor_ref, event.correlation_id)
        name, arg = words[1], words[2].strip() if len(words) == 3 else ""
        async with self._unit_of_work() as uow:
            # The worker may have committed the command but died before settling the event.
            command = {
                "approve": "decide_approval",
                "reject": "decide_approval",
                "merge": "add_merge",
                "stop": "cancel_operation",
                "retry": "resume_operation",
            }.get(name, "start_operation")
            for record in await uow.audit.of_request(event.correlation_id):
                if record.command == command and record.operation_id and not record.error:
                    return EventOutcome(operation_id=record.operation_id, reason=f"{name} accepted")
            operations = await uow.operations.latest_for_work_item(event.work_item_id)
        waiting = [op for op in operations if op.state is OperationState.AWAITING_APPROVAL]
        try:
            if name in {"approve", "reject", "revise"} and (name == "revise" or not arg):
                if len(waiting) != 1:
                    raise MandorError(
                        ErrorCode.APPROVAL_NOT_FOUND,
                        "there is no single pending approval for this work item",
                    )
                current = waiting[0]
                approval = await self._displayed(current, event)
                if name == "revise":
                    operation = await self._revise_comment(event, current, arg, caller)
                else:
                    operation = await self._approvals.decide(
                        approval.approval_id,
                        name == "approve",
                        caller,
                        channel="github",
                        evidence=approval.evidence,
                    )
            elif name in {"stop", "retry"} and not arg:
                active = {
                    OperationState.QUEUED,
                    OperationState.RUNNING,
                    OperationState.AWAITING_APPROVAL,
                }
                if name == "retry":
                    active.add(OperationState.FAILED)
                latest = next((op for op in operations if op.state in active), None)
                if not latest:
                    raise MandorError(ErrorCode.OPERATION_NOT_FOUND, "there is no active operation")
                control = self._control.cancel if name == "stop" else self._control.resume
                operation = await control(latest.operation_id, caller)
            elif name == "review":
                operation = await self._start_comment(event, project, "review-pr", caller, arg)
            elif name == "run" and arg:
                operation = await self._start_comment(event, project, arg, caller)
            elif name == "merge" and not arg:
                queue = self._merges.queue(project.name, event.repository)
                entry = await self._merges.add(
                    queue, int(event.external_ref.rpartition("#")[2]), caller
                )
                return EventOutcome(operation_id=entry.operation_id, reason="merge accepted")
            else:
                raise MandorError(ErrorCode.EVENT_INVALID, "unknown command or invalid arguments")
        except MandorError as error:
            if project.status_comments and operations:
                async with self._unit_of_work() as uow:
                    await uow.events.refresh_status(
                        (waiting or operations)[0].operation_id,
                        event.event_id,
                        f"{error.code}: {error.message}",
                    )
                    await uow.commit()
            return EventOutcome(
                error=error.code, reason=error.message, workflow=arg if name == "run" else None
            )
        return EventOutcome(operation_id=operation.operation_id, reason=f"{name} accepted")

    async def _displayed(self, operation: Operation, event: Event) -> Approval:
        async with self._unit_of_work() as uow:
            approval = await uow.approvals.latest(operation.operation_id)
        if (
            not approval
            or approval.state is not ApprovalState.PENDING
            or not approval.displayed_at
            or event.occurred_at <= approval.displayed_at
        ):
            raise MandorError(
                ErrorCode.APPROVAL_REQUIRED,
                "wait for the full approval in the status comment or use the CLI",
            )
        if approval.expires_at <= max(event.occurred_at, self._clock.now()):
            raise MandorError(ErrorCode.APPROVAL_REQUIRED, "the approval has expired")
        return approval

    async def _revise_comment(
        self, event: Event, operation: Operation, feedback: str, caller: Caller
    ) -> Operation:
        if not feedback:
            raise MandorError(
                ErrorCode.PROMPT_CONTEXT_INCOMPLETE, "`/mandor revise` needs feedback"
            )
        async with self._unit_of_work() as uow:
            snapshot = await uow.snapshots.find(operation.operation_id)
        if not snapshot:
            raise MandorError(ErrorCode.PROMPT_CONTEXT_INCOMPLETE, "the operation has no snapshot")
        values = {
            key: val if isinstance(val, str) else json.dumps(val)
            for key, val in snapshot.inputs.items()
        }
        return await self._operation_start.start(
            StartOperation(
                workflow=operation.workflow,
                inputs={**values, "feedback": feedback},
                idempotency_key=f"comment:{event.event_id}",
                project=operation.project,
                repository=operation.repository,
                work_item_id=event.work_item_id,
                replaces=operation,
                outsider=event.outsider,
            ),
            caller,
        )

    async def _start_comment(
        self, event: Event, project: Project, workflow: str, caller: Caller, profile: str = ""
    ) -> Operation:
        definitions = await self._definitions()
        rule = definitions.workflow(workflow)
        values_by_name = {
            "pull_request": event.external_ref,
            "title": event.payload.title,
            "task": f"{event.payload.title}\n\n{event.payload.body}",
            "mandor_prompt": (
                f"Issue: {event.external_ref}\n\n{event.payload.title}\n\n{event.payload.body}"
            ),
            "issue": event.external_ref,
            "body": event.payload.body,
        }
        values = {
            field.name: values_by_name[field.name]
            for field in definitions.prompts[rule.prompt].inputs
            if field.name in values_by_name
        }
        if rule.trigger:
            values = _inputs(rule.trigger, event)
        if workflow == "review-pr" and profile:
            if definitions.turn_profile(profile).output != "review":
                raise MandorError(ErrorCode.PROMPT_CONTEXT_INCOMPLETE, "choose a reviewer profile")
            values["profile"] = profile
        return await self._operation_start.start(
            StartOperation(
                workflow=workflow,
                inputs=values,
                idempotency_key=f"comment:{event.event_id}",
                project=project.name,
                repository=event.repository,
                work_item_id=event.work_item_id,
                outsider=event.outsider,
            ),
            caller,
        )

    async def _start(
        self, event: Event, project: Project, workflow: str, trigger: Trigger
    ) -> EventOutcome:
        try:
            command = StartOperation(
                workflow=workflow,
                inputs=_inputs(trigger, event),
                auto_start=trigger.auto_start and event.event_type == "github.issues.opened",
                idempotency_key=f"{event.event_id}/{workflow}",
                project=project.name,
                repository=event.repository,
                work_item_id=event.work_item_id,
                outsider=event.outsider,
            )
            caller = Caller(event.actor_ref, event.correlation_id)
            operation = await self._operation_start.start(command, caller)
        except MandorError as error:
            return EventOutcome(workflow=workflow, error=error.code, reason=error.message)
        return EventOutcome(workflow=workflow, operation_id=operation.operation_id)

    async def restore_child_approvals(self) -> None:
        """Older workers queued status comments for the parent alone."""
        async with self._unit_of_work() as uow:
            for approval in await uow.approvals.pending():
                if approval.displayed_at or approval.expires_at <= self._clock.now():
                    continue
                operation = await uow.operations.find(approval.operation_id)
                if not operation or not operation.parent_operation_id or not operation.work_item_id:
                    continue
                history = await uow.operations.events(operation.operation_id)
                await uow.events.restore_status(OperationChange(operation, history[-1]))
            await uow.commit()

    async def send_status(self) -> None:
        """Retry outstanding deliveries independently of running operations."""
        async with self._unit_of_work() as uow:
            pending = await uow.events.pending_status()
        for event in pending:
            with suppress(MandorError):
                await self._send_status(event)

    async def _send_status(self, event: Event) -> None:
        async with self._unit_of_work() as uow:
            operation = await uow.operations.find(event.delivery_id)
            if not operation:
                return
            project = await uow.projects.find(operation.project)
            if not project or not project.active or not project.status_comments:
                return
            approval = await uow.approvals.latest(operation.operation_id)
            pull = await uow.actions.pull_request_of(operation.operation_id)
            turns = await uow.turns.of_operation(operation.operation_id)
        caller = Caller(operation.requester, operation.correlation_id)
        lines = [
            f"Mandor operation `{operation.operation_id}`",
            f"State: **{operation.state}**",
            f"Workflow: `{operation.workflow}`",
        ]
        if turns:
            lines.append(f"Latest step: `{turns[-1].profile}`")
        if pull:
            lines.append(f"Pull request: {pull.url}")
        if operation.failure:
            lines.append(f"Failure: `{operation.failure.code}`")
        if reason := event.details.get("status", {}).get("reason"):
            lines += ["", "Command refused:", "", *("    " + line for line in reason.splitlines())]
        review = None
        if approval and approval.state is ApprovalState.PENDING:
            review = await self._approvals.review(approval.approval_id, caller)
            lines += [
                "",
                "Waiting for an operator. Reply `/mandor approve` or `/mandor reject`.",
                f"Approval expires: {approval.expires_at.isoformat(timespec='seconds')}",
                "",
                *("    " + line for line in review.lines),
            ]
        body = "\n".join(lines)
        if len(body) > 65_000:
            body = body[:64_900] + "\n\nApproval too long for GitHub. Use the CLI to decide."
            review = None
        sent = await self._actions.status_comment(operation, event.external_ref, body, caller)
        async with self._unit_of_work() as uow:
            if review and not review.approval.displayed_at:
                await uow.approvals.save(
                    replace(
                        review.approval,
                        displayed_at=sent.updated_at or self._clock.now(),
                        evidence=review.evidence,
                    )
                )
            await uow.events.settle(event.event_id, ())
            await uow.commit()

    async def _announce(self, event: Event, project: str, outcome: EventOutcome) -> None:
        """Say once where the event happened why nothing comes of it, or somebody waits for ever."""
        number = event.external_ref.rpartition("#")[2]
        if not number.isdecimal():
            return
        comment = NewComment(number=int(number), body=f"Nothing was started: {outcome.reason}.")
        place = Place(
            project=project,
            repository=event.repository,
            once_for=f"{event.work_item_id}/{outcome.workflow}",
        )
        # The operator finds the reason in the list of events in any case, and a refusal of the
        # code host in the audit log.
        with suppress(MandorError):
            await self._actions.create(
                comment, place, Caller(event.actor_ref, event.correlation_id)
            )

    async def _close(
        self, uow: UnitOfWork, project: Project | None, source: str, incoming: IncomingEvent
    ) -> WorkItem | None:
        """Note that nobody goes on with a work item, and return it if mandor knows it.

        The worker removes its worktree later. Work that starts again starts from the beginning.
        """
        if project is None:
            return None
        reference = incoming.external_ref
        item = await uow.work_items.find_by_ref(project.project_id, source, reference)
        if item is None:
            return None
        await uow.work_items.save(replace(item, branch=None))
        worktree = await uow.worktrees.of_work_item(item.work_item_id)
        if worktree:
            await uow.worktrees.save(replace(worktree, closed_at=self._clock.now()))
        return item

    async def _save_work_item(
        self, uow: UnitOfWork, project: Project, source: str, incoming: IncomingEvent
    ) -> WorkItem:
        known = await uow.work_items.find_by_ref(project.project_id, source, incoming.external_ref)
        if known and known.external_ref.casefold() != incoming.external_ref.casefold():
            # The pull request of an issue. Its title says less about the work.
            item = replace(known, branch=incoming.branch or known.branch)
            await uow.work_items.save(item)
            return item
        item = WorkItem(
            work_item_id=known.work_item_id if known else self._ids.new(IdPrefix.WORK_ITEM),
            project_id=project.project_id,
            provider=source,
            external_ref=incoming.external_ref,
            title=incoming.payload.title,
            url=incoming.payload.url,
            branch=incoming.branch or (known.branch if known else None),
        )
        await uow.work_items.save(item)
        return item


def _command(event: IncomingEvent | Event) -> list[str]:
    body = event.details.get("comment", {}).get("body", "")
    words = body.partition("\n")[0].split(maxsplit=2)
    return words if len(words) >= 2 and words[0] == "/mandor" else []


def _operator(source: str, actor: str, project: Project) -> bool:
    login = actor.removeprefix("github:").casefold()
    return source == "github" and any(
        login == op.removeprefix("github:").casefold() for op in project.operators
    )


def _bindings(
    projects: Sequence[Project], provider: str, repository_ref: str
) -> list[tuple[Project, RepositoryBinding]]:
    """Find who uses a repository. This is what the configuration says, never a guess."""
    wanted = repository_ref.casefold()
    return [
        (project, binding)
        for project in projects
        if project.active
        for binding in project.repositories
        if binding.active
        and binding.spec.provider == provider
        and binding.spec.external_ref.casefold() == wanted
    ]


def _is_met(trigger: Trigger, event: Event) -> bool:
    if trigger.event != event.event_type or trigger.label is None:
        return trigger.event == event.event_type
    # A label that was there before starts nothing again.
    return trigger.label.casefold() in [name.casefold() for name in event.added]


def _inputs(trigger: Trigger, event: Event) -> dict[str, str]:
    """Fill in the inputs with what the event said, never with what the work item says now."""
    work_item = {
        "title": event.payload.title,
        "body": event.payload.body,
        "url": event.payload.url,
        "external_ref": event.external_ref,
        "labels": event.after,
    }
    return {
        name: render(template, {**event.details, "work_item": work_item}, f"trigger input {name}")
        for name, template in trigger.inputs.items()
    }


def _refusal(incoming: IncomingEvent, projects: list[str]) -> EventOutcome | None:
    if len(projects) > 1:
        return EventOutcome(
            error=ErrorCode.PROJECT_CONTEXT_REQUIRED,
            reason=f"several projects use {incoming.repository_ref}: {', '.join(projects)}",
        )
    if projects and (
        not incoming.actor_is_trusted
        or (incoming.event_type == "github.issues.opened" and not incoming.author_is_trusted)
    ):
        advice = "somebody who has must do it"
        if incoming.before != incoming.after:
            advice = "somebody who has must remove the label and add it again"
        return EventOutcome(
            error=ErrorCode.PROJECT_ACCESS_DENIED,
            reason=f"{incoming.actor_ref} has no say in {incoming.repository_ref}; {advice}",
        )
    if projects and incoming.is_from_fork:
        return EventOutcome(
            error=ErrorCode.EVENT_INVALID,
            reason=f"the branch of {incoming.external_ref} is in a fork, which mandor cannot "
            "push to",
        )
    return None


def _digest(incoming: IncomingEvent) -> str:
    return digest(json.dumps(asdict(incoming), sort_keys=True, default=str).encode())
