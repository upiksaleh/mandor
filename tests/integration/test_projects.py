import asyncio
import re
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

import pytest
from alembic import command
from typer.testing import CliRunner

from mandor.domain.audit.model import AuditRecord
from mandor.domain.projects.model import Project
from mandor.infrastructure.config.loader import load_config
from mandor.infrastructure.persistence import schema
from mandor.infrastructure.persistence.database import create_database_file, open_engine
from mandor.infrastructure.persistence.unit_of_work import SqlUnitOfWork
from mandor.interfaces.cli.app import app

SECOND_PROJECT = """\
  second:
    agents:
      claude-vps:
        role: reviewer
"""


def _run(config_file: Path, *arguments: str) -> str:
    result = CliRunner().invoke(app, ["--config", str(config_file), *arguments])
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _stored(config_file: Path) -> tuple[Sequence[Project], Sequence[AuditRecord]]:
    async def read() -> tuple[Sequence[Project], Sequence[AuditRecord]]:
        engine = open_engine(load_config(config_file).database_path)
        async with SqlUnitOfWork(engine) as uow:
            stored = await uow.projects.list(), await uow.audit.list()
        await engine.dispose()
        return stored

    return asyncio.run(read())


async def _migrate_down(path: Path, revision: str) -> None:
    """Bring the database to the newest revision and from there back to an older one."""
    config = schema._alembic_config()
    engine = open_engine(path)
    async with engine.begin() as connection:

        def migrate(sync: object) -> None:
            config.attributes["connection"] = sync
            command.upgrade(config, "head")
            command.downgrade(config, revision)

        await connection.run_sync(migrate)
    await engine.dispose()


@pytest.fixture
def migrated(config_file: Path) -> Path:
    _run(config_file, "db", "migrate")
    return config_file


def test_project_is_shown_with_repository_and_role(migrated: Path) -> None:
    output = _run(migrated, "project", "show", "example")
    assert output.startswith("example (active)\n")
    assert "  repository app (active)\n" in output
    assert "    source: github owner/app\n" in output
    assert "  agent claude-vps: developer\n" in output
    assert _run(migrated, "project", "list") == output


def test_loading_the_same_file_again_changes_nothing(migrated: Path) -> None:
    _run(migrated, "project", "list")
    before = _stored(migrated)
    _run(migrated, "project", "list")
    assert _stored(migrated) == before
    [record] = before[1]
    assert record.command == "bootstrap_config"
    assert record.input_summary == "example added"
    assert re.fullmatch(r"sha256:[0-9a-f]{64}", record.input_reference or "")


def test_agent_can_have_a_different_role_per_project(migrated: Path) -> None:
    migrated.write_text(migrated.read_text() + SECOND_PROJECT)
    _run(migrated, "project", "list")
    projects, _ = _stored(migrated)
    assert {project.name: project.memberships[0].role for project in projects} == {
        "example": "developer",
        "second": "reviewer",
    }


def test_changed_role_replaces_the_old_one(migrated: Path) -> None:
    _run(migrated, "project", "list")
    migrated.write_text(migrated.read_text().replace("role: developer", "role: reviewer"))
    output = _run(migrated, "project", "show", "example")
    assert "agent claude-vps: reviewer" in output
    assert "developer" not in output


def test_removed_project_becomes_inactive_without_roles(migrated: Path) -> None:
    original = migrated.read_text()
    migrated.write_text(original + SECOND_PROJECT)
    _run(migrated, "project", "list")
    migrated.write_text(original)
    output = _run(migrated, "project", "show", "second")
    assert output.startswith("second (inactive)\n")
    assert "agent" not in output
    records = _stored(migrated)[1]
    assert [record.input_summary for record in records] == [
        "example added, second added",
        "second deactivated",
    ]


def test_processes_starting_together_create_one_project(migrated: Path) -> None:
    mandor = Path(sys.executable).parent / "mandor"
    processes = [
        subprocess.Popen(
            [mandor, "--config", migrated, "project", "list"],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for _ in range(2)
    ]
    outputs = [process.communicate(timeout=60) for process in processes]
    assert outputs[0] == outputs[1]
    assert [process.returncode for process in processes] == [0, 0]
    projects, records = _stored(migrated)
    assert (len(projects), len(records)) == (1, 1)


def test_unknown_project_is_reported(migrated: Path) -> None:
    result = CliRunner().invoke(app, ["--config", str(migrated), "project", "show", "nope"])
    assert result.exit_code == 1
    assert result.stderr.startswith("PROJECT_NOT_FOUND: ")


def test_database_one_revision_behind_is_refused_before_writing(config_file: Path) -> None:
    path = load_config(config_file).database_path
    create_database_file(path)

    asyncio.run(_migrate_down(path, "-1"))
    content = path.read_bytes()
    result = CliRunner().invoke(app, ["--config", str(config_file), "project", "list"])
    assert result.exit_code == 1
    assert "CONFIG_INVALID" in result.stderr
    assert "mandor db migrate" in result.stderr
    assert path.read_bytes() == content


def test_init_leaves_an_existing_file_alone(config_file: Path) -> None:
    before = config_file.read_text()
    result = CliRunner().invoke(app, ["--config", str(config_file), "init"])
    assert result.exit_code == 1
    assert result.stderr.startswith("CONFIG_INVALID: ")
    assert config_file.read_text() == before


def test_init_leaves_an_existing_definition_alone(tmp_path: Path) -> None:
    prompt = tmp_path / ".mandor" / "prompts" / "implement.md"
    prompt.parent.mkdir(parents=True)
    prompt.write_text("mine")
    result = CliRunner().invoke(app, ["--config", str(tmp_path / "mandor.yaml"), "init"])
    assert result.exit_code == 0
    assert str(prompt) not in result.stdout
    assert prompt.read_text() == "mine"


def test_init_writes_a_working_example(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.chdir(tmp_path)
    path = tmp_path / "mandor.yaml"
    created = CliRunner().invoke(app, ["init"]).stdout.splitlines()
    assert created[0] == f"created {path}"
    assert set(created[1:]) == {
        f"created {file}"
        for folder in (".mandor", ".specify")
        for file in (tmp_path / folder).rglob("*.*")
        if file.is_file()
    }
    _run(path, "config", "validate")
    head, example = path.read_text().split("# projects:\n")
    path.write_text(f"{head}projects:\n{example.replace('# ', '')}")
    _run(path, "config", "validate")
    _run(path, "db", "migrate")
    assert _run(path, "project", "show", "example").startswith("example (active)\n")


def test_stored_repository_survives_the_update_that_adds_setup(migrated: Path) -> None:
    before = _run(migrated, "project", "list")
    asyncio.run(_migrate_down(load_config(migrated).database_path, "0005"))
    _run(migrated, "db", "migrate")
    assert _run(migrated, "project", "list") == before
    # The empty setup is no change, so nothing is written again.
    assert len(_stored(migrated)[1]) == 1


def test_setup_of_a_repository_is_stored(migrated: Path) -> None:
    folder = "working_directory: repos/app\n"
    text = migrated.read_text().replace(folder, f"{folder}        setup: [make, 'a b']\n")
    migrated.write_text(text)
    assert "    setup: make 'a b'\n" in _run(migrated, "project", "show", "example")
    assert _stored(migrated)[0][0].repositories[0].spec.setup == ("make", "a b")
