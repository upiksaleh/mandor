"""Checks of the installation. None of them may write anything."""

import os
import subprocess
from collections.abc import Iterator
from pathlib import Path

from mandor.application.queries.doctor import CheckResult, CheckStatus, DoctorReport
from mandor.domain.common.errors import MandorError
from mandor.infrastructure.config.loader import LoadedConfig
from mandor.infrastructure.filesystem.definitions import load_definitions
from mandor.infrastructure.persistence.database import FILE_MODE
from mandor.infrastructure.persistence.schema import MIGRATE_HINT, require_current_schema

_GIT_TIMEOUT_SECONDS = 10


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
            _check_definitions(config),
            *_check_database(config.database_path),
            git,
            *_check_repositories(config, has_git=git.status is CheckStatus.OK),
        )
    )


def _check_definitions(config: LoadedConfig) -> CheckResult:
    folder = config.definitions_path
    try:
        load_definitions(folder, config.settings.defaults.workflow_engine)
    except MandorError as error:
        return CheckResult("definitions", CheckStatus.FAIL, error.message)
    return CheckResult("definitions", CheckStatus.OK, str(folder))


def _check_database(path: Path) -> Iterator[CheckResult]:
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
    # GIT_DIR and friends would make git answer about another repository.
    environment = {name: value for name, value in os.environ.items() if not name.startswith("GIT_")}
    return subprocess.run(
        ["git", *arguments],
        env=environment,
        check=True,
        capture_output=True,
        text=True,
        timeout=_GIT_TIMEOUT_SECONDS,
    ).stdout.strip()
