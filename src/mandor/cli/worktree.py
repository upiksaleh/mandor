import asyncio
from collections.abc import Sequence
from typing import Annotated

import typer

from mandor.cli.context import container_of
from mandor.cli.terminal import plain
from mandor.core.worktrees.service import ListedWorktree, describe

worktree_app = typer.Typer(
    help="Look after the folders in which agents work.", no_args_is_help=True
)


@worktree_app.command("list")
def list_worktrees(ctx: typer.Context) -> None:
    """Show every worktree: name, project, work item, what is only there, and its folder."""

    async def run() -> Sequence[ListedWorktree]:
        async with container_of(ctx).application() as application:
            return await application.worktrees.list()

    lines = [line for found in asyncio.run(run()) for line in _render(found)]
    typer.echo("\n".join(lines) or "no worktrees")


@worktree_app.command()
def remove(
    ctx: typer.Context,
    name: Annotated[str, typer.Argument(help="Name of the worktree, as `list` shows it.")],
    discard: Annotated[
        bool, typer.Option("--discard", help="Also give up what is not in the repository yet.")
    ] = False,
) -> None:
    """Remove a worktree. The next operation for its work item gets a new one."""
    container = container_of(ctx)

    async def run() -> None:
        async with container.application() as application:
            await application.worktrees.remove(name, container.caller, discard=discard)

    asyncio.run(run())
    typer.echo(f"removed {name}")


def _render(found: ListedWorktree) -> list[str]:
    if found.user:
        state = f"{found.user.operation_id} is {found.user.state}"
    elif found.unsaved is None:
        state = "git cannot read it"
    else:
        only_there = describe(found.unsaved)
        state = f"only there: {only_there}" if only_there else "nothing is only there"
    if found.worktree.closed_at:
        state += ", closed"
    head = (found.worktree.name, found.project, found.external_ref or "no work item", state)
    used_at = found.worktree.last_used_at.isoformat(timespec="seconds")
    return [plain("  ".join(head)), plain(f"  {found.path}, last used {used_at}")]
