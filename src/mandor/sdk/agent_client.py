"""How mandor talks to one kind of agent: what to run for a turn, and how to read the answer."""

from dataclasses import dataclass
from pathlib import Path
from typing import Protocol


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentSettings:
    """What a profile says about its agent. All of it stays the same during a session."""

    model: str | None = None
    effort: str | None = None
    args: tuple[str, ...] = ()
    """More options for the program of the agent."""
    command: tuple[str, ...] = ()
    """The whole command, for a client that has none of its own."""


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentTurn:
    """One question to an agent. The prompt reaches it on standard input."""

    settings: AgentSettings
    schema: Path | None
    """A file with the JSON Schema of the answer. Without one, the answer is any text."""
    session: str
    """The session to go on with, or a new UUID to give to the session that starts."""
    is_new: bool


@dataclass(frozen=True, slots=True, kw_only=True)
class TokenUsage:
    read: int
    """Everything the agent read, from the cache or not."""
    from_cache: int
    written: int


@dataclass(frozen=True, slots=True, kw_only=True)
class AgentAnswer:
    text: str
    usage: TokenUsage | None = None
    counts_session: bool = False
    """True when `usage` counts all turns of the session so far, not only this one."""


class AgentClient(Protocol):
    """Starts one kind of agent, such as Claude Code."""

    @property
    def remembers(self) -> bool:
        """Whether a later turn can go on with a session. If not, no profile can ask for it."""
        ...

    def check(self, settings: AgentSettings) -> None:
        """Raise `ValueError` for settings that this agent has no use for."""
        ...

    def command(self, turn: AgentTurn) -> tuple[str, ...]:
        """Return what to run. What it writes to standard error is only for the log."""
        ...

    def session_in(self, line: str) -> str | None:
        """Return what the agent calls its session, if this line of its output tells.

        mandor asks while the agent still works, because an agent that is stopped halfway can go
        on later as well.
        """
        ...

    def read(self, exit_code: int, output: str) -> AgentAnswer:
        """Find the answer in what the agent wrote to standard output.

        Raises `RUNNER_EXECUTION_FAILED` with what the agent says about a failure. An agent that
        cannot find its session ends with exit code 1 and writes nothing at all, which mandor
        recognizes by itself.
        """
        ...
