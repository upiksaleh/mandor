import asyncio
import json
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.domain.audit.model import AuditRecord
from mandor.domain.identity.model import AgentClient, AgentRegistration
from mandor.infrastructure.config.loader import load_config
from mandor.infrastructure.persistence.database import open_engine
from mandor.infrastructure.persistence.unit_of_work import SqlUnitOfWork
from mandor.interfaces.cli.app import app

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


@pytest.mark.parametrize("options", [(), ("--client", "codex", "--manifest", __file__)])
def test_register_needs_exactly_one_description(migrated: Path, options: tuple[str, ...]) -> None:
    result = _invoke(migrated, "agent", "register", AGENT, *options)
    assert result.exit_code == 2
