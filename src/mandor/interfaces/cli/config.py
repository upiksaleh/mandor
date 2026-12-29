import typer

from mandor.interfaces.cli.context import container_of

config_app = typer.Typer(help="Check the configuration file.", no_args_is_help=True)


@config_app.callback()
def _group() -> None:
    pass


@config_app.command()
def validate(ctx: typer.Context) -> None:
    """Check the configuration file without touching the database."""
    typer.echo(f"{container_of(ctx).load_config().path}: valid")
