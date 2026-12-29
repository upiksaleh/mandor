import asyncio
import os
import pwd
from collections.abc import AsyncGenerator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from mandor.config.definitions import load_definitions
from mandor.config.loader import LoadedConfig, load_config
from mandor.config.manifest import parse_manifest
from mandor.config.skeleton import write_skeleton
from mandor.core.agents.model import AgentManifest
from mandor.core.agents.service import AgentService
from mandor.core.approvals.service import ApprovalService
from mandor.core.caller import Caller
from mandor.core.clock import Clock, SystemClock
from mandor.core.ids import IdGenerator, IdPrefix, RandomIdGenerator
from mandor.core.operations.control import OperationControl
from mandor.core.operations.publish import OperationPublish
from mandor.core.operations.queries import OperationQueries
from mandor.core.operations.start import OperationStart
from mandor.core.projects.service import ProjectService
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.core.workflows.model import Definitions
from mandor.doctor import DoctorReport, diagnose
from mandor.log import open_log
from mandor.registry import Extensions, LoadedPlugin, extensions, load_plugins
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.plugin import PluginContext
from mandor.storage.database import open_engine
from mandor.storage.schema import MigrationResult, migrate, require_current_schema
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import OperationLeases
from mandor.worker.lock import hold_worker_lock
from mandor.worker.loop import Worker


def current_os_user() -> str:
    """Name the user running this process. Environment variables could lie about it."""
    uid = os.getuid()
    try:
        return pwd.getpwuid(uid).pw_name
    except KeyError:
        return f"uid:{uid}"


# shortcut: the only ones there are; let the configuration choose once there is a second.
_RUNNER = "local"
_PUBLISHER = "push_branch"


@dataclass(frozen=True, slots=True)
class Application:
    """The services an interface may call once the database is ready."""

    agents: AgentService
    approvals: ApprovalService
    operation_control: OperationControl
    operation_publish: OperationPublish
    operation_start: OperationStart
    operations: OperationQueries
    projects: ProjectService


class Container:
    """Wires one invocation. Building it touches neither the config file nor the database."""

    def __init__(self, config_path: Path) -> None:
        self.config_path = config_path
        self.clock: Clock = SystemClock()
        self.ids: IdGenerator = RandomIdGenerator()
        self.caller = Caller(current_os_user(), self.ids.new(IdPrefix.CORRELATION))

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
            engines = _extensions(config).workflow_engines
        except MandorError as error:
            return diagnose(error, {})
        return diagnose(config, engines)

    def load_plugins(self) -> tuple[LoadedPlugin, ...]:
        return load_plugins(self.load_config().enabled_plugins)

    async def migrate_database(self) -> MigrationResult:
        return await migrate(self.load_config().database_path)

    @asynccontextmanager
    async def application(self) -> AsyncGenerator[Application]:
        async with self._database() as (config, unit_of_work):
            found = _extensions(config)
            runner = found.runners[_RUNNER]
            operations = OperationQueries(unit_of_work, runner, found.workflow_engines)
            parts = (unit_of_work, self.clock, self.ids)
            yield Application(
                agents=AgentService(*parts),
                approvals=ApprovalService(unit_of_work, operations, self.clock, self.ids),
                operation_control=OperationControl(*parts),
                operation_publish=OperationPublish(
                    unit_of_work, runner, found.publishers[_PUBLISHER], self.clock, self.ids
                ),
                operation_start=OperationStart(
                    unit_of_work,
                    lambda: asyncio.to_thread(_load_definitions, config),
                    self.clock,
                    self.ids,
                ),
                operations=operations,
                projects=ProjectService(*parts),
            )

    @asynccontextmanager
    async def worker(self) -> AsyncGenerator[Worker]:
        """Hold the worker lock for as long as the worker is used."""
        async with self._database() as (config, unit_of_work):
            with hold_worker_lock(config.data_path):
                found = _extensions(config)
                runner = found.runners[_RUNNER]
                leases = OperationLeases(
                    unit_of_work,
                    self.clock,
                    self.ids,
                    requester=self.caller.requester,
                    runner=runner.name,
                )
                yield Worker(leases, runner, found.workflow_engines, open_log())

    @asynccontextmanager
    async def _database(self) -> AsyncGenerator[tuple[LoadedConfig, UnitOfWorkFactory]]:
        """Open the database and bring the stored projects in line with the config file."""
        config = self.load_config()
        require_current_schema(config.database_path)
        engine = open_engine(config.database_path)
        try:
            unit_of_work = partial(SqlUnitOfWork, engine)
            await ProjectService(unit_of_work, self.clock, self.ids).bootstrap(
                config.projects, self.caller
            )
            yield config, unit_of_work
        finally:
            await engine.dispose()


def _extensions(config: LoadedConfig) -> Extensions:
    context = PluginContext(
        data_path=config.data_path, project_path=config.path.parent, environment=os.environ
    )
    return extensions(load_plugins(config.enabled_plugins), context)


def _load_definitions(config: LoadedConfig) -> Definitions:
    engines = _extensions(config).workflow_engines
    return load_definitions(
        config.definitions_path, config.settings.defaults.workflow_engine, engines
    )
