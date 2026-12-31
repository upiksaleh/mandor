"""Run the operator guide against the files a new installation gets."""

import asyncio
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app

GUIDE = Path(__file__).parents[2] / "docs" / "operations" / "work-from-github.md"


@pytest.fixture
def configured(tmp_path: Path) -> Path:
    config = tmp_path / "mandor.yaml"
    Container(config).write_skeleton()
    example = GUIDE.read_text().split("```yaml\n")[1].split("```")[0]
    head, project_example = config.read_text().split("# projects:\n")
    config.write_text(head + "projects:\n" + project_example.replace("# ", ""))
    [default] = Container(config).load_config().projects
    assert not default.operators and not default.status_comments
    config.write_text("version: 1\n" + example)
    for name in ("issue-to-pr", "review-pr", "fix-ci"):
        path = tmp_path / ".mandor" / "workflow-rules" / f"{name}.yaml"
        head, trigger = path.read_text().split("# trigger:")
        path.write_text(head + "trigger:" + trigger.replace("\n# ", "\n"))
    return config


def test_the_guide_enables_the_three_triggers_and_the_reviewer_app(configured: Path) -> None:
    container = Container(configured)
    checked = CliRunner().invoke(app, ["--config", str(configured), "config", "validate"])
    assert checked.exit_code == 0, checked.output
    config = container.load_config()
    [project] = config.projects
    assert project.status_comments and project.operators == ("github:ada",)
    assert config.plugin_settings["github"]["events"] == "poll"
    bots = config.plugin_settings["github"]["bots"]
    assert isinstance(bots, dict) and "reviewer" in bots
    rules = asyncio.run(container.load_definitions()).workflows
    assert {
        name: (rule.trigger.event, rule.trigger.label)
        for name, rule in rules.items()
        if rule.trigger
    } == {
        "issue-to-pr": ("github.issues.labeled", "ready-dev"),
        "review-pr": ("github.pull_request.labeled", "review"),
        "fix-ci": ("github.checks.failed", None),
    }
    assert rules["fix-ci"].max_runs == 3


@pytest.mark.parametrize(("name", "field"), [("review-pr", "pull_request"), ("fix-ci", "checks")])
def test_a_missing_required_trigger_input_is_reported(
    configured: Path, name: str, field: str
) -> None:
    rule = configured.parent / ".mandor" / "workflow-rules" / f"{name}.yaml"
    rule.write_text(
        "".join(
            line
            for line in rule.read_text().splitlines(True)
            if not line.startswith(f"    {field}:")
        )
    )
    result = CliRunner().invoke(app, ["--config", str(configured), "config", "validate"])
    assert result.exit_code == 1
    assert f"prompt {name} requires {field}" in result.stderr
