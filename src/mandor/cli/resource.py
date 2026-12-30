import asyncio
import json
import sys
from collections.abc import Iterable, Sequence
from typing import Annotated

import typer

from mandor.cli.context import container_of
from mandor.cli.terminal import plain
from mandor.core.resources.model import LifecycleState, Outcome, Ownership, PlannedResource
from mandor.core.resources.service import AppliedChange, ReadResource
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.resource_provider import FieldChange

resource_app = typer.Typer(
    help="Keep labels and other things on GitHub the way you describe them.", no_args_is_help=True
)

Names = Annotated[list[str] | None, typer.Argument(help="Only these resources.")]
ProjectOption = Annotated[str | None, typer.Option(help="Only this project.")]
YesOption = Annotated[bool, typer.Option("--yes", help="Do not ask for confirmation.")]
AdoptOption = Annotated[
    bool, typer.Option("--adopt", help="Also overwrite what somebody else made.")
]

_SHOWN = {Outcome.NOT_ADOPTED: "needs --adopt"}
_DONE = {Outcome.CREATE: "created", Outcome.UPDATE: "updated"}


@resource_app.command()
def validate(ctx: typer.Context, names: Names = None, project: ProjectOption = None) -> None:
    """Check the declared resources without asking GitHub or touching the database."""
    found = asyncio.run(container_of(ctx).load_resources(names or (), project))
    _print(f"valid  {resource}" for resource in found)


@resource_app.command()
def plan(ctx: typer.Context, names: Names = None, project: ProjectOption = None) -> None:
    """Show what `apply` would do. Changes nothing."""
    planned = _plan(ctx, names, project, adopt=False)
    if any(item.outcome is Outcome.UNREADABLE for item in planned):
        raise typer.Exit(1)


@resource_app.command()
def apply(
    ctx: typer.Context,
    names: Names = None,
    project: ProjectOption = None,
    yes: YesOption = False,
    adopt: AdoptOption = False,
) -> None:
    """Show what has to change, ask for confirmation, and change it."""
    _apply(ctx, names, project, yes=yes, adopt=adopt)


@resource_app.command()
def update(
    ctx: typer.Context,
    names: Annotated[list[str], typer.Argument(help="The resources to change.")],
    project: ProjectOption = None,
    yes: YesOption = False,
    adopt: AdoptOption = False,
) -> None:
    """Same as `apply`, for the resources you name."""
    _apply(ctx, names, project, yes=yes, adopt=adopt)


@resource_app.command()
def status(ctx: typer.Context, names: Names = None, project: ProjectOption = None) -> None:
    """Show every resource as mandor knows it, without asking GitHub."""

    async def run() -> Sequence[ReadResource]:
        async with container_of(ctx).application() as application:
            return await application.resources.status(names or (), project)

    _print(line for found in asyncio.run(run()) for line in _render_known(found))


@resource_app.command()
def sync(ctx: typer.Context, names: Names = None, project: ProjectOption = None) -> None:
    """Look at the resources on GitHub and remember what they are like. Changes nothing there."""
    container = container_of(ctx)

    async def run() -> list[ReadResource]:
        async with container.application() as application:
            sync = application.resources.sync(names or (), project, container.caller)
            return [found async for found in sync]

    found = asyncio.run(run())
    _print(line for resource in found for line in _render_known(resource))
    if any(resource.error for resource in found):
        raise typer.Exit(1)


def _plan(
    ctx: typer.Context, names: list[str] | None, project: str | None, *, adopt: bool
) -> Sequence[PlannedResource]:
    async def run() -> Sequence[PlannedResource]:
        async with container_of(ctx).application() as application:
            return await application.resources.plan(names or (), project, adopt=adopt)

    planned = asyncio.run(run())
    _print(line for item in planned for line in _render_planned(item))
    return planned


def _apply(
    ctx: typer.Context,
    names: list[str] | None,
    project: str | None,
    *,
    yes: bool,
    adopt: bool,
) -> None:
    container = container_of(ctx)
    planned = _plan(ctx, names, project, adopt=adopt)
    if not yes and any(item.is_change for item in planned):
        if not sys.stdin.isatty():
            raise MandorError(
                ErrorCode.RESOURCE_CHANGE_REQUIRES_APPROVAL,
                "cannot ask for confirmation without a terminal; nothing was changed. "
                "Pass --yes to change it without a question",
            )
        typer.confirm("Make these changes?", abort=True)

    async def run() -> bool:
        is_complete = True
        async with container.application() as application:
            async for done in application.resources.apply(planned, container.caller):
                # The plan already told why something could not be read.
                was_shown = done.planned.outcome in (Outcome.NO_CHANGE, Outcome.UNREADABLE)
                if not was_shown:
                    _print(_render_applied(done))
                is_complete = is_complete and done.error is None
        return is_complete

    if not asyncio.run(run()):
        raise typer.Exit(1)


def _print(lines: Iterable[str]) -> None:
    typer.echo("\n".join(plain(line) for line in lines) or "no resources")


def _render_planned(item: PlannedResource) -> list[str]:
    lines = [f"{_SHOWN.get(item.outcome, item.outcome):<13}  {item.listed}"]
    is_new = item.observed is not None and item.observed.spec is None
    lines += _render_changes(item.changes, is_new=is_new)
    if item.outcome is Outcome.UNREADABLE and item.refusal:
        lines.append(_render_error(item.refusal))
    return lines


def _render_applied(done: AppliedChange) -> list[str]:
    head = "failed" if done.error else _DONE[done.planned.outcome]
    run = f"  {done.run_id}" if done.run_id else ""
    lines = [f"{head:<7}  {done.planned.listed}{run}"]
    return [*lines, _render_error(done.error)] if done.error else lines


def _render_known(found: ReadResource) -> list[str]:
    resource = found.listed.resource
    lines = [f"{resource.lifecycle_state:<8}  {found.listed}"]
    if resource.ownership is Ownership.OBSERVED:
        lines.append("    ownership: observed, so mandor never changes it")
    if resource.external_ref:
        lines.append(f"    external ref: {resource.external_ref}")
    if resource.last_sync_at:
        lines.append(f"    last seen: {resource.last_sync_at.isoformat(timespec='seconds')}")
        if resource.observed_spec is None:
            lines.append("    not there when mandor last looked")
        else:
            lines += _render_changes(found.changes, is_new=False)
    if resource.lifecycle_state is LifecycleState.PLANNED:
        lines.append(
            "    a change is going on or was interrupted; `mandor resource sync` finds out"
        )
    if found.error:
        lines.append(_render_error(found.error))
    elif resource.last_error:
        lines.append(f"    last error: {resource.last_error}")
    return lines


def _render_changes(changes: Iterable[FieldChange], *, is_new: bool) -> list[str]:
    return [
        f"    {change.field}: "
        + ("" if is_new else f"{_as_json(change.before)} -> ")
        + _as_json(change.after)
        for change in changes
    ]


def _render_error(error: MandorError) -> str:
    return f"    {error.code}: {error.message}"


def _as_json(value: object) -> str:
    return json.dumps(value, ensure_ascii=False)
