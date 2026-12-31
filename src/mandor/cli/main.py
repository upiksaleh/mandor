from pathlib import Path
from typing import Annotated

import typer

from mandor.app import Container
from mandor.cli.agent import agent_app
from mandor.cli.approval import approval_app
from mandor.cli.audit import audit_app
from mandor.cli.config import config_app
from mandor.cli.context import container_of
from mandor.cli.db import db_app
from mandor.cli.errors import ErrorReportingGroup
from mandor.cli.event import event_app
from mandor.cli.github import github_app
from mandor.cli.merge import merge_app
from mandor.cli.operation import operation_app
from mandor.cli.plugin import plugin_app
from mandor.cli.project import project_app
from mandor.cli.resource import resource_app
from mandor.cli.review import review_app
from mandor.cli.server import server_app
from mandor.cli.service import service_app
from mandor.cli.status import status
from mandor.cli.up import up_app
from mandor.cli.worker import worker_app
from mandor.cli.workflow import workflow_app
from mandor.cli.worktree import worktree_app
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


app.add_typer(event_app, name="event")


app.add_typer(github_app, name="github")


app.add_typer(merge_app, name="merge")


app.add_typer(operation_app, name="operation")


app.add_typer(plugin_app, name="plugin")
app.add_typer(project_app, name="project")


app.add_typer(resource_app, name="resource")


app.add_typer(review_app, name="review")


app.add_typer(server_app, name="server")
app.add_typer(service_app, name="service")


app.add_typer(worker_app, name="worker")
app.add_typer(up_app, name="up")


app.add_typer(workflow_app, name="workflow")
app.add_typer(worktree_app, name="worktree")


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


app.command()(status)


if __name__ == "__main__":
    app()
