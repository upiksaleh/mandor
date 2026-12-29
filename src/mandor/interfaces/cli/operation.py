import asyncio
from collections.abc import Sequence
from typing import Annotated

import typer

from mandor.application.commands.control_operation import CancelOperation, ResumeOperation
from mandor.application.commands.publish_operation import PublishOperation
from mandor.application.ports.publisher import Published
from mandor.application.ports.runner import RunReport
from mandor.application.queries.operations import OperationStatus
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
from mandor.interfaces.cli.terminal import plain

operation_app = typer.Typer(help="Start and follow operations.", no_args_is_help=True)

_SHOWN_FILES = 20
_NEXT = {
    OperationState.QUEUED: "it starts when `mandor worker run` gets to it",
    OperationState.SUCCEEDED: "the agent finished without an error; check its work, "
    "then run `mandor operation publish {id}`",
    OperationState.FAILED: "fix the cause, then run `mandor operation resume {id}`",
}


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
    """Show one operation, where its work is, and the last output of the agent."""

    async def run() -> OperationStatus:
        async with container_of(ctx).application() as application:
            return await application.operations.status(operation)

    status = asyncio.run(run())
    found = status.operation
    lines = [
        found.operation_id,
        f"  state: {found.state}",
        f"  project: {found.project}",
        f"  repository: {found.repository}",
        f"  agent: {found.agent}",
        f"  workflow: {found.workflow}",
        f"  started: {found.created_at.isoformat(timespec='seconds')} by {found.requester}",
    ]
    if status.step:
        lines.append(f"  step: {plain(status.step)}")
    if found.failure:
        retryable = " (retryable)" if found.failure.retryable else ""
        lines.append(f"  error: {found.failure.code}: {plain(found.failure.message)}{retryable}")
    if status.report:
        lines += _render_report(status.report)
    if status.approval:
        decide = f"mandor approval approve {status.approval.approval_id}"
        lines.append(f"  next: review and decide with `{decide}`, or use `reject`")
    if found.state in _NEXT:
        lines.append(f"  next: {_NEXT[found.state].format(id=found.operation_id)}")
    if status.report and status.report.output:
        lines += ["", "last output:", *(f"  {plain(line)}" for line in status.report.output)]
    typer.echo("\n".join(lines))


@operation_app.command()
def cancel(ctx: typer.Context, operation: str) -> None:
    """Cancel an operation for good. A running agent is told to stop within 15 seconds."""
    container = container_of(ctx)

    async def run() -> None:
        async with container.application() as application:
            await application.control_operation.cancel(
                CancelOperation(
                    operation_id=operation,
                    requester=container.requester,
                    correlation_id=container.correlation_id,
                )
            )

    asyncio.run(run())
    typer.echo(f"cancelled {operation}")


@operation_app.command()
def resume(ctx: typer.Context, operation: str) -> None:
    """Queue a failed operation again. It continues in the same worktree with the same prompt."""
    container = container_of(ctx)

    async def run() -> Operation:
        async with container.application() as application:
            return await application.control_operation.resume(
                ResumeOperation(
                    operation_id=operation,
                    requester=container.requester,
                    correlation_id=container.correlation_id,
                )
            )

    resumed = asyncio.run(run())
    waits = resumed.state is OperationState.AWAITING_APPROVAL
    typer.echo(f"{operation} waits for approval" if waits else f"queued {operation}")


@operation_app.command()
def publish(
    ctx: typer.Context,
    operation: str,
    message: Annotated[
        str | None, typer.Option(help="Commit what is not committed yet, with this message.")
    ] = None,
) -> None:
    """Push the work of a succeeded operation to `origin`, as the branch of the operation."""
    container = container_of(ctx)

    async def run() -> Published:
        async with container.application() as application:
            return await application.publish_operation.handle(
                PublishOperation(
                    operation_id=operation,
                    message=message,
                    requester=container.requester,
                    correlation_id=container.correlation_id,
                )
            )

    published = asyncio.run(run())
    how = "published" if published.is_new else "already published"
    typer.echo(
        f"{how} {published.branch} (commits: {published.commits}, newest: {published.commit[:12]})"
    )


def _render_report(report: RunReport) -> list[str]:
    lines = [f"  worktree: {report.worktree}", f"  branch: {report.branch}"]
    if report.changes is None:
        lines.append("  changes: unknown, because git cannot read the worktree")
    else:
        files = report.changes.uncommitted
        lines.append(f"  commits: {report.changes.commits}")
        lines.append(f"  uncommitted files: {len(files) or 'none'}")
        lines += [f"    {plain(file)}" for file in files[:_SHOWN_FILES]]
        if len(files) > _SHOWN_FILES:
            lines.append(f"    and {len(files) - _SHOWN_FILES} more")
    return [*lines, f"  log: {report.log}"]
