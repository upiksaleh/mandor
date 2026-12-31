import contextlib
import shutil
import socket
import sqlite3
import subprocess
from datetime import UTC, datetime, timedelta
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.worker.lock import hold_worker_lock


def _doctor(config_file: Path) -> tuple[int, dict[str, str]]:
    """Return the exit code and `status message` by check name."""
    result = CliRunner().invoke(app, ["--config", str(config_file), "doctor"])
    assert result.stderr == ""
    checks: dict[str, str] = {}
    for line in result.stdout.splitlines():
        if line.startswith(("ok  ", "warn  ", "fail  ")):
            status, rest = line.split(maxsplit=1)
            name, message = rest.split(": ", 1)
            checks[name] = f"{status} {message}"
    return result.exit_code, checks


def _snapshot(folder: Path) -> dict[Path, tuple[int, bytes]]:
    return {
        path: (path.stat().st_mtime_ns, path.read_bytes())
        for path in folder.rglob("*")
        if path.is_file()
    }


@pytest.fixture
def installed(config_file: Path) -> Path:
    clone = config_file.parent / "repos" / "app"
    subprocess.run(["git", "init", "--quiet", clone], check=True)
    result = CliRunner().invoke(app, ["--config", str(config_file), "db", "migrate"])
    assert result.exit_code == 0
    profiles = config_file.parent / ".mandor" / "agent-profiles"
    profiles.mkdir(parents=True)
    (profiles / "claude-vps.yaml").write_text("version: 1\ncommand: [git]\ntimeout_minutes: 1\n")
    register = ["agent", "register", "claude-vps", "--client", "claude-code"]
    result = CliRunner().invoke(app, ["--config", str(config_file), *register])
    assert result.exit_code == 0
    return config_file


def test_complete_installation_is_healthy(installed: Path) -> None:
    with hold_worker_lock(installed.parent / "var"):
        exit_code, checks = _doctor(installed)
    assert exit_code == 0
    assert set(checks) == {
        "agent claude-vps",
        "agent profile claude-vps",
        "approvals",
        "worker",
        "config",
        "definitions",
        "database file",
        "database revision",
        "git",
        "repository example/app",
    }
    # Nothing separates an agent from the approvals but its own sandbox.
    assert checks.pop("approvals").startswith("warn agents run as you")
    assert all(check.startswith("ok ") for check in checks.values())


def test_nothing_is_written(installed: Path) -> None:
    before = _snapshot(installed.parent)
    _doctor(installed)
    assert _snapshot(installed.parent) == before


def test_broken_config_does_not_stop_the_other_checks(installed: Path) -> None:
    installed.write_text("version: 1\nsever: {}\n")
    exit_code, checks = _doctor(installed)
    assert exit_code == 1
    assert checks["config"].startswith("fail invalid configuration")
    assert checks["git"].startswith("ok ")
    assert checks["database"].startswith("warn skipped")


def test_missing_database_is_reported_and_not_created(config_file: Path) -> None:
    exit_code, checks = _doctor(config_file)
    assert exit_code == 1
    assert checks["database file"].startswith("fail ")
    assert "mandor db migrate" in checks["database file"]
    assert not (config_file.parent / "var").exists()


def test_database_readable_by_others_is_reported(installed: Path) -> None:
    (installed.parent / "var" / "mandor.db").chmod(0o644)
    exit_code, checks = _doctor(installed)
    assert exit_code == 1
    assert "mode 0644" in checks["database file"]
    assert "chmod 600" in checks["database file"]


def test_unmigrated_database_is_reported(config_file: Path) -> None:
    database = config_file.parent / "var" / "mandor.db"
    database.parent.mkdir()
    database.touch(mode=0o600)
    exit_code, checks = _doctor(config_file)
    assert exit_code == 1
    assert checks["database file"].startswith("ok ")
    assert "mandor db migrate" in checks["database revision"]


@pytest.mark.parametrize("problem", ["missing", "plain folder", "folder inside another clone"])
def test_unusable_working_directory_is_reported(installed: Path, problem: str) -> None:
    clone = installed.parent / "repos" / "app"
    clone.rename(installed.parent / "moved")
    if problem != "missing":
        clone.mkdir()
    if problem == "folder inside another clone":
        subprocess.run(["git", "init", "--quiet", installed.parent], check=True)
    exit_code, checks = _doctor(installed)
    assert exit_code == 1
    assert checks["repository example/app"].startswith("fail ")
    assert str(clone) in checks["repository example/app"]


def test_missing_git_is_reported_once(
    installed: Path, tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("PATH", str(tmp_path_factory.mktemp("empty")))
    exit_code, checks = _doctor(installed)
    assert exit_code == 1
    assert checks["git"].startswith("fail ")
    assert checks["repository example/app"].startswith("warn ")


def test_git_environment_does_not_mislead(installed: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("GIT_DIR", "/nonexistent")
    assert _doctor(installed)[0] == 0


def test_gaps_that_keep_work_waiting_are_warnings(installed: Path) -> None:
    config = installed.read_text()
    installed.write_text(config + "      codex:\n        role: reviewer\n")
    profile = installed.parent / ".mandor" / "agent-profiles" / "claude-vps.yaml"
    profile.write_text("version: 1\ncommand: [absent-agent]\ntimeout_minutes: 1\n")
    exit_code, checks = _doctor(installed)
    assert exit_code == 0
    assert checks["worker"].startswith("warn not running")
    assert checks["agent codex"].startswith("warn has a role but is not registered")
    assert checks["agent claude-vps"] == "ok registered"
    assert checks["agent profile claude-vps"].startswith("warn command absent-agent was not found")
    profile.write_text(
        f"version: 1\ncommand: [own]\nenv: ['PATH={installed.parent}']\ntimeout_minutes: 1\n"
    )
    (installed.parent / "own").write_text("#!/bin/sh\n")
    (installed.parent / "own").chmod(0o755)
    found = _doctor(installed)[1]["agent profile claude-vps"]
    assert found == f"ok {installed.parent / 'own'}"


def test_agents_that_steps_ask_are_looked_for_as_well(installed: Path) -> None:
    profiles = installed.parent / ".mandor" / "agent-profiles"
    text = "version: 2\nclient: command\ncommand: [{}]\ntimeout_minutes: 1\n"
    (profiles / "here.yaml").write_text(text.format("git"))
    (profiles / "absent.yaml").write_text(text.format("absent-agent"))
    checks = _doctor(installed)[1]
    assert checks["agent profile here"].startswith("ok /")
    assert checks["agent profile absent"].startswith("warn command absent-agent was not found")


def test_reasons_for_a_label_without_effect_are_warnings(installed: Path) -> None:
    folder = installed.parent / ".mandor"
    (folder / "prompts").mkdir()
    (folder / "prompts" / "plan.md").write_text("---\nversion: 1\n---\nMake a plan.\n")
    (folder / "workflow-rules").mkdir()
    rule = folder / "workflow-rules" / "plan.yaml"
    rule.write_text(
        "version: 1\nprompt: plan\nrole: developer\napproval: none\n"
        "trigger: {event: github.issues.labeled, label: 'needs:plan'}\n"
    )
    with socket.create_server(("127.0.0.1", 0)) as listener:
        port = listener.getsockname()[1]
        installed.write_text(installed.read_text().replace("port: 8000", f"port: {port}"))
        exit_code, checks = _doctor(installed)
        assert exit_code == 0
        assert checks["server"] == f"ok answers on 127.0.0.1, port {port}"
        assert "trigger of plan" not in checks
    installed.write_text(installed.read_text() + "      codex:\n        role: developer\n")
    exit_code, checks = _doctor(installed)
    assert exit_code == 0
    assert checks["server"].startswith(f"warn nothing answers on 127.0.0.1, port {port}")
    assert checks["trigger of plan"].startswith(
        "warn starts nothing in project example, because claude-vps, codex have role developer"
    )
    rule.write_text(rule.read_text().replace("role: developer", "role: planner"))
    assert "because no agent has role planner" in _doctor(installed)[1]["trigger of plan"]


def test_events_that_mandor_no_longer_asks_for_are_reported(
    installed: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", "x")
    assert "events of owner/app" not in _doctor(installed)[1]
    settings = "{github: {credential_ref: 'env://MANDOR_GITHUB_TOKEN', events: poll}}"
    installed.write_text(f"{installed.read_text()}plugins: {{settings: {settings}}}\n")
    monkeypatch.setattr("mandor.plugins.github.api.BASE_URL", "http://127.0.0.1:1/")
    monkeypatch.setattr("mandor.plugins.github.api._PAUSES", (0, 0, 0))

    def found(read_at: datetime | None, error: str | None) -> str:
        with contextlib.closing(sqlite3.connect(installed.parent / "var" / "mandor.db")) as db:
            db.execute("DELETE FROM event_cursors")
            values = (read_at and read_at.replace(tzinfo=None).isoformat(" "), error)
            db.execute("INSERT INTO event_cursors VALUES ('github', 'owner/app', '', ?, ?)", values)
            db.commit()
        return _doctor(installed)[1]["events of owner/app"]

    assert _doctor(installed)[1]["events of owner/app"] == (
        "warn never asked; run `mandor server run`"
    )
    now = datetime.now(UTC)
    asked = f"last asked at {now.isoformat(timespec='seconds')}"
    assert found(now, None) == f"ok {asked}"
    assert found(now, "the App is not installed") == f"warn {asked}; the App is not installed"
    assert found(None, "the App is not installed") == "warn never asked; the App is not installed"
    long_ago = now - timedelta(hours=1)
    assert found(long_ago, None).endswith("; run `mandor server run`")
    assert found(long_ago, None).startswith("warn last asked at ")


@pytest.mark.parametrize(
    ("version", "expected"),
    [
        ("specify 1.4.4", "warn specify 1.4.4 is too old"),
        ("specify 1.4.5", "ok specify 1.4.5"),
        ("specify 1.10.0", "ok specify 1.10.0"),
        (None, "warn specify was not found"),
    ],
)
def test_spec_kit_is_checked_when_a_workflow_needs_it(
    installed: Path, monkeypatch: pytest.MonkeyPatch, version: str | None, expected: str
) -> None:
    git = shutil.which("git")
    assert git is not None
    tools = installed.parent / "tools"
    tools.mkdir()
    (tools / "git").symlink_to(git)
    if version:
        (tools / "specify").write_text(f"#!/bin/sh\necho {version}\n")
        (tools / "specify").chmod(0o755)
    monkeypatch.setenv("PATH", str(tools))
    assert "spec kit" not in _doctor(installed)[1]
    examples = CliRunner().invoke(app, ["--config", str(installed.parent / "x.yaml"), "init"])
    assert examples.exit_code == 0
    exit_code, checks = _doctor(installed)
    assert exit_code == 0
    assert checks["spec kit"].startswith(expected)
