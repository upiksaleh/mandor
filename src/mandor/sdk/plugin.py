"""What a plugin is. mandor finds it through an entry point in the group `mandor.plugins`."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mandor.sdk.agent_client import AgentClient
from mandor.sdk.code_host import CodeHost
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import EventSource
from mandor.sdk.publisher import Publisher
from mandor.sdk.resource_provider import ResourceProvider
from mandor.sdk.runner import Runner
from mandor.sdk.secret import Secret, secret_path
from mandor.sdk.workflow_engine import WorkflowEngine

API_VERSION = 0
"""Zero means that any release may change the contracts."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PluginContext:
    """All a plugin gets from mandor. It never sees the database: it reports, mandor decides."""

    data_path: Path
    """Where files may be stored that belong to neither a project nor a repository."""
    config_path: Path
    """The `mandor.yaml` in use."""
    environment: Mapping[str, str] = field(repr=False)
    run_as: str | None = None
    """The system user agents have to run as, if not the one running mandor."""
    worktrees_path: Path | None = None
    """Where new worktrees belong, unless agents have a user of their own."""
    settings: Mapping[str, object] = field(default_factory=dict[str, object])
    """What `mandor.yaml` has for this plugin, unchecked. Raise `CONFIG_INVALID` for a mistake."""

    @property
    def project_path(self) -> Path:
        """The folder of `mandor.yaml`."""
        return self.config_path.parent

    def secret(self, ref: str) -> Secret:
        """Read what a `credential_ref` names: `env://NAME` or `file://<path>`.

        Call it when the secret is needed, not before, so that mandor works without it until
        then. Raises `ACTOR_NOT_AVAILABLE` when there is nothing to read.
        """
        path = secret_path(ref, self.project_path)
        if path:
            try:
                value, problem = path.read_text(encoding="utf-8").strip(), "the file is empty"
            except OSError as error:
                value, problem = "", str(error.strerror)
            except UnicodeDecodeError:
                value, problem = "", "it is not text"
            place = str(path)
        elif ref.startswith("env://"):
            place = ref.removeprefix("env://")
            value, problem = self.environment.get(place, "").strip(), "the variable is not set"
        else:
            # Without the text, which may be the secret itself.
            raise MandorError(
                ErrorCode.CONFIG_INVALID, "a credential is named as env://NAME or file://<path>"
            )
        if not value:
            raise MandorError(
                ErrorCode.ACTOR_NOT_AVAILABLE, f"cannot read the credential {place}: {problem}"
            )
        return Secret(value)


@dataclass(frozen=True, slots=True, kw_only=True)
class Plugin:
    """What a plugin adds, by the name that is used for it in configuration files."""

    api_version: int
    workflow_engines: Mapping[str, Callable[[PluginContext], WorkflowEngine]] = field(
        default_factory=dict[str, Callable[[PluginContext], WorkflowEngine]]
    )
    runners: Mapping[str, Callable[[PluginContext], Runner]] = field(
        default_factory=dict[str, Callable[[PluginContext], Runner]]
    )
    publishers: Mapping[str, Callable[[PluginContext], Publisher]] = field(
        default_factory=dict[str, Callable[[PluginContext], Publisher]]
    )
    event_sources: Mapping[str, Callable[[PluginContext], EventSource]] = field(
        default_factory=dict[str, Callable[[PluginContext], EventSource]]
    )
    resource_providers: Mapping[str, Callable[[PluginContext], ResourceProvider]] = field(
        default_factory=dict[str, Callable[[PluginContext], ResourceProvider]]
    )
    code_hosts: Mapping[str, Callable[[PluginContext], CodeHost]] = field(
        default_factory=dict[str, Callable[[PluginContext], CodeHost]]
    )
    agent_clients: Mapping[str, Callable[[PluginContext], AgentClient]] = field(
        default_factory=dict[str, Callable[[PluginContext], AgentClient]]
    )
