from collections.abc import Collection, Sequence
from dataclasses import asdict, fields
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.sqlite import insert
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.events.model import Event, EventOutcome, RepositoryReading, WorkItem
from mandor.core.operations.model import OperationChange, OperationState
from mandor.sdk.errors import ErrorCode
from mandor.sdk.event_source import WorkItemContent
from mandor.storage.tables import (
    EventCursorRow,
    OutboxEventRow,
    ProjectRow,
    WorkItemReferenceRow,
    WorkItemRow,
)


class SqlWorkItemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, work_item_id: str) -> WorkItem | None:
        row = await self._session.get(WorkItemRow, work_item_id)
        return _to_work_item(row) if row else None

    async def find_by_ref(
        self, project_id: str, provider: str, external_ref: str
    ) -> WorkItem | None:
        # The configuration may write the name of a repository in other letters than the source.
        wanted = external_ref.lower()
        row = await self._session.scalar(
            select(WorkItemRow).where(
                WorkItemRow.project_id == project_id,
                WorkItemRow.provider == provider,
                func.lower(WorkItemRow.external_ref) == wanted,
            )
        )
        row = row or await self._session.scalar(
            select(WorkItemRow)
            .join(
                WorkItemReferenceRow, WorkItemReferenceRow.work_item_id == WorkItemRow.work_item_id
            )
            .where(
                WorkItemReferenceRow.project_id == project_id,
                WorkItemReferenceRow.provider == provider,
                WorkItemReferenceRow.external_ref == wanted,
            )
        )
        return _to_work_item(row) if row else None

    async def save(self, item: WorkItem) -> None:
        await self._session.merge(WorkItemRow(**asdict(item)))
        # Nothing tells the session that an event needs its work item to be written first.
        await self._session.flush()

    async def add_reference(self, item: WorkItem, external_ref: str) -> None:
        await self._session.merge(
            WorkItemReferenceRow(
                project_id=item.project_id,
                provider=item.provider,
                external_ref=external_ref.lower(),
                work_item_id=item.work_item_id,
            )
        )


def _to_work_item(row: WorkItemRow) -> WorkItem:
    return WorkItem(**{field.name: getattr(row, field.name) for field in fields(WorkItem)})


async def queue_status(session: AsyncSession, change: OperationChange) -> None:
    """Keep one delivery per operation. A late response must not settle a newer state."""
    op = change.operation
    if not op.work_item_id or op.state in {
        OperationState.REQUESTED,
        OperationState.AUTHORIZED,
        OperationState.PLANNED,
    }:
        return
    project_id = await session.scalar(
        select(ProjectRow.project_id).where(
            ProjectRow.name == op.project, ProjectRow.status_comments
        )
    )
    if not project_id:
        return
    # A workflow starts its children directly. Reuse the parent's destination only
    # for the same work item, and address a new sub-issue by its own stored reference.
    if op.parent_operation_id:
        parent = await session.scalar(
            select(OutboxEventRow).where(
                OutboxEventRow.source == "mandor",
                OutboxEventRow.delivery_id == op.parent_operation_id,
                OutboxEventRow.project_id == project_id,
                OutboxEventRow.repository == op.repository,
            )
        )
        if not parent:
            # A workflow started privately must not publish its children's prompts.
            return
        ref = parent.external_ref
        if parent.work_item_id != op.work_item_id:
            ref = await session.scalar(
                select(WorkItemRow.external_ref).where(
                    WorkItemRow.work_item_id == op.work_item_id,
                    WorkItemRow.project_id == project_id,
                    WorkItemRow.provider == "github",
                )
            )
    else:
        # The issue and its pull request share a work item. Answer where the event happened.
        ref = await session.scalar(
            select(OutboxEventRow.external_ref).where(
                OutboxEventRow.correlation_id == op.correlation_id,
                OutboxEventRow.source == "github",
                OutboxEventRow.work_item_id == op.work_item_id,
            )
        )
    if not ref:
        return
    values: dict[str, Any] = dict(
        event_id=f"status:{op.operation_id}:{op.revision}",
        outcomes=None,
        details={},
        occurred_at=change.event.occurred_at,
        received_at=change.event.occurred_at,
    )
    await session.execute(
        insert(OutboxEventRow)
        .values(
            **values,
            source="mandor",
            event_type="operation.status",
            delivery_id=op.operation_id,
            project_id=project_id,
            repository=op.repository,
            work_item_id=op.work_item_id,
            external_ref=ref,
            actor_ref=op.requester,
            correlation_id=op.correlation_id,
            payload={"title": "", "body": "", "url": ""},
            before=[],
            after=[],
        )
        .on_conflict_do_update(index_elements=["source", "delivery_id"], set_=values)
    )


class SqlEventRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, event: Event) -> None:
        self._session.add(OutboxEventRow(**asdict(event)))

    async def is_known(self, source: str, delivery_id: str) -> bool:
        found = await self._session.scalar(
            select(OutboxEventRow.event_id).where(
                OutboxEventRow.source == source, OutboxEventRow.delivery_id == delivery_id
            )
        )
        return found is not None

    async def latest(self, limit: int) -> Sequence[Event]:
        rows = await self._session.scalars(
            select(OutboxEventRow)
            .where(OutboxEventRow.source != "mandor")
            .order_by(OutboxEventRow.received_at.desc(), OutboxEventRow.event_id)
            .limit(limit)
        )
        return [_to_event(row) for row in rows]

    async def oldest_waiting(self) -> Event | None:
        row = await self._session.scalar(
            select(OutboxEventRow)
            .where(OutboxEventRow.source != "mandor", OutboxEventRow.outcomes.is_(None))
            .order_by(OutboxEventRow.received_at, OutboxEventRow.event_id)
            .limit(1)
        )
        return _to_event(row) if row else None

    async def restore_status(self, change: OperationChange) -> None:
        if not await self.is_known("mandor", change.operation.operation_id):
            await queue_status(self._session, change)

    async def pending_status(self) -> Sequence[Event]:
        rows = await self._session.scalars(
            select(OutboxEventRow).where(
                OutboxEventRow.source == "mandor", OutboxEventRow.outcomes.is_(None)
            )
        )
        return [_to_event(row) for row in rows]

    async def refresh_status(self, operation_id: str, event_id: str, reason: str) -> None:
        await self._session.execute(
            update(OutboxEventRow)
            .where(OutboxEventRow.source == "mandor", OutboxEventRow.delivery_id == operation_id)
            .values(
                event_id=f"status:{event_id}", outcomes=None, details={"status": {"reason": reason}}
            )
        )

    async def settle(self, event_id: str, outcomes: tuple[EventOutcome, ...]) -> None:
        await self._session.execute(
            update(OutboxEventRow)
            .where(OutboxEventRow.event_id == event_id, OutboxEventRow.outcomes.is_(None))
            .values(outcomes=[asdict(outcome) for outcome in outcomes])
        )


def _to_event(row: OutboxEventRow) -> Event:
    values = {field.name: getattr(row, field.name) for field in fields(Event)}
    # JSON has neither tuples nor classes.
    values.update(
        payload=WorkItemContent(**row.payload),
        before=tuple(row.before),
        after=tuple(row.after),
        outcomes=None if row.outcomes is None else tuple(map(_to_outcome, row.outcomes)),
    )
    return Event(**values)


def _to_outcome(stored: dict[str, Any]) -> EventOutcome:
    error = stored["error"]
    return EventOutcome(**{**stored, "error": ErrorCode(error) if error else None})


class SqlReadingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, source: str, repository_ref: str) -> RepositoryReading | None:
        row = await self._session.get(EventCursorRow, (source, repository_ref))
        if row is None:
            return None
        return RepositoryReading(
            **{field.name: getattr(row, field.name) for field in fields(RepositoryReading)}
        )

    async def save(self, reading: RepositoryReading) -> None:
        await self._session.merge(EventCursorRow(**asdict(reading)))

    async def keep(self, source: str, repository_refs: Collection[str]) -> None:
        await self._session.execute(
            delete(EventCursorRow).where(
                EventCursorRow.source == source,
                EventCursorRow.repository_ref.not_in(repository_refs),
            )
        )
