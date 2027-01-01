from typing import Annotated, Any, Literal, Self

from pydantic import (
    BaseModel,
    ConfigDict,
    Field,
    HttpUrl,
    JsonValue,
    ValidationError,
    field_validator,
    model_validator,
)
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy import make_url
from sqlalchemy.exc import ArgumentError

from mandor.core.resources.model import Ownership
from mandor.core.worktrees.naming import name_problems

Text = Annotated[str, Field(min_length=1)]


class Section(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, hide_input_in_errors=True)


class RemoteMCPSettings(Section):
    base_url: HttpUrl
    client_id: Text
    credential_ref: Annotated[str, Field(pattern=r"^(env|file)://.+$")]
    accounts: dict[
        Annotated[str, Field(coerce_numbers_to_str=True, pattern=r"^[1-9][0-9]*$")], Text
    ]

    @field_validator("base_url")
    @classmethod
    def _public_origin(cls, value: HttpUrl) -> HttpUrl:
        if (
            value.scheme != "https"
            or value.username is not None
            or value.password is not None
            or value.path != "/"
            or value.query is not None
            or value.fragment is not None
        ):
            raise ValueError("expected a public HTTPS origin such as https://mcp.example.com")
        return value


class ServerAccess(Section):
    remote_mcp: RemoteMCPSettings | None = None


class ServerSettings(Section):
    host: Text = "127.0.0.1"
    port: Annotated[int, Field(ge=1, le=65535)] = 8000


class StorageSettings(Section):
    url: str = "sqlite+aiosqlite:///./var/mandor.db"
    keep_logs: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,3}d$")] = "30d"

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


Concurrency = Annotated[int, Field(strict=True, gt=0)]


class WorkerSettings(Section):
    parallel: Concurrency = 1
    per_agent: dict[Text, Concurrency] = {}


Names = Annotated[tuple[Text, ...], Field(min_length=1)]


class EnterWhen(Section):
    approved_by: Concurrency | Names | None = None
    label: Text | None = None
    paths: Names | None = None

    @model_validator(mode="after")
    def require_condition(self) -> Self:
        if not (self.approved_by or self.label or self.paths):
            raise ValueError("a merge condition cannot be empty")
        return self


class MergeSettings(Section):
    method: Literal["squash", "merge", "rebase"]
    checks: Literal["all"] | tuple[Text, ...]
    enter_when: tuple[EnterWhen, ...]
    on_conflict: Text | None = None
    on_failure: Text | None = None


class RepositoryEntry(Section):
    provider: Text
    external_ref: Text
    role: Text
    default_branch: Text
    working_directory: Text
    setup: tuple[Text, ...] = ()
    merge: MergeSettings | None = None


class AgentEntry(Section):
    role: Text
    mcp_workflows: tuple[Text, ...] = ()


class ProjectEntry(Section):
    repositories: dict[Text, RepositoryEntry] = {}
    agents: dict[Text, AgentEntry] = {}
    operators: tuple[Text, ...] = ()
    status_comments: bool = False


class PluginsEntry(Section):
    enabled: tuple[Text, ...] = ()
    settings: dict[Text, dict[str, Any]] = {}


class WorktreesEntry(Section):
    folder: Text | None = None
    name: Text = "{{ repository.name }}/{{ work_item.number }}-{{ work_item.slug }}"
    keep: Annotated[str, Field(pattern=r"^(until_closed|[1-9][0-9]{0,3}d)$")] = "until_closed"

    @field_validator("name")
    @classmethod
    def _is_usable(cls, value: str) -> str:
        problems = name_problems(value)
        if problems:
            raise ValueError("; ".join(problems))
        return value


class RunnerEntry(Section):
    run_as: Text | None = None
    worktrees: WorktreesEntry = WorktreesEntry()


class ResourceEntry(Section):
    provider: Text
    kind: Text
    project: Text
    repository: Text | None = None
    name: Text
    spec: dict[str, JsonValue] = {}
    ownership: Ownership = Ownership.MANAGED


class ResourcesEntry(Section):
    desired: tuple[ResourceEntry, ...] = ()


class Declarations(Section):
    """Entries that grant access or take it away. They come from the file only.

    An environment differs between a service and a shell, and may be set by somebody else.
    """

    version: Literal[1]
    server: ServerAccess = ServerAccess()
    plugins: PluginsEntry = PluginsEntry()
    worker: WorkerSettings = WorkerSettings()
    runner: RunnerEntry = RunnerEntry()
    projects: dict[Text, ProjectEntry] = {}
    resources: ResourcesEntry = ResourcesEntry()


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
