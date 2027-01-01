"""Agents rely on the tools as they are. A changed fixture has to be a decision, never an accident.

To write it anew after a decision, run `uv run python tests/contract/test_mcp_tools.py`.
"""

import asyncio
import json
from pathlib import Path
from typing import Any, cast

from fastapi import FastAPI
from fastmcp import Client, FastMCP

from mandor.config.manifest import MANIFEST_SCHEMA
from mandor.server.mcp import add_remote_tools, add_tools

FIXTURE = Path(__file__).parents[1] / "fixtures" / "mcp-tools.json"


def _without_texts(schema: Any) -> Any:
    """Texts for people may change at any time."""
    if isinstance(schema, dict):
        fields = cast(dict[str, Any], schema)
        return {
            name: _without_texts(value)
            for name, value in fields.items()
            if name not in ("title", "description") or not isinstance(value, str)
        }
    if isinstance(schema, list):
        return [_without_texts(value) for value in cast(list[Any], schema)]
    return schema


async def _tools() -> dict[str, Any]:
    async with Client(add_tools(FastAPI(), cast(Any, None), MANIFEST_SCHEMA)) as client:
        return {
            tool.name: {
                "input": _without_texts(tool.input_schema),
                "output": _without_texts(tool.output_schema),
                "annotations": tool.annotations
                and tool.annotations.model_dump(by_alias=True, exclude_none=True),
            }
            for tool in await client.list_tools()
        }


async def test_tools_are_the_ones_agents_know() -> None:
    assert await _tools() == json.loads(FIXTURE.read_text())


async def test_remote_tools_share_only_two_local_queries() -> None:
    mcp = FastMCP("mandor")
    add_remote_tools(mcp, cast(Any, None))
    async with Client(mcp) as client:
        remote = {tool.name: tool for tool in await client.list_tools()}
    start = remote.pop("mandor_operation_start")
    assert set(remote) == {"mandor_project_context", "mandor_operation_status"}
    local = await _tools()
    for name, tool in remote.items():
        assert _without_texts(tool.input_schema) == local[name]["input"]
        assert _without_texts(tool.output_schema) == local[name]["output"]
    assert start.annotations and start.annotations.idempotent_hint
    assert start.annotations.read_only_hint is False
    schema = start.input_schema
    assert schema["additionalProperties"] is False
    assert set(schema["required"]) == {"workflow", "inputs", "idempotency_key"}
    assert set(schema["properties"]) == {*schema["required"], "project", "repository"}
    assert schema["properties"]["inputs"]["additionalProperties"] == {"type": "string"}
    assert start.output_schema and set(start.output_schema["required"]) == {
        "operation_id",
        "state",
        "approval_id",
    }


async def test_every_tool_explains_itself() -> None:
    async with Client(add_tools(FastAPI(), cast(Any, None), MANIFEST_SCHEMA)) as client:
        assert client.instructions and "mandor_bootstrap" in client.instructions
        for tool in await client.list_tools():
            assert tool.description, tool.name


if __name__ == "__main__":
    FIXTURE.write_text(json.dumps(asyncio.run(_tools()), indent=2) + "\n")
