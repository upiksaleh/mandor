from collections.abc import Sequence
from dataclasses import asdict

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from mandor.core.projects.model import Membership, Project, RepositoryBinding
from mandor.sdk.repository import RepositorySpec
from mandor.storage.tables import (
    ProjectMembershipRow,
    ProjectRow,
    RepositoryBindingRow,
)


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
                operators=list(project.operators),
                status_comments=project.status_comments,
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
        operators=tuple(row.operators or ()),
        status_comments=row.status_comments,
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
                    setup=tuple(binding.setup),
                ),
            )
            for binding in row.repositories
        ),
        memberships=tuple(
            Membership(
                agent=membership.agent,
                role=membership.role,
                mcp_workflows=tuple(membership.mcp_workflows),
            )
            for membership in row.memberships
        ),
    )
