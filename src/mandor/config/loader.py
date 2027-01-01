from collections.abc import Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Any, cast

from pydantic import ValidationError
from pydantic_settings import BaseSettings, InitSettingsSource, PydanticBaseSettingsSource
from pydantic_settings.exceptions import SettingsError
from sqlalchemy import make_url

from mandor.config.models import (
    Declarations,
    ProjectEntry,
    RemoteMCPSettings,
    ResourceEntry,
    Settings,
    WorkerSettings,
    problems_of,
)
from mandor.core.merging.model import Condition, Queue
from mandor.core.projects.model import Membership, ProjectDeclaration
from mandor.core.worktrees.model import WorktreeRules
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.repository import RepositorySpec
from mandor.sdk.yaml_mapping import parse_mapping


@dataclass(frozen=True, slots=True)
class LoadedConfig:
    path: Path
    settings: Settings
    remote_mcp: RemoteMCPSettings | None
    queues: tuple[Queue, ...]
    worker: WorkerSettings
    database_path: Path
    keep_logs_days: int
    enabled_plugins: tuple[str, ...]
    """Those that run in addition to the built-in ones."""
    plugin_settings: Mapping[str, Mapping[str, object]]
    """By plugin. Only the plugin knows what they mean, and checks them."""
    run_as: str | None
    """The system user agents run as, if not the one running mandor."""
    worktrees_path: Path
    """Where new worktrees belong, unless agents have a user of their own."""
    worktree_rules: WorktreeRules
    projects: tuple[ProjectDeclaration, ...]
    resources: tuple[ResourceEntry, ...]
    """Those in this file. `load_resources` adds the ones in `.mandor/` and checks them all."""

    @property
    def data_path(self) -> Path:
        """Folder of the database. Worktrees, logs, and the worker lock live next to it."""
        return self.database_path.parent

    @property
    def definitions_path(self) -> Path:
        return self.path.parent / ".mandor"


def load_config(path: Path, overrides: Mapping[str, Any] | None = None) -> LoadedConfig:
    """Read the file once and validate it. `overrides` win over environment and file."""
    path = path.absolute()
    content = _read(path)
    in_file = {key: content.pop(key) for key in Settings.model_fields if key in content}
    # The address to listen on is a deployment setting. Who can connect is file-only.
    server = in_file.get("server")
    if isinstance(server, dict) and "remote_mcp" in server:
        content["server"] = {"remote_mcp": cast(dict[str, Any], server).pop("remote_mcp")}
    problems: list[dict[str, str]] = []

    settings = None
    try:
        settings = _settings(in_file, overrides or {})
    except ValidationError as error:
        problems += problems_of(error)
    except SettingsError as error:
        # Its text names the setting and the source, not the value.
        problems.append({"path": "environment", "message": str(error)})

    declarations = None
    try:
        declarations = Declarations.model_validate(content)
    except ValidationError as error:
        problems += problems_of(error)

    if settings is None or declarations is None:
        lines = "".join(f"\n  {problem['path']}: {problem['message']}" for problem in problems)
        raise MandorError(
            ErrorCode.CONFIG_INVALID,
            f"invalid configuration in {path}{lines}",
            details={"file": str(path), "errors": problems},
        )
    database_path = path.parent / str(make_url(settings.storage.url).database)
    worktrees = declarations.runner.worktrees
    folder = database_path.parent / "worktrees"
    if worktrees.folder:
        folder = path.parent / Path(worktrees.folder).expanduser()
    days = None if worktrees.keep == "until_closed" else int(worktrees.keep.removesuffix("d"))
    return LoadedConfig(
        path=path,
        settings=settings,
        remote_mcp=declarations.server.remote_mcp,
        queues=_queues(declarations),
        worker=declarations.worker,
        database_path=database_path,
        keep_logs_days=int(settings.storage.keep_logs.removesuffix("d")),
        enabled_plugins=declarations.plugins.enabled,
        plugin_settings=declarations.plugins.settings,
        run_as=declarations.runner.run_as,
        worktrees_path=folder,
        worktree_rules=WorktreeRules(worktrees.name, timedelta(days=days) if days else None),
        projects=tuple(
            _project(name, entry, path.parent) for name, entry in declarations.projects.items()
        ),
        resources=declarations.resources.desired,
    )


def _read(path: Path) -> dict[Any, Any]:
    def invalid(reason: str) -> MandorError:
        return MandorError(
            ErrorCode.CONFIG_INVALID, f"{path}: {reason}", details={"file": str(path)}
        )

    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise invalid("configuration file not found; create one with `mandor init`") from None
    except OSError as error:
        raise invalid(f"cannot read the configuration file: {error.strerror}") from None
    except UnicodeDecodeError:
        raise invalid("not valid UTF-8") from None
    return parse_mapping(text, invalid)


def _settings(in_file: dict[str, Any], overrides: Mapping[str, Any]) -> Settings:
    class SettingsWithFile(Settings):
        @classmethod
        def settings_customise_sources(
            cls,
            settings_cls: type[BaseSettings],
            init_settings: PydanticBaseSettingsSource,
            env_settings: PydanticBaseSettingsSource,
            dotenv_settings: PydanticBaseSettingsSource,
            file_secret_settings: PydanticBaseSettingsSource,
        ) -> tuple[PydanticBaseSettingsSource, ...]:
            return init_settings, env_settings, InitSettingsSource(settings_cls, in_file)

    return SettingsWithFile(**overrides)


def _project(name: str, entry: ProjectEntry, base: Path) -> ProjectDeclaration:
    return ProjectDeclaration(
        name=name,
        repositories=tuple(
            RepositorySpec(
                name=repository_name,
                provider=repository.provider,
                external_ref=repository.external_ref,
                role=repository.role,
                default_branch=repository.default_branch,
                working_directory=str(base / repository.working_directory),
                setup=repository.setup,
            )
            for repository_name, repository in sorted(entry.repositories.items())
        ),
        memberships=tuple(
            Membership(agent=agent, role=membership.role, mcp_workflows=membership.mcp_workflows)
            for agent, membership in sorted(entry.agents.items())
        ),
        operators=tuple(entry.operators),
        status_comments=entry.status_comments,
    )


def _queues(declarations: Declarations) -> tuple[Queue, ...]:
    queues: dict[str, Queue] = {}
    for name, project in declarations.projects.items():
        for key, repository in project.repositories.items():
            if not (settings := repository.merge):
                continue
            ref = repository.external_ref.casefold()
            if repository.provider != "github" or ref in queues:
                raise MandorError(
                    ErrorCode.CONFIG_INVALID,
                    f"projects.{name}.repositories.{key}.merge needs a unique GitHub repository",
                )
            for condition in settings.enter_when:
                if (
                    condition.label
                    and condition.label.casefold().startswith("risk:")
                    and not condition.paths
                ):
                    raise MandorError(
                        ErrorCode.CONFIG_INVALID,
                        f"projects.{name}.repositories.{key}.merge risk labels require paths",
                    )
            queues[ref] = Queue(
                project=name,
                repository=key,
                ref=ref,
                base=repository.default_branch,
                operators=project.operators,
                method=settings.method,
                checks=settings.checks,
                enter_when=tuple(
                    Condition(rule.approved_by, rule.label, rule.paths or ())
                    for rule in settings.enter_when
                ),
                on_conflict=settings.on_conflict,
                on_failure=settings.on_failure,
            )
    return tuple(queues.values())
