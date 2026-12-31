import json
import re
from collections.abc import Callable, Iterator, Mapping
from dataclasses import dataclass
from datetime import timedelta
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, ValidationError

from mandor.config.loader import LoadedConfig
from mandor.config.models import ResourceEntry, Section, Text, problems_of
from mandor.core.digest import digest
from mandor.core.projects.model import ProjectDeclaration
from mandor.core.resources.declarations import invalid_resources
from mandor.core.resources.model import ResourceDeclaration, prompt_key, title
from mandor.core.turns.answers import schema_problems
from mandor.core.workflows.model import (
    AgentProfile,
    AnswerSchema,
    ApprovalMode,
    Definitions,
    Fields,
    InputField,
    InputType,
    PromptTemplate,
    SessionRule,
    Trigger,
    TurnProfile,
    WorkflowRule,
)
from mandor.core.workflows.prompts import CONTEXT_FIELDS, WORK_ITEM_FIELDS, template_problems
from mandor.sdk.agent_client import AgentClient, AgentSettings
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.event_source import EventType
from mandor.sdk.resource_provider import ResourceCapabilities
from mandor.sdk.workflow_engine import WorkflowEngine
from mandor.sdk.yaml_mapping import parse_mapping

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_FRONT_MATTER = re.compile(r"---\n(.*?)^---\n(.*)", re.DOTALL | re.MULTILINE)
_SCHEMAS = Path(__file__).parent / "schemas"
_ANY_TEXT = "text"
"""The `output` of a profile whose answers have no form."""

InputName = Annotated[str, Field(pattern=r"^[a-z][a-z0-9_]*$")]


def _is_not_reserved(entry: str) -> str:
    if entry.upper().startswith("MANDOR_"):
        raise ValueError("variables of mandor itself are never passed on")
    return entry


EnvironmentEntry = Annotated[
    str, Field(pattern=r"^[A-Za-z_][A-Za-z0-9_]*(=|$)"), AfterValidator(_is_not_reserved)
]


class TriggerEntry(Section):
    event: Text
    label: Text | None = None
    input: dict[InputName, str] = Field(default_factory=dict)
    auto_start: bool = Field(default=False, strict=True)


class WorkflowEntry(Section):
    version: Literal[1]
    engine: Text | None = None
    workflow: Text | None = None
    prompt: Text
    role: Text
    approval: ApprovalMode | None = None
    max_runs: Annotated[int, Field(ge=1)] = 5
    may_start: tuple[Text, ...] = ()
    trigger: TriggerEntry | None = None


class InputEntry(Section):
    type: InputType
    required: bool


class PromptEntry(Section):
    version: Literal[1]
    input: dict[InputName, InputEntry] = Field(default_factory=dict)


class ProfileEntry(Section):
    version: Literal[1]
    command: Annotated[tuple[Text, ...], Field(min_length=1)]
    env: tuple[EnvironmentEntry, ...] = ()
    timeout_minutes: Annotated[int, Field(ge=1)]
    instructions: str = ""


class SessionEntry(Section):
    reuse_within: Annotated[str, Field(pattern=r"^[1-9][0-9]{0,3}[mhd]$")]
    when_expired: Literal["new", "resume"] = "new"


class TurnProfileEntry(Section):
    version: Literal[2]
    client: Text
    model: Text | None = None
    effort: Text | None = None
    args: tuple[Text, ...] = ()
    command: tuple[Text, ...] = ()
    output: Text = _ANY_TEXT
    session: SessionEntry | None = None
    env: tuple[EnvironmentEntry, ...] = ()
    timeout_minutes: Annotated[int, Field(ge=1)]
    instructions: str = ""
    on_limit: Literal["fail", "wait"] = "fail"


class ResourceFile(Section):
    version: Literal[1]
    desired: tuple[ResourceEntry, ...]


@dataclass(frozen=True, slots=True)
class _File:
    name: str
    path: Path
    text: str
    digest: str
    invalid: Callable[[str], MandorError]


def load_definitions(
    folder: Path,
    default_engine: str,
    engines: Mapping[str, WorkflowEngine],
    clients: Mapping[str, AgentClient],
    event_types: Mapping[str, EventType],
    resources: Mapping[str, Mapping[str, Fields]],
) -> Definitions:
    """Read and check every file, so a mistake shows before an agent runs.

    `event_types` are those a trigger may name, and `resources` those a prompt may use.
    """
    prompts = {
        file.name: _prompt(file, resources)
        for file in _files(folder / "prompts", ".md", ErrorCode.PROMPT_TEMPLATE_INVALID)
    }
    workflows = {
        file.name: _workflow(file, default_engine, prompts, engines, event_types)
        for file in _files(folder / "workflow-rules", ".yaml", ErrorCode.WORKFLOW_INVALID)
    }
    for rule in workflows.values():
        unknown = sorted(set(rule.may_start) - workflows.keys())
        if unknown:
            raise MandorError(
                ErrorCode.WORKFLOW_INVALID,
                f"workflow {rule.name}: may_start names unknown workflows {', '.join(unknown)}",
            )
    own = {
        schema.name: schema
        for schema in map(_schema, _files(_SCHEMAS, ".json", ErrorCode.CONFIG_INVALID))
    }
    schemas = dict(own)
    for file in _files(folder / "schemas", ".json", ErrorCode.CONFIG_INVALID):
        if (file.name in own and file.name != "risk") or file.name == _ANY_TEXT:
            raise file.invalid("mandor uses this name itself; choose another one")
        schemas[file.name] = _schema(file)
    profiles: dict[str, AgentProfile] = {}
    turn_profiles: dict[str, TurnProfile] = {}
    for file in _files(folder / "agent-profiles", ".yaml", ErrorCode.CONFIG_INVALID):
        content = parse_mapping(file.text, file.invalid)
        if content.get("version") == 2:
            turn_profiles[file.name] = _turn_profile(file, content, clients, schemas)
        else:
            entry = _validated(ProfileEntry, content, file)
            profiles[file.name] = AgentProfile(
                name=file.name, digest=file.digest, **entry.model_dump()
            )
    return Definitions(
        workflows=workflows,
        prompts=prompts,
        profiles=profiles,
        turn_profiles=turn_profiles,
        schemas=schemas,
        resources=resources,
    )


def load_resources(
    config: LoadedConfig, capabilities: Mapping[str, ResourceCapabilities]
) -> tuple[ResourceDeclaration, ...]:
    """Collect every declared resource, and check what it refers to.

    Whether its `spec` is right is up to the provider.
    """
    entries = [(str(config.path), entry) for entry in config.resources]
    folder = config.definitions_path / "resources"
    for file in _files(folder, ".yaml", ErrorCode.RESOURCE_SPEC_INVALID):
        content = _validated(ResourceFile, parse_mapping(file.text, file.invalid), file)
        entries += [(str(folder / f"{file.name}.yaml"), entry) for entry in content.desired]
    projects = {project.name: project for project in config.projects}
    declared: dict[tuple[str | None, ...], ResourceDeclaration] = {}
    names: dict[tuple[str, ...], str] = {}
    problems: list[str] = []
    for source, entry in entries:
        who = title(entry.project, entry.repository, entry.provider, entry.kind, entry.name)
        try:
            repository = _place(entry, projects, capabilities)
        except ValueError as error:
            problems.append(f"{source}: {who}: {error}")
            continue
        resource = ResourceDeclaration(
            provider=entry.provider,
            kind=entry.kind,
            project=entry.project,
            repository=repository,
            name=entry.name,
            spec=entry.spec,
            ownership=entry.ownership,
            source=source,
        )
        group = (entry.project, entry.provider, entry.kind)
        first = declared.setdefault((*group, repository, entry.name), resource)
        if first is not resource:
            problems.append(f"{source}: {resource}: is already declared in {first.source}")
        key = prompt_key(entry.name)
        other = names.setdefault((*group, key), entry.name)
        if other != entry.name:
            problems.append(
                f"{source}: {resource}: prompts cannot tell it from {other}, because both are "
                f"called {key} there"
            )
    if problems:
        raise invalid_resources(problems)
    return tuple(declared.values())


def _place(
    entry: ResourceEntry,
    projects: Mapping[str, ProjectDeclaration],
    capabilities: Mapping[str, ResourceCapabilities],
) -> str | None:
    """Return the repository a resource belongs to, if its kind is in one. Nothing is guessed."""
    if entry.provider not in capabilities:
        known = ", ".join(sorted(capabilities)) or "none"
        raise ValueError(f"provider {entry.provider} is not supported; known providers: {known}")
    kinds = capabilities[entry.provider].kinds
    if entry.kind not in kinds:
        known = ", ".join(sorted(kinds)) or "none"
        raise ValueError(f"kind {entry.kind} is not supported; known kinds: {known}")
    if entry.project not in projects:
        raise ValueError(f"there is no project {entry.project}")
    if not kinds[entry.kind].in_repository:
        if entry.repository is not None:
            raise ValueError(f"a {entry.kind} is not in a repository, so remove `repository`")
        return None
    names = [r.name for r in projects[entry.project].repositories if r.provider == entry.provider]
    if entry.repository in names or (entry.repository is None and len(names) == 1):
        return entry.repository or names[0]
    problem = f"there is no {entry.provider} repository {entry.repository}"
    if entry.repository is None:
        problem = "name the repository"
    raise ValueError(f"{problem}; the project has {', '.join(names) or 'none'}")


def _files(folder: Path, suffix: str, code: ErrorCode) -> Iterator[_File]:
    def invalid_at(path: Path) -> Callable[[str], MandorError]:
        return lambda reason: MandorError(code, f"{path}: {reason}", details={"file": str(path)})

    try:
        paths = sorted(path for path in folder.iterdir() if path.suffix == suffix)
    except FileNotFoundError:
        return
    except OSError as error:
        raise invalid_at(folder)(f"cannot read the folder: {error.strerror}") from error
    for path in paths:
        invalid = invalid_at(path)
        if not _NAME.fullmatch(path.stem):
            raise invalid("the name may only use lowercase letters, digits, and hyphens")
        yield _read(path, path.stem, invalid)


def _read(path: Path, name: str, invalid: Callable[[str], MandorError]) -> _File:
    try:
        content = path.read_bytes()
        text = content.decode().replace("\r\n", "\n")
    except OSError as error:
        raise invalid(f"cannot read the file: {error.strerror}") from error
    except UnicodeDecodeError:
        raise invalid("not valid UTF-8") from None
    return _File(name, path, text, digest(content), invalid)


def _prompt(file: _File, resources: Mapping[str, Mapping[str, Fields]]) -> PromptTemplate:
    match = _FRONT_MATTER.fullmatch(file.text)
    if not match:
        raise file.invalid("must start with a block of settings between two `---` lines")
    settings, body = match.groups()
    # The added line breaks make reported line numbers those of the file.
    entry = _validated(PromptEntry, parse_mapping(f"\n{settings}", file.invalid), file)
    lines_before = file.text[: match.start(2)].count("\n")
    known = {**CONTEXT_FIELDS, "input": entry.input.keys(), "resources": resources}
    problems = template_problems("\n" * lines_before + body, known)
    if problems:
        raise _invalid_entry(file, problems)
    return PromptTemplate(
        name=file.name,
        version=entry.version,
        digest=file.digest,
        inputs=tuple(InputField(name, i.type, i.required) for name, i in entry.input.items()),
        body=body,
    )


def _workflow(
    file: _File,
    default_engine: str,
    prompts: Mapping[str, PromptTemplate],
    engines: Mapping[str, WorkflowEngine],
    event_types: Mapping[str, EventType],
) -> WorkflowRule:
    entry = _validated(WorkflowEntry, parse_mapping(file.text, file.invalid), file)
    engine = entry.engine or default_engine
    by_default = ApprovalMode.UNTRUSTED if entry.trigger else ApprovalMode.NONE
    problems: list[str] = []
    engine_workflow = None
    if engine not in engines:
        problems.append(f"engine: {engine} is not supported")
    if entry.trigger is not None:
        problems += _trigger_problems(entry.trigger, prompts.get(entry.prompt), event_types)
    if entry.prompt not in prompts:
        problems.append(f"prompt: there is no prompts/{entry.prompt}.md")
    try:
        engine_workflow = engines[engine].load(entry.workflow) if engine in engines else None
    except ValueError as error:
        problems.append(f"workflow: {error}")
    if problems:
        raise _invalid_entry(file, problems)
    return WorkflowRule(
        name=file.name,
        version=entry.version,
        digest=file.digest,
        engine=engine,
        prompt=entry.prompt,
        role=entry.role,
        approval=entry.approval or by_default,
        max_runs=entry.max_runs,
        engine_workflow=engine_workflow,
        trigger=entry.trigger
        and Trigger(
            event=entry.trigger.event,
            label=entry.trigger.label,
            inputs=entry.trigger.input,
            auto_start=entry.trigger.auto_start,
        ),
        may_start=entry.may_start,
    )


def _trigger_problems(
    trigger: TriggerEntry, prompt: PromptTemplate | None, event_types: Mapping[str, EventType]
) -> Iterator[str]:
    """Find what would make every event of this trigger end without an operation."""
    event = event_types.get(trigger.event)
    if event is None:
        known = ", ".join(sorted(event_types)) or "none"
        yield f"trigger.event: {trigger.event} is not supported; known events: {known}"
    elif event.adds_label and trigger.label is None:
        yield f"trigger.label: Field required, because {event.name} adds a label"
    elif not event.adds_label and trigger.label is not None:
        yield f"trigger.label: {event.name} adds no label, so remove this line"
    if trigger.auto_start and trigger.event != "github.issues.opened":
        yield "trigger.auto_start: only for github.issues.opened"
    fields = {**WORK_ITEM_FIELDS, **(event.details if event else {})}
    for name, template in trigger.input.items():
        for problem in template_problems(template, fields):
            yield f"trigger.input.{name}: {problem}"
    if prompt is None:
        return
    for name in trigger.input.keys() - {field.name for field in prompt.inputs}:
        yield f"trigger.input.{name}: is not an input of prompt {prompt.name}"
    for field in prompt.inputs:
        if field.required and field.name not in trigger.input:
            yield f"trigger.input: prompt {prompt.name} requires {field.name}"


def _turn_profile(
    file: _File,
    content: dict[Any, Any],
    clients: Mapping[str, AgentClient],
    schemas: Mapping[str, AnswerSchema],
) -> TurnProfile:
    entry = _validated(TurnProfileEntry, content, file)
    settings = AgentSettings(
        model=entry.model, effort=entry.effort, args=entry.args, command=entry.command
    )
    problems: list[str] = []
    if entry.client not in clients:
        known = ", ".join(sorted(clients))
        problems.append(f"client: {entry.client} is not supported; known clients: {known}")
    else:
        try:
            clients[entry.client].check(settings)
        except ValueError as error:
            problems.append(str(error))
        if entry.session and not clients[entry.client].remembers:
            problems.append(f"session: client {entry.client} remembers nothing to go on with")
    if entry.output != _ANY_TEXT and entry.output not in schemas:
        problems.append(f"output: there is no schemas/{entry.output}.json")
    if problems:
        raise _invalid_entry(file, problems)
    schema = None if entry.output == _ANY_TEXT else schemas[entry.output]
    noticed = entry.model_dump(mode="json", exclude={"timeout_minutes", "session"})
    return TurnProfile(
        name=file.name,
        digest=digest(json.dumps([noticed, schema and schema.content]).encode()),
        client=entry.client,
        settings=settings,
        output=schema.name if schema else None,
        session=entry.session and _session_rule(entry.session),
        env=entry.env,
        timeout_minutes=entry.timeout_minutes,
        instructions=entry.instructions,
        on_limit=entry.on_limit,
    )


def _session_rule(entry: SessionEntry) -> SessionRule:
    unit = {"m": "minutes", "h": "hours", "d": "days"}[entry.reuse_within[-1]]
    return SessionRule(
        reuse_within=timedelta(**{unit: int(entry.reuse_within[:-1])}),
        resumes_expired=entry.when_expired == "resume",
    )


def _schema(file: _File) -> AnswerSchema:
    try:
        content = json.loads(file.text)
    except json.JSONDecodeError as error:
        raise file.invalid(f"not valid JSON at line {error.lineno}: {error.msg}") from None
    problems = list(schema_problems(content))
    if not problems and content["type"] != "object":
        problems.append("the schema: type must be object, or some agents refuse it")
    if problems:
        raise _invalid_entry(file, problems)
    return AnswerSchema(name=file.name, path=file.path, content=content)


def _validated[Entry: Section](entry: type[Entry], content: dict[Any, Any], file: _File) -> Entry:
    try:
        return entry.model_validate(content)
    except ValidationError as error:
        problems = [f"{problem['path']}: {problem['message']}" for problem in problems_of(error)]
        raise _invalid_entry(file, problems) from None


def _invalid_entry(file: _File, problems: list[str]) -> MandorError:
    return file.invalid("invalid definition" + "".join(f"\n  {problem}" for problem in problems))
