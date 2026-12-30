from dataclasses import asdict, fields

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.actions.model import ActionKind, ActionState, ExternalAction
from mandor.storage.tables import ExternalActionRow


class SqlActionRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def find(self, key: str) -> ExternalAction | None:
        row = await self._session.get(ExternalActionRow, key)
        return _to_action(row) if row else None

    async def pull_request_of(self, operation_id: str) -> ExternalAction | None:
        row = await self._session.scalar(
            select(ExternalActionRow)
            .where(
                ExternalActionRow.operation_id == operation_id,
                ExternalActionRow.kind == ActionKind.PULL_REQUEST,
                ExternalActionRow.state == ActionState.SUCCEEDED,
            )
            .order_by(ExternalActionRow.started_at.desc())
            .limit(1)
        )
        return _to_action(row) if row else None

    async def save(self, action: ExternalAction) -> None:
        await self._session.merge(ExternalActionRow(**asdict(action)))


def _to_action(row: ExternalActionRow) -> ExternalAction:
    values = {field.name: getattr(row, field.name) for field in fields(ExternalAction)}
    values.update(kind=ActionKind(row.kind), state=ActionState(row.state))
    return ExternalAction(**values)
