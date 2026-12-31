import os
import sqlite3
from contextlib import closing, suppress
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from alembic import command
from alembic.config import Config
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import Connection

from mandor.sdk.errors import ErrorCode, MandorError
from mandor.storage.database import create_database_file, open_engine

MIGRATE_HINT = "run `mandor db migrate`"


@dataclass(frozen=True, slots=True)
class MigrationResult:
    before: str | None
    after: str | None
    intermediate: tuple[str, ...] = ()


async def migrate(path: Path) -> MigrationResult:
    """Bring the database to the newest revision, creating it when needed."""
    config = _alembic_config()
    create_database_file(path)
    before_revision = read_revision(path)
    _refuse_unknown_revision(path, before_revision)
    head = _scripts().get_current_head()
    if before_revision != head and before_revision is not None:
        _automatic_backup(path, before_revision)

    def upgrade(connection: Connection) -> MigrationResult:
        context = MigrationContext.configure(connection)
        before = context.get_current_revision()
        config.attributes["connection"] = connection
        command.upgrade(config, "head")
        after = context.get_current_revision()
        revisions = [script.revision for script in _scripts().walk_revisions()]
        if before in revisions and after in revisions:
            first, last = revisions.index(after), revisions.index(before)
            intermediate = tuple(reversed(revisions[first + 1 : last]))
        else:
            intermediate = ()
        return MigrationResult(before, after, intermediate)

    engine = open_engine(path)
    try:
        async with engine.begin() as connection:
            return await connection.run_sync(upgrade)
    finally:
        await engine.dispose()


def require_current_schema(path: Path) -> None:
    """Refuse a database that is missing or not at the newest revision, without writing to it."""
    if not path.exists():
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"database {path} does not exist; {MIGRATE_HINT}"
        )
    revision = read_revision(path)
    _refuse_unknown_revision(path, revision)
    head = _scripts().get_current_head()
    if revision != head:
        raise MandorError(
            ErrorCode.CONFIG_INVALID,
            f"database {path} is at revision {revision or 'none'}, expected {head}; {MIGRATE_HINT}",
        )


def backup(path: Path, destination: Path) -> None:
    """Copy a live SQLite database without weakening its file permissions."""
    if destination.exists():
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"backup destination {destination} already exists"
        )
    if not path.exists():
        raise MandorError(ErrorCode.CONFIG_INVALID, f"database {path} does not exist")
    temporary = destination.with_name(f".{destination.name}.tmp-{os.getpid()}")
    try:
        with (
            closing(sqlite3.connect(path)) as source,
            closing(sqlite3.connect(temporary)) as target,
        ):
            source.backup(target)
            if target.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise sqlite3.DatabaseError("integrity check failed")
        os.chmod(temporary, 0o600)
        os.replace(temporary, destination)
    except (OSError, sqlite3.DatabaseError) as error:
        with suppress(FileNotFoundError):
            temporary.unlink()
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"cannot back up database {path}: {error}"
        ) from error


def _automatic_backup(path: Path, revision: str) -> None:
    destination = path.with_name(f"{path.name}.{revision}")
    if not destination.exists():
        backup(path, destination)
    backups = sorted(
        (
            found
            for found in path.parent.glob(f"{path.name}.*")
            if found.is_file() and found.name.removeprefix(f"{path.name}.").isdigit()
        ),
        key=lambda found: found.stat().st_mtime,
        reverse=True,
    )
    for old in backups[3:]:
        old.unlink()


def read_revision(path: Path) -> str | None:
    """Read the revision of an existing file without creating, locking, or changing anything."""
    if not _read_only(path, "SELECT 1 FROM sqlite_master WHERE name = 'alembic_version'"):
        return None
    rows = _read_only(path, "SELECT version_num FROM alembic_version")
    return rows[0][0] if rows else None


def read_agent_names(path: Path) -> set[str]:
    """Read the registered agents of an up-to-date database without changing anything."""
    return {name for (name,) in _read_only(path, "SELECT name FROM agent_clients")}


def read_event_cursors(path: Path) -> dict[tuple[str, str], tuple[datetime | None, str | None]]:
    """Tell when mandor last heard from each repository, and what went wrong since.

    The key is the source and the repository in lowercase. This changes nothing.
    """
    rows = _read_only(path, "SELECT source, repository_ref, read_at, error FROM event_cursors")
    return {
        (source, repository): (
            datetime.fromisoformat(read_at).replace(tzinfo=UTC) if read_at else None,
            error,
        )
        for source, repository, read_at, error in rows
    }


def _read_only(path: Path, query: str) -> list[Any]:
    # Opening a WAL database read-only still creates `-wal` and `-shm`. Without a `-wal` file
    # the main file is complete, so it can be opened as immutable, which creates nothing.
    has_wal = path.with_name(f"{path.name}-wal").exists()
    uri = f"{path.absolute().as_uri()}?{'mode=ro' if has_wal else 'immutable=1'}"
    try:
        with closing(sqlite3.connect(uri, uri=True)) as connection:
            return connection.execute(query).fetchall()
    except sqlite3.DatabaseError as error:
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"cannot read database {path}: {error}"
        ) from error


def _refuse_unknown_revision(path: Path, revision: str | None) -> None:
    known = {script.revision for script in _scripts().walk_revisions()}
    if revision is not None and revision not in known:
        raise MandorError(
            ErrorCode.CONFIG_INVALID,
            f"database {path} is at revision {revision}, which this version of mandor "
            "does not know; update mandor",
        )


def _scripts() -> ScriptDirectory:
    return ScriptDirectory.from_config(_alembic_config())


def _alembic_config() -> Config:
    config = Config()
    location = Path(__file__).parent / "migrations"
    config.set_main_option("script_location", str(location).replace("%", "%%"))
    return config
