from collections.abc import Callable, Sequence
from types import TracebackType
from typing import Protocol, Self

from mandor.domain.audit.model import AuditRecord
from mandor.domain.projects.model import Project


class AuditLog(Protocol):
    """Append-only: there is deliberately no way to change or remove a record."""

    def add(self, record: AuditRecord) -> None: ...

    async def list(self) -> Sequence[AuditRecord]:
        """Return every record, oldest first."""
        ...


class ProjectRepository(Protocol):
    async def list(self) -> Sequence[Project]:
        """Return every project by name, inactive ones included."""
        ...

    async def find(self, name: str) -> Project | None: ...

    async def save(self, project: Project) -> None:
        """Insert or replace the project together with its repositories and memberships."""
        ...


class UnitOfWork(Protocol):
    """One transaction. Leaving the block without `commit()` discards every change."""

    @property
    def audit(self) -> AuditLog: ...

    @property
    def projects(self) -> ProjectRepository: ...

    async def __aenter__(self) -> Self: ...

    async def __aexit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        traceback: TracebackType | None,
    ) -> None: ...

    async def commit(self) -> None: ...


UnitOfWorkFactory = Callable[[], UnitOfWork]
