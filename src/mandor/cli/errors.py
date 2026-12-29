from typing import Any

import typer
from typer.core import TyperGroup

from mandor.app import Container
from mandor.cli.terminal import plain
from mandor.sdk.errors import MandorError


class ErrorReportingGroup(TyperGroup):
    """Root command group: the one place where an expected failure becomes output."""

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except MandorError as error:
            container = ctx.find_object(Container)
            correlation_id = error.correlation_id or (container and container.caller.correlation_id)
            # Tools and agents may have had a say in the message.
            message = "\n".join(plain(line) for line in error.message.splitlines())
            typer.echo(f"{error.code}: {message}", err=True)
            typer.echo(f"correlation ID: {correlation_id}", err=True)
            raise typer.Exit(1) from error
