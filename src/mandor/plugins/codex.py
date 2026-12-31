"""One turn of Codex, which reports one JSON object per line for everything it does."""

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


class _Item(BaseModel):
    type: str
    text: str = ""


class _Usage(BaseModel):
    input_tokens: int = 0
    """Includes the cached ones."""
    cached_input_tokens: int = 0
    output_tokens: int = 0


class _Problem(BaseModel):
    message: str = ""


class _Entry(BaseModel):
    type: str
    thread_id: str | None = None
    item: _Item | None = None
    usage: _Usage | None = None
    error: _Problem | None = None
    message: str = ""


class Codex:
    remembers = True

    def __init__(self, context: PluginContext) -> None:
        pass

    def check(self, settings: AgentSettings) -> None:
        if settings.command:
            raise ValueError("command: only for client command; use args for more options")

    def command(self, turn: AgentTurn) -> tuple[str, ...]:
        settings = turn.settings
        command = ["codex", "exec", "--json"]
        if turn.schema:
            command += ["--output-schema", str(turn.schema)]
        if settings.model:
            command += ["--model", settings.model]
        if settings.effort:
            command += ["--effort", settings.effort]
        # Before `resume`, so that they count for a session that goes on as well.
        command += settings.args
        return (*command, "-") if turn.is_new else (*command, "resume", turn.session, "-")

    def session_in(self, line: str) -> str | None:
        entry = _read(line)
        return entry.thread_id if entry else None

    def read(self, exit_code: int, output: str) -> AgentAnswer:
        text, usage, problem = None, None, ""
        for entry in filter(None, map(_read, output.splitlines())):
            if entry.type == "item.completed" and entry.item and entry.item.type == "agent_message":
                # Several can come, and only the last one is the answer.
                text = entry.item.text
            elif entry.type == "turn.completed":
                # A broken connection is an error as well, and often Codex gets over it.
                usage, problem = entry.usage, ""
            elif entry.type in ("turn.failed", "error"):
                problem = entry.error.message if entry.error else entry.message
        if problem or exit_code != 0 or text is None:
            message = problem or f"ended with exit code {exit_code} and no answer"
            if re.search(r"usage limit|rate limit|quota", message, re.I):
                reset = re.search(r"try again at\s+([^.]*)", message, re.I)
                raise MandorError(
                    ErrorCode.RUNNER_EXECUTION_FAILED,
                    f"codex: {message}",
                    details={
                        "quota": True,
                        "reset": reset.group(1).strip() if reset else "",
                    },
                    retryable=True,
                )
            raise MandorError(
                ErrorCode.RUNNER_EXECUTION_FAILED,
                f"codex: {message}",
            )
        return AgentAnswer(
            text=text,
            usage=usage
            and TokenUsage(
                read=usage.input_tokens,
                from_cache=usage.cached_input_tokens,
                written=usage.output_tokens,
            ),
            counts_session=True,
        )


def _read(line: str) -> _Entry | None:
    try:
        return _Entry.model_validate_json(line)
    except ValidationError:
        return None


plugin = Plugin(api_version=API_VERSION, agent_clients={"codex": Codex})
