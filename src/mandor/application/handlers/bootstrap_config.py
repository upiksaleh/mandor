import json
from dataclasses import asdict

from mandor.application.commands.bootstrap_config import BootstrapConfig
from mandor.application.ports.clock import Clock
from mandor.application.ports.ids import IdGenerator
from mandor.application.ports.unit_of_work import UnitOfWorkFactory
from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.digest import digest
from mandor.domain.common.ids import IdPrefix
from mandor.domain.projects.model import Project, reconcile


class BootstrapConfigHandler:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def handle(self, command: BootstrapConfig) -> None:
        """Write the difference and one audit record, or nothing when there is no difference."""
        async with self._unit_of_work() as uow:
            stored = {project.name: project for project in await uow.projects.list()}
            wanted = {
                declared.name: reconcile(stored.get(declared.name), declared, self._ids.new)
                for declared in command.projects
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
                    requester=command.requester,
                    command="bootstrap_config",
                    result="succeeded",
                    correlation_id=command.correlation_id,
                    input_reference=_digest(command),
                    input_summary=", ".join(_describe(project, stored) for project in changed),
                )
            )
            await uow.commit()


def _digest(command: BootstrapConfig) -> str:
    projects = sorted((asdict(project) for project in command.projects), key=lambda p: p["name"])
    return digest(json.dumps(projects, sort_keys=True).encode())


def _describe(project: Project, stored: dict[str, Project]) -> str:
    if project.name not in stored:
        change = "added"
    elif not project.active:
        change = "deactivated"
    else:
        change = "changed"
    return f"{project.name} {change}"
