import asyncio
from collections.abc import Sequence
from typing import Annotated

import typer

from mandor.cli.context import container_of
from mandor.cli.start import (
    AgentOption,
    InputFileOption,
    InputOption,
    ProjectOption,
    RepositoryOption,
    start_operation,
)
from mandor.cli.terminal import plain
from mandor.core.operations.model import Operation, OperationState
from mandor.core.operations.queries import OperationOverview, OperationStatus
from mandor.core.turns.model import Turn
from mandor.sdk.errors import ErrorCode
from mandor.sdk.publisher import Published
from mandor.sdk.runner import RunReport
from mandor.sdk.workflow_engine import StepOutput

operation_app = typer.Typer(help="Start and follow operations.", no_args_is_help=True)

_SHOWN_FILES = 20
_SHOWN_LINES = 40
_SHOWN_CHARACTERS = 64 * 1024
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

    container = container_of(ctx)

    async def run() -> Sequence[OperationOverview]:
        async with container.application() as application:
            return await application.operations.list(container.caller, project, state)

    lines = [
        f"{overview.operation.operation_id}  {overview.operation.state:<17}  "
        f"{overview.operation.project}  {overview.operation.workflow}  "
        f"{overview.operation.agent}  {overview.operation.created_at.isoformat(timespec='seconds')}"
        + (
            f"  retry at {overview.run.retry_at.isoformat(timespec='seconds')}"
            if overview.run and overview.run.retry_at
            else ""
        )
        for overview in asyncio.run(run())
    ]
    typer.echo("\n".join(lines) or "no operations")


@operation_app.command()
def status(ctx: typer.Context, operation: str) -> None:
    """Show one operation, where its work is, and what its agents answered."""
    container = container_of(ctx)

    async def run() -> OperationStatus:
        async with container.application() as application:
            return await application.operations.status(operation, container.caller)

    status = asyncio.run(run())
    found = status.operation
    lines = [
        found.operation_id,
        f"  state: {found.state}",
        f"  project: {found.project}",
        f"  repository: {found.repository}",
        f"  agent: {found.agent}",
        f"  workflow: {found.workflow}",
        f"  started: {found.created_at.isoformat(timespec='seconds')} by {plain(found.requester)}",
    ]
    if found.parent_operation_id:
        lines.append(f"  parent: {found.parent_operation_id}")
    if status.children:
        lines.append("  children:")
        lines += [
            f"    {child.operation_id}  {child.state}  {child.workflow}"
            for child in status.children
        ]
    if status.work_item:
        item = status.work_item
        lines.append(f"  work item: {plain(f'{item.external_ref} {item.title}')}")
        lines.append(f"    {plain(item.url)}")
    if status.pull_request:
        lines.append(f"  pull request: {plain(status.pull_request.url or '')}")
    if status.step:
        lines.append(f"  step: {plain(status.step)}")
    if found.failure:
        retryable = " (retryable)" if found.failure.retryable else ""
        reason, *details = [plain(line) for line in found.failure.message.splitlines()] or [""]
        lines.append(f"  error: {found.failure.code}: {reason}{retryable}")
        lines += [f"  {line}" for line in details]
    if status.retry_at:
        lines.append(f"  next attempt: {status.retry_at.isoformat(timespec='seconds')}")
    if status.attempts:
        lines.append(f"  attempts: {status.attempts}")
    if status.turns:
        lines.append("  agents:")
        lines += [f"    {plain(_render_turn(turn))}" for turn in status.turns]
    if status.worktree_removed_at:
        removed_at = status.worktree_removed_at.isoformat(timespec="seconds")
        lines.append(f"  worktree: removed {removed_at}")
    elif status.report:
        lines += _render_report(status.report)
    if status.approval:
        if status.approval.reason:
            lines.append(f"  waits because: {plain(status.approval.reason)}")
        decide = f"mandor approval approve {status.approval.approval_id}"
        lines.append(f"  next: review and decide with `{decide}`, or use `reject`")
    if status.pull_request and found.state is OperationState.SUCCEEDED:
        lines.append("  next: review the pull request")
    elif found.state in _NEXT:
        lines.append(f"  next: {_NEXT[found.state].format(id=found.operation_id)}")
    for output in status.step_outputs:
        lines += _render_output(output)
    if status.report and status.report.output:
        lines += ["", "last output:", *(f"  {plain(line)}" for line in status.report.output)]
    typer.echo("\n".join(lines))


@operation_app.command()
def cancel(ctx: typer.Context, operation: str) -> None:
    """Cancel an operation for good. A running agent is told to stop within 15 seconds."""
    container = container_of(ctx)

    async def run() -> None:
        async with container.application() as application:
            await application.operation_control.cancel(operation, container.caller)

    asyncio.run(run())
    typer.echo(f"cancelled {operation}")


@operation_app.command()
def resume(ctx: typer.Context, operation: str) -> None:
    """Queue a failed operation again. It continues in the same worktree with the same prompt."""
    container = container_of(ctx)

    async def run() -> Operation:
        async with container.application() as application:
            return await application.operation_control.resume(operation, container.caller)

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
    branch: Annotated[
        str | None, typer.Option(help="Name of the branch. Default: mandor/<operation>.")
    ] = None,
) -> None:
    """Push the work of a succeeded operation to its repository, as a branch."""
    container = container_of(ctx)

    async def run() -> Published:
        async with container.application() as application:
            return await application.operation_publish.publish(
                operation, message, container.caller, branch=branch
            )

    published = asyncio.run(run())
    how = "published" if published.is_new else "already published"
    typer.echo(
        f"{how} {published.branch} (commits: {published.commits}, newest: {published.commit[:12]})"
    )


def _render_turn(turn: Turn) -> str:
    who = f"{turn.profile}, {'new' if turn.is_new_session else 'continued'} session"
    if turn.error is ErrorCode.RESOURCE_NOT_FOUND:
        return f"{who}: the agent no longer has it, so a new one follows"
    if turn.error:
        return f"{who}: {turn.error}"
    if turn.finished_at is None:
        return f"{who}: started {turn.started_at.isoformat(timespec='seconds')}, not finished"
    if turn.usage is None:
        return f"{who}: answered"
    read, cached, written = turn.usage.read, turn.usage.from_cache, turn.usage.written
    return f"{who}: {read:,} tokens read ({cached:,} from the cache), {written:,} written"


def _render_output(output: StepOutput) -> list[str]:
    # The start is kept, not the end: a review names its findings first.
    lines = output.text[:_SHOWN_CHARACTERS].splitlines()
    shown = [f"  {plain(line)}" for line in lines[:_SHOWN_LINES]]
    if output.is_cut or len(output.text) > _SHOWN_CHARACTERS or len(lines) > _SHOWN_LINES:
        shown.append("  (cut here, there is more)")
    return ["", f"output of step {plain(output.step)}:", *(shown or ["  (none)"])]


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
