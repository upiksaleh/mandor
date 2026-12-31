import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from mandor.core.operations.model import TRANSITIONS, OperationState
from mandor.plugins.claude_code import ClaudeCode
from mandor.plugins.codex import Codex
from mandor.sdk.agent_client import AgentClient
from mandor.sdk.errors import ErrorCode, MandorError
from mandor.sdk.plugin import PluginContext
from mandor.storage.schema import backup

CONTEXT = PluginContext(data_path=Path(), config_path=Path(), environment={})


def test_failed_operation_can_be_cancelled_while_retry_waits() -> None:
    assert OperationState.QUEUED in TRANSITIONS[OperationState.FAILED]


@pytest.mark.parametrize(
    ("client", "output"),
    [
        (
            ClaudeCode(CONTEXT),
            '{"is_error":true,"result":"You\'ve hit your session limit · resets 3:45pm"}',
        ),
        (
            Codex(CONTEXT),
            '{"type":"turn.failed","error":{"message":"You\\u2019ve hit your usage limit. '
            'Try again at 2:53 PM."}}',
        ),
    ],
)
def test_agent_clients_mark_quota_errors(client: AgentClient, output: str) -> None:
    with pytest.raises(MandorError) as caught:
        client.read(1, output)
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED
    assert caught.value.retryable
    assert caught.value.details["quota"] is True


def test_backup_uses_private_destination_and_rejects_overwrite(tmp_path: Path) -> None:
    source, destination = tmp_path / "mandor.db", tmp_path / "copy.db"
    with closing(sqlite3.connect(source)) as connection:
        connection.execute("create table values_(value)")
        connection.execute("insert into values_ values (1)")
        connection.commit()
    backup(source, destination)
    assert destination.stat().st_mode & 0o777 == 0o600
    with closing(sqlite3.connect(destination)) as connection:
        assert connection.execute("select * from values_").fetchall() == [(1,)]
    with pytest.raises(MandorError):
        backup(source, destination)
