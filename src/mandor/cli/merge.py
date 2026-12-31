import asyncio

import typer

from mandor.cli.context import container_of
from mandor.cli.github import Number, ProjectOption, RepositoryOption
from mandor.cli.terminal import plain

merge_app = typer.Typer(help="Manage a repository's merge queue.", no_args_is_help=True)


@merge_app.command("list")
def list_merges(
    ctx: typer.Context, project: ProjectOption = None, repository: RepositoryOption = None
) -> None:
    """Show queued and open pull requests with the policy decision for each."""

    async def run() -> None:
        async with container_of(ctx).application() as app:
            queue = app.merges.queue(project, repository)
            paused, lines = await app.merges.list(queue)
            typer.echo(plain(queue.ref) + (" (paused)" if paused else ""))
            for line in lines:
                typer.echo(plain(line))

    asyncio.run(run())


@merge_app.command()
def pause(
    ctx: typer.Context,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
    resume: bool = False,
) -> None:
    """Stop processing this queue. Use --resume to start again."""
    container = container_of(ctx)

    async def run() -> None:
        async with container.application() as app:
            queue = app.merges.queue(project, repository)
            await app.merges.pause(queue, not resume, container.caller)
            typer.echo("resumed" if resume else "paused")

    asyncio.run(run())


@merge_app.command()
def add(
    ctx: typer.Context,
    number: Number,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Queue the current head of a pull request. Checks still apply."""
    _change(ctx, number, project, repository, add=True)


@merge_app.command()
def remove(
    ctx: typer.Context,
    number: Number,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Take a pull request out of the queue."""
    _change(ctx, number, project, repository, add=False)


def _change(
    ctx: typer.Context, number: int, project: str | None, repository: str | None, *, add: bool
) -> None:
    container = container_of(ctx)

    async def run() -> None:
        async with container.application() as app:
            queue = app.merges.queue(project, repository)
            change = app.merges.add if add else app.merges.remove
            entry = await change(queue, number, container.caller)
            typer.echo(f"#{number}  {entry.state}  {entry.operation_id}")

    asyncio.run(run())
