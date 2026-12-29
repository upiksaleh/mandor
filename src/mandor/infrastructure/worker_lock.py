import fcntl
import os
import time
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from mandor.domain.common.errors import ErrorCode, MandorError

_FILE_NAME = "worker.lock"


@contextmanager
def hold_worker_lock(data_path: Path) -> Iterator[None]:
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
