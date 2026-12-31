from collections.abc import Sequence
from dataclasses import asdict, fields

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.turns.model import AgentSession, Turn
from mandor.sdk.agent_client import TokenUsage
from mandor.sdk.errors import ErrorCode
from mandor.sdk.runner import ProcessIdentity
from mandor.storage.events import SqlEventRepository
from mandor.storage.tables import AgentSessionRow, AgentTurnRow


class SqlTurnRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def save(self, turn: Turn) -> None:
        await self._session.merge(AgentTurnRow(**asdict(turn)))
        if turn.process is None and turn.finished_at is None:
            await SqlEventRepository(self._session).refresh_status(
                turn.operation_id, turn.turn_id, ""
            )

    async def of_operation(self, operation_id: str) -> Sequence[Turn]:
        return await self._find(AgentTurnRow.operation_id == operation_id)

    async def of_session(self, session: str) -> Sequence[Turn]:
        return await self._find(AgentTurnRow.session == session)

    async def find_session(self, worktree_id: str, profile: str) -> AgentSession | None:
        row = await self._session.get(AgentSessionRow, (worktree_id, profile))
        if row is None:
            return None
        return AgentSession(
            **{field.name: getattr(row, field.name) for field in fields(AgentSession)}
        )

    async def save_session(self, session: AgentSession) -> None:
        await self._session.merge(AgentSessionRow(**asdict(session)))

    async def _find(self, condition: object) -> Sequence[Turn]:
        query = select(AgentTurnRow).where(condition)  # pyright: ignore[reportArgumentType]
        order = (AgentTurnRow.started_at, AgentTurnRow.turn_id)
        return [_to_turn(row) for row in await self._session.scalars(query.order_by(*order))]


def _to_turn(row: AgentTurnRow) -> Turn:
    values = {field.name: getattr(row, field.name) for field in fields(Turn)}
    values.update(
        process=ProcessIdentity(**row.process) if row.process else None,
        usage=TokenUsage(**row.usage) if row.usage else None,
        error=ErrorCode(row.error) if row.error else None,
    )
    return Turn(**values)
