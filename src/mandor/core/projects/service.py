import json
from collections.abc import Sequence
from dataclasses import asdict

from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.digest import digest
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.projects.model import Project, ProjectDeclaration, reconcile
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError


class ProjectService:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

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

    async def bootstrap(
        self, declared_projects: Sequence[ProjectDeclaration], caller: Caller
    ) -> None:
        """Make the stored projects match the declared ones.

        Writes the difference and one audit record, or nothing when there is no difference.
        """
        async with self._unit_of_work() as uow:
            stored = {project.name: project for project in await uow.projects.list()}
            wanted = {
                declared.name: reconcile(stored.get(declared.name), declared, self._ids.new)
                for declared in declared_projects
            }
            for name, project in stored.items():
                wanted.setdefault(name, project.deactivated())
            changed = [wanted[name] for name in sorted(wanted) if wanted[name] != stored.get(name)]
            if not changed:
                return
            for project in changed:
                await uow.projects.save(project)
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command="bootstrap_config",
                    result="succeeded",
                    correlation_id=caller.correlation_id,
                    input_reference=_digest(declared_projects),
                    input_summary=", ".join(_describe(project, stored) for project in changed),
                )
            )
            await uow.commit()


def _digest(projects: Sequence[ProjectDeclaration]) -> str:
    declared = sorted((asdict(project) for project in projects), key=lambda p: p["name"])
    return digest(json.dumps(declared, sort_keys=True).encode())


def _describe(project: Project, stored: dict[str, Project]) -> str:
    if project.name not in stored:
        change = "added"
    elif not project.active:
        change = "deactivated"
    else:
        change = "changed"
    return f"{project.name} {change}"
