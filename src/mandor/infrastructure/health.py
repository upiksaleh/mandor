"""Checks of the installation. None of them may write anything."""

import os
import shutil
import subprocess
from collections.abc import Iterator
from pathlib import Path

from mandor.adapters.workflow_engines import speckit_definition as speckit
from mandor.application.queries.doctor import CheckResult, CheckStatus, DoctorReport
from mandor.domain.common.errors import MandorError
from mandor.domain.workflows.model import Definitions
from mandor.infrastructure.config.loader import LoadedConfig
from mandor.infrastructure.filesystem.definitions import load_definitions
from mandor.infrastructure.persistence.database import FILE_MODE
from mandor.infrastructure.persistence.schema import (
    MIGRATE_HINT,
    read_agent_names,
    require_current_schema,
)
from mandor.infrastructure.worker_lock import is_worker_alive

_TIMEOUT_SECONDS = 10


def diagnose(config: LoadedConfig | MandorError) -> DoctorReport:
    """Run every check. Those that need the configuration are skipped when it is broken."""
    git = _check_git()
    if isinstance(config, MandorError):
        skipped = "skipped; fix the configuration first"
        return DoctorReport(
            (
                CheckResult("config", CheckStatus.FAIL, config.message),
                CheckResult("definitions", CheckStatus.WARN, skipped),
                CheckResult("database", CheckStatus.WARN, skipped),
                git,
                CheckResult("repositories", CheckStatus.WARN, skipped),
            )
        )
    return DoctorReport(
        (
            CheckResult("config", CheckStatus.OK, str(config.path)),
            *_check_definitions(config),
            *_check_database(config),
            git,
            *_check_repositories(config, has_git=git.status is CheckStatus.OK),
            _check_worker(config.data_path),
            _check_approvals(),
        )
    )


def _check_definitions(config: LoadedConfig) -> Iterator[CheckResult]:
    folder = config.definitions_path
    try:
        definitions = load_definitions(folder, config.settings.defaults.workflow_engine)
    except MandorError as error:
        yield CheckResult("definitions", CheckStatus.FAIL, error.message)
        return
    yield CheckResult("definitions", CheckStatus.OK, str(folder))
    yield from _check_commands(definitions)
    if any(rule.engine_workflow for rule in definitions.workflows.values()):
        yield _check_speckit()


def _check_commands(definitions: Definitions) -> Iterator[CheckResult]:
    for profile in definitions.profiles.values():
        name, command = f"agent profile {profile.name}", profile.command[0]
        if "/" in command and not command.startswith("/"):
            yield CheckResult(name, CheckStatus.OK, f"{command} is looked up in the worktree")
        elif found := shutil.which(command):
            yield CheckResult(name, CheckStatus.OK, found)
        else:
            # Not a failure: the examples cover agents that need not be installed.
            yield CheckResult(
                name,
                CheckStatus.WARN,
                f"command {command} was not found; install it or correct the profile",
            )


def _check_speckit() -> CheckResult:
    try:
        output = _output("specify", "--version")
        speckit.check_version(output)
    except MandorError as error:
        return CheckResult("spec kit", CheckStatus.WARN, error.message)
    except (OSError, subprocess.SubprocessError):
        return CheckResult("spec kit", CheckStatus.WARN, speckit.MISSING)
    return CheckResult("spec kit", CheckStatus.OK, output)


def _check_worker(data_path: Path) -> CheckResult:
    if is_worker_alive(data_path):
        return CheckResult("worker", CheckStatus.OK, "running")
    return CheckResult(
        "worker",
        CheckStatus.WARN,
        "not running, so operations stay queued; run `mandor worker run`",
    )


def _check_approvals() -> CheckResult:
    # The setting that would run agents as another user does not exist yet.
    return CheckResult(
        "approvals",
        CheckStatus.WARN,
        "agents run as you and could approve their own work; only their sandbox prevents it, "
        "so keep the sandbox options in every agent profile",
    )


def _check_database(config: LoadedConfig) -> Iterator[CheckResult]:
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
