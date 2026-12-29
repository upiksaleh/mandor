from datetime import UTC, datetime
from pathlib import Path

import pytest
from sqlalchemy.ext.asyncio import AsyncEngine

from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.domain.identity.model import AgentClient, AgentManifest
from mandor.domain.operations.model import (
    Operation,
    OperationFailure,
    OperationState,
    request,
    transition,
)
from mandor.domain.projects.model import Project
from mandor.infrastructure.persistence.database import open_engine
from mandor.infrastructure.persistence.schema import migrate
from mandor.infrastructure.persistence.unit_of_work import SqlUnitOfWork

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)
OPERATION = Operation(
    operation_id="op_1",
    project="example",
    repository="app",
    agent="claude",
    workflow="implement",
    requester="tester",
    correlation_id="cor_1",
    created_at=NOW,
)


async def _open(tmp_path: Path) -> AsyncEngine:
    """Return a database that holds `OPERATION` in state requested."""
    path = tmp_path / "mandor.db"
    await migrate(path)
    engine = open_engine(path)
    async with SqlUnitOfWork(engine) as uow:
        await uow.projects.save(Project("prj_1", "example", (), ()))
        await uow.agents.save(AgentClient(name="claude", manifest=AgentManifest(client="cli")))
        await uow.operations.save(request(OPERATION))
        await uow.commit()
    return engine


async def test_only_one_of_two_changes_to_the_same_state_succeeds(tmp_path: Path) -> None:
    engine = await _open(tmp_path)
    cancelled = transition(OPERATION, OperationState.CANCELLED, NOW)
    async with SqlUnitOfWork(engine) as uow:
        await uow.operations.save(cancelled)
        await uow.commit()
    # This caller decided on what it read before the other one committed.
    async with SqlUnitOfWork(engine) as uow:
        with pytest.raises(MandorError) as caught:
            await uow.operations.save(transition(OPERATION, OperationState.AUTHORIZED, NOW))
    assert caught.value.code is ErrorCode.STATE_TRANSITION_INVALID
    async with SqlUnitOfWork(engine) as uow:
        assert await uow.operations.find("op_1") == cancelled.operation
        events = await uow.operations.events("op_1")
    await engine.dispose()
    assert [event.to_state for event in events] == ["requested", "cancelled"]


async def test_state_that_came_back_is_not_mistaken_for_the_old_one(tmp_path: Path) -> None:
    engine = await _open(tmp_path)
    failure = OperationFailure(ErrorCode.RUNNER_UNAVAILABLE, "gone", retryable=True)
    seen: list[Operation] = [OPERATION]
    async with SqlUnitOfWork(engine) as uow:
        for state in ("authorized", "failed", "queued", "running", "failed"):
            to = OperationState(state)
            change = transition(seen[-1], to, NOW, failure if state == "failed" else None)
            await uow.operations.save(change)
            seen.append(change.operation)
        await uow.commit()
    async with SqlUnitOfWork(engine) as uow:
        assert await uow.operations.find("op_1") == seen[-1]
        with pytest.raises(MandorError) as caught:
            await uow.operations.save(transition(seen[2], OperationState.QUEUED, NOW))
    await engine.dispose()
    assert caught.value.code is ErrorCode.STATE_TRANSITION_INVALID


async def test_state_and_event_are_stored_together_or_not_at_all(tmp_path: Path) -> None:
    engine = await _open(tmp_path)
    async with SqlUnitOfWork(engine) as uow:
        await uow.operations.save(transition(OPERATION, OperationState.AUTHORIZED, NOW))
    async with SqlUnitOfWork(engine) as uow:
        assert await uow.operations.find("op_1") == OPERATION
        assert len(await uow.operations.events("op_1")) == 1
    await engine.dispose()
