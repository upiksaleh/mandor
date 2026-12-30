import asyncio

import typer

from mandor.cli.context import container_of

config_app = typer.Typer(help="Check the configuration file.", no_args_is_help=True)


@config_app.callback()
def _group() -> None:
    pass


@config_app.command()
def validate(ctx: typer.Context) -> None:
    """Check the configuration and the files in `.mandor/` without touching the database."""
    container = container_of(ctx)
    path = container.load_config().path
    for rule in asyncio.run(container.load_definitions()).workflows.values():
        for warning in rule.engine_workflow.warnings if rule.engine_workflow else ():
            typer.echo(f"warning: {warning}")
    typer.echo(f"{path}: valid")
