"""Prompts that name labels by their key, from the check of the file to the snapshot."""

import asyncio
from pathlib import Path
from typing import Any

import pytest

from mandor.app import Container
from mandor.core.operations.start import StartOperation

LABEL = "{{provider: github, kind: label, project: example, name: {}, repository: {}}}"
NAME = "resources.github.labels.ready_dev.name"


def _prompt(site: Any, body: str) -> Path:
    path = site.folder / ".mandor" / "prompts" / "implement.md"
    path.write_text(f"---\nversion: 1\n---\n{body}")
    return path


def _started(site: Any, *arguments: str) -> str:
    """Start an operation and return the prompt that was stored for it."""
    run = ("workflow", "run", "implement", "--project", "example", *arguments)
    operation = site.run(*run).strip()
    snapshot: Any = site.read(lambda uow: uow.snapshots.find(operation))
    return snapshot.prompt.split("\n\n", 1)[1]


def _refused(site: Any, *arguments: str) -> str:
    result = site.invoke("workflow", "run", "implement", "--project", "example", *arguments)
    assert result.exit_code == 1
    return result.stderr


def _attempts(site: Any) -> list[tuple[str, str | None]]:
    records: Any = site.read(lambda uow: uow.audit.list())
    return [(r.result, r.error) for r in records if r.command == "start_operation"]


@pytest.fixture
def ready(resource_site: Any) -> Any:
    """The example workflow, with a prompt that takes no input."""
    text = resource_site.config_file.read_text()
    resource_site.config_file.unlink()
    resource_site.run("init")
    resource_site.config_file.write_text(text)
    resource_site.run("agent", "register", "claude", "--client", "claude-code")
    _prompt(resource_site, f"Then add {{{{ {NAME} }}}}.")
    return resource_site


def test_prompt_gets_the_name_from_the_declaration(ready: Any) -> None:
    ready.run("resource", "apply", "--yes")
    [label] = ready.github.labels["owner/app"].values()
    _prompt(ready, f"{{{{ {NAME} }}}} is {{{{ {NAME.replace('name', 'external_ref')} }}}}.")
    ready.run("config", "validate")
    assert _started(ready) == f"ready-dev is {label['id']}."


def test_started_operation_keeps_its_prompt(ready: Any) -> None:
    ready.run("resource", "apply", "--yes")
    operation = ready.run("workflow", "run", "implement", "--project", "example").strip()

    def prompt() -> str:
        snapshot: Any = ready.read(lambda uow: uow.snapshots.find(operation))
        return snapshot.prompt

    before = prompt()
    assert before.endswith("Then add ready-dev.")
    ready.github.labels["owner/app"].clear()
    ready.run("resource", "sync")
    ready.declare()
    ready.run("project", "list")
    assert prompt() == before


@pytest.mark.parametrize(
    ("used", "unknown"),
    [
        ("resources.gitlab.labels.ready_dev.name", "resources.gitlab"),
        ("resources.github.label.ready_dev.name", "resources.github.label"),
        ("resources.github.labels.redy_dev.name", "resources.github.labels.redy_dev"),
        ("resources.github.labels.ready_dev.nama", "resources.github.labels.ready_dev.nama"),
        ("resources.available.github.label", "resources.available.github.label"),
    ],
)
def test_misspelled_resource_is_found_before_anything_starts(
    ready: Any, used: str, unknown: str
) -> None:
    path = _prompt(ready, f"First line.\n{{{{ {used} }}}}")
    for arguments in (("config", "validate"), ("workflow", "list")):
        result = ready.invoke(*arguments)
        assert result.exit_code == 1
        assert result.stderr.startswith(f"PROMPT_TEMPLATE_INVALID: {path}: ")
        assert f"  line 5: unknown variable {unknown}\n" in result.stderr
    assert _refused(ready).startswith("PROMPT_TEMPLATE_INVALID: ")


def test_label_of_the_repository_of_the_operation_is_used(ready: Any) -> None:
    both = [LABEL.format("ready-dev", name) for name in ("app", "docs")]
    ready.declare(*both, repositories=("app", "docs"))
    ready.run("resource", "apply", "--yes")
    _prompt(ready, "{{ resources.github.labels.ready_dev.external_ref }}")
    for name in ("app", "docs"):
        [label] = ready.github.labels[f"owner/{name}"].values()
        assert _started(ready, "--repository", name) == str(label["id"])


def test_label_nobody_has_made_yet_starts_nothing(ready: Any) -> None:
    refusal = _refused(ready)
    assert refusal.startswith(
        "RESOURCE_NOT_READY: the prompt uses the github label ready-dev, which mandor has not "
        "seen yet; run `mandor resource apply ready-dev --project example`\n"
    )
    assert ready.run("operation", "list") == "no operations\n"
    assert _attempts(ready) == [("refused", "RESOURCE_NOT_READY")]
    assert ready.github.requests == []


def test_label_that_changed_can_still_be_used(ready: Any) -> None:
    ready.run("resource", "apply", "--yes")
    ready.github.labels["owner/app"]["ready-dev"]["color"] = "000000"
    assert ready.run("resource", "sync").startswith("drifted")
    assert _started(ready) == "Then add ready-dev."


def test_label_of_another_repository_is_not_used(ready: Any) -> None:
    ready.declare(LABEL.format("ready-dev", "docs"), repositories=("app", "docs"))
    ready.run("resource", "apply", "--yes")
    ready.run("config", "validate")
    refusal = _refused(ready, "--repository", "app")
    assert refusal.startswith(
        "PROMPT_CONTEXT_INCOMPLETE: the prompt uses resources.github.labels.ready_dev, which is "
        "not declared for the repository of this operation in project example\n"
    )
    assert _started(ready, "--repository", "docs") == "Then add ready-dev."


def test_only_labels_that_can_be_used_are_listed(ready: Any) -> None:
    names = ("one", "two", "late")
    here = [LABEL.format(name, "app") for name in names]
    ready.declare(*here, LABEL.format("other", "docs"), repositories=("app", "docs"))
    ready.run("resource", "apply", "one", "two", "other", "--yes")
    _prompt(ready, "{{ resources.available.github.labels | join(', ') }}.")
    assert _started(ready, "--repository", "app") == "one, two."
    # A prompt that only lists them works in a project without any.
    ready.declare()
    assert _started(ready) == "."


def test_prompt_without_resources_needs_no_declaration(ready: Any) -> None:
    ready.declare()
    assert _refused(ready).startswith("PROMPT_TEMPLATE_INVALID: ")
    _prompt(ready, "Hello {{ project.name }}")
    assert _started(ready) == "Hello example"


def test_trigger_cannot_use_resources(ready: Any) -> None:
    path = ready.folder / ".mandor" / "workflow-rules" / "implement.yaml"
    trigger = f"{{event: github.issues.labeled, label: x, input: {{task: '{{{{ {NAME} }}}}'}}}}"
    path.write_text(f"{path.read_text()}\ntrigger: {trigger}\n")
    (ready.folder / ".mandor" / "prompts" / "implement.md").write_text(
        "---\nversion: 1\ninput:\n  task: {type: string, required: true}\n---\n{{ input.task }}"
    )
    result = ready.invoke("config", "validate")
    assert result.stderr.startswith("WORKFLOW_INVALID: ")
    assert "trigger.input.task: unknown variable resources" in result.stderr


async def test_process_that_runs_for_long_learns_of_new_resources(ready: Any) -> None:
    container = Container(ready.config_file)
    async with container.application() as application:
        text = ready.config_file.read_text()
        ready.config_file.write_text(text.replace("ready-dev", "newer"))
        _prompt(ready, "Then add {{ resources.github.labels.newer.name }}.")
        # Another process, as when somebody types the command while the worker runs.
        await asyncio.to_thread(ready.run, "resource", "apply", "--yes")
        command = StartOperation(
            workflow="implement", inputs={}, idempotency_key="key", project="example"
        )
        operation = await application.operation_start.start(command, container.caller)
        found = await application.operations.prompt(operation.operation_id, container.caller)
    assert found.snapshot.prompt.endswith("Then add newer.")
