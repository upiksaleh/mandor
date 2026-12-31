import asyncio

import typer

from mandor.cli.context import container_of
from mandor.cli.start import (
    AgentOption,
    InputFileOption,
    InputOption,
    ProjectOption,
    RepositoryOption,
    start_operation,
)
from mandor.core.workflows.model import Trigger
from mandor.sdk.workflow_engine import WorkflowStep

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
    workflows = asyncio.run(container_of(ctx).load_definitions()).workflows.values()
    lines = [
        f"{rule.name}: prompt {rule.prompt}, role {rule.role}"
        + (f", on {_name(rule.trigger)}" if rule.trigger else "")
        for rule in workflows
    ]
    typer.echo("\n".join(lines) or "no workflows")


@workflow_app.command()
def inspect(ctx: typer.Context, workflow: str) -> None:
    """Show one workflow and the inputs it takes."""
    definitions = asyncio.run(container_of(ctx).load_definitions())
    rule = definitions.workflow(workflow)
    lines = [
        rule.name,
        f"  version: {rule.version}",
        f"  digest: {rule.digest}",
        f"  engine: {rule.engine}",
        f"  prompt: {rule.prompt}",
        f"  role: {rule.role}",
        f"  approval: {rule.approval}",
    ]
    if rule.trigger:
        label = f", label {rule.trigger.label}" if rule.trigger.label else ""
        lines.append(f"  trigger: {rule.trigger.event}{label}")
        if rule.trigger.auto_start:
            lines.append("  trigger auto start: yes")
        lines.append(f"  max runs: {rule.max_runs} for the same issue or pull request")
    if rule.may_start:
        lines.append(f"  may start: {', '.join(rule.may_start)}")
    lines += [
        f"  input {field.name}: {field.type}, {'required' if field.required else 'optional'}"
        for field in definitions.prompts[rule.prompt].inputs
    ]
    if rule.engine_workflow:
        lines.append(f"  workflow: {rule.engine_workflow.name}")
        lines += [_render_step(step) for step in rule.engine_workflow.steps]
    typer.echo("\n".join(lines))


def _name(trigger: Trigger) -> str:
    return f"label {trigger.label}" if trigger.label else trigger.event


def _render_step(step: WorkflowStep) -> str:
    details = [step.type]
    if step.type in ("prompt", "command") and step.agent:
        details.append(step.agent)
    if step.type == "gate":
        details.append("waits for approval")
    return f"  {'  ' * step.depth}step {step.name}: {', '.join(details)}"
