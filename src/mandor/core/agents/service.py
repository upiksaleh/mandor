import json
from collections.abc import Sequence
from dataclasses import asdict, dataclass, replace

from mandor.core.agents.model import (
    AgentClient,
    AgentManifest,
    AgentRegistration,
    agent_not_registered,
)
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.digest import digest
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.projects.resolution import project_not_active
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError


@dataclass(frozen=True, slots=True)
class AgentDetails:
    client: AgentClient
    roles: tuple[tuple[str, str], ...]
    """Pairs of project and role."""
    registrations: Sequence[AgentRegistration]


class AgentService:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def list(self) -> Sequence[AgentClient]:
        async with self._unit_of_work() as uow:
            return await uow.agents.list()

    async def inspect(self, name: str) -> AgentDetails:
        async with self._unit_of_work() as uow:
            client = await uow.agents.find(name)
            if client is None:
                raise agent_not_registered(name)
            projects = await uow.projects.list()
            roles = tuple((p.name, role) for p in projects if (role := p.role_of(name)))
            return AgentDetails(client, roles, await uow.agents.registrations(name))

    async def register(
        self, name: str, manifest: AgentManifest, caller: Caller
    ) -> AgentRegistration:
        """Register an agent, or replace the manifest of a registered one.

        A default project without a role there is refused, not an error.
        """
        now = self._clock.now()
        async with self._unit_of_work() as uow:
            requested = manifest.default_project
            project = await uow.projects.find(requested) if requested else None
            granted = project is not None and project.role_of(name) is not None
            current = await uow.agents.find(name)
            kept = current.default_project if current else None
            await uow.agents.save(
                AgentClient(
                    name=name,
                    manifest=manifest,
                    default_project=requested if granted else kept,
                )
            )
            registration = AgentRegistration(
                registration_id=self._ids.new(IdPrefix.REGISTRATION),
                agent=name,
                registered_at=now,
                requester=caller.requester,
                manifest=manifest,
                default_project_granted=granted,
            )
            uow.agents.add_registration(registration)
            answer = "granted" if granted else "refused: no role there"
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=now,
                    requester=caller.requester,
                    command="register_agent",
                    result="succeeded",
                    correlation_id=caller.correlation_id,
                    agent=name,
                    project=requested if granted else None,
                    input_reference=digest(json.dumps(asdict(manifest), sort_keys=True).encode()),
                    policy_decision=f"default project {answer}" if requested else None,
                )
            )
            await uow.commit()
        return registration

    async def set_default_project(self, name: str, project_name: str, caller: Caller) -> None:
        async with self._unit_of_work() as uow:
            agent = await uow.agents.find(name)
            if agent is None:
                raise agent_not_registered(name)
            project = await uow.projects.find(project_name)
            if project is None or not project.active:
                raise project_not_active(project_name)
            role = project.role_of(name)
            if role is None:
                raise MandorError(
                    ErrorCode.PROJECT_ACCESS_DENIED,
                    f"agent {name} has no role in project {project_name}",
                    details={"agent": name, "project": project_name},
                )
            await uow.agents.save(replace(agent, default_project=project.name))
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command="set_default_project",
                    result="succeeded",
                    correlation_id=caller.correlation_id,
                    agent=name,
                    project=project.name,
                    policy_decision=f"agent has role {role}",
                )
            )
            await uow.commit()
