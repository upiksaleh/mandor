"""What an agent may see and do when it asks by itself, instead of an operator."""

import asyncio
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, cast

import pytest

from mandor.app import Application, Container
from mandor.core.caller import Caller, agent_caller
from mandor.core.operations.queries import OperationQueries
from mandor.sdk.errors import ErrorCode, MandorError

OPERATOR = Caller("ada", "cor_1")
CLAUDE = agent_caller("claude", "cor_1")


def _ask[T](config_file: Path, use: Callable[[Application], Awaitable[T]]) -> T:
    async def run() -> T:
        async with Container(config_file).application() as application:
            return await use(application)

    return asyncio.run(run())


def _refusal(config_file: Path, use: Callable[[Application], Awaitable[Any]]) -> MandorError:
    with pytest.raises(MandorError) as caught:
        _ask(config_file, use)
    return caught.value


@pytest.fixture
def ready(site: Any) -> Path:
    return site.config_file


@pytest.fixture
def operations(site: Any) -> tuple[str, str]:
    """One in each project."""
    return site.start("one"), site.start("two")


def test_agent_reads_the_operations_of_its_project(
    ready: Path, operations: tuple[str, str]
) -> None:
    own, _ = operations
    listed = _ask(ready, lambda a: a.operations.list(CLAUDE))
    assert [found.operation.operation_id for found in listed] == [own]
    assert _ask(ready, lambda a: a.operations.overview(own, CLAUDE)) == listed[0]
    assert (
        "private words" in _ask(ready, lambda a: a.operations.prompt(own, CLAUDE)).snapshot.prompt
    )
    assert _ask(ready, lambda a: a.operations.status(own, CLAUDE)).operation.operation_id == own


def test_agent_learns_nothing_about_other_projects(
    ready: Path, operations: tuple[str, str]
) -> None:
    _, foreign = operations
    reads: list[Callable[[Application], Awaitable[Any]]] = [
        lambda a: a.operations.overview(foreign, CLAUDE),
        lambda a: a.operations.prompt(foreign, CLAUDE),
        lambda a: a.operations.status(foreign, CLAUDE),
        lambda a: a.operations.history(foreign, CLAUDE),
        lambda a: a.projects.context("claude", "two"),
    ]
    for read in reads:
        refused = _refusal(ready, read)
        assert refused.code is ErrorCode.PROJECT_ACCESS_DENIED
        assert "two" not in refused.message
    assert _ask(ready, lambda a: a.operations.list(CLAUDE, "two")) == []


def test_operator_reads_everything(ready: Path, operations: tuple[str, str]) -> None:
    listed = _ask(ready, lambda a: a.operations.list(OPERATOR))
    assert {found.operation.operation_id for found in listed} == set(operations)
    for operation in operations:
        assert _ask(ready, lambda a, o=operation: a.operations.status(o, OPERATOR))


def test_lost_role_ends_the_access(ready: Path, operations: tuple[str, str]) -> None:
    own, _ = operations
    ready.write_text(ready.read_text().replace("claude: {", "codex: {"))
    refused = _refusal(ready, lambda a: a.operations.overview(own, CLAUDE))
    assert refused.code is ErrorCode.PROJECT_ACCESS_DENIED
    assert _ask(ready, lambda a: a.operations.list(CLAUDE)) == []


def test_only_status_looks_at_the_worktree(ready: Path, operations: tuple[str, str]) -> None:
    own, _ = operations

    async def without_a_runner(application: Application) -> None:
        unit_of_work = cast(Any, application.operations)._unit_of_work
        queries = OperationQueries(unit_of_work, cast(Any, None), {})
        assert await queries.list(CLAUDE)
        assert await queries.overview(own, CLAUDE)
        assert await queries.prompt(own, CLAUDE)

    _ask(ready, without_a_runner)


def test_project_context_is_the_named_or_the_default_project(ready: Path, site: Any) -> None:
    named = _ask(ready, lambda a: a.projects.context("claude", "one"))
    assert (named.project.name, named.role) == ("one", "developer")
    # Not even the only project is guessed.
    refused = _refusal(ready, lambda a: a.projects.context("claude"))
    assert refused.code is ErrorCode.PROJECT_CONTEXT_REQUIRED
    assert refused.details == {"projects": ["one"]}
    site.run("project", "set-default", "claude", "one")
    assert _ask(ready, lambda a: a.projects.context("claude")) == named
    assert _refusal(ready, lambda a: a.projects.context("claude", "absent")).code is (
        ErrorCode.PROJECT_NOT_FOUND
    )
