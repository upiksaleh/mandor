import asyncio
from collections.abc import Sequence

import typer

from mandor.domain.projects.model import Project
from mandor.interfaces.cli.context import container_of

project_app = typer.Typer(help="Inspect projects.", no_args_is_help=True)


@project_app.command("list")
def list_projects(ctx: typer.Context) -> None:
    """Show every project with its repositories and agents."""

    async def run() -> Sequence[Project]:
        async with container_of(ctx).application() as application:
            return await application.projects.list()

    projects = asyncio.run(run())
    typer.echo("\n\n".join(_render(project) for project in projects) or "no projects")


@project_app.command()
def show(ctx: typer.Context, project: str) -> None:
    """Show one project with its repositories and agents."""

    async def run() -> Project:
        async with container_of(ctx).application() as application:
            return await application.projects.show(project)

    typer.echo(_render(asyncio.run(run())))


def _render(project: Project) -> str:
    lines = [f"{project.name} ({_status(project.active)})", f"  id: {project.project_id}"]
    for binding in project.repositories:
        spec = binding.spec
        lines += [
            f"  repository {spec.name} ({_status(binding.active)})",
            f"    id: {binding.repository_id}",
            f"    source: {spec.provider} {spec.external_ref}",
            f"    role: {spec.role}",
            f"    default branch: {spec.default_branch}",
            f"    working directory: {spec.working_directory}",
        ]
    lines += [f"  agent {member.agent}: {member.role}" for member in project.memberships]
    return "\n".join(lines)


def _status(active: bool) -> str:
    return "active" if active else "inactive"
