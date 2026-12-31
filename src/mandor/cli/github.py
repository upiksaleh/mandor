import asyncio
from pathlib import Path
from typing import Annotated, Any, cast

import typer

from mandor.cli.context import container_of
from mandor.cli.start import read_file, read_standard_input
from mandor.cli.terminal import plain
from mandor.core.actions.model import ExternalAction
from mandor.core.actions.service import Place
from mandor.core.turns.answers import read_answer
from mandor.sdk.code_host import (
    NewComment,
    NewIssue,
    NewItem,
    Review,
    ReviewComment,
    ReviewSubmission,
    RiskLabel,
)
from mandor.sdk.errors import ErrorCode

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
        "--as", help="A bot name, bot, user-bot or user. Default: `act_as` in the configuration."
    ),
]
ProjectOption = Annotated[
    str | None, typer.Option(help="Project of the repository. Not used in a workflow.")
]
RepositoryOption = Annotated[
    str | None, typer.Option(help="Repository, when the project has several.")
]
ReviewersOption = Annotated[
    str | None, typer.Option("--reviewers", help="People to ask, separated by commas.")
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
    parent: Annotated[int | None, typer.Option(min=1, help="Parent issue number.")] = None,
    labels: Annotated[
        list[str] | None, typer.Option("--label", help="A label. Can be repeated.")
    ] = None,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Open an issue and print its address."""
    item = NewIssue(title=title, body=_read(body_file), labels=tuple(labels or ()), parent=parent)
    _create(ctx, item, _place(ctx, identity, project, repository))


@github_app.command()
def risk(
    ctx: typer.Context,
    number: Number,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Add the risk label from a structured assessment on standard input."""
    text = read_standard_input()
    schema = asyncio.run(container_of(ctx).load_definitions()).schemas["risk"]
    raw, problems = read_answer(text, schema.content)
    result = cast(dict[str, Any], raw)
    if problems or result.get("level") not in ("low", "medium", "high"):
        raise typer.BadParameter("standard input must be risk JSON")
    _create(
        ctx,
        RiskLabel(number=number, level=result["level"]),
        _place(ctx, identity, project, repository),
    )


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
    reviewers: ReviewersOption = None,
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
                reviewers=_reviewers(reviewers),
            )

    typer.echo(asyncio.run(run()).url)


@github_app.command("request-review")
def request_review(
    ctx: typer.Context,
    number: Number,
    reviewers: ReviewersOption,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Ask people to review a pull request."""
    names = _reviewers(reviewers)
    if not names:
        raise typer.BadParameter("give at least one reviewer")
    place = _place(ctx, identity, project, repository)

    async def run() -> None:
        async with container_of(ctx).application() as application:
            await application.actions.request_review(number, names, place, container_of(ctx).caller)

    asyncio.run(run())


@github_app.command("submit-review")
def submit_review(
    ctx: typer.Context,
    number: Number,
    identity: AsOption = None,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
) -> None:
    """Submit a reviewer answer from standard input as Approve or Request changes."""
    place = _place(ctx, identity, project, repository)
    text = read_standard_input()

    async def run() -> ExternalAction:
        container = container_of(ctx)
        schema = (await container.load_definitions()).schemas["review"]
        raw, problems = read_answer(text, schema.content)
        if problems:
            raise typer.BadParameter("standard input must be review JSON")
        review = _read_submission(cast(dict[str, Any], raw))
        async with container.application() as application:
            return await application.actions.submit_review(number, review, place, container.caller)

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
    parts += [str(comment) for comment in found.comments]
    typer.echo("\n".join(plain(line) for line in "\n\n".join(parts).splitlines()))


def _create(ctx: typer.Context, item: NewItem, place: Place) -> None:
    container = container_of(ctx)

    async def run() -> ExternalAction:
        async with container.application() as application:
            return await application.actions.create(item, place, container.caller)

    typer.echo(asyncio.run(run()).url)


def _place(
    ctx: typer.Context, identity: str | None, project: str | None, repository: str | None
) -> Place:
    operation = container_of(ctx).operation_of_workflow(
        ErrorCode.ACTOR_NOT_AVAILABLE, "act on GitHub", "run the command yourself instead"
    )
    if operation and (project or repository):
        raise typer.BadParameter(
            "a workflow acts in the repository of its operation, so leave out --project and "
            "--repository"
        )
    return Place(operation_id=operation, project=project, repository=repository, identity=identity)


def _read(source: str) -> str:
    return read_standard_input() if source == "-" else read_file(Path(source))


def _reviewers(value: str | None) -> tuple[str, ...]:
    return tuple(dict.fromkeys(name.strip() for name in (value or "").split(",") if name.strip()))


def _read_submission(value: dict[str, Any]) -> ReviewSubmission:
    return ReviewSubmission(
        verdict=value["verdict"],
        body=value["summary"],
        comments=tuple(
            ReviewComment(
                path=found["file"],
                line=found["line"],
                body=f"[{found['severity']}] {found['text']}",
            )
            for found in value["findings"]
        ),
    )
