import asyncio

import typer

from mandor.interfaces.cli.context import container_of
from mandor.interfaces.worker.service import serve

worker_app = typer.Typer(help="Run queued operations.", no_args_is_help=True)


@worker_app.callback()
def _group() -> None:
    pass


@worker_app.command()
def run(ctx: typer.Context) -> None:
    """Run queued operations one after another until interrupted. Logs go to standard error."""
    asyncio.run(serve(container_of(ctx)))
