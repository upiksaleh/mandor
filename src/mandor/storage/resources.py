from collections.abc import Sequence
from dataclasses import asdict, fields

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.resources.model import LifecycleState, ManagedResource, Ownership, ResourceRun
from mandor.storage.tables import ManagedResourceRow, ResourceSyncRunRow


class SqlResourceRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self) -> Sequence[ManagedResource]:
        return [
            _to_resource(row) for row in await self._session.scalars(select(ManagedResourceRow))
        ]

    async def find(self, resource_id: str) -> ManagedResource | None:
        row = await self._session.get(ManagedResourceRow, resource_id)
        return _to_resource(row) if row else None

    async def save(self, resource: ManagedResource) -> None:
        await self._session.merge(ManagedResourceRow(**asdict(resource)))

    async def save_run(self, run: ResourceRun) -> None:
        await self._session.merge(ResourceSyncRunRow(**asdict(run)))


def _to_resource(row: ManagedResourceRow) -> ManagedResource:
    values = {field.name: getattr(row, field.name) for field in fields(ManagedResource)}
    values.update(
        ownership=Ownership(row.ownership), lifecycle_state=LifecycleState(row.lifecycle_state)
    )
    return ManagedResource(**values)
