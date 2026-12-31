"""One turn of Claude Code, which reports in a single JSON object."""

import json
import re

from pydantic import BaseModel, ValidationError

from mandor.sdk import (
    API_VERSION,
    AgentAnswer,
    AgentSettings,
    AgentTurn,
    ErrorCode,
    MandorError,
    Plugin,
    PluginContext,
    TokenUsage,
)


class _Usage(BaseModel):
    input_tokens: int = 0
    cache_creation_input_tokens: int = 0
    cache_read_input_tokens: int = 0
    output_tokens: int = 0


class _Report(BaseModel):
    subtype: str = ""
    result: str | None = None
    """Missing when it was interrupted, or ran into a limit."""
    is_error: bool = False
    session_id: str | None = None
    structured_output: object = None
    """The answer in the form of the schema. Missing when the agent did not get there."""
    usage: _Usage = _Usage()


class ClaudeCode:
    remembers = True

    def __init__(self, context: PluginContext) -> None:
        pass

    def check(self, settings: AgentSettings) -> None:
        if settings.command:
            raise ValueError("command: only for client command; use args for more options")

    def command(self, turn: AgentTurn) -> tuple[str, ...]:
        settings = turn.settings
        command = ["claude", "-p", "--output-format", "json"]
        if turn.schema:
            command += ["--json-schema", turn.schema.read_text(encoding="utf-8")]
        if settings.model:
            command += ["--model", settings.model]
        if settings.effort:
            command += ["--effort", settings.effort]
        command += settings.args
        return (*command, "--session-id" if turn.is_new else "--resume", turn.session)

    def session_in(self, line: str) -> str | None:
        try:
            return _Report.model_validate_json(line).session_id
        except ValidationError:
            return None

    def read(self, exit_code: int, output: str) -> AgentAnswer:
        try:
            report = _Report.model_validate_json(output)
        except ValidationError:
            raise _failed(f"claude ended with exit code {exit_code} and no report") from None
        # A failed run still calls itself a success in the field `subtype`.
        if report.is_error or exit_code != 0:
            reason = report.result or report.subtype or f"exit code {exit_code}"
            raise _failed(f"claude: {reason}")
        text = report.result or ""
        if report.structured_output is not None:
            text = json.dumps(report.structured_output, ensure_ascii=False)
        usage = report.usage
        return AgentAnswer(
            text=text,
            usage=TokenUsage(
                read=usage.input_tokens
                + usage.cache_creation_input_tokens
                + usage.cache_read_input_tokens,
                from_cache=usage.cache_read_input_tokens,
                written=usage.output_tokens,
            ),
        )


def _failed(message: str) -> MandorError:
    match = re.search(r"(?:session limit|usage limit).*?resets?\s+([^\n]+)", message, re.I)
    if match or re.search(r"session limit|usage limit|rate limit|quota", message, re.I):
        return MandorError(
            ErrorCode.RUNNER_EXECUTION_FAILED,
            message,
            details={"quota": True, "reset": match.group(1).strip() if match else ""},
            retryable=True,
        )
    return MandorError(ErrorCode.RUNNER_EXECUTION_FAILED, message)


plugin = Plugin(api_version=API_VERSION, agent_clients={"claude-code": ClaudeCode})
