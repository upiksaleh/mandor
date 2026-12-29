"""Running commands as another system user, so that agents have none of the rights of mandor."""

import asyncio
import errno
import os
import pwd
import shlex
import shutil
import signal
from collections.abc import Mapping, Sequence
from pathlib import Path

from mandor.sdk import ErrorCode, MandorError

_ACCOUNT_VARIABLES = {"HOME", "USER", "LOGNAME", "SHELL"}
_POLL_SECONDS = 0.05
# Exit codes that neither a shell nor any common program uses.
_NO_FOLDER, _NO_COMMAND = 214, 215
# The other user enters the folder, because mandor may have no access to it.
_ENTER = f"""\
cd "$1" || exit {_NO_FOLDER}
shift
command -v "$1" >/dev/null || exit {_NO_COMMAND}
exec "$@"
"""
# Takes a signal, a process group, and how often to look for it before and after killing it.
_STOP = f"""\
kill -s "$1" -- "-$2" 2>/dev/null || exit 0
for left in "$3" "$4"; do
  while [ "$left" -gt 0 ]; do
    kill -s 0 -- "-$2" 2>/dev/null || exit 0
    sleep {_POLL_SECONDS}
    left=$((left - 1))
  done
  kill -s KILL -- "-$2" 2>/dev/null
done
"""


class AgentUser:
    """The system user that agents run as. mandor acts for it through `sudo`, and never as root."""

    def __init__(self, name: str, environment: Mapping[str, str]) -> None:
        try:
            account = pwd.getpwnam(name)
        except KeyError:
            raise _invalid(f"there is no system user {name}") from None
        if account.pw_uid == 0:
            raise _invalid("agents must not run as root")
        if account.pw_uid == os.getuid():
            raise _invalid(f"{name} runs mandor itself; create a user of its own for the agents")
        path = environment.get("PATH", os.defpath)
        self.name = name
        self.home = Path(account.pw_dir)
        self.environment = {
            **{key: environment[key] for key in ("LANG", "LC_ALL", "TERM") if key in environment},
            "PATH": f"{self.home / '.local' / 'bin'}:{path}",
        }
        # Never looked up with the path above: it starts with a folder that agents can write to.
        self._sudo = shutil.which("sudo", path=path)

    @property
    def sudo(self) -> tuple[str, ...]:
        """What to put before a command that needs neither a folder nor an environment."""
        if self._sudo is None:
            raise MandorError(
                ErrorCode.RUNNER_UNAVAILABLE,
                "runner.run_as needs sudo, which was not found",
                retryable=True,
            )
        return self._sudo, "-n", "-H", "-u", self.name, "--"

    def command(
        self, command: Sequence[str], folder: str | Path, env: Mapping[str, str]
    ) -> tuple[str, ...]:
        """Wrap a command that is started with `env`.

        Only the names of the variables are passed as an argument, so no list of processes
        shows a value.
        """
        *sudo, separator = self.sudo
        kept = f"--preserve-env={','.join(sorted(env.keys() - _ACCOUNT_VARIABLES))}"
        return *sudo, kept, separator, "sh", "-c", _ENTER, "sh", str(folder), *command

    def shell_command(self, *command: str) -> str:
        return shlex.join((*self.sudo, *command))

    async def check(self, code: int, program: str, folder: str | Path) -> None:
        """Raise when a wrapped command was not even started."""
        if code == _NO_FOLDER:
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(folder))
        if code == _NO_COMMAND:
            raise FileNotFoundError(errno.ENOENT, os.strerror(errno.ENOENT), program)
        if code == 1:
            # `sudo` answers the same when it refuses.
            await self.require()

    async def require(self) -> None:
        """Make sure that mandor may act for this user.

        Without the permission nothing runs at all. Running agents as the user of mandor
        instead would give them the rights this setting takes away.
        """
        if await self._run(self.command(("true",), "/", self.environment)) != 0:
            raise self.refusal()

    def refusal(self) -> MandorError:
        own_name = pwd.getpwuid(os.getuid()).pw_name
        return MandorError(
            ErrorCode.RUNNER_UNAVAILABLE,
            f"mandor may not run commands as {self.name}; put this line into a file in "
            f"/etc/sudoers.d: {own_name} ALL=({self.name}) NOPASSWD:SETENV: ALL",
            details={"user": self.name},
            retryable=True,
        )

    async def stop_group(
        self, group: int, stop_signal: int, grace_seconds: float, kill_seconds: float
    ) -> None:
        """End a process group. Signals of mandor would only reach `sudo` and what it started."""
        looks = [
            str(max(1, round(seconds / _POLL_SECONDS))) for seconds in (grace_seconds, kill_seconds)
        ]
        name = signal.Signals(stop_signal).name.removeprefix("SIG")
        await self._run((*self.sudo, "sh", "-c", _STOP, "sh", name, str(group), *looks))

    async def _run(self, command: tuple[str, ...]) -> int:
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd="/",
            env=self.environment,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            start_new_session=True,
        )
        return await process.wait()


def _invalid(reason: str) -> MandorError:
    return MandorError(ErrorCode.CONFIG_INVALID, f"runner.run_as: {reason}")
