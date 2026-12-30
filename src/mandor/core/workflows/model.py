from collections.abc import Awaitable, Callable, Collection, Mapping
from dataclasses import dataclass
from enum import StrEnum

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


@dataclass(frozen=True, slots=True, kw_only=True)
class Trigger:
    """The event that starts a workflow without anybody asking for it.

    `inputs` holds a template for each input of the prompt, filled in from the work item.
    """

    event: str
    label: str
    inputs: Mapping[str, str]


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
    engine_workflow: EngineWorkflow | None = None
    trigger: Trigger | None = None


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


@dataclass(frozen=True, slots=True)
class Definitions:
    """Everything by name. The prompt of every workflow is present."""

    workflows: Mapping[str, WorkflowRule]
    prompts: Mapping[str, PromptTemplate]
    profiles: Mapping[str, AgentProfile]
    resources: Mapping[str, Mapping[str, Fields]]
    """What a prompt can name below `resources`, whichever project it is for."""

    def workflow(self, name: str) -> WorkflowRule:
        if name not in self.workflows:
            raise MandorError(
                ErrorCode.WORKFLOW_NOT_FOUND, f"no workflow named {name}", details={"name": name}
            )
        return self.workflows[name]


DefinitionLoader = Callable[[], Awaitable[Definitions]]
