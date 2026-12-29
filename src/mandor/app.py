import asyncio
import os
import pwd
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from mandor.config.definitions import load_definitions
from mandor.config.loader import LoadedConfig, load_config
from mandor.config.manifest import parse_manifest
from mandor.config.skeleton import write_skeleton
from mandor.core.agents.model import AgentManifest
from mandor.core.agents.service import AgentQueries, RegisterAgentHandler, SetDefaultProjectHandler
from mandor.core.approvals.service import ApprovalQueries, DecideApprovalHandler
from mandor.core.clock import Clock, SystemClock
from mandor.core.ids import IdGenerator, IdPrefix, RandomIdGenerator
from mandor.core.operations.control import ControlOperationHandler
from mandor.core.operations.publish import PublishOperationHandler
from mandor.core.operations.queries import OperationQueries
from mandor.core.operations.start import StartOperationHandler
from mandor.core.projects.service import BootstrapConfig, BootstrapConfigHandler, ProjectQueries
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.core.workflows.model import Definitions
from mandor.doctor import diagnose
from mandor.log import open_log
from mandor.plugins.builtin import BuiltinWorkflowEngine
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.plugins.push_branch import PushBranchPublisher
from mandor.plugins.speckit.engine import SpecKitWorkflowEngine
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.plugin import DoctorReport
from mandor.sdk.workflow_engine import WorkflowEngine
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


@dataclass(frozen=True, slots=True)
class Application:
    """The services an interface may call once the database is ready."""

    agents: AgentQueries
    approvals: ApprovalQueries
    control_operation: ControlOperationHandler
    decide_approval: DecideApprovalHandler
    operations: OperationQueries
    projects: ProjectQueries
    publish_operation: PublishOperationHandler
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
        async with self._database() as (config, unit_of_work):
            runner = _runner(config)
            operations = OperationQueries(unit_of_work, runner, _engines(config, runner))
            yield Application(
                agents=AgentQueries(unit_of_work),
                approvals=ApprovalQueries(unit_of_work, operations),
                control_operation=ControlOperationHandler(unit_of_work, self.clock, self.ids),
                decide_approval=DecideApprovalHandler(unit_of_work, self.clock, self.ids),
                operations=operations,
                projects=ProjectQueries(unit_of_work),
                publish_operation=PublishOperationHandler(
                    unit_of_work, PushBranchPublisher(runner), self.clock, self.ids
                ),
                register_agent=RegisterAgentHandler(unit_of_work, self.clock, self.ids),
                set_default_project=SetDefaultProjectHandler(unit_of_work, self.clock, self.ids),
                start_operation=StartOperationHandler(
                    unit_of_work,
                    lambda: asyncio.to_thread(_load_definitions, config),
                    self.clock,
                    self.ids,
                ),
            )

    @asynccontextmanager
    async def worker(self) -> AsyncIterator[Worker]:
        """Hold the worker lock for as long as the worker is used."""
        async with self._database() as (config, unit_of_work):
            with hold_worker_lock(config.data_path):
                runner = _runner(config)
                leases = OperationLeases(
                    unit_of_work,
                    self.clock,
                    self.ids,
                    requester=self.requester,
                    runner=runner.name,
                )
                yield Worker(leases, runner, _engines(config, runner), open_log())

    @asynccontextmanager
    async def _database(self) -> AsyncIterator[tuple[LoadedConfig, UnitOfWorkFactory]]:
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
            yield config, unit_of_work
        finally:
            await engine.dispose()


def _runner(config: LoadedConfig) -> LocalRunner:
    return LocalRunner(config.data_path, os.environ)


def _engines(config: LoadedConfig, runner: LocalRunner) -> dict[str, WorkflowEngine]:
    return {
        "builtin": BuiltinWorkflowEngine(runner),
        "speckit": SpecKitWorkflowEngine(runner, config.data_path, config.path.parent),
    }


def _load_definitions(config: LoadedConfig) -> Definitions:
    return load_definitions(config.definitions_path, config.settings.defaults.workflow_engine)
