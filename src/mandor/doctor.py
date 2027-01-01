"""Checks of the installation. None of them may write anything.

Whoever keeps a login for mandor may renew it, though, because it could not be checked otherwise.
"""

import asyncio
import os
import socket
import subprocess
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from mandor.config.loader import LoadedConfig
from mandor.core.workflows.model import Definitions
from mandor.sdk.agent_client import AgentClient, AgentTurn
from mandor.sdk.check import CheckResult, CheckStatus
from mandor.sdk.code_host import CodeHost
from mandor.sdk.errors import MandorError
from mandor.sdk.event_source import EventSource
from mandor.sdk.resource_provider import ResourceProvider
from mandor.sdk.runner import Runner
from mandor.sdk.secret import secret_path
from mandor.sdk.workflow_engine import WorkflowEngine
from mandor.storage.database import FILE_MODE
from mandor.storage.schema import (
    MIGRATE_HINT,
    read_agent_names,
    read_event_cursors,
    require_current_schema,
)
from mandor.worker.lock import is_worker_alive

_TIMEOUT_SECONDS = 10
_SILENCE = timedelta(minutes=5)
"""After this, asking for events no longer works, or nobody does it."""


@dataclass(frozen=True, slots=True)
class DoctorReport:
    results: tuple[CheckResult, ...]

    @property
    def healthy(self) -> bool:
        return all(result.status is not CheckStatus.FAIL for result in self.results)


def diagnose_broken(error: MandorError) -> DoctorReport:
    """Run the few checks that do not need the configuration."""
    skipped = "skipped; fix the configuration first"
    return DoctorReport(
        (
            CheckResult("config", CheckStatus.FAIL, error.message),
            CheckResult("definitions", CheckStatus.WARN, skipped),
            CheckResult("database", CheckStatus.WARN, skipped),
            _check_git(),
            CheckResult("repositories", CheckStatus.WARN, skipped),
        )
    )


def diagnose(
    config: LoadedConfig,
    runner: Runner,
    engines: Mapping[str, WorkflowEngine],
    providers: Mapping[str, ResourceProvider],
    code_hosts: Mapping[str, CodeHost],
    sources: Mapping[str, EventSource],
    clients: Mapping[str, AgentClient],
    load: Callable[[], Definitions],
) -> DoctorReport:
    git = _check_git()
    return DoctorReport(
        (
            CheckResult("config", CheckStatus.OK, str(config.path)),
            *_check_definitions(config, runner, engines, clients, load),
            *_check_database(config, sources),
            git,
            *_check_repositories(config, has_git=git.status is CheckStatus.OK),
            _check_worker(config.data_path),
            *_check_runner(config, runner),
            *_check_providers(providers),
            *_check_code_hosts(config, code_hosts),
        )
    )


def _check_definitions(
    config: LoadedConfig,
    runner: Runner,
    engines: Mapping[str, WorkflowEngine],
    clients: Mapping[str, AgentClient],
    load: Callable[[], Definitions],
) -> Iterator[CheckResult]:
    try:
        definitions = load()
    except MandorError as error:
        yield CheckResult("definitions", CheckStatus.FAIL, error.message)
        return
    yield CheckResult("definitions", CheckStatus.OK, str(config.definitions_path))
    yield from _check_commands(definitions, runner, clients)
    yield from _check_triggers(config, definitions)
    for name in sorted({rule.engine for rule in definitions.workflows.values()}):
        if result := engines[name].check(runner.probe):
            yield result


def _check_commands(
    definitions: Definitions, runner: Runner, clients: Mapping[str, AgentClient]
) -> Iterator[CheckResult]:
    programs = [(p.name, p.env, p.command[0]) for p in definitions.profiles.values()]
    for asked in definitions.turn_profiles.values():
        turn = AgentTurn(settings=asked.settings, schema=None, session="", is_new=True)
        programs.append((asked.name, asked.env, clients[asked.client].command(turn)[0]))
    for profile, env, command in programs:
        name = f"agent profile {profile}"
        if "/" in command and not command.startswith("/"):
            yield CheckResult(name, CheckStatus.OK, f"{command} is looked up in the worktree")
            continue
        # The full path, because a profile may set a PATH that has no shell.
        look = ("/bin/sh", "-c", 'command -v "$1"', "sh", command)
        code, found = runner.probe(look, env)
        if code == 0:
            yield CheckResult(name, CheckStatus.OK, found)
        else:
            # Not a failure: the examples cover agents that need not be installed.
            yield CheckResult(
                name,
                CheckStatus.WARN,
                f"command {command} was not found; install it or correct the profile",
            )


def _check_triggers(config: LoadedConfig, definitions: Definitions) -> Iterator[CheckResult]:
    """Find what would let a label have no effect. The label itself never shows a problem."""
    waiting = [rule for rule in definitions.workflows.values() if rule.trigger]
    if waiting:
        yield _check_server(config.settings.server.host, config.settings.server.port)
    for rule in waiting:
        provider = rule.trigger.event.partition(".")[0] if rule.trigger else None
        for project in config.projects:
            if provider not in [repository.provider for repository in project.repositories]:
                continue
            holders = [member.agent for member in project.memberships if member.role == rule.role]
            if len(holders) != 1:
                found = f"{', '.join(holders)} have" if holders else "no agent has"
                yield CheckResult(
                    f"trigger of {rule.name}",
                    CheckStatus.WARN,
                    f"starts nothing in project {project.name}, because {found} role {rule.role} "
                    "there; give the role to exactly one agent",
                )


def _check_server(host: str, port: int) -> CheckResult:
    try:
        socket.create_connection((host, port), timeout=1).close()
    except OSError:
        return CheckResult(
            "server",
            CheckStatus.WARN,
            f"nothing answers on {host}, port {port}, so no event can start a workflow; "
            "run `mandor server run`",
        )
    return CheckResult("server", CheckStatus.OK, f"answers on {host}, port {port}")


def _check_worker(data_path: Path) -> CheckResult:
    if is_worker_alive(data_path):
        return CheckResult("worker", CheckStatus.OK, "running")
    return CheckResult(
        "worker",
        CheckStatus.WARN,
        "not running, so operations stay queued; run `mandor worker run`",
    )


def _check_runner(config: LoadedConfig, runner: Runner) -> Iterator[CheckResult]:
    own = runner.check()
    if own:
        yield own
    if config.run_as is None:
        yield CheckResult(
            "approvals",
            CheckStatus.WARN,
            "agents run as you, so they can read your credentials; only their sandbox keeps them "
            "from approving their own work and from acting on GitHub as you or your bot, so keep "
            "the sandbox options in every agent profile, or set `run_as` under `runner`",
        )
    elif own and own.status is CheckStatus.OK:
        path = str(config.database_path)
        if runner.probe(("test", "-r", path))[0] == 0:
            yield CheckResult(
                "approvals",
                CheckStatus.FAIL,
                f"{config.run_as} can read {path}, so agents could approve their own work; "
                f"run `chmod {FILE_MODE:o} {path}`",
            )
        else:
            yield CheckResult(
                "approvals", CheckStatus.OK, f"{config.run_as} cannot open the database"
            )
        credentials: list[Any] = [config.plugin_settings]
        if config.remote_mcp:
            credentials.append(config.remote_mcp.credential_ref)
        for file in _secret_files(credentials, config.path.parent):
            if runner.probe(("test", "-r", str(file)))[0] == 0:
                yield CheckResult(
                    "credential",
                    CheckStatus.FAIL,
                    f"{config.run_as} can read {file}, so agents could act as mandor; "
                    f"run `chmod 600 {file}`",
                )
            else:
                yield CheckResult(
                    "credential", CheckStatus.OK, f"{config.run_as} cannot read {file}"
                )


def _secret_files(settings: Any, folder: Path) -> Iterator[Path]:
    """Find every credential file, including references nested in plugin settings."""
    nested: list[Any] = []
    if isinstance(settings, dict):
        nested += cast(dict[str, Any], settings).values()
    elif isinstance(settings, list):
        nested += cast(list[Any], settings)
    elif isinstance(settings, str) and (path := secret_path(settings, folder)):
        yield path
    for value in nested:
        yield from _secret_files(value, folder)


def _check_code_hosts(config: LoadedConfig, hosts: Mapping[str, CodeHost]) -> Iterator[CheckResult]:
    for name, host in hosts.items():
        repositories = tuple(
            repo.external_ref
            for project in config.projects
            for repo in project.repositories
            if repo.provider == name
        )
        yield from asyncio.run(host.check(repositories))


def _check_providers(providers: Mapping[str, ResourceProvider]) -> Iterator[CheckResult]:
    for provider in providers.values():
        if result := asyncio.run(provider.check()):
            yield result


def _check_database(
    config: LoadedConfig, sources: Mapping[str, EventSource]
) -> Iterator[CheckResult]:
    path = config.database_path
    try:
        mode = path.stat().st_mode & 0o777
    except FileNotFoundError:
        yield CheckResult(
            "database file", CheckStatus.FAIL, f"{path} does not exist; {MIGRATE_HINT}"
        )
        return
    except OSError as error:
        yield CheckResult(
            "database file",
            CheckStatus.FAIL,
            f"cannot access {path}: {error.strerror}; run mandor as the user that owns it",
        )
        return
    if mode == FILE_MODE:
        yield CheckResult("database file", CheckStatus.OK, f"{path} has mode {mode:04o}")
    else:
        yield CheckResult(
            "database file",
            CheckStatus.FAIL,
            f"{path} has mode {mode:04o}; run `chmod {FILE_MODE:o} {path}`",
        )
    try:
        require_current_schema(path)
    except MandorError as error:
        yield CheckResult("database revision", CheckStatus.FAIL, error.message)
    else:
        yield CheckResult("database revision", CheckStatus.OK, "up to date")
        yield from _check_registrations(config)
        yield from _check_polling(config, sources)


def _check_registrations(config: LoadedConfig) -> Iterator[CheckResult]:
    registered = read_agent_names(config.database_path)
    with_role = {member.agent for project in config.projects for member in project.memberships}
    for agent in sorted(with_role):
        if agent in registered:
            yield CheckResult(f"agent {agent}", CheckStatus.OK, "registered")
        else:
            yield CheckResult(
                f"agent {agent}",
                CheckStatus.WARN,
                f"has a role but is not registered; "
                f"run `mandor agent register {agent} --client <client>`",
            )


def _check_polling(
    config: LoadedConfig, sources: Mapping[str, EventSource]
) -> Iterator[CheckResult]:
    """Tell when mandor last asked for events, where it has to."""
    asked = {
        (spec.provider, spec.external_ref)
        for project in config.projects
        for spec in project.repositories
        if spec.provider in sources and sources[spec.provider].polls
    }
    cursors = read_event_cursors(config.database_path) if asked else {}
    for provider, repository in sorted(asked):
        read_at, error = cursors.get((provider, repository.casefold()), (None, None))
        when = (
            f"last asked at {read_at.isoformat(timespec='seconds')}" if read_at else "never asked"
        )
        if read_at and not error and datetime.now(UTC) - read_at < _SILENCE:
            status = CheckStatus.OK
        else:
            status, when = CheckStatus.WARN, f"{when}; {error or 'run `mandor server run`'}"
        yield CheckResult(f"events of {repository}", status, when)


def _check_git() -> CheckResult:
    try:
        return CheckResult("git", CheckStatus.OK, _git("--version"))
    except (OSError, subprocess.SubprocessError):
        return CheckResult("git", CheckStatus.FAIL, "git does not run; install git")


def _check_repositories(config: LoadedConfig, *, has_git: bool) -> Iterator[CheckResult]:
    for project in config.projects:
        for spec in project.repositories:
            status, message = _inspect_clone(Path(spec.working_directory), has_git=has_git)
            yield CheckResult(f"repository {project.name}/{spec.name}", status, message)


def _inspect_clone(directory: Path, *, has_git: bool) -> tuple[CheckStatus, str]:
    fix = "clone the repository there or correct working_directory"
    if not os.path.isdir(directory):
        return CheckStatus.FAIL, f"{directory} is not an accessible folder; {fix}"
    if not has_git:
        return CheckStatus.WARN, "skipped; install git first"
    try:
        # A subfolder of another clone also answers, so compare the root.
        is_clone = os.path.samefile(
            _git("-C", str(directory), "rev-parse", "--show-toplevel"), directory
        )
    except subprocess.CalledProcessError as error:
        reason = error.stderr.strip().splitlines()[-1:] or ["git failed"]
        return CheckStatus.FAIL, f"{directory} is not a usable git clone ({reason[0]}); {fix}"
    except (OSError, subprocess.SubprocessError):
        is_clone = False
    if not is_clone:
        return CheckStatus.FAIL, f"{directory} is not the root of a git clone; {fix}"
    return CheckStatus.OK, str(directory)


def _git(*arguments: str) -> str:
    return _output("git", *arguments)


def _output(*command: str) -> str:
    # GIT_DIR and friends would make git answer about another repository.
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return subprocess.run(
        command,
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=_TIMEOUT_SECONDS,
    ).stdout.strip()
