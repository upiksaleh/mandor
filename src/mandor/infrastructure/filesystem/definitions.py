import re
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Annotated, Any, Literal

from pydantic import AfterValidator, Field, ValidationError

from mandor.adapters.workflow_engines import speckit_definition as speckit
from mandor.application.prompts.template import template_problems
from mandor.domain.common.digest import digest
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.workflows.model import (
    AgentProfile,
    ApprovalMode,
    Definitions,
    EngineWorkflow,
    InputField,
    InputType,
    PromptTemplate,
    WorkflowRule,
)
from mandor.infrastructure.config.models import Section, Text, problems_of
from mandor.infrastructure.config.yaml_mapping import parse_mapping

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


class WorkflowEntry(Section):
    version: Literal[1]
    engine: Text | None = None
    workflow: Text | None = None
    prompt: Text
    role: Text
    approval: ApprovalMode
    trigger: dict[str, Any] | None = None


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


def load_definitions(folder: Path, default_engine: str) -> Definitions:
    """Read and check every file, so a mistake shows before an agent runs.

    Workflows of Spec Kit are read from `.specify/` next to the folder.
    """
    prompts = {
        file.name: _prompt(file)
        for file in _files(folder / "prompts", ".md", ErrorCode.PROMPT_TEMPLATE_INVALID)
    }
    workflows = {
        file.name: _workflow(file, default_engine, prompts, folder.parent / ".specify")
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
    problems = template_problems("\n" * lines_before + body, entry.input.keys())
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
    file: _File, default_engine: str, prompts: dict[str, PromptTemplate], speckit_folder: Path
) -> WorkflowRule:
    entry = _validated(WorkflowEntry, parse_mapping(file.text, file.invalid), file)
    engine = entry.engine or default_engine
    problems: list[str] = []
    if engine not in ("builtin", "speckit"):
        problems.append(f"engine: {engine} is not supported")
    if engine == "builtin" and entry.workflow is not None:
        problems.append("workflow: not used by engine builtin")
    if engine == "speckit" and not _NAME.fullmatch(entry.workflow or ""):
        problems.append("workflow: engine speckit needs the ID of a workflow in .specify/workflows")
    if entry.trigger is not None:
        problems.append("trigger: not supported yet")
    if entry.prompt not in prompts:
        problems.append(f"prompt: there is no prompts/{entry.prompt}.md")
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
        engine_workflow=_speckit_workflow(speckit_folder, entry.workflow or "")
        if engine == "speckit"
        else None,
    )


def _speckit_workflow(folder: Path, name: str) -> EngineWorkflow:
    path = folder / "workflows" / name / "workflow.yml"

    def invalid(reason: str) -> MandorError:
        return MandorError(
            ErrorCode.WORKFLOW_INVALID, f"{path}: {reason}", details={"file": str(path)}
        )

    file = _read(path, name, invalid)
    content = parse_mapping(file.text, invalid)
    problems = speckit.problems_of(content)
    if problems:
        raise _invalid_entry(file, problems)
    return EngineWorkflow(
        name=name,
        definition=file.text,
        steps=tuple(speckit.steps_of(content)),
        warnings=tuple(f"{path}: {warning}" for warning in speckit.warnings_of(content)),
    )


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
