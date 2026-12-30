import asyncio
import json
import os
import socket
import subprocess
import sys
from collections.abc import Awaitable, Callable, Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

import pytest
from alembic import command
from fake_github import TOKEN, FakeGitHub
from sqlalchemy import Connection
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.storage import schema
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork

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


@pytest.fixture
def github(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeGitHub]:
    """A GitHub of its own, which commands in this process talk to instead of the real one."""
    github = FakeGitHub()
    monkeypatch.setattr("mandor.plugins.github.api.BASE_URL", github.url)
    monkeypatch.setattr("mandor.plugins.github.api.WEB_URL", github.url)
    monkeypatch.setattr("mandor.plugins.github.api._PAUSES", (0, 0, 0))
    monkeypatch.setattr("mandor.plugins.github.resources._PAUSE_SECONDS", 0)
    monkeypatch.setattr("mandor.core.actions.service._PAUSES", (0, 0, 0))
    yield github
    github.close()


READY_DEV = """\
{provider: github, kind: label, project: example, name: ready-dev,
 spec: {color: "1D76DB", description: Ready for an agent}}"""


class ResourceSite:
    """An installation with one project, whose resources are on a GitHub of its own."""

    def __init__(self, folder: Path, github: FakeGitHub) -> None:
        self.folder = folder
        self.github = github
        self.config_file = folder / "mandor.yaml"
        self.declare(READY_DEV)
        self.run("db", "migrate")

    def declare(self, *resources: str, repositories: Sequence[str] = ("app",)) -> None:
        """Write a configuration with these resources, each in the short form of YAML."""
        self.github.repositories = [f"owner/{name}" for name in repositories]
        lines = ["version: 1", "projects:", "  example:", "    repositories:"]
        lines += [
            f"      {name}: {{provider: github, external_ref: owner/{name}, role: public, "
            f"default_branch: main, working_directory: {name}}}"
            for name in repositories
        ]
        lines += ["    agents: {claude: {role: developer}}"]
        lines += ["plugins: {settings: {github: {credential_ref: 'env://MANDOR_GITHUB_TOKEN'}}}"]
        lines += ["resources:", "  desired:" if resources else "  desired: []"]
        lines += [f"    - {resource}".replace("\n", "\n      ") for resource in resources]
        self.config_file.write_text("\n".join((*lines, "")))

    def invoke(self, *arguments: str) -> Any:
        return CliRunner().invoke(app, ["--config", str(self.config_file), *arguments])

    def run(self, *arguments: str) -> str:
        result = self.invoke(*arguments)
        assert (result.exit_code, result.stderr) == (0, ""), result.output
        return result.stdout

    def read[T](self, use: Callable[[SqlUnitOfWork], Awaitable[T]]) -> T:
        """Look into the database, without the changes that every command makes there first."""

        async def run() -> T:
            engine = open_engine(self.folder / "var" / "mandor.db")
            async with SqlUnitOfWork(engine) as uow:
                result = await use(uow)
            await engine.dispose()
            return result

        return asyncio.run(run())


@pytest.fixture
def resource_site(
    tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch
) -> ResourceSite:
    """Declares the label `ready-dev`, which does not exist yet."""
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", TOKEN)
    return ResourceSite(tmp_path, github)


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
