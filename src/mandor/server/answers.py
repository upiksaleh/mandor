"""What agents are told, the same over HTTP and MCP.

Agents rely on these names: a field can be added, but not renamed or removed.
"""

from datetime import datetime
from typing import Self

from pydantic import BaseModel, ConfigDict

from mandor.core.agents.service import RegisteredAgent
from mandor.core.operations.model import OperationFailure, OperationState
from mandor.core.operations.queries import OperationOverview, OperationPrompt, OperationStatus
from mandor.core.projects.service import ProjectContext

LONGEST_TEXT = 20_000
"""In characters, so that the longest answer still fits what an agent reads at once."""
MOST_FILES = 100


class Answer(BaseModel):
    model_config = ConfigDict(frozen=True)


class RoleAnswer(Answer):
    project: str
    role: str


class AgentAnswer(Answer):
    agent: str
    default_project: str | None
    projects: tuple[RoleAnswer, ...]

    @classmethod
    def of(cls, found: RegisteredAgent) -> Self:
        return cls(
            agent=found.client.name,
            default_project=found.client.default_project,
            projects=tuple(RoleAnswer(project=name, role=role) for name, role in found.roles),
        )


class RepositoryAnswer(Answer):
    name: str
    provider: str
    external_ref: str
    role: str
    default_branch: str


class ProjectAnswer(Answer):
    project: str
    role: str
    repositories: tuple[RepositoryAnswer, ...]

    @classmethod
    def of(cls, found: ProjectContext) -> Self:
        return cls(
            project=found.project.name,
            role=found.role,
            repositories=tuple(
                RepositoryAnswer(
                    name=binding.spec.name,
                    provider=binding.spec.provider,
                    external_ref=binding.spec.external_ref,
                    role=binding.spec.role,
                    default_branch=binding.spec.default_branch,
                )
                for binding in found.project.repositories
                if binding.active
            ),
        )


class WorkItemAnswer(Answer):
    external_ref: str
    title: str
    url: str


class FailureAnswer(Answer):
    code: str
    message: str
    retryable: bool

    @classmethod
    def of(cls, failure: OperationFailure | None) -> Self | None:
        if failure is None:
            return None
        return cls(code=failure.code, message=failure.message, retryable=failure.retryable)


class OperationAnswer(Answer):
    operation_id: str
    state: OperationState
    project: str
    repository: str
    agent: str
    workflow: str
    created_at: datetime
    work_item: WorkItemAnswer | None
    failure: FailureAnswer | None
    approval_id: str | None

    @classmethod
    def of(cls, found: OperationOverview) -> Self:
        operation, item = found.operation, found.work_item
        return cls(
            operation_id=operation.operation_id,
            state=operation.state,
            project=operation.project,
            repository=operation.repository,
            agent=operation.agent,
            workflow=operation.workflow,
            created_at=operation.created_at,
            work_item=item
            and WorkItemAnswer(external_ref=item.external_ref, title=item.title, url=item.url),
            failure=FailureAnswer.of(operation.failure),
            approval_id=found.approval and found.approval.approval_id,
        )


class StartAnswer(Answer):
    operation_id: str
    state: OperationState
    approval_id: str | None


class OperationsAnswer(Answer):
    operations: tuple[OperationAnswer, ...]


class PromptAnswer(Answer):
    operation_id: str
    project: str
    repository: str
    agent: str
    workflow: str
    prompt: str
    prompt_digest: str

    @classmethod
    def of(cls, found: OperationPrompt) -> Self:
        operation = found.operation
        return cls(
            operation_id=operation.operation_id,
            project=operation.project,
            repository=operation.repository,
            agent=operation.agent,
            workflow=operation.workflow,
            prompt=found.snapshot.prompt,
            prompt_digest=found.snapshot.prompt_digest,
        )


class StepAnswer(Answer):
    step: str
    text: str
    is_cut: bool


class ResultAnswer(Answer):
    operation_id: str
    state: OperationState
    failure: FailureAnswer | None
    worktree: str | None
    branch: str | None
    commits: int | None
    uncommitted: tuple[str, ...]
    uncommitted_total: int | None
    output: str | None
    steps: tuple[StepAnswer, ...]
    pull_request: str | None
    """Its address, when the workflow opened one."""

    @classmethod
    def of(cls, found: OperationStatus) -> Self:
        report = found.report
        changes = report and report.changes
        return cls(
            operation_id=found.operation.operation_id,
            state=found.operation.state,
            failure=FailureAnswer.of(found.operation.failure),
            worktree=report and report.worktree,
            branch=report and report.branch,
            commits=changes.commits if changes else None,
            uncommitted=changes.uncommitted[:MOST_FILES] if changes else (),
            uncommitted_total=len(changes.uncommitted) if changes else None,
            # An agent sums up at the end, while a review names its findings first.
            output=("\n".join(report.output)[-LONGEST_TEXT:] or None) if report else None,
            steps=tuple(
                StepAnswer(
                    step=output.step,
                    text=output.text[:LONGEST_TEXT],
                    is_cut=output.is_cut or len(output.text) > LONGEST_TEXT,
                )
                for output in found.step_outputs
            ),
            pull_request=found.pull_request and found.pull_request.url,
        )
