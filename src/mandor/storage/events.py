from collections.abc import Sequence
from dataclasses import asdict, fields
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.events.model import Event, EventOutcome, WorkItem
from mandor.sdk.errors import ErrorCode
from mandor.sdk.event_source import WorkItemContent
from mandor.storage.tables import OutboxEventRow, WorkItemRow


class SqlWorkItemRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, work_item_id: str) -> WorkItem | None:
        row = await self._session.get(WorkItemRow, work_item_id)
        return _to_work_item(row) if row else None

    async def find_by_ref(
        self, project_id: str, provider: str, external_ref: str
    ) -> WorkItem | None:
        row = await self._session.scalar(
            select(WorkItemRow).where(
                WorkItemRow.project_id == project_id,
                WorkItemRow.provider == provider,
                WorkItemRow.external_ref == external_ref,
            )
        )
        return _to_work_item(row) if row else None

    async def save(self, item: WorkItem) -> None:
        await self._session.merge(WorkItemRow(**asdict(item)))
        # Nothing tells the session that an event needs its work item to be written first.
        await self._session.flush()


def _to_work_item(row: WorkItemRow) -> WorkItem:
    return WorkItem(**{field.name: getattr(row, field.name) for field in fields(WorkItem)})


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
            .order_by(OutboxEventRow.received_at.desc(), OutboxEventRow.event_id)
            .limit(limit)
        )
        return [_to_event(row) for row in rows]

    async def oldest_waiting(self) -> Event | None:
        row = await self._session.scalar(
            select(OutboxEventRow)
            .where(OutboxEventRow.outcomes.is_(None))
            .order_by(OutboxEventRow.received_at, OutboxEventRow.event_id)
            .limit(1)
        )
        return _to_event(row) if row else None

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
