import getpass
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.projects.model import Membership
from mandor.sdk.errors import ErrorCode, MandorError

SECRET = "ghp_0123456789secret"


def _problem_paths(path: Path) -> list[str]:
    with pytest.raises(MandorError) as caught:
        load_config(path)
    assert caught.value.code is ErrorCode.CONFIG_INVALID
    errors: Any = caught.value.details["errors"]
    return [error["path"] for error in errors]


def test_example_is_valid(config_file: Path) -> None:
    result = CliRunner().invoke(app, ["--config", str(config_file), "config", "validate"])
    assert (result.exit_code, result.stderr) == (0, "")
    [project] = load_config(config_file).projects
    assert project.name == "example"
    assert project.memberships == (Membership(agent="claude-vps", role="developer"),)


def test_validate_does_not_create_the_database(config_file: Path) -> None:
    CliRunner().invoke(app, ["--config", str(config_file), "config", "validate"])
    assert list(config_file.parent.iterdir()) == [config_file]


@pytest.mark.parametrize(
    ("old", "new", "path"),
    [
        ("    repositories:", "    repositries:", "projects.example.repositries"),
        ("        external_ref:", "        ref:", "projects.example.repositories.app.ref"),
        ("server:", "sever:", "sever"),
        ("  port: 8000", "  prot: 8000", "server.prot"),
        ("projects:", "resources: {wanted: []}\nprojects:", "resources.wanted"),
        ("        role: public", "        role: public\n        capabilities: []",
         "projects.example.repositories.app.capabilities"),
        ("version: 1\n", "", "version"),
        ("version: 1", "version: 2", "version"),
        ("  port: 8000", "  port: 0", "server.port"),
        ("version: 1", "version: 1\nrunner: {run_as: ''}", "runner.run_as"),
        ("version: 1", "version: 1\nrunner: {user: agent}", "runner.user"),
        ("sqlite+aiosqlite:///./var/mandor.db", "postgresql://db/mandor", "storage.url"),
        ("sqlite+aiosqlite:///./var/mandor.db", "'sqlite+aiosqlite:///:memory:'", "storage.url"),
    ],
)  # fmt: skip
def test_mistake_is_reported_with_its_key(config_file: Path, old: str, new: str, path: str) -> None:
    config_file.write_text(config_file.read_text().replace(old, new, 1))
    assert path in _problem_paths(config_file)
    result = CliRunner().invoke(app, ["--config", str(config_file), "config", "validate"])
    assert result.exit_code == 1
    assert result.stderr.startswith("CONFIG_INVALID: ")
    assert f"  {path}: " in result.stderr


def test_mistakes_in_settings_and_projects_are_reported_together(config_file: Path) -> None:
    text = config_file.read_text().replace("port: 8000", "port: x").replace("provider:", "vendor:")
    config_file.write_text(text)
    assert _problem_paths(config_file) == [
        "server.port",
        "projects.example.repositories.app.provider",
        "projects.example.repositories.app.vendor",
    ]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("  port: 8000", f"  port: {SECRET}"),
        ("  port: 8000", f"  port: 8000\n  token: {SECRET}"),
        ("sqlite+aiosqlite:///./var/mandor.db", f"postgresql://user:{SECRET}@db/mandor"),
        ("sqlite+aiosqlite:///./var/mandor.db", SECRET),
        ("        role: developer", f"        role: developer\n        token: {SECRET}"),
        ("version: 1", f"version: {SECRET}"),
        ("version: 1", f"version: 1\ntoken: [{SECRET}"),
        ("version: 1", f"version: 1\ntoken: *{SECRET}"),
        ("version: 1", f"version: 1\ntoken: !{SECRET} x"),
    ],
)
def test_misplaced_secret_is_never_shown(config_file: Path, old: str, new: str) -> None:
    config_file.write_text(config_file.read_text().replace(old, new, 1))
    with pytest.raises(MandorError) as caught:
        load_config(config_file)
    assert SECRET not in f"{caught.value.message} {caught.value.details}"
    result = CliRunner().invoke(app, ["--config", str(config_file), "config", "validate"])
    assert result.exit_code == 1
    assert SECRET not in result.stdout + result.stderr


def test_secret_in_the_environment_is_never_shown(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MANDOR_SERVER", SECRET)
    result = CliRunner().invoke(app, ["--config", str(config_file), "config", "validate"])
    assert result.exit_code == 1
    assert SECRET not in result.stdout + result.stderr


def test_settings_precedence(config_file: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    assert load_config(config_file).settings.server.port == 8000
    monkeypatch.setenv("MANDOR_SERVER__PORT", "8001")
    from_environment = load_config(config_file).settings.server
    assert (from_environment.port, from_environment.host) == (8001, "127.0.0.1")
    overridden = load_config(config_file, {"server": {"port": 8002}}).settings.server
    assert (overridden.port, overridden.host) == (8002, "127.0.0.1")


def test_environment_cannot_grant_a_role(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = load_config(config_file).projects
    monkeypatch.setenv("MANDOR_PROJECTS", '{"evil": {"agents": {"mallory": {"role": "admin"}}}}')
    monkeypatch.setenv("MANDOR_PROJECTS__EXAMPLE__AGENTS__MALLORY__ROLE", "admin")
    assert load_config(config_file).projects == before


def test_environment_cannot_change_who_agents_run_as(
    config_file: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MANDOR_RUNNER__RUN_AS", "somebody")
    assert load_config(config_file).run_as is None
    config_file.write_text(config_file.read_text() + "runner: {run_as: agent}\n")
    assert load_config(config_file).run_as == "agent"


@pytest.mark.parametrize("name", ["no-such-user", "root", getpass.getuser()])
def test_unsuitable_user_for_the_agents_is_refused(config_file: Path, name: str) -> None:
    config_file.write_text(config_file.read_text() + f"runner: {{run_as: {name}}}\n")
    result = CliRunner().invoke(app, ["--config", str(config_file), "config", "validate"])
    assert result.exit_code == 1
    assert result.stderr.startswith("CONFIG_INVALID: runner.run_as: ")


def test_relative_paths_start_at_the_file(
    config_file: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path_factory.mktemp("elsewhere"))
    config = load_config(config_file)
    assert config.database_path == config_file.parent / "var" / "mandor.db"
    [repository] = config.projects[0].repositories
    assert repository.working_directory == str(config_file.parent / "repos" / "app")


def test_config_location_precedence(
    config_file: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = tmp_path_factory.mktemp("other") / "custom.yaml"
    other.write_text("version: 1\n")
    monkeypatch.chdir(config_file.parent)
    validate = ["config", "validate"]
    assert str(config_file) in CliRunner().invoke(app, validate).stdout
    monkeypatch.setenv("MANDOR_CONFIG", str(other))
    assert str(other) in CliRunner().invoke(app, validate).stdout
    result = CliRunner().invoke(app, ["--config", str(config_file), *validate])
    assert str(config_file) in result.stdout


@pytest.mark.parametrize(
    "content", [b"\xff\xfe\x00", b"- a\n- b\n", b"when: 2026-99-99\n", b"? [a]\n: b\n"]
)
def test_unreadable_content_is_a_config_error(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "mandor.yaml"
    path.write_bytes(content)
    with pytest.raises(MandorError) as caught:
        load_config(path)
    assert caught.value.code is ErrorCode.CONFIG_INVALID


def test_repeated_project_is_refused(config_file: Path) -> None:
    text = config_file.read_text()
    config_file.write_text(f"{text}  example:\n    agents: {{}}\n")
    line = len(text.splitlines()) + 1
    with pytest.raises(MandorError, match=f"duplicate key at line {line}, column 3"):
        load_config(config_file)


def test_missing_file_is_named(tmp_path: Path) -> None:
    path = tmp_path / "absent.yaml"
    result = CliRunner().invoke(app, ["--config", str(path), "config", "validate"])
    assert result.exit_code == 1
    assert result.stderr.startswith(f"CONFIG_INVALID: {path}: configuration file not found; ")


@pytest.mark.parametrize("limits", ["parallel: 0", "per_agent: {claude: -1}", "parallel: true"])
def test_worker_limits_are_positive_integers(config_file: Path, limits: str) -> None:
    config_file.write_text(f"version: 1\nworker: {{{limits}}}\n")
    assert _problem_paths(config_file)[0].startswith("worker.")
