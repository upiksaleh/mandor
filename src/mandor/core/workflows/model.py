from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from datetime import timedelta
from enum import StrEnum
from pathlib import Path
from typing import Any

from mandor.sdk.agent_client import AgentSettings
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.workflow_engine import EngineWorkflow

type Fields = Mapping[str, Fields] | Collection[str]
"""The names a template can use at one level. Only a mapping has more levels below."""


class InputType(StrEnum):
    STRING = "string"
    NUMBER = "number"
    BOOLEAN = "boolean"


@dataclass(frozen=True, slots=True)
class InputField:
    name: str
    type: InputType
    required: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class PromptTemplate:
    name: str
    version: int
    digest: str
    inputs: tuple[InputField, ...]
    body: str


class ApprovalMode(StrEnum):
    NONE = "none"
    BEFORE_RUN = "before_run"
    UNTRUSTED = "untrusted"
    """Only when somebody without a say in the repository wrote what the agent would read."""


@dataclass(frozen=True, slots=True, kw_only=True)
class Trigger:
    """The event that starts a workflow without anybody asking for it.

    `inputs` holds a template for each input of the prompt, filled in from the work item.
    """

    event: str
    label: str | None
    """Only for an event that adds one."""
    inputs: Mapping[str, str]
    auto_start: bool = False


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowRule:
    """One prompt for the agent that holds `role` in the project.

    Without an `engine_workflow` that agent does all the work. With one, its steps do, and
    the agent only lends its profile.
    """

    name: str
    version: int
    digest: str
    engine: str
    prompt: str
    role: str
    approval: ApprovalMode
    max_runs: int
    """How often events may start it for the same work item."""
    engine_workflow: EngineWorkflow | None = None
    trigger: Trigger | None = None
    may_start: tuple[str, ...] = ()

    @property
    def warnings(self) -> tuple[str, ...]:
        """Name what works, but probably not the way somebody wants it."""
        found = self.engine_workflow.warnings if self.engine_workflow else ()
        if self.trigger and self.approval is ApprovalMode.NONE:
            found = (
                *found,
                f"workflow {self.name}: with `approval: none`, the agent also reads what "
                "strangers write, and nobody is asked first; leave out `approval` to be asked",
            )
        return found


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentProfile:
    """How a runner starts the agent of the same name. `env` holds `NAME` or `NAME=value`."""

    name: str
    version: int
    digest: str
    command: tuple[str, ...]
    env: tuple[str, ...]
    timeout_minutes: int
    instructions: str


@dataclass(frozen=True, slots=True, kw_only=True)
class AnswerSchema:
    """The form an answer has to have."""

    name: str
    path: Path
    """The file, for agents that read it themselves."""
    content: Mapping[str, Any]


@dataclass(frozen=True, slots=True, kw_only=True)
class SessionRule:
    """When an agent goes on with its last session, in which it still knows what it did and why."""

    reuse_within: timedelta
    """After its last use. An agent reads what is still in its cache much cheaper."""
    resumes_expired: bool
    """Whether it also goes on after that time."""


@dataclass(frozen=True, slots=True, kw_only=True)
class TurnProfile:
    """How a step of a workflow asks an agent. The name is only that of the file."""

    name: str
    digest: str
    """Of all that the agent would notice, unlike its time limit."""
    client: str
    settings: AgentSettings
    output: str | None
    """The schema of the answer. Without one, the answer is any text."""
    session: SessionRule | None
    """Without one, every turn starts a new session."""
    env: tuple[str, ...]
    timeout_minutes: int
    instructions: str
    on_limit: str = "fail"


@dataclass(frozen=True, slots=True, kw_only=True)
class Definitions:
    """Everything by name. The prompt of every workflow and the schema of every profile exist."""

    workflows: Mapping[str, WorkflowRule]
    prompts: Mapping[str, PromptTemplate]
    profiles: Mapping[str, AgentProfile]
    turn_profiles: Mapping[str, TurnProfile]
    schemas: Mapping[str, AnswerSchema]
    resources: Mapping[str, Mapping[str, Fields]]
    """What a prompt can name below `resources`, whichever project it is for."""

    def profile(self, name: str) -> AgentProfile:
        if name not in self.profiles:
            reason = f"there is no agent-profiles/{name}.yaml"
            if name in self.turn_profiles:
                reason = f"agent-profiles/{name}.yaml has version 2, for `mandor agent run` only"
            raise _no_agent(name, reason)
        return self.profiles[name]

    def turn_profile(self, name: str) -> TurnProfile:
        if name not in self.turn_profiles:
            reason = f"there is no agent-profiles/{name}.yaml"
            if name in self.profiles:
                reason = f"agent-profiles/{name}.yaml has version 1, and this needs version 2"
            raise _no_agent(name, reason)
        return self.turn_profiles[name]

    def prompt(self, name: str) -> PromptTemplate:
        if name not in self.prompts:
            raise MandorError(
                ErrorCode.PROMPT_TEMPLATE_INVALID,
                f"there is no prompts/{name}.md",
                details={"name": name},
            )
        return self.prompts[name]

    def workflow(self, name: str) -> WorkflowRule:
        if name not in self.workflows:
            raise MandorError(
                ErrorCode.WORKFLOW_NOT_FOUND, f"no workflow named {name}", details={"name": name}
            )
        return self.workflows[name]


def _no_agent(name: str, reason: str) -> MandorError:
    return MandorError(
        ErrorCode.RUNNER_UNAVAILABLE,
        f"agent {name} cannot be started: {reason}",
        details={"agent": name},
    )


DefinitionLoader = Callable[[], Awaitable[Definitions]]
