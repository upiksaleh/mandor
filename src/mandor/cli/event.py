import asyncio
from collections.abc import Sequence

import typer

from mandor.cli.context import container_of
from mandor.cli.terminal import plain
from mandor.core.events.model import EventOutcome
from mandor.core.events.service import ListedEvent

event_app = typer.Typer(help="Follow what happened elsewhere.", no_args_is_help=True)


@event_app.callback()
def _group() -> None:
    pass


@event_app.command("list")
def list_events(ctx: typer.Context) -> None:
    """Show the 20 newest events: ID, time, work item, what happened, project, and the outcome."""

    async def run() -> Sequence[ListedEvent]:
        async with container_of(ctx).application() as application:
            return await application.events.list()

    lines = [line for listed in asyncio.run(run()) for line in _render(listed)]
    typer.echo("\n".join(lines) or "no events")


def _render(listed: ListedEvent) -> list[str]:
    event = listed.event
    # Such as "changes requested". A label can be gone again when mandor asks for it.
    kind = event.event_type.rpartition(".")[2].replace("_", " ")
    head = (
        event.event_id,
        event.received_at.isoformat(timespec="seconds"),
        event.external_ref,
        ", ".join(event.added) or ("no new label" if kind == "labeled" else kind),
        listed.project or "no project",
    )
    results = ["waiting"]
    if event.outcomes is not None:
        results = [_result(outcome) for outcome in event.outcomes] or ["no workflow"]
    return [plain("  ".join(head)), *(f"  {plain(result)}" for result in results)]


def _result(outcome: EventOutcome) -> str:
    # A reason can have several lines, and `plain` would join the words at their ends.
    reason = " ".join((outcome.reason or "").split())
    result = outcome.operation_id or f"{outcome.error}: {reason}"
    return f"{outcome.workflow}: {result}" if outcome.workflow else result
