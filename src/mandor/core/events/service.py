import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace

from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.digest import digest
from mandor.core.events.model import Event, EventOutcome, WorkItem
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.start import OperationStart, StartOperation
from mandor.core.projects.model import Project, RepositoryBinding
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.core.workflows.model import DefinitionLoader, Trigger
from mandor.core.workflows.prompts import render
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
        definitions: DefinitionLoader,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._operation_start = operation_start
        self._definitions = definitions
        self._clock = clock
        self._ids = ids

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
            if await uow.events.is_known(source, incoming.delivery_id):
                return None
            found = _bindings(await uow.projects.list(), source, incoming.repository_ref)
            projects = {project.name: project for project, _ in found}
            project = next(iter(projects.values())) if len(projects) == 1 else None
            refusal = _refusal(incoming, list(projects))
            work_item = policy = None
            if project and not refusal:
                work_item = await self._save_work_item(uow, project, source, incoming)
                policy = f"{incoming.actor_ref} has a say in {incoming.repository_ref}"
            outcomes = (refusal,) if refusal else None if project else ()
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
            await uow.commit()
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
        definitions = await self._definitions()
        outcomes = tuple(
            [
                await self._start(event, project.name, rule.name, rule.trigger)
                for rule in definitions.workflows.values()
                if rule.trigger and _is_met(rule.trigger, event)
            ]
        )
        async with self._unit_of_work() as uow:
            await uow.events.settle(event.event_id, outcomes)
            await uow.commit()
        return replace(event, outcomes=outcomes)

    async def _start(
        self, event: Event, project: str, workflow: str, trigger: Trigger
    ) -> EventOutcome:
        try:
            command = StartOperation(
                workflow=workflow,
                inputs=_inputs(trigger, event),
                idempotency_key=f"{event.event_id}/{workflow}",
                project=project,
                repository=event.repository,
                work_item_id=event.work_item_id,
            )
            caller = Caller(event.actor_ref, event.correlation_id)
            operation = await self._operation_start.start(command, caller)
        except MandorError as error:
            return EventOutcome(workflow=workflow, error=error.code, reason=error.message)
        return EventOutcome(workflow=workflow, operation_id=operation.operation_id)

    async def _save_work_item(
        self, uow: UnitOfWork, project: Project, source: str, incoming: IncomingEvent
    ) -> WorkItem:
        known = await uow.work_items.find_by_ref(project.project_id, source, incoming.external_ref)
        item = WorkItem(
            work_item_id=known.work_item_id if known else self._ids.new(IdPrefix.WORK_ITEM),
            project_id=project.project_id,
            provider=source,
            external_ref=incoming.external_ref,
            title=incoming.payload.title,
            url=incoming.payload.url,
        )
        await uow.work_items.save(item)
        return item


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
    """Tell whether the event added the label. One that was there before starts nothing again."""
    label = trigger.label.casefold()
    return trigger.event == event.event_type and label in [name.casefold() for name in event.added]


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
        name: render(template, {"work_item": work_item}, f"trigger input {name}")
        for name, template in trigger.inputs.items()
    }


def _refusal(incoming: IncomingEvent, projects: list[str]) -> EventOutcome | None:
    if len(projects) > 1:
        return EventOutcome(
            error=ErrorCode.PROJECT_CONTEXT_REQUIRED,
            reason=f"several projects use {incoming.repository_ref}: {', '.join(projects)}",
        )
    if projects and not incoming.actor_is_trusted:
        return EventOutcome(
            error=ErrorCode.PROJECT_ACCESS_DENIED,
            reason=f"{incoming.actor_ref} has no say in {incoming.repository_ref}; "
            "somebody who has must remove the label and add it again",
        )
    return None


def _digest(incoming: IncomingEvent) -> str:
    return digest(json.dumps(asdict(incoming), sort_keys=True, default=str).encode())
