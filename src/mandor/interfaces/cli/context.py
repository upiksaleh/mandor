import typer

from mandor.composition.container import Container


def container_of(ctx: typer.Context) -> Container:
    container = ctx.find_object(Container)
    if container is None:
        raise RuntimeError("the root command did not set up the container")
    return container
