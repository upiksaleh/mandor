import asyncio
import json
import os
import socket
import subprocess
import sys
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

import pytest
from alembic import command
from sqlalchemy import Connection
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.storage import schema
from mandor.storage.database import open_engine

EXAMPLE_CONFIG = """\
version: 1

server:
  host: 127.0.0.1
  port: 8000

storage:
  url: sqlite+aiosqlite:///./var/mandor.db

projects:
  example:
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: repos/app
    agents:
      claude-vps:
        role: developer
"""


TWO_PROJECTS = """\
version: 1
projects:
  one:
    repositories:
      app: {provider: github, external_ref: owner/one, role: public, default_branch: main,
        working_directory: one}
    agents:
      claude: {role: developer}
  two:
    repositories:
      app: {provider: github, external_ref: owner/two, role: public, default_branch: main,
        working_directory: two}
    agents:
      codex: {role: developer}
"""


@dataclass(frozen=True)
class Site:
    """An installation with an agent of its own in each of two projects."""

    config_file: Path
    tokens: dict[str, str]

    def run(self, *arguments: str) -> str:
        result = CliRunner().invoke(app, ["--config", str(self.config_file), *arguments])
        assert (result.exit_code, result.stderr) == (0, "")
        return result.stdout

    def start(self, project: str, task: str = "private words") -> str:
        run = ("workflow", "run", "implement", "--project", project)
        return self.run(*run, "--input", f"task={task}").strip()


@pytest.fixture
def anyio_backend() -> str:
    return "asyncio"


@pytest.fixture(autouse=True)
def _no_mandor_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    for name in [name for name in os.environ if name.upper().startswith("MANDOR_")]:
        monkeypatch.delenv(name)


@pytest.fixture
def config_file(tmp_path: Path) -> Path:
    path = tmp_path / "mandor.yaml"
    path.write_text(EXAMPLE_CONFIG, encoding="utf-8")
    return path


@pytest.fixture
def migrate_down() -> Callable[[Path, str], None]:
    """Bring a database to the newest revision and from there back to an older one."""

    async def run(path: Path, revision: str) -> None:
        config = schema._alembic_config()
        engine = open_engine(path)

        def migrate(connection: Connection) -> None:
            config.attributes["connection"] = connection
            command.upgrade(config, "head")
            command.downgrade(config, revision)

        async with engine.begin() as connection:
            await connection.run_sync(migrate)
        await engine.dispose()

    return lambda path, revision: asyncio.run(run(path, revision))


@pytest.fixture
def site(tmp_path: Path) -> Site:
    site = Site(tmp_path / "mandor.yaml", {})
    site.run("init")
    site.config_file.write_text(TWO_PROJECTS)
    site.run("db", "migrate")
    for agent in ("claude", "codex"):
        registered = site.run("agent", "register", agent, "--client", agent)
        site.tokens[agent] = registered.split()[-1]
    return site


class StartServer(Protocol):
    def __call__(self, config_file: Path, **environment: str) -> tuple[subprocess.Popen[str], str]:
        """Return the process and the address of a server that already listens."""
        ...


@pytest.fixture
def start_server() -> Iterator[StartServer]:
    """Run servers in processes of their own. Their log is on standard error."""
    started: list[subprocess.Popen[str]] = []

    def start(config_file: Path, **environment: str) -> tuple[subprocess.Popen[str], str]:
        with socket.create_server(("127.0.0.1", 0)) as listener:
            port = listener.getsockname()[1]
        process = subprocess.Popen(
            [Path(sys.executable).parent / "mandor", "--config", config_file, "server", "run"],
            env={**os.environ, "MANDOR_SERVER__PORT": str(port), **environment},
            stderr=subprocess.PIPE,
            text=True,
        )
        started.append(process)
        assert process.stderr is not None
        while json.loads(process.stderr.readline())["event"] != "server_started":
            pass
        return process, f"http://127.0.0.1:{port}"

    yield start
    for process in started:
        process.kill()
        process.communicate()
