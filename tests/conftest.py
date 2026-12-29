import os
from pathlib import Path

import pytest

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
