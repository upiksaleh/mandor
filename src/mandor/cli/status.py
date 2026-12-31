import asyncio
import json
import socket
from collections.abc import Sequence
from typing import Annotated, Any

import typer

from mandor.cli.context import container_of
from mandor.core.operations.model import OperationState
from mandor.core.operations.queries import OperationOverview


def status(
    ctx: typer.Context, json_output: Annotated[bool, typer.Option("--json")] = False
) -> None:
    """Show the state of Mandor without requiring its server or worker."""
    container = container_of(ctx)
    config = container.load_config()

    async def read() -> dict[str, Any]:
        async with container.application() as application:
            groups = {
                name: await application.operations.list(container.caller, state=state)
                for name, state in (
                    ("awaiting_approval", OperationState.AWAITING_APPROVAL),
                    ("running", OperationState.RUNNING),
                    ("queued", OperationState.QUEUED),
                    ("failed", OperationState.FAILED),
                )
            }
            merge = await application.merges.summary()
            return {
                "server": _server_alive(config.settings.server.host, config.settings.server.port),
                "worker": container.worker_alive(),
                "awaiting_approval": _operations(groups["awaiting_approval"]),
                "running": _operations(groups["running"]),
                "queued": _operations(groups["queued"]),
                "retrying": _retrying(groups["failed"]),
                "failures": _failures(groups["failed"]),
                "merge_queue": merge,
            }

    found = asyncio.run(read())
    if json_output:
        typer.echo(json.dumps(found, ensure_ascii=False))
        return
    lines = [
        f"server: {'running' if found['server'] else 'stopped'}",
        f"worker: {'running' if found['worker'] else 'stopped'}",
        f"waiting for operator: {len(found['awaiting_approval'])}",
        f"running: {len(found['running'])}",
        f"queued: {len(found['queued'])}",
        f"next attempts: {len(found['retrying'])}",
        f"failures: {len(found['failures'])}",
        f"merge queue: {len(found['merge_queue'])}",
    ]
    for item in found["retrying"]:
        lines.append(f"  {item['operation_id']}: {item['retry_at']}")
    typer.echo("\n".join(lines))


def _server_alive(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.2):
            return True
    except OSError:
        return False


def _operations(found: Sequence[OperationOverview]) -> list[str]:
    return [item.operation.operation_id for item in found]


def _retrying(found: Sequence[OperationOverview]) -> list[dict[str, str]]:
    return [
        {"operation_id": item.operation.operation_id, "retry_at": item.run.retry_at.isoformat()}
        for item in found
        if item.run and item.run.retry_at
    ]


def _failures(found: Sequence[OperationOverview]) -> list[dict[str, str]]:
    result: list[dict[str, str]] = []
    for item in found:
        if item.operation.failure and not (item.run and item.run.retry_at):
            result.append(
                {
                    "operation_id": item.operation.operation_id,
                    "code": str(item.operation.failure.code),
                }
            )
    return result
