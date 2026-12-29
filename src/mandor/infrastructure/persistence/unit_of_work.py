from collections.abc import Sequence
from dataclasses import asdict, fields
from types import TracebackType
from typing import Self

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from mandor.domain.audit.model import AuditRecord
from mandor.domain.projects.model import Membership, Project
from mandor.domain.repositories.model import RepositoryBinding, RepositorySpec
from mandor.infrastructure.persistence.tables import (
    AuditRecordRow,
    ProjectMembershipRow,
    ProjectRow,
    RepositoryBindingRow,
)


class SqlAuditLog:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    def add(self, record: AuditRecord) -> None:
        self._session.add(AuditRecordRow(**asdict(record)))

    async def list(self) -> Sequence[AuditRecord]:
        order = (AuditRecordRow.occurred_at, AuditRecordRow.audit_id)
        rows = await self._session.scalars(select(AuditRecordRow).order_by(*order))
        names = [field.name for field in fields(AuditRecord)]
        return [AuditRecord(**{name: getattr(row, name) for name in names}) for row in rows]


class SqlProjectRepository:
    def __init__(self, session: AsyncSession) -> None:
        self._session = session

    async def list(self) -> Sequence[Project]:
        rows = await self._session.scalars(select(ProjectRow).order_by(ProjectRow.name))
        return [_to_project(row) for row in rows]

    async def find(self, name: str) -> Project | None:
        row = await self._session.scalar(select(ProjectRow).where(ProjectRow.name == name))
        return _to_project(row) if row else None

    async def save(self, project: Project) -> None:
        # merge() also deletes memberships that are no longer in the list.
        await self._session.merge(
            ProjectRow(
                project_id=project.project_id,
                name=project.name,
                active=project.active,
                repositories=[
                    RepositoryBindingRow(
                        repository_id=binding.repository_id,
                        project_id=project.project_id,
                        active=binding.active,
                        **asdict(binding.spec),
                    )
                    for binding in project.repositories
                ],
                memberships=[
                    ProjectMembershipRow(project_id=project.project_id, **asdict(membership))
                    for membership in project.memberships
                ],
            )
        )


def _to_project(row: ProjectRow) -> Project:
    return Project(
        project_id=row.project_id,
        name=row.name,
        active=row.active,
        repositories=tuple(
            RepositoryBinding(
                repository_id=binding.repository_id,
                active=binding.active,
                spec=RepositorySpec(
                    name=binding.name,
                    provider=binding.provider,
                    external_ref=binding.external_ref,
                    role=binding.role,
                    default_branch=binding.default_branch,
                    working_directory=binding.working_directory,
                ),
            )
            for binding in row.repositories
        ),
        memberships=tuple(
            Membership(agent=membership.agent, role=membership.role)
            for membership in row.memberships
        ),
    )


class SqlUnitOfWork:
    def __init__(self, engine: AsyncEngine) -> None:
        self._session = AsyncSession(engine)
        self.audit = SqlAuditLog(self._session)
        self.projects = SqlProjectRepository(self._session)

    async def __aenter__(self) -> Self:
        return self

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None:
        await self._session.close()

    async def commit(self) -> None:
        await self._session.commit()
