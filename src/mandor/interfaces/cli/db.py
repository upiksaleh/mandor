import asyncio

import typer

from mandor.interfaces.cli.context import container_of

db_app = typer.Typer(help="Manage the database.", no_args_is_help=True)


@db_app.callback()
def _group() -> None:
    pass


@db_app.command()
def migrate(ctx: typer.Context) -> None:
    """Create the database, or bring it to the newest revision."""
    result = asyncio.run(container_of(ctx).migrate_database())
    typer.echo(f"revision before: {result.before or 'none'}")
    typer.echo(f"revision after: {result.after}")
