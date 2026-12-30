import asyncio
import signal

import typer

from mandor.app import Container
from mandor.cli.context import container_of


async def serve(container: Container) -> None:
    """Run the server until SIGINT or SIGTERM."""
    loop = asyncio.get_running_loop()
    for number in (signal.SIGINT, signal.SIGTERM):
        # The HTTP server ends by itself, but then sends the signal to this process once more.
        # Without a handler, that would end it before the database is closed.
        loop.add_signal_handler(number, lambda: None)
    async with container.server() as server:
        await server.run()


server_app = typer.Typer(help="Answer agents and receive webhooks.", no_args_is_help=True)


@server_app.callback()
def _group() -> None:
    pass


@server_app.command()
def run(ctx: typer.Context) -> None:
    """Answer agents over HTTP, and receive webhooks. Logs go to standard error."""
    asyncio.run(serve(container_of(ctx)))
