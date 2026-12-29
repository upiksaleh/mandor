from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.interfaces.cli.app import app

WORKFLOW = "workflow-rules/implement.yaml"
PROMPT = "prompts/implement.md"
PROFILE = "agent-profiles/claude.yaml"


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


@pytest.fixture
def initialized(tmp_path: Path) -> Path:
    path = tmp_path / "mandor.yaml"
    assert _invoke(path, "init").exit_code == 0
    return path


def _edit(config_file: Path, name: str, old: str, new: str) -> Path:
    path = config_file.parent / ".mandor" / name
    text = path.read_text()
    assert old in text
    path.write_text(text.replace(old, new, 1))
    return path


def test_example_is_valid_and_shown(initialized: Path) -> None:
    result = _invoke(initialized, "config", "validate")
    assert (result.exit_code, result.stderr) == (0, "")
    listed = _invoke(initialized, "workflow", "list").stdout
    assert listed == "implement: prompt implement, role developer\n"
    shown = _invoke(initialized, "workflow", "inspect", "implement").stdout
    assert "  engine: builtin\n" in shown
    assert shown.endswith("  input task: string, required\n")


def test_missing_folder_means_no_workflows(config_file: Path) -> None:
    assert _invoke(config_file, "config", "validate").exit_code == 0
    assert _invoke(config_file, "workflow", "list").stdout == "no workflows\n"


@pytest.mark.parametrize(
    ("name", "old", "new", "code", "reason"),
    [
        (PROMPT, "input.task", "input.taks", "PROMPT_TEMPLATE_INVALID", "input.taks"),
        (PROMPT, "input.task", "input.__class__", "PROMPT_TEMPLATE_INVALID", "input.__class__"),
        (PROMPT, "---\nversion", "version", "PROMPT_TEMPLATE_INVALID", "---"),
        (PROMPT, "{type: string,", "{type: text,", "PROMPT_TEMPLATE_INVALID", "input.task.type"),
        (PROMPT, "{{ input.task }}", "{{ input.task }", "PROMPT_TEMPLATE_INVALID", "line 8"),
        (WORKFLOW, "prompt: implement", "prompt: absent", "WORKFLOW_INVALID", "prompts/absent.md"),
        (WORKFLOW, "role: developer", "rule: developer", "WORKFLOW_INVALID", "rule: unknown key"),
        (WORKFLOW, "version: 1", "version: 2", "WORKFLOW_INVALID", "version"),
        (WORKFLOW, "approval: none", "approval: before_run", "WORKFLOW_INVALID",
         "approval: before_run is not supported yet"),
        (WORKFLOW, "engine: builtin", "engine: speckit\nworkflow: feature", "WORKFLOW_INVALID",
         "engine: speckit is not supported yet"),
        (WORKFLOW, "approval: none", "approval: none\ntrigger: {event: github.issues.labeled}",
         "WORKFLOW_INVALID", "trigger: not supported yet"),
        ("agent-profiles/codex.yaml", "[codex, exec, --sandbox, workspace-write]", "codex exec",
         "CONFIG_INVALID", "command"),
        (PROFILE, "timeout_minutes: 60", "timeout_minutes: 0", "CONFIG_INVALID", "timeout_minutes"),
    ],
)  # fmt: skip
def test_mistake_is_reported_with_its_file(
    initialized: Path, name: str, old: str, new: str, code: str, reason: str
) -> None:
    path = _edit(initialized, name, old, new)
    result = _invoke(initialized, "config", "validate")
    assert result.exit_code == 1
    assert result.stderr.startswith(f"{code}: {path}: ")
    assert reason in result.stderr
    doctor = _invoke(initialized, "doctor")
    assert doctor.exit_code == 1
    assert f"fail  definitions: {path}: " in doctor.stdout


def test_misplaced_secret_is_never_shown(initialized: Path) -> None:
    _edit(initialized, PROFILE, "env: []", "env: ['TO KEN=ghp_secret']")
    result = _invoke(initialized, "config", "validate")
    assert result.stderr.startswith("CONFIG_INVALID: ")
    assert "ghp_secret" not in result.stderr


def test_file_name_with_other_characters_is_refused(initialized: Path) -> None:
    folder = initialized.parent / ".mandor" / "prompts"
    (folder / "implement.md").rename(folder / "Implement.md")
    result = _invoke(initialized, "config", "validate")
    assert result.stderr.startswith("PROMPT_TEMPLATE_INVALID: ")


def test_name_cannot_reach_outside_the_folder(initialized: Path) -> None:
    workflow = initialized.parent / ".mandor" / WORKFLOW
    (initialized.parent / "secret.yaml").write_text(workflow.read_text())
    result = _invoke(initialized, "workflow", "inspect", "../../secret")
    assert result.exit_code == 1
    assert result.stderr.startswith("WORKFLOW_NOT_FOUND: ")


def test_default_engine_applies_to_a_workflow_without_one(initialized: Path) -> None:
    _edit(initialized, WORKFLOW, "engine: builtin\n", "")
    assert _invoke(initialized, "config", "validate").exit_code == 0
    initialized.write_text(initialized.read_text() + "\ndefaults: {workflow_engine: speckit}\n")
    assert "speckit is not supported yet" in _invoke(initialized, "config", "validate").stderr
