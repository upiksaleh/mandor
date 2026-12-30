import asyncio
from typing import Annotated

import typer

from mandor.cli.context import container_of
from mandor.cli.terminal import plain
from mandor.core.audit import AuditRecord
from mandor.core.operations.model import OperationEvent
from mandor.core.operations.queries import OperationHistory

audit_app = typer.Typer(help="Read the audit log.", no_args_is_help=True)


@audit_app.callback()
def _group() -> None:
    pass


@audit_app.command()
def show(
    ctx: typer.Context,
    operation: Annotated[
        str, typer.Argument(help="An operation, or a change that `mandor resource apply` made.")
    ],
) -> None:
    """Show every state change and audit record of one operation, oldest first."""
    container = container_of(ctx)

    async def run() -> OperationHistory:
        async with container.application() as application:
            return await application.operations.history(operation, container.caller)

    typer.echo("\n".join(_render(entry) for entry in asyncio.run(run()).entries))


def _render(entry: OperationEvent | AuditRecord) -> str:
    at = entry.occurred_at.isoformat(timespec="seconds")
    if isinstance(entry, OperationEvent):
        return f"{at}  state {entry.from_state or '-'} -> {entry.to_state}"
    lines = [f"{at}  {entry.command} {entry.result}, requested by {plain(entry.requester)}"]
    details = {
        "agent": entry.agent,
        "runner": entry.runner,
        "actor": entry.effective_actor,
        "summary": entry.input_summary,
        "change": entry.change_plan,
        "policy": entry.policy_decision,
        "input": entry.input_reference,
        "workflow": entry.workflow_version,
        "prompt": entry.prompt_version,
        "declared": entry.desired_digest,
        "found": entry.observed_digest,
        "error": entry.error,
        "correlation ID": entry.correlation_id,
    }
    lines += [f"    {name}: {plain(value)}" for name, value in details.items() if value]
    return "\n".join(lines)
