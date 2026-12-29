from typing import Any

import typer
from typer.core import TyperGroup

from mandor.composition.container import Container
from mandor.domain.common.errors import MandorError


class ErrorReportingGroup(TyperGroup):
    """Root command group: the one place where an expected failure becomes output."""

    def invoke(self, ctx: Any) -> Any:
        try:
            return super().invoke(ctx)
        except MandorError as error:
            container = ctx.find_object(Container)
            correlation_id = error.correlation_id or (container and container.correlation_id)
            typer.echo(f"{error.code}: {error.message}", err=True)
            typer.echo(f"correlation ID: {correlation_id}", err=True)
            raise typer.Exit(1) from error
