import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from mandor.core.approvals.model import request_approval
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.clock import Clock
from mandor.core.digest import digest
from mandor.core.ids import IdGenerator, IdPrefix
from mandor.core.operations.control import OperationControl
from mandor.core.operations.model import (
    IdempotencyRecord,
    InputValue,
    Operation,
    OperationState,
    PromptSnapshot,
    request,
    transition,
)
from mandor.core.projects.model import Project
from mandor.core.projects.resolution import Target, TargetRequest, resolve_target
from mandor.core.resources.model import ManagedResource
from mandor.core.resources.prompts import resource_context
from mandor.core.unit_of_work import UnitOfWork, UnitOfWorkFactory
from mandor.core.workflows.model import (
    AgentProfile,
    ApprovalMode,
    DefinitionLoader,
    Definitions,
    Fields,
    PromptTemplate,
    WorkflowRule,
)
from mandor.core.workflows.prompts import read_inputs, render
from mandor.sdk.errors import ErrorCode, MandorError


@dataclass(frozen=True, slots=True, kw_only=True)
class StartOperation:
    """Start a workflow. `inputs` holds text, converted to the types the prompt declares."""

    workflow: str
    inputs: Mapping[str, str]
    idempotency_key: str
    project: str | None = None
    repository: str | None = None
    agent: str | None = None
    work_item_id: str | None = None
    replaces: Operation | None = None
    outsider: str | None = None
    """Who wrote the inputs, when they have no say in the repository."""


class OperationStart:
    def __init__(
        self,
        unit_of_work: UnitOfWorkFactory,
        definitions: DefinitionLoader,
        clock: Clock,
        ids: IdGenerator,
    ) -> None:
        self._unit_of_work = unit_of_work
        self._definitions = definitions
        self._clock = clock
        self._ids = ids

    async def start(self, command: StartOperation, caller: Caller) -> Operation:
        """Store an operation with its snapshot, queued or waiting for approval.

        A refused request leaves only an audit record.
        """
        try:
            definitions = await self._definitions()
            async with self._unit_of_work() as uow:
                operation = await self._start(command, definitions, uow, caller)
                await uow.commit()
            return operation
        except MandorError as error:
            await self._record_refusal(command, error, caller)
            raise

    async def _start(
        self, command: StartOperation, definitions: Definitions, uow: UnitOfWork, caller: Caller
    ) -> Operation:
        earlier = await uow.idempotency.find(command.idempotency_key)
        if earlier is not None:
            operation = await uow.operations.find(earlier.operation_id)
            if operation is None or earlier.request_digest != _digest(command):
                raise MandorError(
                    ErrorCode.IDEMPOTENCY_CONFLICT,
                    "this idempotency key was already used for a different request",
                    details={"operation": earlier.operation_id},
                )
            return operation

        rule = definitions.workflow(command.workflow)
        # An operator, who names no work item, decides about every single run.
        item_id = command.work_item_id
        if item_id and await uow.operations.count(rule.name, item_id) >= rule.max_runs:
            raise MandorError(
                ErrorCode.RUN_LIMIT_REACHED,
                f"{rule.name} was started as often for this as its max_runs allows "
                f"({rule.max_runs}); raise it to go on",
                details={"workflow": rule.name, "max_runs": rule.max_runs},
            )
        inputs = read_inputs(definitions.prompts[rule.prompt].inputs, command.inputs)
        target = resolve_target(
            TargetRequest(
                role=rule.role,
                project=command.project,
                repository=command.repository,
                agent=command.agent,
            ),
            {project.name: project for project in await uow.projects.list()},
            {agent.name: agent for agent in await uow.agents.list()},
        )
        profile = definitions.profile(target.agent.name)

        now = self._clock.now()
        change = request(
            Operation(
                operation_id=self._ids.new(IdPrefix.OPERATION),
                project=target.project.name,
                repository=target.repository.spec.name,
                agent=target.agent.name,
                workflow=rule.name,
                requester=caller.requester,
                correlation_id=caller.correlation_id,
                created_at=now,
                work_item_id=command.work_item_id,
            )
        )
        resources = await uow.resources.list()
        snapshot = _snapshot(
            change.operation, definitions, rule, profile, target, inputs, resources
        )
        reason = None
        if command.replaces:
            # Reusing the inputs must also preserve why they needed approval.
            original = await uow.approvals.latest(command.replaces.operation_id)
            reason = original.reason if original else None
            control = OperationControl(self._unit_of_work, self._clock, self._ids)
            await control.cancel_in(uow, command.replaces, caller)
        await uow.operations.save(change)
        if command.outsider and not reason:
            place = target.repository.spec.external_ref
            reason = f"{command.outsider} wrote this, and has no say in {place}"
        waits = rule.approval is ApprovalMode.BEFORE_RUN or (
            rule.approval is ApprovalMode.UNTRUSTED and reason is not None
        )
        last = OperationState.AWAITING_APPROVAL if waits else OperationState.QUEUED
        for state in (OperationState.AUTHORIZED, OperationState.PLANNED, last):
            change = transition(change.operation, state, now)
            await uow.operations.save(change)
        uow.snapshots.add(snapshot)
        if waits:
            uow.approvals.add(
                request_approval(
                    self._ids.new(IdPrefix.APPROVAL), change.operation, now, reason=reason
                )
            )
        uow.idempotency.add(
            IdempotencyRecord(
                key=command.idempotency_key,
                request_digest=_digest(command),
                operation_id=change.operation.operation_id,
                created_at=now,
            )
        )
        uow.audit.add(
            AuditRecord(
                audit_id=self._ids.new(IdPrefix.AUDIT),
                occurred_at=now,
                requester=caller.requester,
                command="start_operation",
                result="succeeded",
                correlation_id=caller.correlation_id,
                operation_id=change.operation.operation_id,
                agent=target.agent.name,
                project=target.project.name,
                repository=target.repository.spec.name,
                input_reference=_digest(command),
                input_summary=f"workflow {rule.name}",
                policy_decision=f"agent has role {rule.role}"
                + (f"; an operator has to approve: {reason}" if waits and reason else ""),
                prompt_version=f"{snapshot.template_version} {snapshot.template_digest}",
                workflow_version=f"{rule.version} {rule.digest}",
            )
        )
        return change.operation

    async def _record_refusal(
        self, command: StartOperation, error: MandorError, caller: Caller
    ) -> None:
        async with self._unit_of_work() as uow:
            uow.audit.add(
                AuditRecord(
                    audit_id=self._ids.new(IdPrefix.AUDIT),
                    occurred_at=self._clock.now(),
                    requester=caller.requester,
                    command="start_operation",
                    result="refused",
                    correlation_id=caller.correlation_id,
                    agent=command.agent,
                    project=command.project,
                    repository=command.repository,
                    input_reference=_digest(command),
                    input_summary=f"workflow {command.workflow}",
                    # Only the code: the message may quote what the requester typed.
                    error=error.code,
                )
            )
            await uow.commit()


def render_prompt(
    template: PromptTemplate,
    operation: Operation,
    project: Project,
    *,
    agent: str,
    role: str,
    inputs: Mapping[str, InputValue],
    known: Mapping[str, Mapping[str, Fields]],
    resources: Sequence[ManagedResource],
) -> str:
    """Fill in a template for an operation. `known` are the resources a prompt may name."""
    [binding] = [found for found in project.repositories if found.spec.name == operation.repository]
    repository = binding.spec
    return render(
        template.body,
        {
            "project": {"name": project.name},
            "repository": {
                "name": repository.name,
                "provider": repository.provider,
                "external_ref": repository.external_ref,
                "role": repository.role,
                "default_branch": repository.default_branch,
            },
            "agent": {"name": agent, "role": role},
            "operation": {"id": operation.operation_id, "workflow": operation.workflow},
            "input": inputs,
            "resources": resource_context(known, resources, project, binding),
        },
    )


def _snapshot(
    operation: Operation,
    definitions: Definitions,
    rule: WorkflowRule,
    profile: AgentProfile,
    target: Target,
    inputs: dict[str, InputValue],
    resources: Sequence[ManagedResource],
) -> PromptSnapshot:
    template = definitions.prompts[rule.prompt]
    prompt = render_prompt(
        template,
        operation,
        target.project,
        agent=target.agent.name,
        role=rule.role,
        inputs=inputs,
        known=definitions.resources,
        resources=resources,
    )
    if profile.instructions:
        prompt = f"{profile.instructions.rstrip()}\n\n{prompt}"
    return PromptSnapshot(
        operation_id=operation.operation_id,
        prompt=prompt,
        prompt_digest=digest(prompt.encode()),
        inputs=inputs,
        workflow_version=rule.version,
        workflow_digest=rule.digest,
        template=template.name,
        template_version=template.version,
        template_digest=template.digest,
        profile_version=profile.version,
        profile_digest=profile.digest,
        command=profile.command,
        env=profile.env,
        timeout_minutes=profile.timeout_minutes,
        engine=rule.engine,
        engine_workflow=rule.engine_workflow.name if rule.engine_workflow else None,
        engine_definition=rule.engine_workflow.definition if rule.engine_workflow else None,
    )


def _digest(command: StartOperation) -> str:
    asked = {
        "workflow": command.workflow,
        "project": command.project,
        "repository": command.repository,
        "agent": command.agent,
        "inputs": dict(command.inputs),
    }
    return digest(json.dumps(asked, sort_keys=True).encode())
