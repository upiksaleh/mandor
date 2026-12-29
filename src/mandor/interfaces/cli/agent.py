import asyncio
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from mandor.application.commands.agents import RegisterAgent
from mandor.application.queries.agents import AgentDetails
from mandor.domain.identity.model import AgentClient, AgentManifest, AgentRegistration
from mandor.interfaces.cli.context import container_of

agent_app = typer.Typer(help="Register and inspect agents.", no_args_is_help=True)


@agent_app.command()
def register(
    ctx: typer.Context,
    agent: str,
    client: Annotated[
        str | None, typer.Option(help="Client application, such as claude-code.")
    ] = None,
    manifest: Annotated[
        Path | None,
        typer.Option(help="JSON file describing the agent.", exists=True, dir_okay=False),
    ] = None,
) -> None:
    """Register an agent, or replace what is known about it."""
    if (client is None) == (manifest is None):
        raise typer.BadParameter("give either --client or --manifest")
    container = container_of(ctx)
    described = (
        container.load_manifest(manifest) if manifest else AgentManifest(client=client or "")
    )

    async def run() -> AgentRegistration:
        async with container.application() as application:
            return await application.register_agent.handle(
                RegisterAgent(
                    agent=agent,
                    manifest=described,
                    requester=container.requester,
                    correlation_id=container.correlation_id,
                )
            )

    registration = asyncio.run(run())
    typer.echo(f"registered {agent}")
    if described.default_project and not registration.default_project_granted:
        typer.echo(
            f"default project {described.default_project} was not set: "
            f"{agent} has no role there in {container.config_path}",
            err=True,
        )


@agent_app.command("list")
def list_agents(ctx: typer.Context) -> None:
    """Show every registered agent."""

    async def run() -> Sequence[AgentClient]:
        async with container_of(ctx).application() as application:
            return await application.agents.list()

    agents = asyncio.run(run())
    lines = [
        f"{agent.name}: {agent.manifest.client}, default project {agent.default_project or 'none'}"
        for agent in agents
    ]
    typer.echo("\n".join(lines) or "no agents")


@agent_app.command()
def inspect(ctx: typer.Context, agent: str) -> None:
    """Show one agent with its roles and registration history."""

    async def run() -> AgentDetails:
        async with container_of(ctx).application() as application:
            return await application.agents.inspect(agent)

    typer.echo(_render(asyncio.run(run())))


def _render(details: AgentDetails) -> str:
    client, manifest = details.client, details.client.manifest
    environment = [f"{name}={value}" for name, value in sorted(manifest.environment.items())]
    lines = [
        client.name,
        f"  client: {manifest.client}",
        f"  protocol version: {manifest.protocol_version}",
        f"  models: {', '.join(manifest.models) or 'none'}",
        f"  reasoning efforts: {', '.join(manifest.reasoning_efforts) or 'none'}",
        f"  cloud: {'yes' if manifest.cloud else 'no'}",
        f"  runners: {', '.join(manifest.runners) or 'none'}",
        f"  environment: {', '.join(environment) or 'none'}",
        f"  default project: {client.default_project or 'none'}",
    ]
    lines += [f"  project {project}: {role}" for project, role in details.roles]
    for entry in details.registrations:
        line = f"  registered {entry.registered_at.isoformat(timespec='seconds')}"
        line += f" by {entry.requester}"
        if entry.manifest.default_project:
            answer = "granted" if entry.default_project_granted else "refused"
            line += f", default project {entry.manifest.default_project} {answer}"
        lines.append(line)
    return "\n".join(lines)
