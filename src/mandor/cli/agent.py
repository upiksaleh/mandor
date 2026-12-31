import asyncio
import signal
from collections.abc import Sequence
from pathlib import Path
from typing import Annotated

import typer

from mandor.app import Container
from mandor.cli.context import container_of
from mandor.cli.start import (
    InputFileOption,
    InputOption,
    read_inputs,
    read_standard_input,
)
from mandor.core.agents.model import AgentClient, AgentManifest
from mandor.core.agents.service import AgentDetails, RegisteredAgent
from mandor.core.turns.service import AskAgent
from mandor.sdk.errors import ErrorCode, MandorError

agent_app = typer.Typer(help="Register, inspect, and ask agents.", no_args_is_help=True)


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
    new_token: Annotated[
        bool,
        typer.Option(
            "--new-token", help="Only replace the token. The old one stops working at once."
        ),
    ] = False,
) -> None:
    """Register an agent, or replace what is known about it.

    An agent without a token gets one. It is printed once, as only a digest of it is stored.
    """
    if [client is not None, manifest is not None, new_token].count(True) != 1:
        raise typer.BadParameter("give one of --client, --manifest, and --new-token")
    container = container_of(ctx)
    if new_token:
        token = asyncio.run(_replace_token(container, agent))
        typer.echo(f"replaced the token of {agent}; the old one no longer works")
        _print_token(token)
        return
    described = (
        container.load_manifest(manifest) if manifest else AgentManifest(client=client or "")
    )

    async def run() -> RegisteredAgent:
        async with container.application() as application:
            return await application.agents.register(agent, described, container.caller)

    registered = asyncio.run(run())
    typer.echo(f"registered {agent}")
    if registered.token:
        _print_token(registered.token)
    requested = described.default_project
    if requested and requested not in dict(registered.roles):
        typer.echo(
            f"default project {requested} was not set: "
            f"{agent} has no role there in {container.config_path}",
            err=True,
        )


async def _replace_token(container: Container, agent: str) -> str:
    async with container.application() as application:
        return await application.agents.replace_token(agent, container.caller)


def _print_token(token: str) -> None:
    typer.echo("its token, which mandor cannot show again:")
    typer.echo(token)


@agent_app.command()
def run(
    ctx: typer.Context,
    profile: Annotated[str, typer.Argument(help="Name of a file in `.mandor/agent-profiles`.")],
    prompt: Annotated[
        str | None,
        typer.Option(help="Name of a file in `.mandor/prompts`. Default: standard input."),
    ] = None,
    inputs: InputOption = None,
    input_files: InputFileOption = None,
) -> None:
    """Ask an agent, and print nothing but its answer. Only a step of a workflow can do this.

    The agent works in the worktree of the operation. Its profile says which program it is, and
    which form the answer has to have.
    """
    container = container_of(ctx)
    operation = container.operation_of_workflow(
        ErrorCode.RUNNER_UNAVAILABLE, "ask an agent", "use a step of type prompt instead"
    )
    if operation is None:
        raise MandorError(
            ErrorCode.RUNNER_UNAVAILABLE,
            "only a step of a workflow can ask an agent like this, because the agent works in the "
            "worktree of its operation",
        )
    if prompt is None and (inputs or input_files):
        raise typer.BadParameter("--input and --input-file belong to --prompt")
    command = AskAgent(
        operation_id=operation,
        profile=profile,
        text=None if prompt else read_standard_input(),
        prompt=prompt,
        inputs=read_inputs(inputs or [], input_files or []),
    )

    async def ask() -> str:
        halt = asyncio.Event()
        loop = asyncio.get_running_loop()
        for number in (signal.SIGINT, signal.SIGTERM):
            loop.add_signal_handler(number, halt.set)
        async with container.application() as application:
            return await application.turns.ask(command, container.caller, halt)

    typer.echo(asyncio.run(ask()))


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
