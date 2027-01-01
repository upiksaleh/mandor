import asyncio
import os
import pwd
from collections.abc import AsyncGenerator, Mapping, Sequence
from contextlib import AbstractContextManager, asynccontextmanager, closing, suppress
from dataclasses import dataclass
from datetime import timedelta
from functools import partial
from pathlib import Path
from typing import TYPE_CHECKING

from structlog.typing import FilteringBoundLogger

from mandor.config.definitions import load_definitions, load_resources
from mandor.config.loader import LoadedConfig, load_config
from mandor.config.manifest import MANIFEST_SCHEMA, parse_manifest
from mandor.config.skeleton import write_skeleton
from mandor.core.actions.service import ActionService
from mandor.core.agents.model import AgentManifest
from mandor.core.agents.service import AgentService
from mandor.core.approvals.service import ApprovalService
from mandor.core.caller import Caller
from mandor.core.clock import Clock, SystemClock
from mandor.core.events.polling import EventPolling
from mandor.core.events.service import EventService
from mandor.core.ids import IdGenerator, IdPrefix, RandomIdGenerator
from mandor.core.merging.service import MergeService
from mandor.core.operations.control import OperationControl
from mandor.core.operations.publish import OperationPublish
from mandor.core.operations.queries import OperationQueries
from mandor.core.operations.start import OperationStart
from mandor.core.projects.service import ProjectService
from mandor.core.resources.declarations import check_specs, choose
from mandor.core.resources.model import ResourceDeclaration
from mandor.core.resources.prompts import resource_fields
from mandor.core.resources.service import ResourceService
from mandor.core.turns.service import TurnService
from mandor.core.unit_of_work import UnitOfWorkFactory
from mandor.core.workflows.model import DefinitionLoader, Definitions
from mandor.core.worktrees.service import WorktreeService
from mandor.doctor import DoctorReport, diagnose, diagnose_broken
from mandor.log import open_log
from mandor.registry import Extensions, LoadedPlugin, extensions, load_plugins
from mandor.sdk.check import CheckStatus
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import EventType
from mandor.sdk.plugin import PluginContext
from mandor.sdk.resource_provider import ResourceCapabilities
from mandor.sdk.runner import Runner
from mandor.sdk.workflow_engine import OPERATION_VARIABLE
from mandor.storage.database import open_engine
from mandor.storage.schema import MigrationResult, backup, migrate, require_current_schema
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import OperationLeases
from mandor.worker.lock import hold_up_lock, hold_worker_lock, is_worker_alive
from mandor.worker.loop import Worker

if TYPE_CHECKING:
    from mandor.server.http import HttpServer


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

    actions: ActionService
    agents: AgentService
    approvals: ApprovalService
    events: EventService
    merges: MergeService
    operation_control: OperationControl
    operation_publish: OperationPublish
    operation_start: OperationStart
    operations: OperationQueries
    projects: ProjectService
    resources: ResourceService
    turns: TurnService
    worktrees: WorktreeService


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

    def operation_of_workflow(self, code: ErrorCode, wish: str, advice: str) -> str | None:
        """Return the operation whose workflow runs this command, if one does.

        The rest is for the error when agents have a user of their own.
        """
        operation_id = os.environ.get(OPERATION_VARIABLE)
        if operation_id and self.load_config().run_as:
            # Told here, because this user would only learn that it cannot open the database.
            raise MandorError(
                code,
                f"a workflow cannot {wish} while `run_as` is set under `runner`: its steps run as "
                f"that user, who has no access to mandor; {advice}",
            )
        return operation_id or None

    async def load_definitions(self) -> Definitions:
        return await _load_definitions(self.load_config())

    async def load_resources(
        self, names: Sequence[str], project: str | None
    ) -> Sequence[ResourceDeclaration]:
        config = self.load_config()
        declared = await _load_resources(config, _extensions(config))
        return choose(declared, names, project, [known.name for known in config.projects])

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
            found = _extensions(config)
        except MandorError as error:
            return diagnose_broken(error)
        return diagnose(
            config,
            found.runners[_RUNNER],
            found.workflow_engines,
            found.resource_providers,
            found.code_hosts,
            found.event_sources,
            found.agent_clients,
            lambda: asyncio.run(_load_definitions(config)),
        )

    def load_plugins(self) -> tuple[LoadedPlugin, ...]:
        return load_plugins(self.load_config().enabled_plugins)

    async def migrate_database(self) -> MigrationResult:
        return await migrate(self.load_config().database_path)

    def backup_database(self, destination: Path) -> None:
        backup(self.load_config().database_path, destination)

    def data_path(self) -> Path:
        return self.load_config().data_path

    def worker_alive(self) -> bool:
        return is_worker_alive(self.load_config().data_path)

    def up_lock(self) -> AbstractContextManager[None]:
        return hold_up_lock(self.load_config().data_path)

    @asynccontextmanager
    async def application(self) -> AsyncGenerator[Application]:
        async with self._database() as (config, found, unit_of_work):
            yield self._application(config, unit_of_work, found)

    @asynccontextmanager
    async def worker(self) -> AsyncGenerator[Worker]:
        """Hold the worker lock for as long as the worker is used."""
        async with self._database() as (config, found, unit_of_work):
            with hold_worker_lock(config.data_path):
                runner = found.runners[_RUNNER]
                leases = OperationLeases(
                    unit_of_work,
                    self.clock,
                    self.ids,
                    requester=self.caller.requester,
                    runner=runner,
                    rules=config.worktree_rules,
                )
                application = self._application(config, unit_of_work, found)
                events = application.events
                send_status = (
                    events.send_status if any(p.status_comments for p in config.projects) else None
                )
                if send_status is not None:
                    await events.restore_child_approvals()
                worktrees = self._worktrees(config, unit_of_work, runner)
                yield Worker(
                    leases,
                    events.dispatch,
                    runner,
                    found.workflow_engines,
                    open_log(),
                    queues={
                        q.ref: partial(application.merges.advance, q, self.caller)
                        for q in config.queues
                    },
                    parallel=config.worker.parallel,
                    per_agent=config.worker.per_agent,
                    tidy=partial(worktrees.tidy, self.caller),
                    status=send_status,
                    clock=self.clock,
                    cleanup_logs=partial(self._cleanup_logs, config, unit_of_work),
                )

    @asynccontextmanager
    async def server(self) -> AsyncGenerator["HttpServer"]:
        """Listen for as long as the server is used."""
        # Imported here, because this alone takes longer than most commands.
        from mandor.server.http import HttpServer, create_app, listen
        from mandor.server.poller import Poller
        from mandor.server.remote import RemoteMCP

        async with self._database() as (config, found, unit_of_work):
            log = open_log()
            await _check_sources(config, found, log)
            application = self._application(config, unit_of_work, found)
            remote = None
            if access := config.remote_mcp:
                secret = await asyncio.to_thread(
                    _plugin_context(config).secret, access.credential_ref
                )
                remote = RemoteMCP(str(access.base_url).rstrip("/"), access.client_id, secret)
            app = create_app(
                application,
                found.event_sources,
                self.ids,
                log,
                parse_manifest,
                MANIFEST_SCHEMA,
                remote,
            )
            polling = EventPolling(unit_of_work, application.events, self.clock, self.ids)
            poller = Poller(polling, found.event_sources, log)
            settings = config.settings.server
            with closing(listen(settings.host, settings.port)) as listener:
                yield HttpServer(app, listener, poller, log)

    def _application(
        self, config: LoadedConfig, unit_of_work: UnitOfWorkFactory, found: Extensions
    ) -> Application:
        runner = found.runners[_RUNNER]
        operations = OperationQueries(unit_of_work, runner, found.workflow_engines)
        parts = (unit_of_work, self.clock, self.ids)
        actions = self._actions(unit_of_work, found)
        approvals = ApprovalService(unit_of_work, operations, self.clock, self.ids)
        start = self._operation_start(config, unit_of_work)
        control = OperationControl(*parts)
        merges = MergeService(
            *parts, config.queues, found.code_hosts["github"], runner, start, _loader(config)
        )
        return Application(
            merges=merges,
            actions=actions,
            agents=AgentService(*parts, remote_accounts=partial(_remote_accounts, config)),
            approvals=approvals,
            events=EventService(
                unit_of_work,
                start,
                actions,
                _loader(config),
                self.clock,
                self.ids,
                approvals,
                control,
                merges,
            ),
            operation_control=control,
            operation_publish=self._publish(unit_of_work, found),
            operation_start=start,
            operations=operations,
            projects=ProjectService(*parts),
            resources=ResourceService(unit_of_work, found.resource_providers, self.clock, self.ids),
            turns=TurnService(
                unit_of_work, _loader(config), found.agent_clients, runner, self.clock, self.ids
            ),
            worktrees=self._worktrees(config, unit_of_work, runner),
        )

    def _publish(self, unit_of_work: UnitOfWorkFactory, found: Extensions) -> OperationPublish:
        return OperationPublish(
            unit_of_work,
            found.runners[_RUNNER],
            found.publishers[_PUBLISHER],
            found.code_hosts,
            self.clock,
            self.ids,
        )

    def _actions(self, unit_of_work: UnitOfWorkFactory, found: Extensions) -> ActionService:
        return ActionService(
            unit_of_work,
            found.code_hosts,
            self._publish(unit_of_work, found),
            found.runners[_RUNNER],
            self.clock,
            self.ids,
        )

    def _worktrees(
        self, config: LoadedConfig, unit_of_work: UnitOfWorkFactory, runner: Runner
    ) -> WorktreeService:
        return WorktreeService(unit_of_work, runner, config.worktree_rules, self.clock, self.ids)

    async def _cleanup_logs(self, config: LoadedConfig, unit_of_work: UnitOfWorkFactory) -> None:
        cutoff = self.clock.now() - timedelta(days=config.keep_logs_days)
        async with unit_of_work() as uow:
            operation_ids = await uow.operations.logs_to_delete(cutoff)
        folder = config.data_path / "logs"
        for operation_id in operation_ids:
            with suppress(FileNotFoundError):
                (folder / f"{operation_id}.log").unlink()

    def _operation_start(
        self, config: LoadedConfig, unit_of_work: UnitOfWorkFactory
    ) -> OperationStart:
        return OperationStart(unit_of_work, _loader(config), self.clock, self.ids)

    @asynccontextmanager
    async def _database(
        self,
    ) -> AsyncGenerator[tuple[LoadedConfig, Extensions, UnitOfWorkFactory]]:
        """Open the database and bring what is declared in it in line with the configuration."""
        config = self.load_config()
        require_current_schema(config.database_path)
        found = _extensions(config)
        declared = await _load_resources(config, found)
        engine = open_engine(config.database_path)
        try:
            unit_of_work = partial(SqlUnitOfWork, engine)
            projects = ProjectService(unit_of_work, self.clock, self.ids)
            providers = found.resource_providers
            resources = ResourceService(unit_of_work, providers, self.clock, self.ids)
            async with unit_of_work() as uow:
                await projects.bootstrap(uow, config.projects, self.caller)
                await resources.bootstrap(uow, declared, self.caller)
                await uow.commit()
            yield config, found, unit_of_work
        finally:
            await engine.dispose()


async def _remote_accounts(config: LoadedConfig) -> Mapping[str, str]:
    previous = config.remote_mcp
    current = (await asyncio.to_thread(load_config, config.path)).remote_mcp
    if (
        not previous
        or not current
        or previous.base_url != current.base_url
        or previous.client_id != current.client_id
        or previous.credential_ref != current.credential_ref
    ):
        return {}
    return current.accounts


def _plugin_context(config: LoadedConfig) -> PluginContext:
    return PluginContext(
        data_path=config.data_path,
        config_path=config.path,
        environment=os.environ,
        run_as=config.run_as,
        worktrees_path=config.worktrees_path,
    )


def _extensions(config: LoadedConfig) -> Extensions:
    return extensions(
        load_plugins(config.enabled_plugins), _plugin_context(config), config.plugin_settings
    )


def _event_types(found: Extensions) -> dict[str, EventType]:
    sources = found.event_sources.values()
    return {event.name: event for source in sources for event in source.event_types}


async def _check_sources(
    config: LoadedConfig, found: Extensions, log: FilteringBoundLogger
) -> None:
    """Refuse to start when the events a workflow waits for would all be turned away."""
    for name, source in found.event_sources.items():
        result = source.check()
        if result.status is not CheckStatus.FAIL:
            continue
        workflows = (await _loader(config)()).workflows.values()
        known = {event.name for event in source.event_types}
        if any(rule.trigger and rule.trigger.event in known for rule in workflows):
            raise MandorError(ErrorCode.CONFIG_INVALID, result.message)
        log.warning("webhooks_refused", source=name, reason=result.message)


def _loader(config: LoadedConfig) -> DefinitionLoader:
    async def load() -> Definitions:
        # A worker runs for months, and a prompt can use a resource that was declared since.
        return await _load_definitions(await asyncio.to_thread(load_config, config.path))

    return load


async def _load_definitions(config: LoadedConfig) -> Definitions:
    found = _extensions(config)
    declared = await _load_resources(config, found)
    definitions = await asyncio.to_thread(
        load_definitions,
        config.definitions_path,
        config.settings.defaults.workflow_engine,
        found.workflow_engines,
        found.agent_clients,
        _event_types(found),
        resource_fields(declared, await _capabilities(found)),
    )
    for queue in config.queues:
        for workflow in (queue.on_failure, queue.on_conflict):
            if workflow and workflow not in definitions.workflows:
                raise MandorError(
                    ErrorCode.CONFIG_INVALID, f"unknown merge workflow {workflow} for {queue.ref}"
                )
    return definitions


async def _load_resources(
    config: LoadedConfig, found: Extensions
) -> tuple[ResourceDeclaration, ...]:
    """Read and check every declared resource, without asking any vendor."""
    declared = await asyncio.to_thread(load_resources, config, await _capabilities(found))
    await check_specs(declared, found.resource_providers)
    return declared


async def _capabilities(found: Extensions) -> Mapping[str, ResourceCapabilities]:
    return {name: await known.capabilities() for name, known in found.resource_providers.items()}
