"""Asking a source for events, from its answer to what mandor stores of it."""

import asyncio
import contextlib
import io
import json
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import pytest
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.events.model import Event, RepositoryReading
from mandor.core.events.polling import EventPolling
from mandor.log import open_log
from mandor.sdk import (
    CheckResult,
    CheckStatus,
    ErrorCode,
    EventType,
    IncomingEvent,
    MandorError,
    Polled,
    WorkItemContent,
)
from mandor.server.poller import Poller
from mandor.storage.database import open_engine
from mandor.storage.events import SqlReadingRepository
from mandor.storage.unit_of_work import SqlUnitOfWork

LABELED = IncomingEvent(
    event_type="github.issues.labeled",
    delivery_id="event:1",
    repository_ref="owner/app",
    external_ref="owner/app#12",
    actor_ref="github:octocat",
    actor_is_trusted=True,
    author_ref="github:octocat",
    author_is_trusted=True,
    occurred_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    payload=WorkItemContent(title="Export fails", body="", url="https://example.com/12"),
    before=(),
    after=("ready-dev",),
)
MORE = """\
      docs: {provider: github, external_ref: owner/docs, role: public, default_branch: main,
        working_directory: docs}
      tasks: {provider: linear, external_ref: owner/tasks, role: public, default_branch: main,
        working_directory: tasks}
    agents:
"""


class FakeSource:
    """Answers with what a test put there. The cursor counts the answers."""

    event_types = (EventType(name=LABELED.event_type, adds_label=True),)

    def __init__(self, *, polls: bool = True) -> None:
        self.polls = polls
        self.asked: list[tuple[str, str | None]] = []
        self.answers: dict[str, list[tuple[IncomingEvent, ...] | MandorError]] = {}
        self.was_asked_often = asyncio.Event()

    def check(self) -> CheckResult:
        return CheckResult("fake", CheckStatus.OK, "always")

    async def receive(self, headers: Mapping[str, str], body: bytes) -> None:
        raise AssertionError("nobody sends anything here")

    async def poll(self, repository_ref: str, cursor: str | None) -> Polled:
        self.asked.append((repository_ref, cursor))
        if len(self.asked) == 7:
            self.was_asked_often.set()
        waiting = self.answers.get(repository_ref)
        answer = waiting.pop(0) if waiting else ()
        if isinstance(answer, MandorError):
            raise answer
        return Polled(events=answer, cursor=str(int(cursor or 0) + 1))


def _run(config_file: Path, *arguments: str) -> str:
    result = CliRunner().invoke(app, ["--config", str(config_file), *arguments])
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _with_polling[T](config_file: Path, use: Callable[[EventPolling], Awaitable[T]]) -> T:
    async def run() -> T:
        container = Container(config_file)
        async with container._database() as (config, found, unit_of_work):
            actions = container._actions(unit_of_work, found)
            events = container._events(config, unit_of_work, actions)
            return await use(EventPolling(unit_of_work, events, container.clock, container.ids))

    return asyncio.run(run())


def _poll(config_file: Path, source: FakeSource, repository: str = "owner/app") -> Sequence[Event]:
    return _with_polling(config_file, lambda polling: polling.poll("github", source, repository))


def _used(config_file: Path, source: FakeSource, name: str = "github") -> Sequence[str]:
    return _with_polling(config_file, lambda polling: polling.repositories(name, source))


def _reading(config_file: Path, repository: str = "owner/app") -> RepositoryReading | None:
    async def run() -> RepositoryReading | None:
        engine = open_engine(load_config(config_file).database_path)
        async with SqlUnitOfWork(engine) as uow:
            found = await uow.readings.find("github", repository)
        await engine.dispose()
        return found

    return asyncio.run(run())


@pytest.fixture
def ready(config_file: Path) -> Path:
    _run(config_file, "db", "migrate")
    return config_file


def test_each_answer_starts_where_the_last_one_ended(ready: Path) -> None:
    source = FakeSource()
    second = replace(LABELED, delivery_id="event:2")
    # The source may report something again.
    source.answers["owner/app"] = [(LABELED,), (LABELED, second), ()]
    assert [event.delivery_id for event in _poll(ready, source)] == ["event:1"]
    assert [event.delivery_id for event in _poll(ready, source)] == ["event:2"]
    assert _poll(ready, source) == []
    assert [cursor for _, cursor in source.asked] == [None, "1", "2"]
    assert _run(ready, "event", "list").count("evt_") == 2


def test_events_and_cursor_are_stored_together_or_not_at_all(
    ready: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def die(repository: SqlReadingRepository, reading: RepositoryReading) -> None:
        raise RuntimeError("killed")

    source = FakeSource()
    source.answers["owner/app"] = [(LABELED,), (LABELED,)]
    with monkeypatch.context() as patch:
        patch.setattr(SqlReadingRepository, "save", die)
        with pytest.raises(RuntimeError, match="killed"):
            _poll(ready, source)
    assert _run(ready, "event", "list") == "no events\n"
    # Asked again from the same place, and nothing is there twice.
    assert len(_poll(ready, source)) == 1
    assert [cursor for _, cursor in source.asked] == [None, None]


def test_failed_question_is_asked_again_from_the_same_place(ready: Path) -> None:
    source = FakeSource()
    broken = MandorError(ErrorCode.RESOURCE_PROVIDER_UNAVAILABLE, "cannot reach it", retryable=True)
    source.answers["owner/app"] = [(), broken, (LABELED,)]
    _poll(ready, source)
    before = _reading(ready)
    assert before is not None
    with pytest.raises(MandorError, match="cannot reach it"):
        _poll(ready, source)
    assert _reading(ready) == replace(before, error="cannot reach it")
    assert len(_poll(ready, source)) == 1
    after = _reading(ready)
    assert after is not None
    assert (after.cursor, after.error) == ("2", None)
    assert [cursor for _, cursor in source.asked] == [None, "1", "1"]


def test_only_repositories_in_use_are_asked_about(ready: Path) -> None:
    text = ready.read_text().replace("    agents:\n", MORE)
    text += "  copy:\n    repositories:\n      app: {provider: github, external_ref: Owner/App,\n"
    text += "        role: public, default_branch: main, working_directory: copy}\n"
    ready.write_text(text)
    assert _used(ready, FakeSource()) == ["Owner/App", "owner/docs"]
    assert _used(ready, FakeSource(), "linear") == ["owner/tasks"]
    assert _used(ready, FakeSource(polls=False)) == []


@pytest.mark.parametrize("pause", ["the repository was not in use", "webhooks came instead"])
def test_what_happened_while_mandor_did_not_ask_starts_nothing(ready: Path, pause: str) -> None:
    source, text = FakeSource(), ready.read_text()
    assert _used(ready, source) == ["owner/app"]
    _poll(ready, source)
    assert _used(ready, source) == ["owner/app"]
    assert _reading(ready) is not None
    if pause == "webhooks came instead":
        _used(ready, FakeSource(polls=False))
    else:
        ready.write_text("version: 1\n")
        _used(ready, source)
    ready.write_text(text)
    assert _reading(ready) is None
    _poll(ready, source)
    assert [cursor for _, cursor in source.asked] == [None, None]


def _entries(log: io.StringIO) -> list[dict[str, Any]]:
    return [json.loads(line) for line in log.getvalue().splitlines()]


def test_repository_that_cannot_be_read_does_not_stop_the_others(
    ready: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    ready.write_text(ready.read_text().replace("    agents:\n", MORE))
    monkeypatch.setattr("mandor.server.poller._PAUSE_SECONDS", 0)
    source, log = FakeSource(), io.StringIO()
    refused = MandorError(ErrorCode.ACTOR_NOT_AVAILABLE, "the App is not installed")
    source.answers["owner/app"] = [refused, refused, (LABELED,)]

    async def ask(polling: EventPolling) -> None:
        with contextlib.redirect_stderr(log):
            poller = Poller(polling, {"github": source}, open_log())
        running = asyncio.create_task(poller.run())
        await source.was_asked_often.wait()
        running.cancel()
        with pytest.raises(asyncio.CancelledError):
            await running

    _with_polling(ready, ask)
    assert [repository for repository, _ in source.asked[:4]] == [
        *("owner/app", "owner/docs"),
        *("owner/app", "owner/docs"),
    ]
    # A problem that lasts is reported once, and so is its end.
    entries = _entries(log)
    assert [entry["event"] for entry in entries] == [
        "poll_failed",
        "poll_works_again",
        "event_received",
    ]
    assert (entries[0]["repository"], entries[0]["error"]) == ("owner/app", "ACTOR_NOT_AVAILABLE")
    assert "Export fails" not in log.getvalue()


def test_poller_ends_when_everything_is_sent(ready: Path) -> None:
    async def ask(polling: EventPolling) -> None:
        async with asyncio.timeout(5):
            await Poller(polling, {"github": FakeSource(polls=False)}, open_log()).run()

    _with_polling(ready, ask)
