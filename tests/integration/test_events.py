"""Events from elsewhere, from their arrival to what the operator sees of them."""

import asyncio
from collections.abc import Awaitable, Callable, Sequence
from dataclasses import replace
from datetime import UTC, datetime
from pathlib import Path

import pytest
from typer.testing import CliRunner

from mandor.app import Application, Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.events.model import Event, WorkItem
from mandor.sdk.event_source import IncomingEvent, WorkItemContent
from mandor.storage.database import open_engine
from mandor.storage.events import SqlEventRepository
from mandor.storage.unit_of_work import SqlUnitOfWork

LABELED = IncomingEvent(
    event_type="github.issues.labeled",
    delivery_id="delivery-1",
    repository_ref="owner/app",
    external_ref="owner/app#12",
    actor_ref="github:octocat",
    actor_is_trusted=True,
    author_ref="github:octocat",
    author_is_trusted=True,
    occurred_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    payload=WorkItemContent(
        title="Export fails", body="private words", url="https://example.com/12"
    ),
    before=("bug",),
    after=("bug", "ready-dev"),
)
SECOND_PROJECT = """\
  second:
    repositories:
      copy:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: repos/copy
"""


def _run(config_file: Path, *arguments: str) -> str:
    result = CliRunner().invoke(app, ["--config", str(config_file), *arguments])
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _with_services[T](config_file: Path, use: Callable[[Application], Awaitable[T]]) -> T:
    async def run() -> T:
        async with Container(config_file).application() as application:
            return await use(application)

    return asyncio.run(run())


def _receive(config_file: Path, *incoming: IncomingEvent) -> list[Event | None]:
    async def receive(application: Application) -> list[Event | None]:
        return [await application.events.receive("github", event, "cor_1") for event in incoming]

    return _with_services(config_file, receive)


def _with_database[T](config_file: Path, read: Callable[[SqlUnitOfWork], Awaitable[T]]) -> T:
    async def run() -> T:
        engine = open_engine(load_config(config_file).database_path)
        async with SqlUnitOfWork(engine) as uow:
            result = await read(uow)
        await engine.dispose()
        return result

    return asyncio.run(run())


def _events(config_file: Path) -> Sequence[Event]:
    return _with_database(config_file, lambda uow: uow.events.latest(100))


def _work_item(config_file: Path, event: Event) -> WorkItem | None:
    return _with_database(config_file, lambda uow: uow.work_items.find(event.work_item_id or ""))


@pytest.fixture
def ready(config_file: Path) -> Path:
    _run(config_file, "db", "migrate")
    return config_file


@pytest.mark.parametrize("repository", ["owner/app", "Owner/App"])
def test_event_belongs_to_the_project_that_uses_the_repository(
    ready: Path, repository: str
) -> None:
    [event] = _receive(ready, replace(LABELED, repository_ref=repository))
    assert event is not None
    assert (event.repository, event.outcomes, event.added) == ("app", None, ("ready-dev",))
    assert _events(ready) == [event]
    item = _work_item(ready, event)
    assert item is not None
    assert (item.project_id, item.title, item.url) == (
        event.project_id,
        "Export fails",
        "https://example.com/12",
    )
    assert _run(ready, "event", "list").splitlines() == [
        f"{event.event_id}  {event.received_at.isoformat(timespec='seconds')}  "
        "owner/app#12  ready-dev  example",
        "  waiting",
    ]


def _inactive_project(text: str) -> str:
    return "version: 1\n"


def _inactive_repository(text: str) -> str:
    head, rest = text.split("    repositories:\n")
    return head + "    agents:\n" + rest.split("    agents:\n")[1]


@pytest.mark.parametrize("change", [_inactive_project, _inactive_repository, None])
def test_event_nobody_uses_the_repository_of_is_only_stored(
    ready: Path, change: Callable[[str], str] | None
) -> None:
    _run(ready, "project", "list")
    incoming = LABELED
    if change:
        ready.write_text(change(ready.read_text()))
    else:
        incoming = replace(LABELED, repository_ref="owner/other")
    [event] = _receive(ready, incoming)
    assert event is not None
    assert (event.project_id, event.repository, event.work_item_id) == (None, None, None)
    assert event.outcomes == ()
    lines = _run(ready, "event", "list").splitlines()
    assert lines[0].endswith("  no project")
    assert lines[1:] == ["  no workflow"]


def test_repository_of_two_projects_is_ambiguous(ready: Path) -> None:
    ready.write_text(ready.read_text() + SECOND_PROJECT)
    [event] = _receive(ready, LABELED)
    assert event is not None
    assert event.project_id is None
    assert _run(ready, "event", "list").splitlines()[1] == (
        "  PROJECT_CONTEXT_REQUIRED: several projects use owner/app: example, second"
    )


def test_two_names_for_one_repository_leave_the_choice_open(ready: Path) -> None:
    repository = ready.read_text().split("    repositories:\n")[1].split("    agents:\n")[0]
    again = repository.replace("      app:\n", "      copy:\n")
    ready.write_text(ready.read_text().replace(repository, repository + again))
    [event] = _receive(ready, LABELED)
    assert event is not None
    assert event.project_id is not None
    assert (event.repository, event.outcomes) == (None, None)


def test_label_of_an_outsider_does_not_count(ready: Path) -> None:
    [event] = _receive(ready, replace(LABELED, actor_is_trusted=False))
    assert event is not None
    assert event.work_item_id is None
    result = _run(ready, "event", "list").splitlines()[1]
    assert result.startswith("  PROJECT_ACCESS_DENIED: github:octocat has no say in owner/app")


def test_outsider_cannot_auto_start_a_workflow(ready: Path) -> None:
    incoming = replace(LABELED, event_type="github.issues.opened", author_is_trusted=False)
    [event] = _receive(ready, incoming)
    assert event and event.outcomes and event.outcomes[0].error == "PROJECT_ACCESS_DENIED"
    assert _with_services(ready, lambda app: app.events.dispatch()) is None
    assert _run(ready, "operation", "list") == "no operations\n"


def test_delivery_that_came_before_changes_nothing(ready: Path) -> None:
    changed = replace(LABELED, payload=replace(LABELED.payload, title="Something else"))
    first, second = _receive(ready, LABELED, changed)
    assert second is None
    assert _events(ready) == [first]
    assert first is not None
    item = _work_item(ready, first)
    assert item is not None
    assert item.title == "Export fails"


def test_same_delivery_at_the_same_time_is_stored_once(ready: Path) -> None:
    async def receive(application: Application) -> list[Event | None]:
        return await asyncio.gather(
            *(application.events.receive("github", LABELED, f"cor_{n}") for n in range(5))
        )

    stored = [event for event in _with_services(ready, receive) if event]
    assert _events(ready) == stored
    assert len(stored) == 1


def test_later_event_updates_the_work_item(ready: Path) -> None:
    later = replace(
        LABELED, delivery_id="delivery-2", payload=replace(LABELED.payload, title="New title")
    )
    first, second = _receive(ready, LABELED, later)
    assert first is not None
    assert second is not None
    assert first.work_item_id == second.work_item_id
    item = _work_item(ready, first)
    assert item is not None
    assert item.title == "New title"
    # The event keeps what was true when it happened.
    assert [event.payload.title for event in _events(ready)] == ["New title", "Export fails"]


def test_failure_halfway_leaves_nothing(ready: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail(repository: SqlEventRepository, event: Event) -> None:
        raise RuntimeError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(SqlEventRepository, "add", fail)
        with pytest.raises(RuntimeError, match="disk full"):
            _receive(ready, LABELED)
    assert _events(ready) == []
    [project] = _with_database(ready, lambda uow: uow.projects.list())

    async def find(uow: SqlUnitOfWork) -> WorkItem | None:
        return await uow.work_items.find_by_ref(project.project_id, "github", "owner/app#12")

    assert _with_database(ready, find) is None


def test_every_event_is_audited_without_its_content(ready: Path) -> None:
    [event, _] = _receive(
        ready, LABELED, replace(LABELED, delivery_id="delivery-2", actor_is_trusted=False)
    )
    assert event is not None
    records = _with_database(ready, lambda uow: uow.audit.list())
    received = [record for record in records if record.command == "receive_event"]
    assert [(record.result, record.error) for record in received] == [
        ("succeeded", None),
        ("refused", "PROJECT_ACCESS_DENIED"),
    ]
    assert {(record.requester, record.correlation_id) for record in received} == {
        ("github:octocat", "cor_1")
    }
    assert received[0].input_summary == (
        f"event {event.event_id} github.issues.labeled owner/app#12"
    )
    assert "private" not in repr(records)
    assert "Export" not in repr(records)


def test_text_from_elsewhere_cannot_control_the_terminal(ready: Path) -> None:
    _receive(ready, replace(LABELED, external_ref="owner/app#1\x1b[2J", after=("\x1b]0;x\x07",)))
    output = _run(ready, "event", "list")
    assert "\x1b" not in output
    assert "\x07" not in output


def test_without_events_the_list_says_so(ready: Path) -> None:
    assert _run(ready, "event", "list") == "no events\n"
