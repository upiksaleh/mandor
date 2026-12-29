from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml
from pydantic import ValidationError
from pydantic_settings import BaseSettings, InitSettingsSource, PydanticBaseSettingsSource
from pydantic_settings.exceptions import SettingsError
from sqlalchemy import make_url

from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.projects.model import Membership, ProjectDeclaration
from mandor.domain.repositories.model import RepositorySpec
from mandor.infrastructure.config.models import Declarations, ProjectEntry, Settings

_DUPLICATE_KEY = "duplicate key"


@dataclass(frozen=True, slots=True)
class LoadedConfig:
    path: Path
    settings: Settings
    database_path: Path
    projects: tuple[ProjectDeclaration, ...]


def load_config(path: Path, overrides: Mapping[str, Any] | None = None) -> LoadedConfig:
    """Read the file once and validate it. `overrides` win over environment and file."""
    path = path.absolute()
    content = _read(path)
    in_file = {key: content.pop(key) for key in Settings.model_fields if key in content}
    problems: list[dict[str, str]] = []

    settings = None
    try:
        settings = _settings(in_file, overrides or {})
    except ValidationError as error:
        problems += _problems(error)
    except SettingsError as error:
        # Its text names the setting and the source, not the value.
        problems.append({"path": "environment", "message": str(error)})

    declarations = None
    try:
        declarations = Declarations.model_validate(content)
    except ValidationError as error:
        problems += _problems(error)

    if settings is None or declarations is None:
        lines = "".join(f"\n  {problem['path']}: {problem['message']}" for problem in problems)
        raise MandorError(
            ErrorCode.CONFIG_INVALID,
            f"invalid configuration in {path}{lines}",
            details={"file": str(path), "errors": problems},
        )
    return LoadedConfig(
        path=path,
        settings=settings,
        database_path=path.parent / str(make_url(settings.storage.url).database),
        projects=tuple(
            _project(name, entry, path.parent) for name, entry in declarations.projects.items()
        ),
    )


class _UniqueKeyLoader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys, which would silently drop a project or a role."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict[Any, Any]:
        seen: set[str] = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            if key.value in seen:
                raise yaml.constructor.ConstructorError(None, None, _DUPLICATE_KEY, key.start_mark)
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def _read(path: Path) -> dict[Any, Any]:
    def invalid(reason: str) -> MandorError:
        return MandorError(
            ErrorCode.CONFIG_INVALID, f"{path}: {reason}", details={"file": str(path)}
        )

    try:
        content = yaml.load(path.read_text(encoding="utf-8"), Loader=_UniqueKeyLoader)
    except FileNotFoundError:
        raise invalid("configuration file not found; create one with `mandor init`") from None
    except OSError as error:
        raise invalid(f"cannot read the configuration file: {error.strerror}") from None
    except (yaml.YAMLError, ValueError) as error:
        # The parser quotes the offending text, which may be a secret, so only keep the position.
        mark = getattr(error, "problem_mark", None)
        where = f" at line {mark.line + 1}, column {mark.column + 1}" if mark else ""
        is_duplicate = getattr(error, "problem", None) == _DUPLICATE_KEY
        raise invalid(f"{_DUPLICATE_KEY if is_duplicate else 'not valid YAML'}{where}") from None
    if content is None:
        return {}
    if not isinstance(content, dict):
        raise invalid("the top level must be a mapping")
    return content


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


def _problems(error: ValidationError) -> list[dict[str, str]]:
    return [
        {
            "path": ".".join(str(part) for part in problem["loc"]),
            "message": "unknown key"
            if problem["type"] == "extra_forbidden"
            else problem["msg"].removeprefix("Value error, "),
        }
        for problem in error.errors(include_url=False, include_context=False, include_input=False)
    ]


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
            )
            for repository_name, repository in sorted(entry.repositories.items())
        ),
        memberships=tuple(
            Membership(agent=agent, role=membership.role)
            for agent, membership in sorted(entry.agents.items())
        ),
    )
