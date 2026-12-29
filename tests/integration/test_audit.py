import asyncio
from collections.abc import Sequence
from pathlib import Path

from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.agents.model import AgentManifest
from mandor.core.audit import AuditRecord
from mandor.core.caller import Caller
from mandor.core.operations.start import StartOperation
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork


async def _records(config_file: Path) -> Sequence[AuditRecord]:
    engine = open_engine(load_config(config_file).database_path)
    try:
        async with SqlUnitOfWork(engine) as uow:
            return await uow.audit.list()
    finally:
        await engine.dispose()


def test_every_change_records_its_caller(config_file: Path) -> None:
    for arguments in (["init"], ["db", "migrate"]):
        text = config_file.read_text() if config_file.exists() else ""
        if arguments == ["init"]:
            config_file.unlink()
        assert CliRunner().invoke(app, ["--config", str(config_file), *arguments]).exit_code == 0
        if arguments == ["init"]:
            config_file.write_text(text.replace("claude-vps", "claude"))

    async def run() -> Sequence[AuditRecord]:
        container = Container(config_file)
        container.caller = Caller("tester", "cor_1")
        async with container.application() as application:
            await application.agents.register(
                "claude", AgentManifest(client="claude-code"), container.caller
            )
            await application.agents.set_default_project("claude", "example", container.caller)
            command = StartOperation(
                workflow="implement", inputs={"task": "x"}, idempotency_key="k", agent="claude"
            )
            operation = await application.operation_start.start(command, container.caller)
            await application.operation_control.cancel(operation.operation_id, container.caller)
        return await _records(config_file)

    records = asyncio.run(run())
    assert {record.command for record in records} == {
        "bootstrap_config",
        "register_agent",
        "set_default_project",
        "start_operation",
        "cancel_operation",
    }
    assert {(record.requester, record.correlation_id) for record in records} == {
        ("tester", "cor_1")
    }
