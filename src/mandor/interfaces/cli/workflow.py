import typer

from mandor.interfaces.cli.context import container_of
from mandor.interfaces.cli.start import (
    AgentOption,
    InputFileOption,
    InputOption,
    ProjectOption,
    RepositoryOption,
    start_operation,
)

workflow_app = typer.Typer(help="Inspect and start workflows.", no_args_is_help=True)


@workflow_app.command()
def run(
    ctx: typer.Context,
    workflow: str,
    project: ProjectOption = None,
    repository: RepositoryOption = None,
    agent: AgentOption = None,
    inputs: InputOption = None,
    input_files: InputFileOption = None,
) -> None:
    """Queue an operation for this workflow and print its ID."""
    start_operation(ctx, workflow, project, repository, agent, inputs, input_files)


@workflow_app.command("list")
def list_workflows(ctx: typer.Context) -> None:
    """Show every workflow."""
    workflows = container_of(ctx).load_definitions().workflows.values()
    lines = [f"{rule.name}: prompt {rule.prompt}, role {rule.role}" for rule in workflows]
    typer.echo("\n".join(lines) or "no workflows")


@workflow_app.command()
def inspect(ctx: typer.Context, workflow: str) -> None:
    """Show one workflow and the inputs it takes."""
    definitions = container_of(ctx).load_definitions()
    rule = definitions.workflow(workflow)
    lines = [
        rule.name,
        f"  version: {rule.version}",
        f"  digest: {rule.digest}",
        f"  engine: {rule.engine}",
        f"  prompt: {rule.prompt}",
        f"  role: {rule.role}",
    ]
    lines += [
        f"  input {field.name}: {field.type}, {'required' if field.required else 'optional'}"
        for field in definitions.prompts[rule.prompt].inputs
    ]
    typer.echo("\n".join(lines))
