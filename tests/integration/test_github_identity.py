"""Who mandor is on GitHub, from `mandor.yaml` to `mandor doctor`."""

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app

APP = """
plugins:
  settings:
    github:
      client_id: Iv23liExample
      credential_ref: file://keys/app.pem
"""


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _doctor(config_file: Path) -> list[str]:
    lines = _invoke(config_file, "doctor").stdout.splitlines()
    return [line for line in lines if " github: " in line]


@pytest.fixture
def with_app(config_file: Path, github: Any) -> Path:
    config_file.write_text(config_file.read_text() + APP)
    key = config_file.parent / "keys" / "app.pem"
    key.parent.mkdir()
    key.write_text(github.private_key)
    assert _invoke(config_file, "db", "migrate").exit_code == 0
    return config_file


def test_doctor_names_the_bot(with_app: Path) -> None:
    assert _doctor(with_app) == ["ok    github: mandor acts as github:octoapp[bot]"]


def test_example_of_init_only_has_to_be_uncommented(tmp_path: Path) -> None:
    path = tmp_path / "mandor.yaml"
    assert _invoke(path, "init").exit_code == 0
    head, example = path.read_text().split("  # settings:\n")
    settings, rest = example.split("\n\n", 1)
    path.write_text(f"{head}  settings:\n{settings.replace('  # ', '  ')}\n\n{rest}")
    assert _invoke(path, "config", "validate").exit_code == 0
    assert Container(path).load_config().plugin_settings == {
        "github": {
            "client_id": "Iv23liExample",
            "credential_ref": "file://~/.config/mandor/github-app.pem",
            "act_as": {"default": "bot", "push": "user"},
        }
    }


def test_doctor_names_everybody_mandor_acts_as(with_app: Path) -> None:
    with with_app.open("a") as file:
        file.write("      act_as: {comment: user-bot}\n")
    lines = [line for line in _invoke(with_app, "doctor").stdout.splitlines() if " github" in line]
    assert lines == [
        "ok    github: mandor acts as github:octoapp[bot]",
        "fail  github user-bot: nobody is logged in for user-bot; run `mandor github login`",
    ]
    assert _invoke(with_app, "github", "login").exit_code == 0
    lines = [line for line in _invoke(with_app, "doctor").stdout.splitlines() if " github" in line]
    assert lines[1:] == ["ok    github user-bot: mandor acts as github:octocat via octoapp"]


def test_doctor_does_not_miss_a_bot_nobody_uses(config_file: Path, github: Any) -> None:
    assert _invoke(config_file, "db", "migrate").exit_code == 0
    with config_file.open("a") as file:
        file.write("plugins: {settings: {github: {act_as: {default: user}}}}\n")
    lines = [line for line in _invoke(config_file, "doctor").stdout.splitlines()]
    assert not [line for line in lines if " github: " in line]
    assert [line for line in lines if " github user: " in line]


def test_doctor_asks_nobody_without_settings(config_file: Path, github: Any) -> None:
    assert _doctor(config_file) == []
    assert github.requests == []


@pytest.mark.parametrize("problem", ["missing", "no key"])
def test_broken_key_only_stops_what_needs_it(with_app: Path, github: Any, problem: str) -> None:
    key = with_app.parent / "keys" / "app.pem"
    key.unlink()
    if problem == "no key":
        key.write_text("no key")
    [line] = _doctor(with_app)
    assert line.startswith("fail  github: ")
    assert ("cannot read the credential" in line) == (problem == "missing")
    assert _invoke(with_app, "doctor").exit_code == 1
    result = _invoke(with_app, "operation", "list")
    assert (result.exit_code, result.stdout, result.stderr) == (0, "no operations\n", "")
    assert _invoke(with_app, "resource", "status").exit_code == 0


@pytest.mark.parametrize(
    ("settings", "problem"),
    [
        ("github: {token: ghp_secret}", "plugins.settings.github.token: unknown key"),
        ("github: ghp_secret", "plugins.settings.github: "),
        ("linear: {token: ghp_secret}", "plugin linear has settings, but is not named under"),
    ],
)
def test_wrong_settings_are_named_and_not_shown(
    config_file: Path, settings: str, problem: str
) -> None:
    assert _invoke(config_file, "db", "migrate").exit_code == 0
    with config_file.open("a") as file:
        file.write(f"plugins: {{settings: {{{settings}}}}}\n")
    for command in (("config", "validate"), ("project", "list")):
        result = _invoke(config_file, *command)
        assert result.exit_code == 1
        assert result.stderr.startswith("CONFIG_INVALID: ")
        assert problem in result.stderr
        assert "ghp_secret" not in result.stdout + result.stderr


def test_environment_cannot_change_who_mandor_is(
    with_app: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = Container(with_app).load_config().plugin_settings
    monkeypatch.setenv("MANDOR_PLUGINS__SETTINGS__GITHUB__CREDENTIAL_REF", "env://OTHER")
    monkeypatch.setenv("MANDOR_PLUGINS", '{"settings": {"github": {"client_id": "other"}}}')
    assert Container(with_app).load_config().plugin_settings == before
    assert _doctor(with_app) == ["ok    github: mandor acts as github:octoapp[bot]"]


def test_other_commands_do_not_load_the_library_for_github(with_app: Path) -> None:
    source = (
        "import sys; from mandor.cli.main import app; "
        f"app(['--config', {str(with_app)!r}, 'project', 'list'], standalone_mode=False); "
        "print([name for name in ('githubkit', 'httpx2') if name in sys.modules])"
    )
    done = subprocess.run([sys.executable, "-c", source], capture_output=True, text=True)
    assert done.stdout.splitlines()[-1] == "[]"
