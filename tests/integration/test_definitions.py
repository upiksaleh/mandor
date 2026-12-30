from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.cli.main import app

WORKFLOW = "workflow-rules/implement.yaml"
FEATURE = "workflow-rules/feature.yaml"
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
    assert listed == (
        "feature: prompt implement, role developer\n"
        "implement: prompt implement, role developer\n"
        "issue-to-pr: prompt issue, role developer\n"
    )
    shown = _invoke(initialized, "workflow", "inspect", "implement").stdout
    assert "  engine: builtin\n" in shown
    assert shown.endswith("  input task: string, required\n")
    shown = _invoke(initialized, "workflow", "inspect", "feature").stdout
    assert shown.splitlines()[-4:] == [
        "  workflow: feature",
        "  step implement: prompt, claude",
        "  step review: prompt, codex",
        "  step fix: prompt, claude",
    ]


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
        (WORKFLOW, "approval: none", "approval: later", "WORKFLOW_INVALID", "approval"),
        (WORKFLOW, "engine: builtin", "engine: other", "WORKFLOW_INVALID",
         "engine: other is not supported"),
        (WORKFLOW, "engine: builtin", "workflow: feature", "WORKFLOW_INVALID",
         "workflow: not used by engine builtin"),
        (FEATURE, "workflow: feature", "workflow: ../feature", "WORKFLOW_INVALID", "workflow: "),
        (PROFILE, "env:", "env:\n  - MANDOR_X=1", "CONFIG_INVALID", "env.0"),
        (PROFILE, "env:", "env:\n  - mandor_token", "CONFIG_INVALID", "env.0"),
        (WORKFLOW, "approval: none", "approval: none\ntrigger: {event: github.issues.labeled}",
         "WORKFLOW_INVALID", "trigger.label"),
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


TASK = "task: '{{ work_item.title }}'"


def _add_trigger(config_file: Path, event: str, label: str, inputs: str) -> Path:
    trigger = f"trigger: {{event: {event}, label: '{label}', input: {{{inputs}}}}}"
    return _edit(config_file, WORKFLOW, "approval: none", f"approval: none\n{trigger}")


def test_trigger_of_the_example_only_has_to_be_uncommented(initialized: Path) -> None:
    path = initialized.parent / ".mandor" / WORKFLOW
    head, trigger = path.read_text().split("# trigger:\n")
    lines = [line.removeprefix("#").removeprefix(" ") for line in trigger.splitlines()]
    path.write_text("\n".join((f"{head}trigger:", *lines, "")))
    result = _invoke(initialized, "config", "validate")
    assert (result.exit_code, result.stderr) == (0, "")
    listed = _invoke(initialized, "workflow", "list").stdout
    assert "implement: prompt implement, role developer, on label ready-dev\n" in listed


def test_trigger_is_shown(initialized: Path) -> None:
    _add_trigger(initialized, "github.issues.labeled", "needs:plan", TASK)
    result = _invoke(initialized, "config", "validate")
    assert (result.exit_code, result.stderr) == (0, "")
    listed = _invoke(initialized, "workflow", "list").stdout
    assert "implement: prompt implement, role developer, on label needs:plan\n" in listed
    shown = _invoke(initialized, "workflow", "inspect", "implement").stdout
    assert "  trigger: github.issues.labeled, label needs:plan\n" in shown


@pytest.mark.parametrize(
    ("event", "label", "inputs", "reason"),
    [
        ("github.issues.opened", "x", TASK, "github.issues.opened is not supported; known events: "
         "github.issues.labeled"),
        ("github.issues.labeled", "", TASK, "trigger.label: "),
        ("github.issues.labeled", "x", "", "trigger.input: prompt implement requires task"),
        ("github.issues.labeled", "x", f"{TASK}, tusk: x",
         "trigger.input.tusk: is not an input of prompt implement"),
        ("github.issues.labeled", "x", "task: '{{ work_item.titel }}'",
         "trigger.input.task: line 1: unknown variable work_item.titel"),
        ("github.issues.labeled", "x", "task: '{{ input.task }}'",
         "trigger.input.task: unknown variable input"),
        ("github.issues.labeled", "x", "task: '{{ work_item.title'", "trigger.input.task: line 1"),
    ],
)  # fmt: skip
def test_trigger_that_could_never_work_is_refused(
    initialized: Path, event: str, label: str, inputs: str, reason: str
) -> None:
    path = _add_trigger(initialized, event, label, inputs)
    result = _invoke(initialized, "config", "validate")
    assert result.stderr.startswith(f"WORKFLOW_INVALID: {path}: ")
    assert reason in result.stderr


def test_misplaced_secret_is_never_shown(initialized: Path) -> None:
    _edit(initialized, PROFILE, "env:", "env:\n  - TO KEN=ghp_secret")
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
    assert "needs the ID of a workflow" in _invoke(initialized, "config", "validate").stderr


GATE = "{id: check, type: gate, message: 'Go on?', verdict_input: verdict}"
OTHER = "{id: other, type: gate, message: 'Sure?', verdict_input: verdict}"
INPUTS = "mandor_prompt: {type: string}, verdict: {type: string}"


def _speckit(config_file: Path, inputs: str, steps: str) -> Path:
    path = config_file.parent / ".specify" / "workflows" / "feature" / "workflow.yml"
    path.write_text(f"inputs: {{{inputs}}}\nsteps: [{steps}]\n")
    return path


@pytest.mark.parametrize(
    ("inputs", "steps", "reason"),
    [
        ("task: {type: string}", "", "inputs: mandor_prompt must be declared"),
        ("mandor_prompt: {type: number}", "", "inputs: mandor_prompt must be declared"),
        (INPUTS, "{id: check, type: gate}", "step check: needs a verdict_input"),
        (INPUTS, "{id: a, type: if, then: [{id: b, type: gate}]}", "step b: needs a verdict_input"),
        (INPUTS, "{id: a, type: if, else: [{id: b, type: gate}]}", "step b: needs a verdict_input"),
        (INPUTS, "{id: a, type: switch, cases: {x: [{id: b, type: gate}]}}", "step b: needs"),
        (INPUTS, "{id: a, type: switch, default: [{id: b, type: gate}]}", "step b: needs"),
        (INPUTS, "{id: a, type: fan-out, step: {id: b, type: gate}}", "step b: needs"),
        ("mandor_prompt: {type: string}", GATE, "step check: input verdict must be declared"),
        (INPUTS, GATE.replace("verdict}", "mandor_prompt}"), "step check: needs a verdict_input"),
        (INPUTS, GATE.replace("}", ", options: [ok, reject]}"), "options must include approve"),
        # Each of these would let a run pass a gate nobody approved.
        (INPUTS.replace("verdict: {type: string}", "verdict: {type: string, default: approve}"),
         GATE, "without a default"),
        (INPUTS, f"{GATE}, {OTHER}", "step other: another gate already uses verdict_input verdict"),
        (INPUTS, f"{{id: a, type: while, steps: [{GATE}]}}", "only be asked the first time"),
        (INPUTS, "{id: a, type: workflow, workflow: other}", "another workflow is not supported"),
    ],
)  # fmt: skip
def test_run_that_mandor_could_not_control_is_refused(
    initialized: Path, inputs: str, steps: str, reason: str
) -> None:
    path = _speckit(initialized, inputs, steps)
    result = _invoke(initialized, "config", "validate")
    assert result.stderr.startswith(f"WORKFLOW_INVALID: {path}: ")
    assert reason in result.stderr


def test_missing_speckit_workflow_is_named(initialized: Path) -> None:
    _edit(initialized, FEATURE, "workflow: feature", "workflow: absent")
    result = _invoke(initialized, "config", "validate")
    assert result.stderr.startswith("WORKFLOW_INVALID: ")
    assert "absent/workflow.yml: cannot read the file" in result.stderr


def test_gate_and_branches_are_shown(initialized: Path) -> None:
    _speckit(initialized, INPUTS, f"{{id: a, type: if, then: [{GATE}]}}")
    shown = _invoke(initialized, "workflow", "inspect", "feature").stdout
    assert shown.endswith("  step a: if\n    step check: gate, waits for approval\n")


def test_prompt_step_without_a_timeout_is_a_warning(initialized: Path) -> None:
    _speckit(initialized, INPUTS, "{id: a, type: prompt, integration: claude}")
    result = _invoke(initialized, "config", "validate")
    assert result.exit_code == 0
    assert "step a: has no timeout, so Spec Kit stops it after 300 seconds" in result.stdout
