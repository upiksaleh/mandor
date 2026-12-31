import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import typer

from mandor.cli.context import container_of
from mandor.sdk.errors import ErrorCode, MandorError

_CHILDREN = ("server", "worker")


def run_up(config: Path) -> None:
    """Supervise the HTTP server and worker in one foreground process."""
    stop = False

    def request_stop(*_: object) -> None:
        nonlocal stop
        stop = True

    old = {number: signal.getsignal(number) for number in (signal.SIGINT, signal.SIGTERM)}
    for number in old:
        signal.signal(number, request_stop)
    processes: dict[str, subprocess.Popen[Any]] = {}
    started: dict[str, float] = {}
    delays = dict.fromkeys(_CHILDREN, 1.0)
    try:
        from mandor.app import Container

        with Container(config).up_lock():
            while not stop:
                for name in _CHILDREN:
                    process = processes.get(name)
                    if process is None:
                        processes[name] = _start(name, config)
                        started[name] = time.monotonic()
                        continue
                    if process.poll() is None:
                        continue
                    if name == "server" and time.monotonic() - started[name] < 2:
                        raise MandorError(
                            ErrorCode.CONFIG_INVALID,
                            "server stopped immediately; its port may already be in use",
                        )
                    processes.pop(name)
                    time.sleep(delays[name])
                    delays[name] = min(delays[name] * 2, 30)
                time.sleep(0.1)
    finally:
        for process in processes.values():
            if process.poll() is None:
                process.terminate()
        deadline = time.monotonic() + 10
        for process in processes.values():
            remaining = max(0, deadline - time.monotonic())
            try:
                process.wait(timeout=remaining)
            except subprocess.TimeoutExpired:
                process.kill()
        for number, handler in old.items():
            signal.signal(number, handler)


def _start(name: str, config: Path) -> subprocess.Popen[Any]:
    return subprocess.Popen(
        [sys.executable, "-m", "mandor.cli.main", "--config", str(config), name, "run"],
        stdout=None,
        stderr=None,
    )


up_app = typer.Typer(help="Run the server and worker together.", no_args_is_help=False)


@up_app.callback(invoke_without_command=True)
def up(ctx: typer.Context) -> None:
    if ctx.invoked_subcommand is None:
        run_up(container_of(ctx).config_path)
