"""What `mandor agent run` does for a step of a workflow, with agents that are scripts."""

import asyncio
import json
import os
import signal
import subprocess
import sys
import time
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from datetime import datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from places import RULES, begin
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.clock import SystemClock
from mandor.core.events.model import WorkItem
from mandor.core.ids import RandomIdGenerator
from mandor.core.turns.model import Turn
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.sdk.agent_client import TokenUsage
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import Claim, OperationLeases

CONFIG = """\
version: 1
projects:
  example:
    repositories:
      app: {provider: github, external_ref: owner/app, role: public, default_branch: main,
        working_directory: clone}
    agents:
      claude: {role: developer}
"""

# Notes what it was asked, then does what the test wrote for it.
AGENT = """\
#!{python}
import json, os, pathlib, sys, time
base = pathlib.Path({base!r})
name = pathlib.Path(sys.argv[0]).name
prompt = sys.stdin.read()
number = len(list(base.glob("asked-*")))
(base / f"asked-{{number}}").write_text(json.dumps([name, sys.argv[1:], os.getcwd(), prompt]))
print("a word for the log", file=sys.stderr)
exec((base / f"{{name}}.py").read_text())
"""
GOOD = {"verdict": "approve", "summary": "Fine.", "findings": []}
SLEEP = "(base / 'started').write_text(str(os.getpid())); time.sleep(60)"


def _git(folder: Path, *arguments: str) -> None:
    options = ("user.name=t", "user.email=t@example.com", "commit.gpgsign=false")
    command = ["git", *(part for option in options for part in ("-c", option)), *arguments]
    subprocess.run(command, cwd=folder, check=True, capture_output=True)


class Site:
    """An installation with an operation that a step works for."""

    def __init__(self, folder: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder = folder
        self.config_file = folder / "mandor.yaml"
        self.tools = folder / "tools"
        self.monkeypatch = monkeypatch
        _git(folder, "init", "--quiet", "--initial-branch=main", "clone")
        _git(folder / "clone", "commit", "--quiet", "--allow-empty", "--message", "first")
        self.tools.mkdir()
        for name in ("claude", "codex", "own"):
            (self.tools / name).write_text(AGENT.format(python=sys.executable, base=str(folder)))
            (self.tools / name).chmod(0o755)
        monkeypatch.setenv("PATH", f"{self.tools}:{os.environ['PATH']}")
        self.run("init")
        self.config_file.write_text(CONFIG)
        self.run("db", "migrate")
        self.run("agent", "register", "claude", "--client", "claude-code")
        self.begin()

    def begin(self, issue: int | None = None) -> None:
        """Begin an operation the way a worker does. Those for the same issue share a worktree."""
        run = ("workflow", "run", "implement", "--project", "example", "--input", "task=x")
        self.monkeypatch.delenv("MANDOR_OPERATION", raising=False)
        self.operation = self.run(*run).strip()
        self._claim = asyncio.run(self._begin(issue))
        self.monkeypatch.setenv("MANDOR_OPERATION", self.operation)

    def end(self) -> None:
        async def finish() -> None:
            async with self._leases() as (_, leases, _):
                await leases.finish(self._claim.lease, None)

        asyncio.run(finish())

    async def _begin(self, issue: int | None) -> Claim:
        async with self._leases() as (unit_of_work, leases, runner):
            if issue:
                async with unit_of_work() as uow:
                    [project] = await uow.projects.list()
                    item = WorkItem(
                        work_item_id=f"wi_{issue}",
                        project_id=project.project_id,
                        provider="github",
                        external_ref=f"owner/app#{issue}",
                        title="Export",
                        url="https://example.com",
                    )
                    await uow.work_items.save(item)
                    await uow.operations.assign(self.operation, item.work_item_id)
                    await uow.commit()
            return await begin(leases, runner)

    @asynccontextmanager
    async def _leases(
        self,
    ) -> AsyncIterator[tuple[Callable[[], SqlUnitOfWork], OperationLeases, LocalRunner]]:
        config = load_config(self.config_file)
        engine = open_engine(config.database_path)
        runner = LocalRunner(config.data_path, os.environ)
        unit_of_work = partial(SqlUnitOfWork, engine)
        leases = OperationLeases(
            *(unit_of_work, SystemClock(), RandomIdGenerator()),
            requester="tester",
            runner=runner,
            rules=RULES,
        )
        yield unit_of_work, leases, runner
        await engine.dispose()

    @property
    def worktree(self) -> Path:
        return self.folder / "var" / "worktrees" / self.operation

    @property
    def log(self) -> str:
        return (self.folder / "var" / "logs" / f"{self.operation}.log").read_text()

    def profile(self, name: str, *lines: str, minutes: int = 1) -> None:
        text = "\n".join(("version: 2", f"timeout_minutes: {minutes}", *lines, ""))
        (self.folder / ".mandor" / "agent-profiles" / f"{name}.yaml").write_text(text)

    def agent(self, name: str, source: str) -> None:
        (self.folder / f"{name}.py").write_text(source)

    def invoke(self, *arguments: str, stdin: str = "") -> Any:
        command = ["--config", str(self.config_file), *arguments]
        return CliRunner().invoke(app, command, input=stdin)

    def run(self, *arguments: str, stdin: str = "") -> str:
        result = self.invoke(*arguments, stdin=stdin)
        assert (result.exit_code, result.stderr) == (0, ""), result.output
        return result.stdout

    def ask(self, profile: str, *options: str, prompt: str = "Do it") -> str:
        return self.run("agent", "run", profile, *options, stdin=prompt)

    def refused(self, code: str, *arguments: str, stdin: str = "Do it") -> str:
        result = self.invoke("agent", "run", *arguments, stdin=stdin)
        assert result.exit_code == 1, result.output
        assert result.stderr.startswith(f"{code}: "), result.stderr
        # Whoever reads the answer must not take anything else for one.
        assert result.stdout == ""
        return result.stderr

    def asked(self) -> list[tuple[str, list[str], str, str]]:
        files = sorted(self.folder.glob("asked-*"))
        return [tuple(json.loads(file.read_text())) for file in files]  # pyright: ignore[reportReturnType]

    def turns(self) -> list[Turn]:
        async def read() -> list[Turn]:
            engine = open_engine(load_config(self.config_file).database_path)
            async with SqlUnitOfWork(engine) as uow:
                found = await uow.turns.of_operation(self.operation)
            await engine.dispose()
            return list(found)

        return asyncio.run(read())


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Site:
    return Site(tmp_path, monkeypatch)


def _claude(**report: Any) -> str:
    """Return a script that answers like Claude Code, in the session it was told."""
    given = {"type": "result", "is_error": False, "result": "", **report}
    return (
        "at = [n for n, a in enumerate(sys.argv) if a in ('--session-id', '--resume')][0]\n"
        f"print(json.dumps({{**{given!r}, 'session_id': sys.argv[at + 1]}}))"
    )


def _forgetful(script: str) -> str:
    """Return a script that only goes on with a session that it has begun, like real agents."""
    return f"""\
resumed = [a for n, a in enumerate(sys.argv) if sys.argv[n - 1] in ('--resume', 'resume')]
if resumed and not (base / resumed[0]).exists():
    print('No conversation found', file=sys.stderr); sys.exit(1)
begun = [a for n, a in enumerate(sys.argv) if sys.argv[n - 1] == '--session-id']
(base / (begun or resumed or ['thread-1'])[0]).touch()
{script}"""


def _codex(*lines: Any) -> str:
    entries = [{"type": "thread.started", "thread_id": "thread-1"}, *lines]
    return "\n".join(f"print({json.dumps(entry)!r})" for entry in entries)


def _message(text: str) -> dict[str, Any]:
    return {"type": "item.completed", "item": {"type": "agent_message", "text": text}}


def _used(read: int, cached: int, written: int) -> dict[str, Any]:
    usage = {"input_tokens": read, "cached_input_tokens": cached, "output_tokens": written}
    return {"type": "turn.completed", "usage": usage}


def test_answer_is_all_a_step_gets_to_see(site: Site) -> None:
    site.profile("writer", "client: codex", "model: big", "instructions: Be brief.")
    site.agent(
        "codex",
        "print('Loading ...')\n"
        + _codex(_message("I will look first."), _message("Done.\nAll of it."), _used(9, 5, 2)),
    )
    assert site.ask("writer", prompt="Write it") == "Done.\nAll of it.\n"
    [(name, arguments, folder, prompt)] = site.asked()
    assert (name, arguments) == ("codex", ["exec", "--json", "--model", "big", "-"])
    assert (folder, prompt) == (str(site.worktree), "Be brief.\n\nWrite it")
    # The operator finds both what the agent complained about and what it answered.
    assert "[mandor] agent writer: codex\na word for the log\n" in site.log
    assert "[mandor] answer of writer:\nDone.\nAll of it.\n" in site.log
    [turn] = site.turns()
    assert (turn.profile, turn.client, turn.session) == ("writer", "codex", "thread-1")
    assert (turn.usage, turn.error, turn.is_new_session) == (
        TokenUsage(read=9, from_cache=5, written=2),
        None,
        True,
    )
    assert turn.finished_at is not None


def test_structured_answer_is_json_that_fits(site: Site) -> None:
    site.profile("reviewer", "client: claude-code", "output: review")
    site.agent("claude", _claude(result="ignored", structured_output=GOOD))
    answer = site.ask("reviewer")
    assert json.loads(answer) == GOOD
    assert answer.count("\n") == 1
    [(_, arguments, _, _)] = site.asked()
    schema = json.loads(arguments[arguments.index("--json-schema") + 1])
    assert schema["properties"]["verdict"]["enum"] == ["approve", "request_changes"]


def test_wrong_answer_is_asked_for_again_in_the_same_session(site: Site) -> None:
    site.profile("reviewer", "client: claude-code", "output: review", "model: big")
    good = _claude(structured_output=GOOD).replace("\n", "\n    ")
    bad = _claude(result="Looks fine to me").replace("\n", "\n    ")
    site.agent("claude", f"if number:\n    {good}\nelse:\n    {bad}")
    assert json.loads(site.ask("reviewer", prompt="Review it")) == GOOD
    (_, first, _, _), (_, second, _, prompt) = site.asked()
    assert first[-2] == "--session-id"
    assert second[-2:] == ["--resume", first[-1]]
    # Nothing else changes, or the whole session would have to be read again.
    assert second[:-2] == first[:-2]
    assert "- it is not JSON\n" in prompt
    assert '"request_changes"' in prompt
    assert "Review it" not in prompt
    assert [turn.is_new_session for turn in site.turns()] == [True, False]


def test_agent_without_a_memory_gets_the_whole_question_again(site: Site) -> None:
    site.profile("reviewer", "client: command", "command: [own]", "output: review")
    site.agent("own", f"print(json.dumps({GOOD!r}) if number else '{{}}')")
    assert json.loads(site.ask("reviewer", prompt="Review it")) == GOOD
    _, (_, _, _, prompt) = site.asked()
    assert prompt.startswith("Review it\n\nYour answer does not have the form")
    assert "- the answer.verdict is missing\n" in prompt


@pytest.mark.parametrize("client", ["claude-code", "codex", "command"])
def test_reviewer_who_never_answers_in_the_form_has_not_approved(site: Site, client: str) -> None:
    lines = ["command: [own]"] if client == "command" else []
    site.profile("reviewer", f"client: {client}", "output: review", *lines)
    site.agent("claude", _claude(result="VERDICT: APPROVED"))
    site.agent("codex", _codex(_message("VERDICT: APPROVED")))
    site.agent("own", "print('VERDICT: APPROVED')")
    error = site.refused("RUNNER_EXECUTION_FAILED", "reviewer")
    assert "agent reviewer did not answer in the form review: it is not JSON" in error
    assert len(site.asked()) == 2
    audit = site.run("audit", "show", site.operation)
    assert "run_agent failed" in audit
    assert f"summary: {client}, turns: 2\n" in audit


def test_tokens_of_earlier_turns_are_not_counted_twice(site: Site) -> None:
    site.profile("reviewer", "client: codex", "output: review")
    # Codex counts from the start of the session.
    good = _codex(_message(json.dumps(GOOD)), _used(23224, 11266, 41)).replace("\n", "\n    ")
    bad = _codex(_message("no"), _used(11269, 0, 20)).replace("\n", "\n    ")
    site.agent("codex", f"if number:\n    {good}\nelse:\n    {bad}")
    site.ask("reviewer")
    first, second = site.turns()
    assert first.usage == TokenUsage(read=11269, from_cache=0, written=20)
    assert second.usage == TokenUsage(read=11955, from_cache=11266, written=21)
    status = site.run("operation", "status", site.operation)
    assert (
        "  agents:\n"
        "    reviewer, new session: 11,269 tokens read (0 from the cache), 20 written\n"
        "    reviewer, continued session: 11,955 tokens read (11,266 from the cache), 21 written\n"
    ) in status


def test_prompt_can_come_from_a_file_with_inputs(site: Site) -> None:
    site.profile("reviewer", "client: command", "command: [own]")
    site.agent("own", "print('ok')")
    prompt = site.folder / ".mandor" / "prompts" / "look.md"
    prompt.write_text(
        "---\nversion: 1\ninput:\n  focus: {type: string, required: true}\n---\n"
        "{{ agent.name }}/{{ agent.role }} in {{ repository.name }} for {{ operation.workflow }}: "
        "{{ input.focus }}"
    )
    assert site.ask("reviewer", "--prompt", "look", "--input", "focus={{ 7 * 7 }}") == "ok\n"
    [(_, _, _, text)] = site.asked()
    assert text == "reviewer/developer in app for implement: {{ 7 * 7 }}"
    error = site.refused("PROMPT_CONTEXT_INCOMPLETE", "reviewer", "--prompt", "look")
    assert "input focus is required" in error
    error = site.refused("PROMPT_TEMPLATE_INVALID", "reviewer", "--prompt", "../look")
    assert "there is no prompts/../look.md" in error


@pytest.mark.parametrize("prompt", ["", " \n"])
def test_empty_prompt_starts_nobody(site: Site, prompt: str) -> None:
    site.profile("writer", "client: command", "command: [own]")
    error = site.refused("PROMPT_CONTEXT_INCOMPLETE", "writer", stdin=prompt)
    assert "the prompt is empty" in error
    assert site.turns() == []


def test_agent_sees_neither_secrets_nor_mandor(site: Site) -> None:
    site.monkeypatch.setenv("MANDOR_GITHUB_TOKEN", "secret")
    site.monkeypatch.setenv("OTHER_TOKEN", "secret")
    site.monkeypatch.setenv("PASSED_ON", "yes")
    site.profile("writer", "client: command", "command: [own]", "env: [PASSED_ON, OWN=given]")
    site.agent("own", "print(json.dumps(dict(os.environ)))")
    seen = json.loads(site.ask("writer"))
    assert "secret" not in seen.values()
    assert not [name for name in seen if name.startswith("MANDOR_")]
    assert (seen["PASSED_ON"], seen["OWN"]) == ("yes", "given")


@pytest.mark.parametrize(
    ("lines", "source", "code", "reason"),
    [
        (["client: command", "command: [absent]"], "", "RUNNER_UNAVAILABLE",
         "agent writer: command absent was not found; install it, or correct the profile"),
        (["client: command", "command: [own]"], "sys.exit(3)", "RUNNER_EXECUTION_FAILED",
         "the agent ended with exit code 3"),
        (["client: claude-code"], _claude(is_error=True, result="Not logged in"),
         "RUNNER_EXECUTION_FAILED", "claude: Not logged in"),
    ],
)  # fmt: skip
def test_failure_of_the_agent_fails_the_step(
    site: Site, lines: list[str], source: str, code: str, reason: str
) -> None:
    site.profile("writer", *lines)
    site.agent("claude", source)
    site.agent("own", source)
    assert reason in site.refused(code, "writer")
    [turn] = site.turns()
    assert (turn.error, turn.finished_at is not None) == (code, True)
    status = site.run("operation", "status", site.operation)
    assert f"    writer, new session: {code}\n" in status


def test_only_a_running_operation_can_ask(site: Site) -> None:
    site.profile("writer", "client: command", "command: [own]")
    site.run("operation", "cancel", site.operation)
    error = site.refused("STATE_TRANSITION_INVALID", "writer")
    assert f"operation {site.operation} is cancelled" in error
    site.monkeypatch.delenv("MANDOR_OPERATION")
    error = site.refused("RUNNER_UNAVAILABLE", "writer")
    assert "only a step of a workflow can ask an agent like this" in error
    assert site.asked() == []


def test_agents_with_a_user_of_their_own_cannot_ask(site: Site) -> None:
    site.config_file.write_text(f"{CONFIG}runner: {{run_as: somebody}}\n")
    error = site.refused("RUNNER_UNAVAILABLE", "writer")
    assert "a workflow cannot ask an agent while `run_as` is set under `runner`" in error
    assert "; use a step of type prompt instead" in error


def test_profile_of_the_other_kind_is_named(site: Site) -> None:
    error = site.refused("RUNNER_UNAVAILABLE", "claude")
    assert "agent-profiles/claude.yaml has version 1, and this needs version 2" in error
    assert "there is no agent-profiles/nobody.yaml" in site.refused("RUNNER_UNAVAILABLE", "nobody")
    site.profile("claude", "client: claude-code")
    run = ("workflow", "run", "implement", "--project", "example", "--input", "task=x")
    site.monkeypatch.delenv("MANDOR_OPERATION")
    result = site.invoke(*run)
    assert "agent-profiles/claude.yaml has version 2, for `mandor agent run` only" in result.stderr


def _wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 30
    while not condition():
        assert time.monotonic() < deadline, "gave up waiting"
        time.sleep(0.05)


def _is_running(pid: int) -> bool:
    state = subprocess.run(["ps", "-o", "stat=", "-p", str(pid)], capture_output=True, text=True)
    return state.stdout.strip()[:1] not in ("", "Z")


@pytest.mark.parametrize("number", [signal.SIGINT, signal.SIGTERM])
def test_agent_ends_with_its_step(site: Site, number: int) -> None:
    site.profile("writer", "client: command", "command: [own]")
    child = "import subprocess; subprocess.Popen(['sleep', '60']); "
    site.agent("own", child + SLEEP)
    mandor = Path(sys.executable).parent / "mandor"
    command = [mandor, "--config", site.config_file, "agent", "run", "writer"]
    (site.folder / "prompt").write_text("Do it")
    with (site.folder / "prompt").open() as prompt:
        process = subprocess.Popen(command, stdin=prompt, stderr=subprocess.PIPE, text=True)
    started = site.folder / "started"
    _wait_for(lambda: started.exists() and bool(started.read_text()))
    group = int(started.read_text())
    process.send_signal(number)
    _, error = process.communicate(timeout=20)
    assert process.returncode == 1
    assert "RUNNER_UNAVAILABLE: agent writer was stopped before it finished" in error
    # Nobody is left of the whole group.
    with pytest.raises(ProcessLookupError):
        os.killpg(group, 0)
    [turn] = site.turns()
    assert (turn.error, turn.finished_at is not None) == ("RUNNER_UNAVAILABLE", True)


def test_time_limit_ends_the_agent(site: Site, monkeypatch: pytest.MonkeyPatch) -> None:
    site.profile("writer", "client: command", "command: [own]")
    site.agent("own", SLEEP)
    monkeypatch.setattr("mandor.core.turns.service._MINUTE", 0.05)
    error = site.refused("RUNNER_EXECUTION_FAILED", "writer")
    assert "agent writer own did not finish within" in error
    assert not _is_running(int((site.folder / "started").read_text()))


REUSE = "session: {reuse_within: 55m}"
ANSWER = _forgetful(_claude(result="Done."))


class LaterClock(SystemClock):
    def __init__(self, minutes: float) -> None:
        self._offset = timedelta(minutes=minutes)

    def now(self) -> datetime:
        return super().now() + self._offset


def _sessions(site: Site) -> list[tuple[str, str, str]]:
    """Return who was asked, and how each of them was told its session."""
    found: list[tuple[str, str, str]] = []
    for name, arguments, _, _ in site.asked():
        options = ("--session-id", "--resume", "resume")
        places = [n for n, argument in enumerate(arguments) if argument in options]
        found.append((name, *(arguments[places[0] :][:2] if places else ("", ""))))  # pyright: ignore[reportArgumentType]
    return found


@pytest.mark.parametrize("later", [False, True])
def test_everybody_goes_on_with_the_session_they_had(site: Site, later: bool) -> None:
    site.profile("developer", "client: claude-code", REUSE)
    site.profile("reviewer", "client: codex", "output: review", REUSE)
    site.agent("claude", ANSWER)
    site.agent("codex", _forgetful(_codex(_message(json.dumps(GOOD)), _used(9, 5, 2))))
    site.begin(issue=1)
    for number in range(2):
        site.ask("developer", prompt=f"Work {number}")
        site.ask("reviewer", prompt=f"Review {number}")
        if later and not number:
            # Such as after a review on GitHub, which starts an operation of its own.
            site.end()
            site.begin(issue=1)
    (_, how, session), first, *rest = _sessions(site)
    assert (how, first) == ("--session-id", ("codex", "", ""))
    assert rest == [("claude", "--resume", session), ("codex", "resume", "thread-1")]
    assert [prompt for _, _, _, prompt in site.asked()] == [
        *("Work 0", "Review 0", "Work 1", "Review 1")
    ]
    status = site.run("operation", "status", site.operation)
    assert "    developer, continued session: " in status
    assert "    reviewer, continued session: " in status
    assert status.count(", new session: ") == (0 if later else 2)


def test_nobody_hears_of_another_task(site: Site) -> None:
    site.profile("developer", "client: claude-code", REUSE)
    site.agent("claude", ANSWER)
    for issue in (1, 2, 1):
        site.begin(issue)
        site.ask("developer")
        site.end()
    first, second, third = _sessions(site)
    assert (first[1], second[1], third[1]) == ("--session-id", "--session-id", "--resume")
    assert first[2] == third[2] != second[2]


def test_without_a_rule_every_turn_is_a_new_session(site: Site) -> None:
    site.profile("developer", "client: claude-code")
    site.agent("claude", ANSWER)
    site.ask("developer")
    site.ask("developer")
    assert [how for _, how, _ in _sessions(site)] == ["--session-id", "--session-id"]


@pytest.mark.parametrize(
    ("minutes", "before", "after", "goes_on"),
    [
        (54, (REUSE,), (REUSE,), True),
        (56, (REUSE,), (REUSE,), False),
        (56, (REUSE,), ("session: {reuse_within: 2h}",), True),
        (9000, (REUSE,), ("session: {reuse_within: 55m, when_expired: resume}",), True),
        (0, (REUSE,), (), False),
        # The agent would notice these, and all that it has read would have to be read again.
        (0, (REUSE,), (REUSE, "model: other"), False),
        (0, (REUSE,), (REUSE, "effort: high"), False),
        (0, (REUSE,), (REUSE, "args: [--verbose]"), False),
        (0, (REUSE,), (REUSE, "output: review"), False),
        (0, (REUSE,), (REUSE, "env: [A=b]"), False),
        (0, (REUSE,), (REUSE, "instructions: Hurry."), False),
    ],
)  # fmt: skip
def test_session_ends_with_its_time_or_a_change_of_the_agent(
    site: Site,
    monkeypatch: pytest.MonkeyPatch,
    minutes: float,
    before: tuple[str, ...],
    after: tuple[str, ...],
    goes_on: bool,
) -> None:
    site.agent("claude", _forgetful(_claude(result=json.dumps(GOOD))))
    site.profile("developer", "client: claude-code", *before)
    site.ask("developer")
    # Another time limit changes nothing for the agent.
    site.profile("developer", "client: claude-code", *after, minutes=2)
    monkeypatch.setattr("mandor.app.SystemClock", lambda: LaterClock(minutes))
    site.ask("developer")
    first, second = _sessions(site)
    assert (second[1], second[2] == first[2]) == (
        "--resume" if goes_on else "--session-id",
        goes_on,
    )


def test_changed_schema_starts_a_new_session(site: Site) -> None:
    schema = site.folder / ".mandor" / "schemas" / "size.json"
    schema.parent.mkdir(exist_ok=True)
    site.agent("claude", _forgetful(_claude(result="{}")))
    site.profile("developer", "client: claude-code", "output: size", REUSE)
    for properties in ({}, {"size": {"type": "string"}}):
        schema.write_text(json.dumps({"type": "object", "properties": properties}))
        site.ask("developer")
    assert [how for _, how, _ in _sessions(site)] == ["--session-id", "--session-id"]


@pytest.mark.parametrize("client", ["claude-code", "codex"])
def test_session_that_is_gone_is_replaced(site: Site, client: str) -> None:
    site.profile("developer", f"client: {client}", REUSE)
    site.agent("claude", ANSWER)
    site.agent("codex", _forgetful(_codex(_message("Done."), _used(9, 5, 2))))
    site.ask("developer")
    session = site.turns()[0].session
    (site.folder / session).unlink()
    assert site.ask("developer", prompt="Go on") == "Done.\n"
    assert [prompt for _, _, _, prompt in site.asked()] == ["Do it", "Go on", "Go on"]
    assert [turn.is_new_session for turn in site.turns()] == [True, False, True]
    status = site.run("operation", "status", site.operation)
    assert "    developer, continued session: the agent no longer has it, so a new " in status
    # The new one is known from now on.
    site.ask("developer")
    assert _sessions(site)[-1][1:] == (
        *("resume" if client == "codex" else "--resume",),
        site.turns()[2].session,
    )


def test_agent_that_forgot_the_question_hears_it_again(site: Site) -> None:
    # Such as with `--no-session-persistence` among its options.
    site.profile("reviewer", "client: claude-code", "output: review")
    good, bad = (
        _claude(result=text).replace("\n", "\n    ") for text in (json.dumps(GOOD), "Fine")
    )
    site.agent(
        "claude",
        f"if '--resume' in sys.argv: sys.exit(1)\nif number:\n    {good}\nelse:\n    {bad}",
    )
    assert json.loads(site.ask("reviewer", prompt="Review it")) == GOOD
    *_, (_, _, _, prompt) = site.asked()
    # Without the question, an answer in the right form would mean nothing.
    assert prompt.startswith("Review it\n\nYour answer does not have the form")


@pytest.mark.parametrize(("client", "resume"), [("claude-code", "--resume"), ("codex", "resume")])
def test_agent_that_was_stopped_halfway_goes_on(
    site: Site, monkeypatch: pytest.MonkeyPatch, client: str, resume: str
) -> None:
    site.profile("developer", f"client: {client}", REUSE)
    wait = "\nimport time; sys.stdout.flush(); number or time.sleep(60)\n"
    site.agent("claude", _forgetful(f"{wait}{_claude(result='Done.')}"))
    site.agent("codex", _forgetful(f"{_codex()}{wait}{_codex(_message('Done.'), _used(9, 5, 2))}"))
    with monkeypatch.context() as patch:
        patch.setattr("mandor.core.turns.service._MINUTE", 1)
        assert "did not finish within" in site.refused("RUNNER_EXECUTION_FAILED", "developer")
    assert site.ask("developer") == "Done.\n"
    first, second = site.turns()
    assert _sessions(site)[1][1:] == (resume, first.session)
    assert (second.session, second.is_new_session) == (first.session, False)


def test_two_steps_at_once_do_not_share_a_session(site: Site) -> None:
    site.profile("developer", "client: claude-code", REUSE)
    site.agent("claude", _forgetful(f"import time; number or time.sleep(3)\n{_claude(result='x')}"))
    mandor = Path(sys.executable).parent / "mandor"
    command = [mandor, "--config", site.config_file, "agent", "run", "developer"]
    (site.folder / "prompt").write_text("Do it")
    with (site.folder / "prompt").open() as prompt:
        process = subprocess.Popen(command, stdin=prompt, stdout=subprocess.DEVNULL)
    _wait_for(lambda: len(site.asked()) == 1)
    site.ask("developer")
    assert process.wait(timeout=20) == 0
    first, second = _sessions(site)
    assert (first[1], second[1]) == ("--session-id", "--session-id")
    assert first[2] != second[2]


@pytest.mark.parametrize(("need", "approved"), [("all", False), ("any", True), ("2", False)])
def test_review_counts_only_approvals_and_names_the_author(
    site: Site, need: str, approved: bool
) -> None:
    for name in ("security", "tests"):
        site.profile(
            name, "client: command", "command: [own]", "output: review", f"instructions: {name}"
        )
    finding = {"file": "a.py", "line": 2, "text": "Check the user", "severity": "high"}
    change = {"summary": "Check access.", "verdict": "request_changes", "findings": [finding]}
    site.agent(
        "own", f"print(json.dumps({change!r} if prompt.startswith('security') else {GOOD!r}))"
    )
    result = json.loads(site.run("review", "--by", "security,tests", "--need", need, stdin="Look"))
    assert result["verdict"] == ("approve" if approved else "request_changes")
    assert result["findings"] == [{**finding, "text": "[security] Check the user"}]
    assert len(site.turns()) == 2


def test_a_failed_reviewer_does_not_count_as_approval(site: Site) -> None:
    site.profile("one", "client: command", "command: [own]", "output: review")
    site.profile("two", "client: command", "command: [absent]", "output: review")
    site.agent("own", f"print(json.dumps({GOOD!r}))")
    result = json.loads(site.run("review", "--by", "one,two", "--need", "all", stdin="Look"))
    assert result["verdict"] == "request_changes"
    assert "reviewer failed: two" in result["summary"]


def test_a_reviewer_cannot_rewrite_even_an_untracked_file(site: Site) -> None:
    site.profile("one", "client: command", "command: [own]", "output: review")
    (site.worktree / "result").write_text("original")
    site.agent(
        "own", f"pathlib.Path('result').write_text('different'); print(json.dumps({GOOD!r}))"
    )
    result = site.invoke("review", "--by", "one", "--need", "all", stdin="Look")
    assert result.exit_code == 1
    assert "reviewer changed the worktree: result" in result.stderr


def test_triage_checks_the_original_workflows_labels_and_reviewers(site: Site) -> None:
    site.end()
    rule = site.folder / ".mandor/workflow-rules/implement.yaml"
    rule.write_text(rule.read_text() + "may_start: [feature]\n")
    site.config_file.write_text(
        CONFIG
        + """
resources:
  desired:
    - {provider: github, kind: label, project: example, name: good-first,
       spec: {color: "112233", description: Ready}}
"""
    )
    site.begin()
    rule.write_text(rule.read_text().replace("feature", "implement"))
    site.config_file.write_text(CONFIG)
    valid = dict(
        workflow="feature",
        labels=["good-first"],
        reviewers=["reviewer"],
        size="small",
        questions=[],
    )
    site.agent("claude", _claude(structured_output=valid))
    assert json.loads(site.ask("mandor")) == valid
    for field, wrong in (
        ("workflow", "implement"),
        ("labels", ["good_first"]),
        ("reviewers", ["developer"]),
    ):
        site.agent("claude", _claude(structured_output={**valid, field: wrong}))
        assert f"answer.{field}" in site.refused("RUNNER_EXECUTION_FAILED", "mandor")
    assert len(site.asked()) == 7
