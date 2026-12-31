import sys
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.cli.main import app

PLUGIN = "from mandor.sdk import *\nplugin = Plugin(api_version=API_VERSION, {})\n"
ECHO = PLUGIN.format('workflow_engines={"echo": lambda context: None}')

Install = Callable[..., None]


@pytest.fixture
def install(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Install:
    """Install packages without a package manager: a module next to its metadata."""
    site = tmp_path / "site"
    site.mkdir()
    monkeypatch.syspath_prepend(site)

    def install(package: str, source: str, plugin: str | None = None) -> None:
        (site / f"{package}.py").write_text(source)
        metadata = site / f"{package}-1.0.dist-info"
        metadata.mkdir()
        (metadata / "METADATA").write_text(
            f"Metadata-Version: 2.1\nName: {package}\nVersion: 1.0\n"
        )
        entry = f"[mandor.plugins]\n{plugin or package} = {package}:plugin\n"
        (metadata / "entry_points.txt").write_text(entry)
        monkeypatch.delitem(sys.modules, package, raising=False)

    return install


def _enable(config_file: Path, *plugins: str) -> None:
    with config_file.open("a") as file:
        file.write(f"plugins: {{enabled: [{', '.join(plugins)}]}}\n")


def _list(config_file: Path) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), "plugin", "list"])


def test_built_in_plugins_always_run(config_file: Path) -> None:
    names = [line.split()[0] for line in _list(config_file).stdout.splitlines()]
    assert names == [
        "builtin",
        "claude_code",
        "codex",
        "github",
        "local_runner",
        "push_branch",
        "speckit",
    ]
    _enable(config_file, "speckit")
    assert [line.split()[0] for line in _list(config_file).stdout.splitlines()] == names


def test_enabled_plugin_is_listed_with_its_package(config_file: Path, install: Install) -> None:
    install("echo_package", ECHO, "echo")
    _enable(config_file, "echo")
    assert "echo (echo_package 1.0): workflow engine echo" in _list(config_file).stdout


def test_installed_plugin_is_not_even_imported_until_it_is_enabled(
    config_file: Path, install: Install, monkeypatch: pytest.MonkeyPatch
) -> None:
    install("quiet_package", ECHO, "echo")
    monkeypatch.setenv("MANDOR_PLUGINS__ENABLED", '["echo"]')
    result = _list(config_file)
    assert (result.exit_code, "echo" in result.stdout) == (0, False)
    assert "quiet_package" not in sys.modules


@pytest.mark.parametrize(
    ("source", "reason"),
    [
        ("import does_not_exist", "cannot be loaded: ModuleNotFoundError"),
        ("raise SystemError", "cannot be loaded: SystemError"),
        ("plugin = None", "is not a mandor.sdk.Plugin"),
        ("from mandor.sdk import Plugin\nplugin = Plugin(api_version=99)", "plugin API 99"),
        (PLUGIN.format('runners={"local": lambda context: None}'), "already does"),
    ],
)
def test_unusable_plugin_is_named(
    config_file: Path, install: Install, source: str, reason: str
) -> None:
    install("odd_package", source, "odd")
    _enable(config_file, "odd")
    result = CliRunner().invoke(app, ["--config", str(config_file), "workflow", "list"])
    assert result.exit_code == 1
    assert result.stderr.startswith("CONFIG_INVALID: plugin odd ")
    assert reason in result.stderr


def test_missing_plugin_is_reported_with_the_installed_ones(config_file: Path) -> None:
    _enable(config_file, "linear")
    assert "plugin linear is not installed; installed are builtin," in _list(config_file).stderr


def test_package_cannot_take_the_name_of_a_built_in_plugin(
    config_file: Path, install: Install
) -> None:
    install("impostor", ECHO, "speckit")
    result = _list(config_file)
    assert "plugin speckit is ambiguous" in result.stderr
    assert "impostor 1.0" in result.stderr
    assert "impostor" not in sys.modules


def test_doctor_names_a_broken_plugin_and_goes_on(config_file: Path, install: Install) -> None:
    install("broken_package", "import does_not_exist", "broken")
    _enable(config_file, "broken")
    output = CliRunner().invoke(app, ["--config", str(config_file), "doctor"]).stdout
    assert "fail  config: plugin broken cannot be loaded" in output
    assert "git version" in output
