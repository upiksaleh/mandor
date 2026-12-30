from collections.abc import Sequence
from dataclasses import asdict
from typing import Any, cast

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.agents.model import AgentClient, AgentManifest, AgentRegistration
from mandor.storage.tables import (
    AgentClientRow,
    AgentRegistrationRow,
)


class SqlAgentRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self) -> Sequence[AgentClient]:
        rows = await self._session.scalars(select(AgentClientRow).order_by(AgentClientRow.name))
        return [_to_agent(row) for row in rows]

    async def find(self, name: str) -> AgentClient | None:
        row = await self._session.get(AgentClientRow, name)
        return _to_agent(row) if row else None

    async def save(self, agent: AgentClient) -> None:
        # merge() only changes the columns it is given, so the token survives.
        await self._session.merge(AgentClientRow(**asdict(agent)))
        # Nothing tells the session that a registration needs its agent to be written first.
        await self._session.flush()

    async def find_by_token(self, token_digest: str) -> AgentClient | None:
        row = await self._session.scalar(
            select(AgentClientRow).where(AgentClientRow.token_digest == token_digest)
        )
        return _to_agent(row) if row else None

    async def has_token(self, name: str) -> bool:
        row = await self._session.get(AgentClientRow, name)
        return row is not None and row.token_digest is not None

    async def set_token(self, name: str, token_digest: str) -> None:
        row = await self._session.get_one(AgentClientRow, name)
        row.token_digest = token_digest

    def add_registration(self, registration: AgentRegistration) -> None:
        self._session.add(AgentRegistrationRow(**asdict(registration)))

    async def registrations(self, agent: str) -> Sequence[AgentRegistration]:
        rows = await self._session.scalars(
            select(AgentRegistrationRow)
            .where(AgentRegistrationRow.agent == agent)
            .order_by(AgentRegistrationRow.registered_at, AgentRegistrationRow.registration_id)
        )
        return [
            AgentRegistration(
                registration_id=row.registration_id,
                agent=row.agent,
                registered_at=row.registered_at,
                requester=row.requester,
                manifest=_to_manifest(row.manifest),
                default_project_granted=row.default_project_granted,
            )
            for row in rows
        ]


def _to_agent(row: AgentClientRow) -> AgentClient:
    return AgentClient(
        name=row.name, manifest=_to_manifest(row.manifest), default_project=row.default_project
    )


def _to_manifest(stored: dict[str, Any]) -> AgentManifest:
    # JSON has no tuples.
    values: dict[str, Any] = {
        name: tuple(cast(list[Any], value)) if isinstance(value, list) else value
        for name, value in stored.items()
    }
    return AgentManifest(**values)
