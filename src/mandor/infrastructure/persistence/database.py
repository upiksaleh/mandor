import os
from pathlib import Path
from typing import Any

from sqlalchemy import URL, Connection, event
from sqlalchemy.ext.asyncio import AsyncEngine, create_async_engine

from mandor.domain.common.errors import ErrorCode, MandorError

FILE_MODE = 0o600
_BUSY_TIMEOUT_MS = 5000


def create_database_file(path: Path) -> None:
    """Create the file readable by its owner only. SQLite gives `-wal` and `-shm` the same mode."""
    try:
        if not path.parent.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            # Only in a folder made here: in an existing one this would hide the user's files.
            (path.parent / ".gitignore").write_text("*\n", encoding="utf-8")
        os.close(os.open(path, os.O_CREAT | os.O_RDWR, FILE_MODE))
    except OSError as error:
        raise MandorError(
            ErrorCode.CONFIG_INVALID, f"cannot create database {path}: {error.strerror}"
        ) from error


def open_engine(path: Path) -> AsyncEngine:
    # isolation_level=None stops the driver from opening transactions behind our back.
    engine = create_async_engine(
        URL.create("sqlite+aiosqlite", database=str(path)),
        connect_args={"isolation_level": None},
    )

    @event.listens_for(engine.sync_engine, "connect")
    def configure(connection: Any, _record: object) -> None:
        cursor = connection.cursor()
        cursor.execute(f"PRAGMA busy_timeout={_BUSY_TIMEOUT_MS}")
        cursor.execute("PRAGMA journal_mode=WAL")
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()

    @event.listens_for(engine.sync_engine, "begin")
    def begin(connection: Connection) -> None:
        # A transaction that reads first and writes later cannot wait for another writer; it
        # fails at once. Taking the write lock up front makes the busy timeout apply.
        # shortcut: reads queue behind writers too; add read-only transactions when they contend.
        connection.exec_driver_sql("BEGIN IMMEDIATE")

    return engine
