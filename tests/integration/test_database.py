import asyncio
import sqlite3
import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from typer.testing import CliRunner

from mandor.domain.audit.model import AuditRecord
from mandor.domain.common.errors import ErrorCode, MandorError
from mandor.infrastructure.persistence.database import open_engine
from mandor.infrastructure.persistence.schema import migrate, read_revision, require_current_schema
from mandor.infrastructure.persistence.tables import Base
from mandor.infrastructure.persistence.unit_of_work import SqlUnitOfWork
from mandor.interfaces.cli.app import app

NOW = datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC)

WRITER = """
import asyncio, sys
from pathlib import Path
sys.path.insert(0, sys.argv[3])
from test_database import record
from mandor.infrastructure.persistence.database import open_engine
from mandor.infrastructure.persistence.unit_of_work import SqlUnitOfWork

async def main():
    engine = open_engine(Path(sys.argv[1]))
    print("ready", flush=True)
    sys.stdin.readline()
    for number in range(15):
        async with SqlUnitOfWork(engine) as uow:
            await uow.audit.list()
            uow.audit.add(record(f"aud_{sys.argv[2]}_{number}"))
            await uow.commit()
    await engine.dispose()

asyncio.run(main())
"""


def record(audit_id: str) -> AuditRecord:
    return AuditRecord(
        audit_id=audit_id,
        occurred_at=NOW,
        requester="tester",
        command="test",
        result="succeeded",
        correlation_id="cor_test",
    )


@pytest.fixture
def database(tmp_path: Path) -> Path:
    path = tmp_path / "var" / "mandor.db"
    asyncio.run(migrate(path))
    return path


def _modes(folder: Path) -> dict[str, int]:
    return {file.name: file.stat().st_mode & 0o777 for file in folder.iterdir()}


async def _records(path: Path) -> list[AuditRecord]:
    engine = open_engine(path)
    async with SqlUnitOfWork(engine) as uow:
        records = list(await uow.audit.list())
    await engine.dispose()
    return records


def test_migrating_twice_changes_nothing(config_file: Path) -> None:
    arguments = ["--config", str(config_file), "db", "migrate"]
    first = CliRunner().invoke(app, arguments)
    path = config_file.parent / "var" / "mandor.db"
    head = read_revision(path)
    assert first.stdout == f"revision before: none\nrevision after: {head}\n"
    content = path.read_bytes()
    second = CliRunner().invoke(app, arguments)
    assert second.stdout == f"revision before: {head}\nrevision after: {head}\n"
    assert path.read_bytes() == content


async def test_models_match_the_migrations(tmp_path: Path) -> None:
    path = tmp_path / "mandor.db"
    await migrate(path)
    engine = open_engine(path)
    async with engine.connect() as connection:
        differences = await connection.run_sync(
            lambda sync: compare_metadata(MigrationContext.configure(sync), Base.metadata)
        )
    await engine.dispose()
    assert differences == []


def test_new_data_folder_is_ignored_by_git(database: Path) -> None:
    assert (database.parent / ".gitignore").read_text() == "*\n"


async def test_existing_folder_gets_no_gitignore(tmp_path: Path) -> None:
    await migrate(tmp_path / "mandor.db")
    assert not (tmp_path / ".gitignore").exists()


async def test_files_are_private_to_the_owner(tmp_path: Path) -> None:
    path = tmp_path / "mandor.db"
    await migrate(path)
    engine = open_engine(path)
    async with SqlUnitOfWork(engine) as uow:
        uow.audit.add(record("aud_1"))
        await uow.commit()
        modes = _modes(tmp_path)
    await engine.dispose()
    assert modes == {"mandor.db": 0o600, "mandor.db-wal": 0o600, "mandor.db-shm": 0o600}


async def test_committed_record_is_read_back_unchanged(tmp_path: Path) -> None:
    path = tmp_path / "mandor.db"
    await migrate(path)
    engine = open_engine(path)
    async with SqlUnitOfWork(engine) as uow:
        uow.audit.add(record("aud_1"))
        await uow.commit()
    await engine.dispose()
    assert await _records(path) == [record("aud_1")]


async def test_nothing_is_kept_without_a_commit(tmp_path: Path) -> None:
    path = tmp_path / "mandor.db"
    await migrate(path)
    engine = open_engine(path)
    with pytest.raises(RuntimeError, match="boom"):
        async with SqlUnitOfWork(engine) as uow:
            uow.audit.add(record("aud_failed"))
            await uow.audit.list()
            raise RuntimeError("boom")
    async with SqlUnitOfWork(engine) as uow:
        uow.audit.add(record("aud_forgotten"))
        await uow.audit.list()
    await engine.dispose()
    assert await _records(path) == []


def test_two_processes_can_write_at_the_same_time(database: Path) -> None:
    writers = [
        subprocess.Popen(
            [sys.executable, "-c", WRITER, str(database), name, str(Path(__file__).parent)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        for name in ("a", "b")
    ]
    for writer in writers:
        assert writer.stdout is not None
        assert writer.stdout.readline() == "ready\n"
    for writer in writers:
        assert writer.stdin is not None
        writer.stdin.write("go\n")
        writer.stdin.flush()
    for writer in writers:
        _, errors = writer.communicate(timeout=60)
        assert (writer.returncode, errors) == (0, "")
    assert len(asyncio.run(_records(database))) == 30


def test_missing_database_is_refused_and_not_created(tmp_path: Path) -> None:
    path = tmp_path / "var" / "mandor.db"
    with pytest.raises(MandorError, match="mandor db migrate") as caught:
        require_current_schema(path)
    assert caught.value.code is ErrorCode.CONFIG_INVALID
    assert list(tmp_path.iterdir()) == []


def test_unmigrated_database_is_refused_and_not_changed(tmp_path: Path) -> None:
    path = tmp_path / "mandor.db"
    connection = sqlite3.connect(path)
    connection.execute("CREATE TABLE other (id)")
    connection.close()
    content = path.read_bytes()
    with pytest.raises(MandorError, match="mandor db migrate"):
        require_current_schema(path)
    assert path.read_bytes() == content
    assert list(tmp_path.iterdir()) == [path]


def test_database_of_a_newer_version_is_refused(database: Path) -> None:
    connection = sqlite3.connect(database)
    connection.execute("UPDATE alembic_version SET version_num = '9999'")
    connection.commit()
    connection.close()
    with pytest.raises(MandorError, match="update mandor"):
        require_current_schema(database)
    with pytest.raises(MandorError, match="update mandor"):
        asyncio.run(migrate(database))


def test_file_that_is_not_a_database_is_refused(tmp_path: Path) -> None:
    path = tmp_path / "mandor.db"
    path.write_text("not a database, but long enough to look like a header" * 10)
    with pytest.raises(MandorError, match="cannot read database") as caught:
        asyncio.run(migrate(path))
    assert caught.value.code is ErrorCode.CONFIG_INVALID
