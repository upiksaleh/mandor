"""Finds plugins through entry points. The ones mandor brings along take the same way."""

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, replace
from importlib.metadata import EntryPoint, entry_points

from mandor.sdk import (
    API_VERSION,
    AgentClient,
    CodeHost,
    ErrorCode,
    EventSource,
    MandorError,
    Plugin,
    PluginContext,
    Publisher,
    ResourceProvider,
    Runner,
    WorkflowEngine,
)

GROUP = "mandor.plugins"
BUILT_IN = (
    "builtin",
    "claude_code",
    "codex",
    "github",
    "local_runner",
    "push_branch",
    "speckit",
)


@dataclass(frozen=True, slots=True)
class LoadedPlugin:
    name: str
    source: str
    """The installed package it comes from, with its version."""
    plugin: Plugin


@dataclass(frozen=True, slots=True)
class Extensions:
    """What the loaded plugins provide, by name."""

    workflow_engines: Mapping[str, WorkflowEngine]
    runners: Mapping[str, Runner]
    publishers: Mapping[str, Publisher]
    event_sources: Mapping[str, EventSource]
    resource_providers: Mapping[str, ResourceProvider]
    code_hosts: Mapping[str, CodeHost]
    agent_clients: Mapping[str, AgentClient]


def extensions(
    plugins: Iterable[LoadedPlugin],
    context: PluginContext,
    settings: Mapping[str, Mapping[str, object]],
) -> Extensions:
    """Create what the plugins provide. Each plugin only gets to see its own settings."""
    plugins = tuple(plugins)
    for name in sorted(settings.keys() - {p.name for p in plugins}):
        raise _unusable(name, "has settings, but is not named under plugins.enabled")
    contexts = {p.name: replace(context, settings=settings.get(p.name, {})) for p in plugins}
    return Extensions(
        _provided(((p.name, p.plugin.workflow_engines) for p in plugins), contexts),
        _provided(((p.name, p.plugin.runners) for p in plugins), contexts),
        _provided(((p.name, p.plugin.publishers) for p in plugins), contexts),
        _provided(((p.name, p.plugin.event_sources) for p in plugins), contexts),
        _provided(((p.name, p.plugin.resource_providers) for p in plugins), contexts),
        _provided(((p.name, p.plugin.code_hosts) for p in plugins), contexts),
        _provided(((p.name, p.plugin.agent_clients) for p in plugins), contexts),
    )


def _provided[T](
    offers: Iterable[tuple[str, Mapping[str, Callable[[PluginContext], T]]]],
    contexts: Mapping[str, PluginContext],
) -> dict[str, T]:
    result: dict[str, T] = {}
    for plugin, factories in offers:
        for name, factory in factories.items():
            if name in result:
                # Otherwise a plugin could quietly take the place of another one.
                raise _unusable(plugin, f"provides {name}, which another plugin already does")
            result[name] = factory(contexts[plugin])
    return result


def load_plugins(enabled: Iterable[str]) -> tuple[LoadedPlugin, ...]:
    """Load the built-in plugins and the enabled ones. Being installed is not enough to run."""
    found: dict[str, list[EntryPoint]] = {}
    for entry in entry_points(group=GROUP):
        found.setdefault(entry.name, []).append(entry)
    return tuple(_load(name, found) for name in dict.fromkeys((*BUILT_IN, *enabled)))


def _load(name: str, found: Mapping[str, list[EntryPoint]]) -> LoadedPlugin:
    entries = found.get(name, [])
    if not entries:
        raise _unusable(name, f"is not installed; installed are {', '.join(sorted(found))}")
    if len(entries) > 1:
        raise _unusable(name, f"is ambiguous: {' and '.join(map(_source, entries))} have it")
    try:
        plugin = entries[0].load()
    except Exception as error:
        raise _unusable(name, f"cannot be loaded: {type(error).__name__}: {error}") from error
    if not isinstance(plugin, Plugin):
        raise _unusable(name, f"is broken: {entries[0].value} is not a mandor.sdk.Plugin")
    if plugin.api_version != API_VERSION:
        raise _unusable(
            name, f"was made for plugin API {plugin.api_version}, this mandor has {API_VERSION}"
        )
    return LoadedPlugin(name, _source(entries[0]), plugin)


def _source(entry: EntryPoint) -> str:
    return f"{entry.dist.name} {entry.dist.version}" if entry.dist else "an unknown package"


def _unusable(name: str, reason: str) -> MandorError:
    return MandorError(
        ErrorCode.CONFIG_INVALID, f"plugin {name} {reason}", details={"plugin": name}
    )
