"""What agents are started with, and what mandor makes of their output.

The outputs were recorded from Claude Code 2.1.358 and Codex 0.180.0.
"""

import json
from pathlib import Path
from typing import Any

import pytest

from mandor.plugins.builtin import CommandClient
from mandor.plugins.claude_code import ClaudeCode
from mandor.plugins.codex import Codex
from mandor.sdk import (
    AgentClient,
    AgentSettings,
    AgentTurn,
    ErrorCode,
    MandorError,
    PluginContext,
    TokenUsage,
)

RECORDED = Path(__file__).parents[1] / "fixtures" / "agents"
CONTEXT = PluginContext(data_path=Path(), config_path=Path(), environment={})
CLAUDE, CODEX, COMMAND = ClaudeCode(CONTEXT), Codex(CONTEXT), CommandClient(CONTEXT)
SESSION = "550e8400-e29b-41d4-a716-446655440000"
THREAD = "0199a213-81c0-7800-8aa1-bbab2a035a53"
FULL = AgentSettings(model="big", effort="high", args=("--permission-mode", "auto"))


@pytest.fixture
def schema(tmp_path: Path) -> Path:
    path = tmp_path / "review.json"
    path.write_text('{"type": "object"}')
    return path


def _turn(schema: Path | None = None, *, is_new: bool = True, **settings: Any) -> AgentTurn:
    given = AgentSettings(**settings) if settings else FULL
    return AgentTurn(settings=given, schema=schema, session=SESSION, is_new=is_new)


def test_claude_is_told_which_session_to_use(schema: Path) -> None:
    start = ("claude", "-p", "--output-format", "json")
    options = ("--model", "big", "--effort", "high", "--permission-mode", "auto")
    assert CLAUDE.command(_turn()) == (*start, *options, "--session-id", SESSION)
    assert CLAUDE.command(_turn(schema, is_new=False)) == (
        *start,
        *("--json-schema", '{"type": "object"}'),
        *options,
        *("--resume", SESSION),
    )


def test_codex_gets_its_options_before_the_session(schema: Path) -> None:
    options = ("--model", "big", "--effort", "high", "--permission-mode", "auto")
    assert CODEX.command(_turn()) == ("codex", "exec", "--json", *options, "-")
    assert CODEX.command(_turn(schema, is_new=False)) == (
        *("codex", "exec", "--json", "--output-schema", str(schema)),
        *options,
        *("resume", SESSION, "-"),
    )


def test_nothing_is_added_that_the_profile_does_not_ask_for() -> None:
    empty = AgentTurn(settings=AgentSettings(), schema=None, session=SESSION, is_new=True)
    assert CLAUDE.command(empty)[4:] == ("--session-id", SESSION)
    assert CODEX.command(empty) == ("codex", "exec", "--json", "-")
    assert COMMAND.command(_turn(command=("python3", "agent.py"))) == ("python3", "agent.py")


def test_answer_of_claude_is_what_fits_the_schema() -> None:
    answer = CLAUDE.read(0, (RECORDED / "claude-answer.json").read_text())
    assert json.loads(answer.text) == {"verdict": "approve", "summary": "ok"}
    # Claude counts what it reads from the cache on its own, and every turn for itself.
    assert answer.usage == TokenUsage(read=28209, from_cache=0, written=241)
    assert not answer.counts_session


def test_answer_of_claude_can_be_any_text() -> None:
    report = {"type": "result", "result": "Hello", "session_id": SESSION, "is_error": False}
    assert CLAUDE.read(0, json.dumps(report)).text == "Hello"


def test_last_message_of_codex_is_the_answer() -> None:
    output = (RECORDED / "codex-answer.jsonl").read_text()
    assert output.count("agent_message") == 2
    answer = CODEX.read(0, output)
    assert answer.text == "Done."
    assert answer.usage == TokenUsage(read=23083, from_cache=19670, written=104)
    assert answer.counts_session


@pytest.mark.parametrize(
    ("client", "file", "session"),
    [
        (CLAUDE, "claude-answer.json", SESSION),
        (CLAUDE, "claude-error.json", SESSION),
        (CODEX, "codex-answer.jsonl", THREAD),
        (CODEX, "codex-error.jsonl", THREAD),
    ],
)
def test_agent_tells_its_session_even_when_it_fails(
    client: AgentClient, file: str, session: str
) -> None:
    lines = (RECORDED / file).read_text().splitlines()
    assert {found for line in lines if (found := client.session_in(line))} == {session}
    assert client.session_in("a warning") is None
    assert client.remembers


def test_codex_that_got_its_connection_back_has_answered() -> None:
    start, *rest = (RECORDED / "codex-answer.jsonl").read_text().splitlines()
    broken = '{"type":"error","message":"Reconnecting... waiting for network"}'
    assert CODEX.read(0, "\n".join([start, broken, broken, *rest])).text == "Done."
    # But not when it ended before that.
    with pytest.raises(MandorError, match="Reconnecting"):
        CODEX.read(0, "\n".join([start, broken]))


@pytest.mark.parametrize(
    ("client", "code", "output", "reason"),
    [
        # Claude Code calls this a success in the field `subtype`.
        (CLAUDE, 1, "claude-error.json", "claude: There's an issue with the selected model"),
        (CLAUDE, 0, "claude-error.json", "claude: There's an issue with the selected model"),
        (CLAUDE, 143, "", "claude ended with exit code 143 and no report"),
        (CLAUDE, 0, "Not logged in", "claude ended with exit code 0 and no report"),
        (CODEX, 1, "codex-error.jsonl", "ve hit your usage limit. Try again at 2:53 PM."),
        (CODEX, 1, "", "codex: ended with exit code 1 and no answer"),
        (CODEX, 0, "not JSON\n[]\n{}", "codex: ended with exit code 0 and no answer"),
        (COMMAND, 3, "half an answer", "the agent ended with exit code 3"),
    ],
)
def test_agent_that_did_not_answer_says_why(
    client: AgentClient, code: int, output: str, reason: str
) -> None:
    file = RECORDED / output
    with pytest.raises(MandorError) as caught:
        client.read(code, file.read_text() if output and file.is_file() else output)
    assert caught.value.code is ErrorCode.RUNNER_EXECUTION_FAILED
    assert reason in caught.value.message


def test_claude_that_was_interrupted_has_not_answered() -> None:
    # It ends with exit code 0 then.
    report = {"subtype": "error_during_execution", "is_error": True, "result": None}
    line = json.dumps({"type": "result", **report, "session_id": SESSION})
    assert CLAUDE.session_in(line) == SESSION
    with pytest.raises(MandorError, match="claude: error_during_execution"):
        CLAUDE.read(0, line)


def test_any_command_answers_with_its_output() -> None:
    answer = COMMAND.read(0, "\n {} \n")
    assert (answer.text, answer.usage) == ("{}", None)
    assert COMMAND.session_in('{"session_id": "x"}') is None
    assert not COMMAND.remembers


@pytest.mark.parametrize(
    ("client", "settings", "reason"),
    [
        (CLAUDE, {"command": ("claude",)}, "command: only for client command"),
        (CODEX, {"command": ("codex",)}, "command: only for client command"),
        (COMMAND, {}, "command: Field required"),
        (COMMAND, {"command": ("x",), "model": "big"}, "model: not used by client command"),
        (COMMAND, {"command": ("x",), "effort": "high"}, "effort: not used by client command"),
        (COMMAND, {"command": ("x",), "args": ("-v",)}, "args: not used by client command"),
    ],
)
def test_setting_without_a_use_is_refused(
    client: AgentClient, settings: dict[str, Any], reason: str
) -> None:
    with pytest.raises(ValueError, match=reason):
        client.check(AgentSettings(**settings))
