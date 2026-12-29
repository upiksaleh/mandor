import asyncio
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from mandor.application.commands.bootstrap_config import BootstrapConfig
from mandor.application.handlers.agents import RegisterAgentHandler, SetDefaultProjectHandler
from mandor.application.handlers.bootstrap_config import BootstrapConfigHandler
from mandor.application.handlers.start_operation import StartOperationHandler
from mandor.application.ports.clock import Clock
from mandor.application.ports.ids import IdGenerator
from mandor.application.queries.agents import AgentQueries
from mandor.application.queries.doctor import DoctorReport
from mandor.application.queries.operations import OperationQueries
from mandor.application.queries.projects import ProjectQueries
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.common.ids import IdPrefix
from mandor.domain.identity.model import AgentManifest
from mandor.domain.workflows.model import Definitions
from mandor.infrastructure.clock import SystemClock
from mandor.infrastructure.config.loader import LoadedConfig, load_config
from mandor.infrastructure.config.manifest import parse_manifest
from mandor.infrastructure.config.skeleton import write_skeleton
from mandor.infrastructure.filesystem.definitions import load_definitions
from mandor.infrastructure.health import diagnose
from mandor.infrastructure.ids import RandomIdGenerator
from mandor.infrastructure.os_user import current_os_user
from mandor.infrastructure.persistence.database import open_engine
from mandor.infrastructure.persistence.schema import (
    MigrationResult,
    migrate,
    require_current_schema,
)
from mandor.infrastructure.persistence.unit_of_work import SqlUnitOfWork


@dataclass(frozen=True, slots=True)
class Application:
    """The services an interface may call once the database is ready."""

    agents: AgentQueries
    operations: OperationQueries
    projects: ProjectQueries
    register_agent: RegisterAgentHandler
    set_default_project: SetDefaultProjectHandler
    start_operation: StartOperationHandler


class Container:
    """Wires one invocation. Building it touches neither the config file nor the database."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.clock: Clock = SystemClock()
        self.ids: IdGenerator = RandomIdGenerator()
        self.requester = current_os_user()
        self.correlation_id = self.ids.new(IdPrefix.CORRELATION)

    def write_skeleton(self) -> list[Path]:
        return write_skeleton(self.config_path)

    def load_config(self) -> LoadedConfig:
        return load_config(self.config_path)

    def load_definitions(self) -> Definitions:
        return _load_definitions(self.load_config())

    def load_manifest(self, path: Path) -> AgentManifest:
        try:
            content = path.read_bytes()
        except OSError as error:
            raise MandorError(
                ErrorCode.CONFIG_INVALID, f"cannot read {path}: {error.strerror}"
            ) from error
        return parse_manifest(content)

    def diagnose(self) -> DoctorReport:
        try:
            config = self.load_config()
        except MandorError as error:
            return diagnose(error)
        return diagnose(config)

    async def migrate_database(self) -> MigrationResult:
        return await migrate(self.load_config().database_path)

    @asynccontextmanager
    async def application(self) -> AsyncIterator[Application]:
        """Open the database and bring the stored projects in line with the config file."""
        config = self.load_config()
        require_current_schema(config.database_path)
        engine = open_engine(config.database_path)
        try:
            unit_of_work = partial(SqlUnitOfWork, engine)
            await BootstrapConfigHandler(unit_of_work, self.clock, self.ids).handle(
                BootstrapConfig(
                    projects=config.projects,
                    requester=self.requester,
                    correlation_id=self.correlation_id,
                )
            )
            yield Application(
                agents=AgentQueries(unit_of_work),
                operations=OperationQueries(unit_of_work),
                projects=ProjectQueries(unit_of_work),
                register_agent=RegisterAgentHandler(unit_of_work, self.clock, self.ids),
                set_default_project=SetDefaultProjectHandler(unit_of_work, self.clock, self.ids),
                start_operation=StartOperationHandler(
                    unit_of_work,
                    lambda: asyncio.to_thread(_load_definitions, config),
                    self.clock,
                    self.ids,
                ),
            )
        finally:
            await engine.dispose()


def _load_definitions(config: LoadedConfig) -> Definitions:
    return load_definitions(config.definitions_path, config.settings.defaults.workflow_engine)
