from collections.abc import Sequence
from dataclasses import asdict, fields

from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.audit import AuditRecord
from mandor.storage.tables import (
    AuditRecordRow,
)


class SqlAuditLog:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, record: AuditRecord) -> None:
        self._session.add(AuditRecordRow(**asdict(record)))

    async def list(self) -> Sequence[AuditRecord]:
        return await self._read(select(AuditRecordRow))

    async def of_operation(self, operation_id: str) -> Sequence[AuditRecord]:
        return await self._read(
            select(AuditRecordRow).where(AuditRecordRow.operation_id == operation_id)
        )

    async def of_request(self, correlation_id: str) -> Sequence[AuditRecord]:
        return await self._read(
            select(AuditRecordRow).where(AuditRecordRow.correlation_id == correlation_id)
        )

    async def _read(self, query: Select[AuditRecordRow]) -> Sequence[AuditRecord]:
        order = (AuditRecordRow.occurred_at, AuditRecordRow.audit_id)
        rows = await self._session.scalars(query.order_by(*order))
        names = [field.name for field in fields(AuditRecord)]
        return [AuditRecord(**{name: getattr(row, name) for name in names}) for row in rows]
