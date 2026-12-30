import asyncio
import json
import re
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.config.manifest import parse_manifest
from mandor.core.agents.model import AgentClient, AgentRegistration
from mandor.core.audit import AuditRecord
from mandor.core.caller import agent_caller
from mandor.core.digest import digest
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork

AGENT = "claude-vps"
MANIFEST = {
    "protocol_version": 1,
    "client": "claude-code",
    "models": ["opus"],
    "reasoning_efforts": ["medium", "high"],
    "cloud": False,
    "runners": ["local"],
    "environment": {"os": "darwin"},
    "default_project": "example",
}

Stored = tuple[AgentClient | None, Sequence[AgentRegistration], Sequence[AuditRecord]]


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _run(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _refused(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert result.exit_code == 1
    return result.stderr.split(":")[0]


def _register(config_file: Path, agent: str, manifest: dict[str, Any]) -> Any:
    path = config_file.parent / "manifest.json"
    path.write_text(json.dumps(manifest))
    return _invoke(config_file, "agent", "register", agent, "--manifest", str(path))


def _stored(config_file: Path, agent: str = AGENT) -> Stored:
    """Return the agent, its history, and the audit records other than the bootstrap."""

    async def read() -> Stored:
        engine = open_engine(load_config(config_file).database_path)
        async with SqlUnitOfWork(engine) as uow:
            records = [r for r in await uow.audit.list() if r.command != "bootstrap_config"]
            stored = await uow.agents.find(agent), await uow.agents.registrations(agent), records
        await engine.dispose()
        return stored

    return asyncio.run(read())


def _token(output: str) -> str:
    [token] = re.findall(r"^mandor_[\w-]{43}$", output, re.M)
    return token


def _owner(config_file: Path, token: str) -> str:
    async def run() -> str:
        async with Container(config_file).application() as application:
            return (await application.agents.authenticate(token)).name

    return asyncio.run(run())


def _is_refused(config_file: Path, token: str) -> bool:
    with pytest.raises(MandorError) as caught:
        _owner(config_file, token)
    return caught.value.code is ErrorCode.AUTHENTICATION_REQUIRED


@pytest.fixture
def migrated(config_file: Path) -> Path:
    _run(config_file, "db", "migrate")
    return config_file


def test_registered_agent_is_shown_with_its_roles(migrated: Path) -> None:
    result = _register(migrated, AGENT, MANIFEST)
    assert (result.exit_code, result.stderr) == (0, "")
    output = _run(migrated, "agent", "inspect", AGENT)
    assert output.startswith(f"{AGENT}\n  client: claude-code\n")
    assert "  models: opus\n" in output
    assert "  environment: os=darwin\n" in output
    assert "  default project: example\n" in output
    assert "  project example: developer\n" in output
    assert ", default project example granted\n" in output
    listed = _run(migrated, "agent", "list")
    assert listed == f"{AGENT}: claude-code, default project example\n"


def test_registering_again_replaces_the_manifest_and_keeps_the_history(migrated: Path) -> None:
    _register(migrated, AGENT, MANIFEST)
    _run(migrated, "agent", "register", AGENT, "--client", "codex")
    agent, history, records = _stored(migrated)
    assert agent is not None
    assert (agent.manifest.client, agent.manifest.models) == ("codex", ())
    assert agent.default_project == "example"
    assert [entry.manifest.client for entry in history] == ["claude-code", "codex"]
    assert [record.command for record in records] == ["register_agent"] * 2


@pytest.mark.parametrize(
    "change",
    [{"protocol_version": 2}, {"tools": []}, {"client": None}, {"models": "opus"}],
)
def test_manifest_of_another_protocol_changes_nothing(
    migrated: Path, change: dict[str, Any]
) -> None:
    result = _register(migrated, AGENT, MANIFEST | change)
    assert result.exit_code == 1
    assert result.stderr.startswith("CLIENT_UPDATE_REQUIRED: ")
    assert next(iter(change)) in result.stderr
    assert _stored(migrated) == (None, [], [])


def test_file_that_is_not_json_is_refused(migrated: Path) -> None:
    path = migrated.parent / "manifest.json"
    path.write_bytes(b"\xff{")
    refused = _refused(migrated, "agent", "register", AGENT, "--manifest", str(path))
    assert refused == "CLIENT_UPDATE_REQUIRED"


@pytest.mark.parametrize("project", ["example", "absent"])
def test_default_project_without_a_role_stays_empty_but_is_recorded(
    migrated: Path, project: str
) -> None:
    result = _register(migrated, "stranger", MANIFEST | {"default_project": project})
    assert result.exit_code == 0
    assert f"default project {project} was not set" in result.stderr
    agent, [entry], [record] = _stored(migrated, "stranger")
    assert agent is not None
    assert agent.default_project is None
    assert (entry.manifest.default_project, entry.default_project_granted) == (project, False)
    assert record.policy_decision == "default project refused: no role there"


def test_set_default_is_stored_with_one_audit_record(migrated: Path) -> None:
    _run(migrated, "agent", "register", AGENT, "--client", "claude-code")
    _run(migrated, "project", "set-default", AGENT, "example")
    agent, history, records = _stored(migrated)
    assert agent is not None
    assert (agent.default_project, len(history)) == ("example", 1)
    assert [record.command for record in records] == ["register_agent", "set_default_project"]


def test_set_default_is_refused(migrated: Path) -> None:
    set_default = ("project", "set-default")
    assert _refused(migrated, *set_default, AGENT, "example") == "AGENT_NOT_REGISTERED"
    _run(migrated, "agent", "register", "stranger", "--client", "codex")
    assert _refused(migrated, *set_default, "stranger", "example") == "PROJECT_ACCESS_DENIED"
    assert _refused(migrated, *set_default, "stranger", "absent") == "PROJECT_NOT_FOUND"
    agent, _, records = _stored(migrated, "stranger")
    assert agent is not None
    assert (agent.default_project, len(records)) == (None, 1)


def test_unknown_agent_cannot_be_inspected(migrated: Path) -> None:
    assert _refused(migrated, "agent", "inspect", "absent") == "AGENT_NOT_REGISTERED"


@pytest.mark.parametrize(
    "options",
    [(), ("--client", "codex", "--manifest", __file__), ("--client", "codex", "--new-token")],
)
def test_register_needs_exactly_one_description(migrated: Path, options: tuple[str, ...]) -> None:
    result = _invoke(migrated, "agent", "register", AGENT, *options)
    assert result.exit_code == 2


def test_token_is_printed_once_and_outlives_a_new_manifest(migrated: Path) -> None:
    token = _token(_run(migrated, "agent", "register", AGENT, "--client", "claude-code"))
    assert _owner(migrated, token) == AGENT
    assert "mandor_" not in _run(migrated, "agent", "register", AGENT, "--client", "codex")
    assert _owner(migrated, token) == AGENT


def test_new_token_replaces_the_old_one_and_nothing_else(migrated: Path) -> None:
    old = _token(_register(migrated, AGENT, MANIFEST).stdout)
    before = _stored(migrated)
    new = _token(_run(migrated, "agent", "register", AGENT, "--new-token"))
    assert _is_refused(migrated, old)
    assert _owner(migrated, new) == AGENT
    agent, history, records = _stored(migrated)
    assert (agent, history) == before[:2]
    assert [record.command for record in records] == ["register_agent", "replace_agent_token"]


def test_new_token_needs_a_registered_agent(migrated: Path) -> None:
    refused = _refused(migrated, "agent", "register", "absent", "--new-token")
    assert refused == "AGENT_NOT_REGISTERED"
    assert _stored(migrated, "absent") == (None, [], [])


def test_agent_registered_before_there_were_tokens_gets_one(
    migrated: Path, migrate_down: Callable[[Path, str], None]
) -> None:
    _register(migrated, AGENT, MANIFEST)
    migrate_down(load_config(migrated).database_path, "0010")
    _run(migrated, "db", "migrate")
    token = _token(_register(migrated, AGENT, MANIFEST).stdout)
    assert _owner(migrated, token) == AGENT


@pytest.mark.parametrize("wrong", ["", "mandor_", f"mandor_{'x' * 43}"])
def test_only_the_token_itself_proves_who_an_agent_is(migrated: Path, wrong: str) -> None:
    token = _token(_run(migrated, "agent", "register", AGENT, "--client", "claude-code"))
    assert _is_refused(migrated, wrong)
    # What the database holds is of no use to somebody who could read it.
    assert _is_refused(migrated, digest(token.encode()))


def test_token_itself_is_stored_nowhere(migrated: Path) -> None:
    async def register() -> str:
        async with Container(migrated).application() as application:
            caller = agent_caller(AGENT, "cor_1")
            manifest = parse_manifest(json.dumps(MANIFEST).encode())
            registered = await application.agents.register(AGENT, manifest, caller)
            assert registered.token
            assert registered.token not in repr(registered)
            # While the database is open, the newest changes are in a file of their own.
            files = list((migrated.parent / "var").iterdir())
            assert any(file.name.endswith("-wal") for file in files)
            assert not any(registered.token.encode() in file.read_bytes() for file in files)
            return registered.token

    token = asyncio.run(register())
    assert token not in _run(migrated, "agent", "inspect", AGENT)
    assert token not in repr(_stored(migrated))


def test_registering_the_same_again_writes_nothing(migrated: Path) -> None:
    _register(migrated, "stranger", MANIFEST)
    before = _stored(migrated, "stranger")
    _register(migrated, "stranger", MANIFEST)
    assert _stored(migrated, "stranger") == before
    # With a role, the same request has another answer.
    roles = migrated.read_text().replace("claude-vps", "stranger")
    migrated.write_text(roles)
    _register(migrated, "stranger", MANIFEST)
    agent, history, records = _stored(migrated, "stranger")
    assert agent is not None
    assert (agent.default_project, len(history), len(records)) == ("example", 2, 2)
