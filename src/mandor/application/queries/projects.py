from collections.abc import Sequence

from mandor.application.ports.unit_of_work import UnitOfWorkFactory
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.projects.model import Project


class ProjectQueries:
    def __init__(self, unit_of_work: UnitOfWorkFactory) -> None:
        self._unit_of_work = unit_of_work

    async def list(self) -> Sequence[Project]:
        """Return every project by name, inactive ones included."""
        async with self._unit_of_work() as uow:
            return await uow.projects.list()

    async def show(self, name: str) -> Project:
        async with self._unit_of_work() as uow:
            project = await uow.projects.find(name)
        if project is None:
            raise MandorError(
                ErrorCode.PROJECT_NOT_FOUND, f"no project named {name}", details={"project": name}
            )
        return project
