import json
from dataclasses import asdict, replace

from mandor.application.commands.agents import RegisterAgent, SetDefaultProject
from mandor.application.ports.clock import Clock
from mandor.application.ports.ids import IdGenerator
from mandor.application.ports.unit_of_work import UnitOfWorkFactory
from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.digest import digest
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.common.ids import IdPrefix
from mandor.domain.identity.model import AgentClient, AgentRegistration, agent_not_registered
from mandor.domain.projects.resolution import project_not_active


class RegisterAgentHandler:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def handle(self, command: RegisterAgent) -> AgentRegistration:
        """Store the manifest. A default project without a role there is refused, not an error."""
        manifest, now = command.manifest, self._clock.now()
        async with self._unit_of_work() as uow:
            requested = manifest.default_project
            project = await uow.projects.find(requested) if requested else None
            granted = project is not None and project.role_of(command.agent) is not None
            current = await uow.agents.find(command.agent)
            kept = current.default_project if current else None
            await uow.agents.save(
                AgentClient(
                    name=command.agent,
                    manifest=manifest,
                    default_project=requested if granted else kept,
                )
            )
            registration = AgentRegistration(
                registration_id=self._ids.new(IdPrefix.REGISTRATION),
                agent=command.agent,
                registered_at=now,
                requester=command.requester,
                manifest=manifest,
                default_project_granted=granted,
            )
            uow.agents.add_registration(registration)
            answer = "granted" if granted else "refused: no role there"
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=now,
                    requester=command.requester,
                    command="register_agent",
                    result="succeeded",
                    correlation_id=command.correlation_id,
                    agent=command.agent,
                    project=requested if granted else None,
                    input_reference=digest(json.dumps(asdict(manifest), sort_keys=True).encode()),
                    policy_decision=f"default project {answer}" if requested else None,
                )
            )
            await uow.commit()
        return registration


class SetDefaultProjectHandler:
    def __init__(self, unit_of_work: UnitOfWorkFactory, clock: Clock, ids: IdGenerator) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids

    async def handle(self, command: SetDefaultProject) -> None:
        async with self._unit_of_work() as uow:
            agent = await uow.agents.find(command.agent)
            if agent is None:
                raise agent_not_registered(command.agent)
            project = await uow.projects.find(command.project)
            if project is None or not project.active:
                raise project_not_active(command.project)
            role = project.role_of(command.agent)
            if role is None:
                raise MandorError(
                    ErrorCode.PROJECT_ACCESS_DENIED,
                    f"agent {command.agent} has no role in project {command.project}",
                    details={"agent": command.agent, "project": command.project},
                )
            await uow.agents.save(replace(agent, default_project=project.name))
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=command.requester,
                    command="set_default_project",
                    result="succeeded",
                    correlation_id=command.correlation_id,
                    agent=command.agent,
                    project=project.name,
                    policy_decision=f"agent has role {role}",
                )
            )
            await uow.commit()
