from collections.abc import Sequence
from dataclasses import dataclass

from mandor.application.ports.unit_of_work import UnitOfWorkFactory
from mandor.domain.identity.model import AgentClient, AgentRegistration, agent_not_registered


@dataclass(frozen=True, slots=True)
class AgentDetails:
    client: AgentClient
    roles: tuple[tuple[str, str], ...]
    """Pairs of project and role."""
    registrations: Sequence[AgentRegistration]


class AgentQueries:
    def __init__(self, unit_of_work: UnitOfWorkFactory) -> None:
        self._unit_of_work = unit_of_work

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
