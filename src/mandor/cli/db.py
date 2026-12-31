import asyncio
from pathlib import Path

import typer

from mandor.cli.context import container_of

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
    if result.intermediate:
        typer.echo(f"migrations: {', '.join(result.intermediate)}")


@db_app.command("backup")
def backup_database(ctx: typer.Context, file: Path) -> None:
    """Make a private SQLite backup while Mandor is running."""
    container = container_of(ctx)
    container.backup_database(file)
    typer.echo(f"backed up database to {file}")
