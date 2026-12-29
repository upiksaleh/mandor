from typing import Annotated, Literal

from pydantic import BaseModel, ConfigDict, Field, ValidationError, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

Text = Annotated[str, Field(min_length=1)]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class ServerSettings(Section):
    host: Text = "127.0.0.1"
    port: Annotated[int, Field(ge=1, le=65535)] = 8000


class StorageSettings(Section):
    url: str = "sqlite+aiosqlite:///./var/mandor.db"

    @field_validator("url")
    @classmethod
    def _is_sqlite_file(cls, value: str) -> str:
        expected = "must look like sqlite+aiosqlite:///<path to a file>"
        try:
            url = make_url(value)
        except ArgumentError:
            raise ValueError(expected) from None
        is_file = url.database and url.database != ":memory:"
        if url.drivername != "sqlite+aiosqlite" or url.host or url.query or not is_file:
            raise ValueError(expected)
        return value


class DefaultsSettings(Section):
    workflow_engine: Text = "builtin"
    reasoning_effort: Text = "medium"


class PluginsSettings(Section):
    enabled: tuple[Text, ...] = ()


class RunnerSettings(Section):
    run_as: Text | None = None

    @field_validator("run_as")
    @classmethod
    def _is_not_supported(cls, value: str | None) -> None:
        # Ignoring it would run agents with more rights than the operator believes.
        if value is not None:
            raise ValueError("not supported yet; leave it empty")


class Settings(BaseSettings):
    """Deployment settings. Environment variables may override them."""

    model_config = SettingsConfigDict(
        env_prefix="MANDOR_",
        env_nested_delimiter="__",
        extra="forbid",
        frozen=True,
        hide_input_in_errors=True,
    )

    server: ServerSettings = ServerSettings()
    storage: StorageSettings = StorageSettings()
    defaults: DefaultsSettings = DefaultsSettings()
    plugins: PluginsSettings = PluginsSettings()
    runner: RunnerSettings = RunnerSettings()


class RepositoryEntry(Section):
    provider: Text
    external_ref: Text
    role: Text
    default_branch: Text
    working_directory: Text
    setup: tuple[Text, ...] = ()


class AgentEntry(Section):
    role: Text


class ProjectEntry(Section):
    repositories: dict[Text, RepositoryEntry] = {}
    agents: dict[Text, AgentEntry] = {}


class Declarations(Section):
    """Entries that grant access. They come from the file only, never from the environment."""

    version: Literal[1]
    projects: dict[Text, ProjectEntry] = {}


def problems_of(error: ValidationError) -> list[dict[str, str]]:
    """Describe each mistake by its key, never by the value, which may be a secret."""
    return [
        {
            "path": ".".join(str(part) for part in problem["loc"]),
            "message": "unknown key"
            if problem["type"] == "extra_forbidden"
            else problem["msg"].removeprefix("Value error, "),
        }
        for problem in error.errors(include_url=False, include_context=False, include_input=False)
    ]
