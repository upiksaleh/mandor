from dataclasses import asdict, fields

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.merging.model import Entry
from mandor.storage.tables import MergeEntryRow, MergePauseRow


class SqlMergeRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def entries(self, ref: str) -> list[Entry]:
        query = (
            select(MergeEntryRow)
            .where(MergeEntryRow.ref == ref)
            .order_by(MergeEntryRow.entered, MergeEntryRow.number)
        )
        return [_entry(row) for row in await self._session.scalars(query)]

    async def find(self, ref: str, number: int) -> Entry | None:
        row = await self._session.get(MergeEntryRow, (ref, number))
        return _entry(row) if row else None

    async def save(self, entry: Entry) -> None:
        await self._session.merge(MergeEntryRow(**asdict(entry)))

    async def paused(self, ref: str) -> bool:
        return await self._session.get(MergePauseRow, ref) is not None

    async def pause(self, ref: str, paused: bool) -> None:
        if paused:
            await self._session.merge(MergePauseRow(ref=ref))
        else:
            await self._session.execute(delete(MergePauseRow).where(MergePauseRow.ref == ref))


def _entry(row: MergeEntryRow) -> Entry:
    data = {field.name: getattr(row, field.name) for field in fields(Entry)}
    data["inherited"] = tuple(row.inherited)
    return Entry(**data)
