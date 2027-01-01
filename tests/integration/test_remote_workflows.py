"""Permission to request a workflow belongs to the caller, not the executing agent."""

import asyncio
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from remote_client import CONFIG, SECRET, UPSTREAM

from mandor.app import Container
from mandor.core.audit import AuditRecord
from mandor.core.caller import agent_caller
from mandor.core.operations.start import StartOperation
from mandor.sdk.errors import ErrorCode, MandorError

ASK = StartOperation(
    project="one", workflow="implement", inputs={"task": "private words"}, idempotency_key="job-1"
)
MEMBER = "cloud: {role: reader, mcp_workflows: [implement]}"


@pytest.fixture
def allowed(site: Any) -> Path:
    config: Path = site.config_file
    text = config.read_text().replace("      claude:", f"      {MEMBER}\n      claude:")
    remote = CONFIG.replace("123: claude", "123: cloud, 456: cloud, 789: claude")
    config.write_text(text + remote)
    site.run("agent", "register", "cloud", "--client", "remote")
    return config


@pytest.mark.parametrize(
    ("subject", "command", "expected"),
    [
        ("123", replace(ASK, project=None), ErrorCode.PROJECT_CONTEXT_REQUIRED),
        ("123", replace(ASK, project="two"), ErrorCode.PROJECT_ACCESS_DENIED),
        ("123", replace(ASK, workflow="review"), ErrorCode.PROJECT_ACCESS_DENIED),
        ("789", ASK, ErrorCode.PROJECT_ACCESS_DENIED),
        ("123", replace(ASK, inputs={}), ErrorCode.PROMPT_CONTEXT_INCOMPLETE),
        ("123", replace(ASK, inputs={"agent": "codex"}), ErrorCode.PROMPT_CONTEXT_INCOMPLETE),
        ("123", replace(ASK, repository="unknown"), ErrorCode.REPOSITORY_REQUIRED),
    ],
)
async def test_refusal_creates_no_operation_or_approval(
    allowed: Path, subject: str, command: StartOperation, expected: ErrorCode
) -> None:
    container = Container(allowed)
    async with container.application() as app:
        caller = await app.agents.remote_caller(subject, "cor_test")
        with pytest.raises(MandorError) as denied:
            await app.operation_start.start(command, caller)
        assert denied.value.code == expected
        assert not await app.operations.list(container.caller)
        assert not await app.approvals.pending()


async def test_remote_start_is_scoped_to_the_requester_and_always_waits(allowed: Path) -> None:
    container = Container(allowed)
    async with container.application() as app:
        start = app.operation_start.start
        caller = await app.agents.remote_caller("123", "cor_first")
        await app.agents.set_default_project("cloud", "one", container.caller)
        command = replace(ASK, project=None)
        first, again = await asyncio.gather(start(command, caller), start(command, caller))
        assert first == again
        assert first.state == "awaiting_approval"
        assert (first.project, first.agent) == ("one", "claude")
        [waiting] = await app.approvals.pending()
        assert waiting.operation == first
        with pytest.raises(MandorError) as denied:
            await app.approvals.decide(waiting.approval.approval_id, True, caller, channel="cli")
        assert denied.value.code == ErrorCode.PROJECT_ACCESS_DENIED
        with pytest.raises(MandorError) as conflict:
            await start(replace(command, inputs={"task": "something else"}), caller)
        assert conflict.value.code == ErrorCode.IDEMPOTENCY_CONFLICT
        history = await app.operations.history(first.operation_id, container.caller)
        [audit] = [item for item in history.entries if isinstance(item, AuditRecord)]
        assert audit.requester == "agent:cloud (github:123)"
        assert (audit.agent, audit.correlation_id) == ("claude", "cor_first")
        assert audit.policy_decision and "approve" in audit.policy_decision
        for private in ("private words", "job-1", SECRET, UPSTREAM):
            assert private not in str(audit)

        other = await app.agents.remote_caller("456", "cor_other")
        second = await start(command, other)
        local = await start(ASK, container.caller)
        assert len({first.operation_id, second.operation_id, local.operation_id}) == 3
        assert local.state == "queued"
        with pytest.raises(MandorError) as denied:
            await start(ASK, agent_caller("cloud", "cor_local"))
        assert denied.value.code == ErrorCode.PROJECT_ACCESS_DENIED


@pytest.mark.parametrize("new", ["cloud: {role: reader}", "other: {role: reader}"])
async def test_retries_check_current_role_and_workflow_permission(allowed: Path, new: str) -> None:
    container = Container(allowed)
    async with container.application() as app:
        caller = await app.agents.remote_caller("123", "cor_test")
        first = await app.operation_start.start(ASK, caller)
        text = await asyncio.to_thread(allowed.read_text)
        await asyncio.to_thread(allowed.write_text, text.replace(MEMBER, new))
        async with container.application():
            pass  # Another command has loaded the change into the same database.
        for key in (ASK.idempotency_key, "another"):
            with pytest.raises(MandorError) as denied:
                await app.operation_start.start(replace(ASK, idempotency_key=key), caller)
            assert denied.value.code == ErrorCode.PROJECT_ACCESS_DENIED
            assert first.operation_id not in str(denied.value.details)
        [pending] = await app.approvals.pending()
        assert pending.operation == first
