import asyncio
import sys
from pathlib import Path
from typing import Annotated

import typer

from mandor.cli.context import container_of
from mandor.cli.start import read_file
from mandor.cli.terminal import plain
from mandor.core.actions.model import ExternalAction
from mandor.core.actions.service import Place
from mandor.sdk.code_host import NewComment, NewIssue, NewItem, Review, ReviewComment

github_app = typer.Typer(
    help="Act on GitHub, as a bot or as you. A step of a workflow can use these commands as well: "
    "they then act for its operation, and repeating the step makes nothing twice.",
    no_args_is_help=True,
)

Number = Annotated[int, typer.Argument(min=1, help="Number of the issue or pull request.")]
TitleOption = Annotated[str, typer.Option(help="The title.")]
BodyOption = Annotated[
    str, typer.Option("--body-file", help="UTF-8 file with the text, or - for standard input.")
]
AsOption = Annotated[
    str | None,
    typer.Option(
        "--as", help="Who does it: bot, user-bot, or user. Default: `act_as` in the configuration."
    ),
]
ProjectOption = Annotated[
    str | None, typer.Option(help="Project of the repository. Not used in a workflow.")
]
RepositoryOption = Annotated[
    str | None, typer.Option(help="Repository, when the project has several.")
]


@github_app.command()
def login(ctx: typer.Context) -> None:
    """Allow mandor to act as you through your GitHub App, which is the identity user-bot."""
    container = container_of(ctx)

    def show(address: str, code: str) -> None:
        typer.echo(f"Open {plain(address)} and enter the code {plain(code)}")

    async def run() -> str:
        async with container.application() as application:
            return await application.actions.log_in("github", show, container.caller)

    typer.echo(f"logged in; user-bot acts as {asyncio.run(run())}")


@github_app.command()
def logout(ctx: typer.Context) -> None:
    """Forget what `login` got."""
    container = container_of(ctx)

    async def run() -> bool:
        async with container.application() as application:
            return await application.actions.log_out("github", container.caller)

    typer.echo("logged out" if asyncio.run(run()) else "nobody was logged in")


@github_app.command()
def issue(
    ctx: typer.Context,
    title: TitleOption,
    body_file: BodyOption,
    labels: Annotated[
        list[str] | None, typer.Option("--label", help="A label. Can be repeated.")
    ] = None,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Open an issue and print its address."""
    item = NewIssue(title=title, body=_read(body_file), labels=tuple(labels or ()))
    _create(ctx, item, _place(ctx, identity, project, repository))


@github_app.command()
def comment(
    ctx: typer.Context,
    number: Number,
    body_file: BodyOption,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Comment on an issue or a pull request, and print the address of the comment."""
    body = _read(body_file)
    if not body.strip():
        raise typer.BadParameter("the comment is empty")
    item = NewComment(number=number, body=body)
    _create(ctx, item, _place(ctx, identity, project, repository))


@github_app.command()
def pr(
    ctx: typer.Context,
    title: TitleOption,
    body_file: BodyOption,
    branch: Annotated[
        str | None, typer.Option(help="Name of the branch. Default: mandor/<operation>.")
    ] = None,
    closes: Annotated[
        int | None, typer.Option(min=1, help="Issue that ends when this is merged.")
    ] = None,
    draft: Annotated[bool, typer.Option("--draft", help="Not ready for a review yet.")] = False,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Open a pull request and print its address.

    In a workflow this first commits what is left, with the title as its message, and pushes the
    branch. A pull request that is already open for the branch is used again.
    """
    container = container_of(ctx)
    body, place = _read(body_file), _place(ctx, identity, project, repository)

    async def run() -> ExternalAction:
        async with container.application() as application:
            return await application.actions.open_pull_request(
                title,
                body,
                place,
                container.caller,
                branch=branch,
                closes=closes,
                is_draft=draft,
            )

    typer.echo(asyncio.run(run()).url)


@github_app.command()
def review(
    ctx: typer.Context,
    number: Number,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Print what the newest review that asks for changes wants, with its comments."""
    place = _place(ctx, identity, project, repository)

    async def run() -> Review:
        async with container_of(ctx).application() as application:
            return await application.actions.requested_changes(number, place)

    found = asyncio.run(run())
    parts = [found.body] if found.body.strip() else []
    parts += [_render(remark) for remark in found.comments]
    typer.echo("\n".join(plain(line) for line in "\n\n".join(parts).splitlines()))


def _render(remark: ReviewComment) -> str:
    place = remark.path if remark.line is None else f"{remark.path}:{remark.line}"
    return f"{place}: {remark.body}"


def _create(ctx: typer.Context, item: NewItem, place: Place) -> None:
    container = container_of(ctx)

    async def run() -> ExternalAction:
        async with container.application() as application:
            return await application.actions.create(item, place, container.caller)

    typer.echo(asyncio.run(run()).url)


def _place(
    ctx: typer.Context, identity: str | None, project: str | None, repository: str | None
) -> Place:
    operation = container_of(ctx).operation_of_workflow()
    if operation and (project or repository):
        raise typer.BadParameter(
            "a workflow acts in the repository of its operation, so leave out --project and "
            "--repository"
        )
    return Place(operation_id=operation, project=project, repository=repository, identity=identity)


def _read(source: str) -> str:
    if source != "-":
        return read_file(Path(source))
    try:
        return sys.stdin.buffer.read().decode()
    except UnicodeDecodeError:
        raise typer.BadParameter("standard input is not valid UTF-8") from None
