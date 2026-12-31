import typer

from mandor.cli.context import container_of

plugin_app = typer.Typer(help="Inspect plugins.", no_args_is_help=True)


@plugin_app.callback()
def _group() -> None:
    pass


@plugin_app.command("list")
def list_plugins(ctx: typer.Context) -> None:
    """Show every active plugin, the package it comes from, and what it provides."""
    for found in container_of(ctx).load_plugins():
        offers = [
            *(f"workflow engine {name}" for name in found.plugin.workflow_engines),
            *(f"runner {name}" for name in found.plugin.runners),
            *(f"publisher {name}" for name in found.plugin.publishers),
            *(f"event source {name}" for name in found.plugin.event_sources),
            *(f"resource provider {name}" for name in found.plugin.resource_providers),
            *(f"code host {name}" for name in found.plugin.code_hosts),
            *(f"agent client {name}" for name in found.plugin.agent_clients),
        ]
        typer.echo(f"{found.name} ({found.source}): {', '.join(offers)}")
