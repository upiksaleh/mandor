from pathlib import Path
from typing import Annotated

import typer

from mandor.composition.container import Container
from mandor.interfaces.cli.agent import agent_app
from mandor.interfaces.cli.approval import approval_app
from mandor.interfaces.cli.audit import audit_app
from mandor.interfaces.cli.config import config_app
from mandor.interfaces.cli.context import container_of
from mandor.interfaces.cli.db import db_app
from mandor.interfaces.cli.errors import ErrorReportingGroup
from mandor.interfaces.cli.operation import operation_app
from mandor.interfaces.cli.project import project_app
from mandor.interfaces.cli.worker import worker_app
from mandor.interfaces.cli.workflow import workflow_app
from mandor.version import VERSION

app = typer.Typer(
    name="mandor",
    cls=ErrorReportingGroup,
    help="Coordinate AI agents working on your projects.",
    no_args_is_help=True,
    pretty_exceptions_enable=False,
)
app.add_typer(agent_app, name="agent")
app.add_typer(approval_app, name="approval")
app.add_typer(audit_app, name="audit")
app.add_typer(config_app, name="config")
app.add_typer(db_app, name="db")
app.add_typer(operation_app, name="operation")
app.add_typer(project_app, name="project")
app.add_typer(worker_app, name="worker")
app.add_typer(workflow_app, name="workflow")


def _print_version(requested: bool) -> None:
    if requested:
        typer.echo(f"mandor {VERSION}")
        raise typer.Exit


@app.callback()
def main(
    ctx: typer.Context,
    config: Annotated[
        Path, typer.Option("--config", envvar="MANDOR_CONFIG", help="Configuration file to use.")
    ] = Path("mandor.yaml"),
    version: Annotated[
        bool,
        typer.Option(
            "--version", callback=_print_version, is_eager=True, help="Print the version and exit."
        ),
    ] = False,
) -> None:
    ctx.obj = Container(config)


@app.command()
def init(ctx: typer.Context) -> None:
    """Write a starting configuration and an example workflow. Existing files never change."""
    for path in container_of(ctx).write_skeleton():
        typer.echo(f"created {path}")


@app.command()
def doctor(ctx: typer.Context) -> None:
    """Check the installation without changing anything."""
    report = container_of(ctx).diagnose()
    for result in report.results:
        typer.echo(f"{result.status:<4}  {result.name}: {result.message}")
    if not report.healthy:
        raise typer.Exit(1)
