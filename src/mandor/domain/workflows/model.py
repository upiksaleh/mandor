from collections.abc import Mapping
from dataclasses import dataclass
from enum import StrEnum

from mandor.domain.common.errors import ErrorCode, MandorError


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


@dataclass(frozen=True, slots=True, kw_only=True)
class WorkflowRule:
    """One prompt for one agent that holds `role` in the project."""

    name: str
    version: int
    digest: str
    engine: str
    prompt: str
    role: str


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

    def workflow(self, name: str) -> WorkflowRule:
        if name not in self.workflows:
            raise MandorError(
                ErrorCode.WORKFLOW_NOT_FOUND, f"no workflow named {name}", details={"name": name}
            )
        return self.workflows[name]
