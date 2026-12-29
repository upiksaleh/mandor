import re
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, ValidationError

from mandor.config.models import Section, Text, problems_of
from mandor.core.digest import digest
from mandor.core.workflows.model import (
    AgentProfile,
    ApprovalMode,
    Definitions,
    InputField,
    InputType,
    PromptTemplate,
    Trigger,
    WorkflowRule,
)
from mandor.core.workflows.prompts import CONTEXT_FIELDS, WORK_ITEM_FIELDS, template_problems
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.workflow_engine import WorkflowEngine
from mandor.sdk.yaml_mapping import parse_mapping

_NAME = re.compile(r"[a-z0-9]+(-[a-z0-9]+)*")
_FRONT_MATTER = re.compile(r"---\n(.*?)^---\n(.*)", re.DOTALL | re.MULTILINE)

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
    label: Text
    input: dict[InputName, str] = Field(default_factory=dict)


class WorkflowEntry(Section):
    version: Literal[1]
    engine: Text | None = None
    workflow: Text | None = None
    prompt: Text
    role: Text
    approval: ApprovalMode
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


@dataclass(frozen=True, slots=True)
class _File:
    name: str
    text: str
    digest: str
    invalid: Callable[[str], MandorError]


def load_definitions(
    folder: Path,
    default_engine: str,
    engines: Mapping[str, WorkflowEngine],
    event_types: Collection[str],
) -> Definitions:
    """Read and check every file, so a mistake shows before an agent runs.

    `event_types` are those a trigger may name.
    """
    prompts = {
        file.name: _prompt(file)
        for file in _files(folder / "prompts", ".md", ErrorCode.PROMPT_TEMPLATE_INVALID)
    }
    workflows = {
        file.name: _workflow(file, default_engine, prompts, engines, event_types)
        for file in _files(folder / "workflow-rules", ".yaml", ErrorCode.WORKFLOW_INVALID)
    }
    profiles = {
        file.name: _profile(file)
        for file in _files(folder / "agent-profiles", ".yaml", ErrorCode.CONFIG_INVALID)
    }
    return Definitions(workflows, prompts, profiles)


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
    return _File(name, text, digest(content), invalid)


def _prompt(file: _File) -> PromptTemplate:
    match = _FRONT_MATTER.fullmatch(file.text)
    if not match:
        raise file.invalid("must start with a block of settings between two `---` lines")
    settings, body = match.groups()
    # The added line breaks make reported line numbers those of the file.
    entry = _validated(PromptEntry, parse_mapping(f"\n{settings}", file.invalid), file)
    lines_before = file.text[: match.start(2)].count("\n")
    known = {**CONTEXT_FIELDS, "input": entry.input.keys()}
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
    event_types: Collection[str],
) -> WorkflowRule:
    entry = _validated(WorkflowEntry, parse_mapping(file.text, file.invalid), file)
    engine = entry.engine or default_engine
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
        approval=entry.approval,
        engine_workflow=engine_workflow,
        trigger=entry.trigger
        and Trigger(
            event=entry.trigger.event, label=entry.trigger.label, inputs=entry.trigger.input
        ),
    )


def _trigger_problems(
    trigger: TriggerEntry, prompt: PromptTemplate | None, event_types: Collection[str]
) -> Iterator[str]:
    """Find what would make every event of this trigger end without an operation."""
    if trigger.event not in event_types:
        known = ", ".join(sorted(event_types)) or "none"
        yield f"trigger.event: {trigger.event} is not supported; known events: {known}"
    for name, template in trigger.input.items():
        for problem in template_problems(template, WORK_ITEM_FIELDS):
            yield f"trigger.input.{name}: {problem}"
    if prompt is None:
        return
    for name in trigger.input.keys() - {field.name for field in prompt.inputs}:
        yield f"trigger.input.{name}: is not an input of prompt {prompt.name}"
    for field in prompt.inputs:
        if field.required and field.name not in trigger.input:
            yield f"trigger.input: prompt {prompt.name} requires {field.name}"


def _profile(file: _File) -> AgentProfile:
    entry = _validated(ProfileEntry, parse_mapping(file.text, file.invalid), file)
    return AgentProfile(name=file.name, digest=file.digest, **entry.model_dump())


def _validated[Entry: Section](entry: type[Entry], content: dict[Any, Any], file: _File) -> Entry:
    try:
        return entry.model_validate(content)
    except ValidationError as error:
        problems = [f"{problem['path']}: {problem['message']}" for problem in problems_of(error)]
        raise _invalid_entry(file, problems) from None


def _invalid_entry(file: _File, problems: list[str]) -> MandorError:
    return file.invalid("invalid definition" + "".join(f"\n  {problem}" for problem in problems))
