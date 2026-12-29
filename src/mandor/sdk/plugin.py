"""What a plugin is. mandor finds it through an entry point in the group `mandor.plugins`."""

from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

from mandor.sdk.event_source import EventSource
from mandor.sdk.publisher import Publisher
from mandor.sdk.runner import Runner
from mandor.sdk.workflow_engine import WorkflowEngine

API_VERSION = 0
"""Zero means that any release may change the contracts."""


@dataclass(frozen=True, slots=True, kw_only=True)
class PluginContext:
    """All a plugin gets from mandor. It never sees the database: it reports, mandor decides."""

    data_path: Path
    """Where files may be stored that belong to neither a project nor a repository."""
    project_path: Path
    """The folder of `mandor.yaml`."""
    environment: Mapping[str, str]
    run_as: str | None = None
    """The system user agents have to run as, if not the one running mandor."""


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
