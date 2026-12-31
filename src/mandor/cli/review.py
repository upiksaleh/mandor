import asyncio
import signal
from typing import Annotated

import typer

from mandor.cli.context import container_of
from mandor.cli.start import read_standard_input
from mandor.core.turns.service import ReviewAgents
from mandor.sdk.errors import ErrorCode, MandorError

review_app = typer.Typer(
    help="Run several reviewers on the current operation.", no_args_is_help=True
)


@review_app.callback(invoke_without_command=True)
def review(
    ctx: typer.Context,
    by: Annotated[str, typer.Option("--by", help="Reviewer profiles, separated by commas.")],
    need: Annotated[str, typer.Option("--need", help="all, any, or the number of approvals.")],
) -> None:
    """Ask reviewers in parallel and print one combined review."""
    container = container_of(ctx)
    operation = container.operation_of_workflow(
        ErrorCode.RUNNER_UNAVAILABLE, "review a worktree", "run it as a workflow step"
    )
    if operation is None:
        raise MandorError(ErrorCode.RUNNER_UNAVAILABLE, "`mandor review` only works in a workflow")
    profiles = tuple(dict.fromkeys(name.strip() for name in by.split(",") if name.strip()))
    if not profiles:
        raise typer.BadParameter("give at least one reviewer with --by")

    async def run() -> str:
        halt = asyncio.Event()
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(number, halt.set)
        async with container.application() as application:
            return await application.turns.review(
                ReviewAgents(operation, profiles, need, read_standard_input()),
                container.caller,
                halt,
            )

    typer.echo(asyncio.run(run()))
