import asyncio
import signal

import typer

from mandor.app import Container
from mandor.cli.context import container_of


async def serve(container: Container) -> None:
    """Run the worker until SIGINT or SIGTERM, then stop its agents and return."""
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, stop.set)
    async with container.worker() as worker:
        await worker.run(stop)


worker_app = typer.Typer(help="Run queued operations.", no_args_is_help=True)


@worker_app.callback()
def _group() -> None:
    pass


@worker_app.command()
def run(ctx: typer.Context) -> None:
    """Run operations and merge queues until interrupted. Logs go to standard error."""
    asyncio.run(serve(container_of(ctx)))
