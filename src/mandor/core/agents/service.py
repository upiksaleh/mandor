import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace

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
from mandor.core.projects.model import Project
from mandor.core.projects.resolution import project_not_active
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.sdk.errors import ErrorCode, MandorError


@dataclass(frozen=True, slots=True)
class AgentDetails:
    client: AgentClient
    roles: tuple[tuple[str, str], ...]
    """Pairs of project and role."""
    registrations: Sequence[AgentRegistration]


@dataclass(frozen=True, slots=True)
class RegisteredAgent:
    client: AgentClient
    roles: tuple[tuple[str, str], ...]
    """Pairs of project and role."""
    token: str | None = field(default=None, repr=False)
    """Only there when it was made just now. Nobody can look it up later."""


class AgentService:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        clock: Clock,
        ids: IdGenerator,
        remote_accounts: Callable[[], Awaitable[Mapping[str, str]]],
    ) -> None:
        self._unit_of_work = unit_of_work
        self._clock = clock
        self._ids = ids
        self._remote_accounts = remote_accounts

    async def list(self) -> Sequence[AgentClient]:
        async with self._unit_of_work() as uow:
            return await uow.agents.list()

    async def inspect(self, name: str) -> AgentDetails:
        async with self._unit_of_work() as uow:
            client = await uow.agents.find(name)
            if client is None:
                raise agent_not_registered(name)
            roles = _roles(name, await uow.projects.list())
            return AgentDetails(client, roles, await uow.agents.registrations(name))

    async def register(self, name: str, manifest: AgentManifest, caller: Caller) -> RegisteredAgent:
        """Register an agent, or replace the manifest of a registered one.

        A default project without a role there is refused, not an error. An agent without a
        token gets one. Nothing is written when nothing is new.
        """
        now = self._clock.now()
        async with self._unit_of_work() as uow:
            roles = _roles(name, await uow.projects.list())
            requested = manifest.default_project
            granted = requested in dict(roles)
            current = await uow.agents.find(name)
            kept = current.default_project if current else None
            client = AgentClient(
                name=name, manifest=manifest, default_project=requested if granted else kept
            )
            token = None if await uow.agents.has_token(name) else self._ids.token()
            if client == current and token is None:
                return RegisteredAgent(client, roles)
            await uow.agents.save(client)
            if token:
                await uow.agents.set_token(name, digest(token.encode()))
            uow.agents.add_registration(
                AgentRegistration(
                    registration_id=self._ids.new(IdPrefix.REGISTRATION),
                    agent=name,
                    registered_at=now,
                    requester=caller.requester,
                    manifest=manifest,
                    default_project_granted=granted,
                )
            )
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
                    input_summary="with a new token" if token else None,
                    policy_decision=f"default project {answer}" if requested else None,
                )
            )
            await uow.commit()
        return RegisteredAgent(client, roles, token)

    async def replace_token(self, name: str, caller: Caller) -> str:
        """Return a new token for an agent. The old one stops working at once."""
        token = self._ids.token()
        async with self._unit_of_work() as uow:
            if await uow.agents.find(name) is None:
                raise agent_not_registered(name)
            await uow.agents.set_token(name, digest(token.encode()))
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command="replace_agent_token",
                    result="succeeded",
                    correlation_id=caller.correlation_id,
                    agent=name,
                )
            )
            await uow.commit()
        return token

    async def authenticate(self, token: str) -> AgentClient:
        """Find out which agent a token belongs to."""
        async with self._unit_of_work() as uow:
            agent = await uow.agents.find_by_token(digest(token.encode()))
        if agent is None:
            raise MandorError(
                ErrorCode.AUTHENTICATION_REQUIRED,
                "the token of an agent is missing or not valid; "
                "`mandor agent register <agent> --new-token` prints a new one",
            )
        return agent

    async def remote_caller(self, account: str | None, correlation_id: str) -> Caller:
        """Resolve a verified account for each request, even on an existing connection."""
        accounts = await self._remote_accounts()
        if account and (name := accounts.get(account)):
            async with self._unit_of_work() as uow:
                if await uow.agents.find(name) is not None:
                    return Caller(f"agent:{name} (github:{account})", correlation_id, name, account)
        raise MandorError(ErrorCode.PROJECT_ACCESS_DENIED, "this account has no registered agent")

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


def _roles(agent: str, projects: Sequence[Project]) -> tuple[tuple[str, str], ...]:
    return tuple((p.name, role) for p in projects if (role := p.role_of(agent)))
