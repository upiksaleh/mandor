import asyncio
from collections.abc import Sequence
from typing import Annotated

import typer

from mandor.domain.operations.model import Operation, OperationState
from mandor.interfaces.cli.context import container_of
from mandor.interfaces.cli.start import (
    AgentOption,
    InputFileOption,
    InputOption,
    ProjectOption,
    RepositoryOption,
    start_operation,
)

operation_app = typer.Typer(help="Start and follow operations.", no_args_is_help=True)


@operation_app.command()
def start(
    ctx: typer.Context,
    workflow: Annotated[str, typer.Option(help="Workflow to run.")],
    project: ProjectOption = None,
    repository: RepositoryOption = None,
    agent: AgentOption = None,
    inputs: InputOption = None,
    input_files: InputFileOption = None,
) -> None:
    """Queue an operation and print its ID. Same as `mandor workflow run`."""
    start_operation(ctx, workflow, project, repository, agent, inputs, input_files)


@operation_app.command("list")
def list_operations(
    ctx: typer.Context,
    project: Annotated[str | None, typer.Option(help="Only this project.")] = None,
    state: Annotated[OperationState | None, typer.Option(help="Only this state.")] = None,
) -> None:
    """Show the 20 newest operations: ID, state, project, workflow, agent, and start time."""

    async def run() -> Sequence[Operation]:
        async with container_of(ctx).application() as application:
            return await application.operations.list(project, state)

    lines = [
        f"{operation.operation_id}  {operation.state:<17}  {operation.project}  "
        f"{operation.workflow}  {operation.agent}  "
        f"{operation.created_at.isoformat(timespec='seconds')}"
        for operation in asyncio.run(run())
    ]
    typer.echo("\n".join(lines) or "no operations")


@operation_app.command()
def status(ctx: typer.Context, operation: str) -> None:
    """Show one operation."""

    async def run() -> Operation:
        async with container_of(ctx).application() as application:
            return await application.operations.status(operation)

    found = asyncio.run(run())
    lines = [
        found.operation_id,
        f"  state: {found.state}",
        f"  project: {found.project}",
        f"  repository: {found.repository}",
        f"  agent: {found.agent}",
        f"  workflow: {found.workflow}",
        f"  started: {found.created_at.isoformat(timespec='seconds')} by {found.requester}",
    ]
    if found.failure:
        retryable = " (retryable)" if found.failure.retryable else ""
        lines.append(f"  error: {found.failure.code}: {found.failure.message}{retryable}")
    typer.echo("\n".join(lines))
