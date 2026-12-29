"""Child processes in a process group of their own, so everything they start can be stopped."""

import asyncio
import os
import signal
import sys
from collections.abc import Awaitable, Callable, Mapping, Sequence
from pathlib import Path
from typing import IO

from mandor.plugins.local_runner.user import AgentUser
from mandor.sdk.runner import Halted, ProcessIdentity

_POLL_SECONDS = 0.05
_KILL_WAIT_SECONDS = 5


async def run_process(
    command: Sequence[str],
    *,
    cwd: str | Path,
    env: Mapping[str, str],
    stdin: IO[bytes] | int,
    stdout: IO[bytes] | int,
    stderr: IO[bytes] | int,
    timeout_seconds: float,
    grace_seconds: float,
    halt: asyncio.Event,
    on_start: Callable[[ProcessIdentity], Awaitable[None]] | None = None,
    stop_signal: int = signal.SIGTERM,
    user: AgentUser | None = None,
) -> int:
    """Return the exit code, or raise `TimeoutError` or `Halted`. The whole group is gone then.

    `stop_signal` is how the command is asked to end early, before it is killed. Without a
    `user` the command runs as the user of mandor. `NotADirectoryError` means that a `user`
    could not enter `cwd`.
    """
    if halt.is_set():
        raise Halted
    process = await asyncio.create_subprocess_exec(
        *(user.command(command, cwd, env) if user else command),
        cwd="/" if user else cwd,
        env=env,
        stdin=stdin,
        stdout=stdout,
        stderr=stderr,
        start_new_session=True,
    )
    try:
        if on_start and (started := await started_at(process.pid)):
            await on_start(ProcessIdentity(process.pid, started))
        code = await _exit_code(process, timeout_seconds, halt)
        stop_signal = signal.SIGTERM
    finally:
        # Also after a normal exit, because the agent may have left children behind.
        await _stop_group(process.pid, stop_signal, grace_seconds, user)
        await process.wait()
    if user:
        await user.check(code, command[0], cwd)
    return code


async def stop_leftover(
    process: ProcessIdentity, stop_signal: int, grace_seconds: float, user: AgentUser | None
) -> None:
    # shortcut: children of a leader that is gone are left alone, because nothing proves the
    # group is still ours; record a cgroup or the members when that turns out to matter.
    if await started_at(process.pid) == process.started:
        await _stop_group(process.pid, stop_signal, grace_seconds, user)


async def started_at(pid: int) -> str | None:
    """Return when a process started, in a form only good for comparing."""
    if sys.platform == "linux":
        return _started_from_proc(pid)
    return await started_from_ps(pid)


def _started_from_proc(pid: int) -> str | None:
    # Counted from boot. `ps` derives a date from it that moves when the clock is corrected.
    try:
        stat = Path(f"/proc/{pid}/stat").read_text(encoding="utf-8", errors="replace")
    except (FileNotFoundError, ProcessLookupError):
        return None
    # The name of the program stands in parentheses and may contain spaces.
    return stat.rpartition(")")[2].split()[19]


async def started_from_ps(pid: int) -> str | None:
    process = await asyncio.create_subprocess_exec(
        *("ps", "-o", "lstart=", "-p", str(pid)),
        env={"PATH": "/bin:/usr/bin", "LC_ALL": "C", "TZ": "UTC"},
        stdout=asyncio.subprocess.PIPE,
    )
    output, _ = await process.communicate()
    return output.decode().strip() or None


async def _exit_code(
    process: asyncio.subprocess.Process, timeout_seconds: float, halt: asyncio.Event
) -> int:
    exited = asyncio.create_task(process.wait())
    halted = asyncio.create_task(halt.wait())
    try:
        await asyncio.wait(
            {exited, halted}, timeout=timeout_seconds, return_when=asyncio.FIRST_COMPLETED
        )
        if exited.done():
            return exited.result()
        raise Halted if halted.done() else TimeoutError
    finally:
        exited.cancel()
        halted.cancel()


async def _stop_group(
    group: int, stop_signal: int, grace_seconds: float, user: AgentUser | None
) -> None:
    if user:
        await user.stop_group(group, stop_signal, grace_seconds, _KILL_WAIT_SECONDS)
        # Only `sudo` can be left, and nobody would wait for it when it lost its permission.
        _signal_group(group, signal.SIGKILL)
        return
    loop = asyncio.get_running_loop()
    for number, seconds in ((stop_signal, grace_seconds), (signal.SIGKILL, _KILL_WAIT_SECONDS)):
        deadline = loop.time() + seconds
        alive = _signal_group(group, number)
        while alive and loop.time() < deadline:
            await asyncio.sleep(_POLL_SECONDS)
            alive = _signal_group(group, 0)
        if not alive:
            return


def _signal_group(group: int, number: int) -> bool:
    """Tell whether the group still has a process to signal."""
    try:
        os.killpg(group, number)
    except (ProcessLookupError, PermissionError):
        # macOS answers "not permitted" for a group that only holds finished processes.
        return False
    return True
