from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from mandor.application.commands.bootstrap_config import BootstrapConfig
from mandor.application.handlers.bootstrap_config import BootstrapConfigHandler
from mandor.application.ports.clock import Clock
from mandor.application.ports.ids import IdGenerator
from mandor.application.queries.doctor import DoctorReport
from mandor.application.queries.projects import ProjectQueries
from mandor.domain.common.errors import MandorError
from mandor.domain.common.ids import IdPrefix
from mandor.infrastructure.clock import SystemClock
from mandor.infrastructure.config.loader import LoadedConfig, load_config
from mandor.infrastructure.config.skeleton import write_skeleton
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

    projects: ProjectQueries


class Container:
    """Wires one invocation. Building it touches neither the config file nor the database."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.clock: Clock = SystemClock()
        self.ids: IdGenerator = RandomIdGenerator()
        self.correlation_id = self.ids.new(IdPrefix.CORRELATION)

    def write_skeleton(self) -> Path:
        return write_skeleton(self.config_path)

    def load_config(self) -> LoadedConfig:
        return load_config(self.config_path)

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
                    requester=current_os_user(),
                    correlation_id=self.correlation_id,
                )
            )
            yield Application(projects=ProjectQueries(unit_of_work))
        finally:
            await engine.dispose()
