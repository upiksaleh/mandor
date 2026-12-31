import fcntl
import os
import time
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path

from mandor.sdk.errors import ErrorCode, MandorError

_FILE_NAME = "worker.lock"
_UP_FILE_NAME = "up.lock"


@contextmanager
def hold_worker_lock(data_path: Path) -> Generator[None]:
    """Prove that this is the only worker. The system releases the lock however it ends."""
    descriptor = os.open(data_path / _FILE_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        # `is_worker_alive` takes the lock for an instant, so one refusal proves nothing.
        for attempt in range(5):
            if _try_lock(descriptor, fcntl.LOCK_EX):
                break
            time.sleep(0.05 * attempt)
        else:
            raise MandorError(
                ErrorCode.RUNNER_UNAVAILABLE,
                f"another worker is already running for {data_path}",
            )
        yield
    finally:
        os.close(descriptor)


def is_worker_alive(data_path: Path) -> bool:
    """Look at the lock without creating the file."""
    try:
        descriptor = os.open(data_path / _FILE_NAME, os.O_RDONLY)
    except OSError:
        return False
    try:
        return not _try_lock(descriptor, fcntl.LOCK_SH)
    finally:
        os.close(descriptor)


def _try_lock(descriptor: int, kind: int) -> bool:
    try:
        fcntl.flock(descriptor, kind | fcntl.LOCK_NB)
    except BlockingIOError:
        return False
    return True


@contextmanager
def hold_up_lock(data_path: Path) -> Generator[None]:
    """Keep one supervisor for a data folder."""
    descriptor = os.open(data_path / _UP_FILE_NAME, os.O_RDWR | os.O_CREAT, 0o600)
    try:
        if not _try_lock(descriptor, fcntl.LOCK_EX):
            raise MandorError(
                ErrorCode.RUNNER_UNAVAILABLE, "another `mandor up` is already running"
            )
        yield
    finally:
        os.close(descriptor)


def is_up_alive(data_path: Path) -> bool:
    try:
        descriptor = os.open(data_path / _UP_FILE_NAME, os.O_RDONLY)
    except OSError:
        return False
    try:
        return not _try_lock(descriptor, fcntl.LOCK_SH)
    finally:
        os.close(descriptor)
