"""Shared by the two commands that start an operation."""

import asyncio
import json
import sys
from pathlib import Path
from typing import Annotated

import typer

from mandor.cli.context import container_of
from mandor.core.digest import digest
from mandor.core.ids import IdPrefix
from mandor.core.operations.model import Operation
from mandor.core.operations.start import StartOperation
from mandor.sdk.errors import ErrorCode

ProjectOption = Annotated[
    str | None, typer.Option(help="Project to work on. Default: the default project of --agent.")
]
RepositoryOption = Annotated[
    str | None, typer.Option(help="Repository to work in, when the project has several.")
]
AgentOption = Annotated[
    str | None, typer.Option(help="Agent to use, when several have the role the workflow needs.")
]
InputOption = Annotated[
    list[str] | None, typer.Option("--input", metavar="NAME=VALUE", help="Input of the prompt.")
]
InputFileOption = Annotated[
    list[str] | None,
    typer.Option("--input-file", metavar="NAME=PATH", help="Input read from a UTF-8 file."),
]


def start_operation(
    ctx: typer.Context,
    workflow: str,
    project: str | None,
    repository: str | None,
    agent: str | None,
    inputs: list[str] | None,
    input_files: list[str] | None,
) -> None:
    container = container_of(ctx)
    parent_operation_id = container.operation_of_workflow(
        ErrorCode.PROJECT_ACCESS_DENIED,
        "start another workflow",
        "start child workflows only from a workflow step",
    )
    values = read_inputs(inputs or [], input_files or [])
    key = container.ids.new(IdPrefix.IDEMPOTENCY)
    if parent_operation_id:
        key = "child:" + digest(
            json.dumps(
                {"parent": parent_operation_id, "workflow": workflow, "inputs": values},
                sort_keys=True,
            ).encode()
        )
    command = StartOperation(
        workflow=workflow,
        project=project,
        repository=repository,
        agent=agent,
        inputs=values,
        idempotency_key=key,
        parent_operation_id=parent_operation_id,
    )

    async def run() -> Operation:
        async with container.application() as application:
            return await application.operation_start.start(command, container.caller)

    typer.echo(asyncio.run(run()).operation_id)


def read_inputs(inputs: list[str], input_files: list[str]) -> dict[str, str]:
    values: dict[str, str] = {}
    pairs = [("--input", text) for text in inputs]
    pairs += [("--input-file", text) for text in input_files]
    for option, text in pairs:
        name, separator, value = text.partition("=")
        if not separator or not name:
            raise typer.BadParameter(f"{option} must look like NAME=...")
        if name in values:
            raise typer.BadParameter(f"input {name} is given twice")
        values[name] = value if option == "--input" else read_file(Path(value))
    return values


def read_standard_input() -> str:
    try:
        return sys.stdin.buffer.read().decode()
    except UnicodeDecodeError:
        raise typer.BadParameter("standard input is not valid UTF-8") from None


def read_file(path: Path) -> str:
    try:
        # Decoded by hand, because reading as text would change the line endings.
        return path.read_bytes().decode()
    except OSError as error:
        raise typer.BadParameter(f"cannot read {path}: {error.strerror}") from error
    except UnicodeDecodeError:
        raise typer.BadParameter(f"{path} is not valid UTF-8") from None
