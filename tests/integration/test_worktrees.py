"""One worktree for everything that is done about an issue, from its first operation to its end."""

import asyncio
import json
import os
import sqlite3
import subprocess
import sys
from collections.abc import Awaitable, Callable
from contextlib import closing
from dataclasses import replace
from datetime import UTC, datetime, timedelta
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fake_github import CLIENT_ID, Access
from places import begin
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.clock import SystemClock
from mandor.core.ids import RandomIdGenerator
from mandor.core.operations.model import OperationFailure
from mandor.core.worktrees.model import StoredWorktree
from mandor.core.worktrees.service import Tidied
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.sdk import ErrorCode, IncomingEvent, MandorError, WorkItemContent
from mandor.storage.database import open_engine
from mandor.storage.schema import migrate
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import OperationLeases

CONFIG = f"""\
version: 1
plugins:
  settings:
    github: {{client_id: {CLIENT_ID}, credential_ref: 'file://app.pem'}}
projects:
  example:
    repositories:
      app: {{provider: github, external_ref: owner/app, role: public, default_branch: main,
        working_directory: clone}}
    agents:
      claude: {{role: developer}}
"""
RULE = """\
version: 1
prompt: implement
role: developer
approval: none
trigger:
"""
LABEL = "  event: github.issues.labeled\n  label: ready-dev\n  input: {task: go}\n"
REVIEW = "  event: github.pull_request.changes_requested\n  input: {task: '{{ review.body }}'}\n"
LABELED = IncomingEvent(
    event_type="github.issues.labeled",
    delivery_id="event:1",
    repository_ref="owner/app",
    external_ref="owner/app#1",
    actor_ref="github:octocat",
    actor_is_trusted=True,
    author_ref="github:octocat",
    author_is_trusted=True,
    occurred_at=datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
    payload=WorkItemContent(title="Export fails", body="", url="https://example.com/1"),
    before=(),
    after=("ready-dev",),
)
CLOSED = replace(LABELED, event_type="github.issues.closed", closes=True, before=("ready-dev",))


def _reviewed(number: int, branch: str) -> IncomingEvent:
    return replace(
        LABELED,
        event_type="github.pull_request.changes_requested",
        external_ref=f"owner/app#{number}",
        payload=WorkItemContent(title="feat: export", body="", url="https://example.com/2"),
        details={"review": {"author": "github:octocat", "body": "Shorten it", "comments": ""}},
        after=(),
        branch=branch,
    )


def _git(folder: Path, *arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class LaterClock(SystemClock):
    def __init__(self, days: float) -> None:
        self._offset = timedelta(days=days)

    def now(self) -> datetime:
        return super().now() + self._offset


class Site:
    """An installation in which a label and a review start operations."""

    def __init__(self, folder: Path, github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder = folder
        self.github = github
        self.monkeypatch = monkeypatch
        self.config_file = folder / "mandor.yaml"
        self.origin = folder / "github" / "owner" / "app.git"
        self.clone = folder / "clone"
        self._events = 0
        github.repositories_folder = folder / "github"
        _git(folder, "init", "--quiet", "--bare", "--initial-branch=main", str(self.origin))
        _git(folder, "init", "--quiet", "--initial-branch=main", "clone")
        for name, value in (
            ("user.name", "Ada"),
            ("user.email", "ada@example.com"),
            ("commit.gpgsign", "false"),
        ):
            _git(self.clone, "config", name, value)
        self.commit_to_main("first")
        (folder / "app.pem").write_text(github.private_key)
        self.run("init")
        self.config_file.write_text(CONFIG)
        rules = folder / ".mandor" / "workflow-rules"
        (rules / "implement.yaml").write_text(RULE + LABEL)
        (rules / "revise.yaml").write_text(RULE + REVIEW)
        self.run("db", "migrate")
        self.run("agent", "register", "claude", "--client", "claude-code")
        github.add_issue("owner/app", Access("octocat"), title="Export fails")

    def commit_to_main(self, name: str) -> str:
        (self.clone / name).write_text(f"{name}\n")
        _git(self.clone, "add", name)
        _git(self.clone, "commit", "--quiet", "--message", name)
        _git(self.clone, "push", "--quiet", str(self.origin), "HEAD:main")
        if "origin" not in _git(self.clone, "remote"):
            _git(self.clone, "remote", "add", "origin", str(self.origin))
        return _git(self.clone, "rev-parse", "HEAD")

    def invoke(self, *arguments: str, stdin: str = "") -> Any:
        command = ["--config", str(self.config_file), *arguments]
        return CliRunner().invoke(app, command, input=stdin)

    def run(self, *arguments: str, stdin: str = "") -> str:
        result = self.invoke(*arguments, stdin=stdin)
        assert (result.exit_code, result.stderr) == (0, ""), result.output
        return result.stdout

    def refused(self, code: str, *arguments: str) -> str:
        result = self.invoke(*arguments)
        assert result.exit_code == 1, result.output
        assert result.stderr.startswith(f"{code}: "), result.stderr
        return result.stderr

    def start(self) -> str:
        """Start an operation by hand, which has no work item."""
        run = ("workflow", "run", "implement", "--project", "example", "--input", "task=x")
        return self.run(*run).strip()

    def report(self, *incoming: IncomingEvent) -> list[str]:
        """Let events arrive, and return the operations they start."""

        async def receive() -> list[str]:
            started: list[str] = []
            async with Container(self.config_file).application() as application:
                for event in incoming:
                    self._events += 1
                    event = replace(event, delivery_id=f"event:{self._events}")
                    await application.events.receive("github", event, f"cor_{self._events}")
                while event := await application.events.dispatch():
                    started += [o.operation_id for o in event.outcomes or () if o.operation_id]
            return started

        return asyncio.run(receive())

    def _with_leases[T](self, use: Callable[[OperationLeases, LocalRunner], Awaitable[T]]) -> T:
        async def run() -> T:
            config = load_config(self.config_file)
            engine = open_engine(config.database_path)
            runner = LocalRunner(config.data_path, os.environ, worktrees_path=config.worktrees_path)
            leases = OperationLeases(
                partial(SqlUnitOfWork, engine),
                SystemClock(),
                RandomIdGenerator(),
                requester="tester",
                runner=runner,
                rules=config.worktree_rules,
            )
            try:
                return await use(leases, runner)
            finally:
                await engine.dispose()

        return asyncio.run(run())

    def claimed(self) -> str | None:
        """Return which operation a worker would take now, and let it keep it."""

        async def use(leases: OperationLeases, runner: LocalRunner) -> str | None:
            claim = await leases.claim()
            return claim.operation.operation_id if claim else None

        return self._with_leases(use)

    def work(
        self,
        change: Callable[[Path], object] = lambda folder: None,
        pull: str | None = None,
        failure: OperationFailure | None = None,
    ) -> tuple[str, Path]:
        """Run the next operation. Its agent makes a change, and a step opens a pull request."""

        async def start(leases: OperationLeases, runner: LocalRunner) -> Any:
            return await begin(leases, runner)

        claim = self._with_leases(start)
        operation = claim.operation.operation_id
        [folder] = [found.path for found in self.present() if self._works_in(operation, found)]
        folder = Path(folder or "")
        change(folder)
        if pull:
            with self.monkeypatch.context() as patch:
                patch.setenv("MANDOR_OPERATION", operation)
                options = ("--branch", pull) if pull != "same" else ()
                self.run(
                    *("github", "pr", "--title", "feat: export", "--body-file", "-", *options),
                    stdin="Done.",
                )

        async def finish(leases: OperationLeases, runner: LocalRunner) -> None:
            await leases.finish(claim.lease, failure)

        self._with_leases(finish)
        return operation, folder

    def sets_up(self) -> bool:
        """Run the next operation, and tell whether its setup command had to run."""

        async def start(leases: OperationLeases, runner: LocalRunner) -> Any:
            return await begin(leases, runner)

        claim = self._with_leases(start)
        run = self.read(lambda uow: uow.runs.find(claim.operation.operation_id))
        assert run is not None

        async def finish(leases: OperationLeases, runner: LocalRunner) -> None:
            if not run.setup_done:
                await leases.set_up(claim.lease)
            await leases.finish(claim.lease, None)

        self._with_leases(finish)
        return not run.setup_done

    def _works_in(self, operation: str, worktree: StoredWorktree) -> bool:
        found = self.read(lambda uow: uow.worktrees.of_operation(operation))
        return found is not None and found.worktree_id == worktree.worktree_id

    def read[T](self, use: Callable[[SqlUnitOfWork], Awaitable[T]]) -> T:
        async def run() -> T:
            engine = open_engine(load_config(self.config_file).database_path)
            async with SqlUnitOfWork(engine) as uow:
                result = await use(uow)
            await engine.dispose()
            return result

        return asyncio.run(run())

    def present(self) -> list[StoredWorktree]:
        return list(self.read(lambda uow: uow.worktrees.present()))

    def tidy(self, days: float = 0) -> list[Tidied]:
        """Do what a worker does now and then."""

        async def run() -> list[Tidied]:
            container = Container(self.config_file)
            container.clock = LaterClock(days)
            async with container.application() as application:
                return list(await application.worktrees.tidy(container.caller))

        return asyncio.run(run())


@pytest.fixture
def site(tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch) -> Site:
    return Site(tmp_path, github, monkeypatch)


def _write(name: str) -> Callable[[Path], object]:
    return lambda folder: (folder / name).write_text(f"{name}\n")


def test_rounds_of_a_review_share_a_folder_until_the_pull_request_is_closed(site: Site) -> None:
    [first] = site.report(LABELED)
    operation, folder = site.work(_write("export.py"), pull="feat/1-export")
    assert (operation, folder) == (
        first,
        site.folder / "var" / "worktrees" / "app" / "1-export-fails",
    )
    for number in range(2):
        site.report(_reviewed(2, "feat/1-export"))
        # Nobody has to name the branch again.
        _, again = site.work(_write(f"round-{number}"), pull="same")
        assert again == folder
    assert {"export.py", "round-0", "round-1"} <= {file.name for file in folder.iterdir()}
    assert len(site.present()) == 1
    [pull] = [item for item in site.github.items["owner/app"] if "head" in item]
    assert _git(site.origin, "rev-list", "--count", "main..feat/1-export") == "3"
    # Every operation is about the issue, whatever number the event had.
    listed = site.run("event", "list")
    assert listed.count("  owner/app#2  changes requested  example\n") == 2
    status = site.run("operation", "status", site.run("operation", "list").split()[0])
    assert "  work item: owner/app#1 Export fails\n" in status

    assert site.tidy() == []
    site.report(replace(CLOSED, external_ref=f"owner/app#{pull['number']}"))
    assert site.tidy() == [Tidied("app/1-export-fails", None)]
    assert not folder.exists()
    assert len(_git(site.clone, "worktree", "list").splitlines()) == 1
    assert site.run("worktree", "list") == "no worktrees\n"
    status = site.run("operation", "status", first)
    assert "  worktree: removed 20" in status


def test_operations_for_the_same_work_wait_for_each_other(site: Site) -> None:
    first, second = site.report(LABELED, LABELED)
    [other] = site.report(replace(LABELED, external_ref="owner/app#7"))
    by_hand = site.start()
    assert site.claimed() == first
    # The second one is older than these two.
    assert [site.claimed(), site.claimed(), site.claimed()] == [other, by_hand, None]
    site.run("operation", "cancel", first)
    assert site.claimed() == second


def test_decision_that_is_missing_keeps_the_worktree_as_well(site: Site) -> None:
    rule = site.folder / ".mandor" / "workflow-rules" / "implement.yaml"
    text = rule.read_text()
    rule.write_text(text.replace("approval: none", "approval: before_run"))
    [waiting] = site.report(LABELED)
    rule.write_text(text)
    [second] = site.report(LABELED)
    assert site.claimed() is None
    site.run("approval", "reject", site.run("approval", "list").split()[0])
    assert site.claimed() == second
    assert waiting != second


def test_operation_started_by_hand_gets_its_work_item_from_the_pull_request(site: Site) -> None:
    operation = site.start()
    _, folder = site.work(_write("export.py"), pull="feat/export")
    assert folder == site.folder / "var" / "worktrees" / operation
    status = site.run("operation", "status", operation)
    assert "  work item: owner/app#2 feat: export\n" in status
    site.report(_reviewed(2, "feat/export"))
    revision, again = site.work()
    assert (again, revision != operation) == (folder, True)


def test_pull_request_of_somebody_else_gets_a_worktree_from_its_branch(site: Site) -> None:
    _git(site.clone, "switch", "--quiet", "--create", "fix/typo")
    (site.clone / "theirs").write_text("theirs\n")
    _git(site.clone, "add", ".")
    _git(site.clone, "commit", "--quiet", "--message", "theirs")
    _git(site.clone, "push", "--quiet", "origin", "fix/typo")
    _git(site.clone, "switch", "--quiet", "main")
    site.github.add_pull("owner/app", "fix/typo", by="grace")
    site.report(_reviewed(2, "fix/typo"))
    _, folder = site.work(_write("ours"), pull="same")
    assert folder.name == "2-feat-export"
    assert (folder / "theirs").exists()
    assert _git(site.origin, "log", "--format=%s", "main..fix/typo") == "feat: export\ntheirs"


def test_new_operation_names_what_an_earlier_one_left(site: Site) -> None:
    site.report(LABELED, LABELED)
    broken = OperationFailure(ErrorCode.RUNNER_EXECUTION_FAILED, "it broke", retryable=False)
    _, folder = site.work(_write("half.py"), failure=broken)
    with pytest.raises(Exception, match=r"files not committed: 1.*\n  \?\? half\.py"):
        site.work()
    assert (folder / "half.py").read_text() == "half.py\n"


def test_setup_is_only_repeated_when_somebody_else_changed_the_code(site: Site) -> None:
    site.report(LABELED)
    assert site.sets_up()
    site.report(LABELED)
    assert not site.sets_up()
    site.commit_to_main("second")
    site.report(LABELED)
    assert site.sets_up()
    # What an operation itself has published does not count.
    site.report(LABELED)
    site.work(_write("export.py"), pull="feat/1-export")
    site.report(_reviewed(2, "feat/1-export"))
    assert not site.sets_up()


def test_closed_work_stays_when_something_is_only_there(site: Site) -> None:
    site.report(LABELED)
    _, folder = site.work(_write("export.py"))
    site.report(CLOSED)
    kept = "this is only there: 1 file that nobody has committed"
    assert site.tidy() == [Tidied("app/1-export-fails", kept)]
    assert (folder / "export.py").exists()
    shown = site.run("worktree", "list")
    assert shown.startswith(
        "app/1-export-fails  example  owner/app#1  only there: 1 file that nobody has committed, "
        f"closed\n  {folder}, last used 20"
    )
    error = site.refused("RUNNER_EXECUTION_FAILED", "worktree", "remove", "app/1-export-fails")
    assert "because this is only there: 1 file that nobody has committed" in error
    assert (folder / "export.py").exists()
    removed = site.run("worktree", "remove", "app/1-export-fails", "--discard")
    assert removed == "removed app/1-export-fails\n"
    assert not folder.exists()
    with closing(sqlite3.connect(site.folder / "var" / "mandor.db")) as database:
        [(policy, reference)] = database.execute(
            "SELECT policy_decision, input_summary FROM audit_records "
            "WHERE command = 'remove_worktree'"
        )
    assert policy == "asked for by an operator, with everything in it"
    assert reference == "worktree app/1-export-fails"


def test_work_that_goes_on_is_not_closed_any_more(site: Site) -> None:
    site.report(LABELED)
    _, folder = site.work(_write("export.py"), pull="feat/1-export")
    site.report(replace(CLOSED, external_ref="owner/app#2"))
    [operation] = site.report(LABELED)
    # Somebody needs it, so it is not removed under their feet.
    assert site.tidy() == []
    assert site.claimed() == operation
    assert [found.closed_at for found in site.present()] == [None]
    assert folder.exists()


def test_end_that_comes_while_an_operation_starts_is_not_forgotten(site: Site) -> None:
    site.report(LABELED)

    async def close_meanwhile(leases: OperationLeases, runner: LocalRunner) -> None:
        claim = await leases.claim()
        assert claim is not None
        place, commit = claim.worktree.place, claim.worktree.saved_commit
        prepared = await runner.prepare(place, claim.repository, None, commit, asyncio.Event())
        await asyncio.to_thread(site.report, CLOSED)
        await leases.prepared(claim.lease, claim.worktree, prepared)
        await leases.finish(claim.lease, None)

    site._with_leases(close_meanwhile)
    assert site.tidy() == [Tidied("app/1-export-fails", None)]


def test_new_start_after_the_end_begins_at_the_beginning(site: Site) -> None:
    site.report(LABELED)
    site.work(_write("export.py"), pull="feat/1-export")
    _git(site.origin, "branch", "-D", "feat/1-export")
    site.report(replace(CLOSED, external_ref="owner/app#2"))
    second = site.commit_to_main("second")
    site.report(LABELED)
    # The branch is gone, and nobody looks for it.
    _, folder = site.work()
    assert _git(folder, "rev-parse", "HEAD") == second
    assert not (folder / "export.py").exists()


def test_worktrees_can_be_kept_for_some_days_instead(site: Site) -> None:
    site.config_file.write_text(CONFIG + "runner: {worktrees: {keep: 7d}}\n")
    site.report(LABELED)
    site.work()
    site.report(CLOSED)
    site.start()
    _, by_hand = site.work()
    assert site.tidy(days=6.9) == []
    gone = {found.name: found.kept_because for found in site.tidy(days=7.1)}
    assert gone == {"app/1-export-fails": None, by_hand.name: None}


def test_other_folder_is_only_for_new_worktrees(site: Site) -> None:
    site.report(LABELED)
    _, folder = site.work(_write("export.py"), pull="feat/1-export")
    settings = "{folder: elsewhere, name: '{{ project.name }}-{{ work_item.number }}'}"
    site.config_file.write_text(f"{CONFIG}runner: {{worktrees: {settings}}}\n")
    site.report(_reviewed(2, "feat/1-export"))
    assert site.work()[1] == folder
    site.report(replace(LABELED, external_ref="owner/app#7"))
    assert site.work()[1] == site.folder / "elsewhere" / "example-7"


def test_title_cannot_lead_out_of_the_folder(site: Site) -> None:
    title = replace(LABELED.payload, title="../../../🎉 escape")
    site.report(replace(LABELED, payload=title))
    assert site.work()[1] == site.folder / "var" / "worktrees" / "app" / "1-escape"


def test_name_that_somebody_uses_already_gets_a_number(site: Site) -> None:
    taken = site.folder / "var" / "worktrees" / "app" / "1-export-fails"
    taken.mkdir(parents=True)
    (taken / "precious").write_text("mine\n")
    site.report(LABELED)
    _, folder = site.work()
    assert folder.name == "1-export-fails-2"
    assert (taken / "precious").read_text() == "mine\n"


def test_worktree_in_use_is_not_removed(site: Site) -> None:
    [operation] = site.report(LABELED)
    site.work(failure=OperationFailure(ErrorCode.RUNNER_EXECUTION_FAILED, "x", retryable=True))
    site.run("operation", "resume", operation)
    remove = ("worktree", "remove", "app/1-export-fails", "--discard")
    error = site.refused("STATE_TRANSITION_INVALID", *remove)
    assert f"operation {operation} is queued and works there" in error
    assert f"  {operation} is queued\n" in site.run("worktree", "list")
    error = site.refused("RESOURCE_NOT_FOUND", "worktree", "remove", "absent")
    assert "there is no worktree absent" in error


def test_operation_without_its_worktree_cannot_go_on(site: Site) -> None:
    [operation] = site.report(LABELED)
    site.work(failure=OperationFailure(ErrorCode.RUNNER_EXECUTION_FAILED, "x", retryable=True))
    site.run("worktree", "remove", "app/1-export-fails")
    error = site.refused("STATE_TRANSITION_INVALID", "operation", "resume", operation)
    assert "its worktree app/1-export-fails was removed; start a new operation" in error


def test_removal_that_was_interrupted_is_finished_later(
    site: Site, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def die(runner: LocalRunner, *arguments: object) -> None:
        raise RuntimeError("killed")

    site.report(LABELED)
    _, folder = site.work()
    with monkeypatch.context() as patch:
        patch.setattr(LocalRunner, "remove", die)
        assert isinstance(
            site.invoke("worktree", "remove", "app/1-export-fails").exception, RuntimeError
        )
    # Whoever comes in between gets another one.
    site.report(LABELED)
    assert site.work()[1].name == "1-export-fails-2"
    assert folder.exists()
    assert site.tidy() == [Tidied("app/1-export-fails", None)]
    assert not folder.exists()


def test_half_of_a_later_operation_is_not_published(site: Site) -> None:
    [first] = site.report(LABELED)
    site.work(_write("export.py"))
    site.run("operation", "publish", first, "--message", "one")
    [second] = site.report(LABELED)
    assert site.claimed() == second
    error = site.refused("PUBLISH_POLICY_BLOCKED", "operation", "publish", first)
    assert f"{second} is running, and it works in the same worktree" in error


def test_operation_from_before_worktrees_were_remembered_goes_on(
    site: Site, migrate_down: Callable[[Path, str], None]
) -> None:
    operation = site.start()
    broken = OperationFailure(ErrorCode.RUNNER_EXECUTION_FAILED, "x", retryable=True)
    _, folder = site.work(_write("half.py"), failure=broken)
    database = site.folder / "var" / "mandor.db"
    migrate_down(database, "0014")
    with closing(sqlite3.connect(database)) as db:
        names = {name for (name,) in db.execute("SELECT name FROM sqlite_master")}
    assert "worktrees" not in names
    asyncio.run(migrate(database))
    status = site.run("operation", "status", operation)
    assert f"  worktree: {folder}\n" in status
    assert "    ?? half.py\n" in status
    site.run("operation", "resume", operation)
    assert site.claimed() == operation
    assert (folder / "half.py").exists()


@pytest.mark.parametrize(
    ("worktrees", "problem"),
    [
        ("{keep: 7}", "runner.worktrees.keep: "),
        ("{keep: 0d}", "runner.worktrees.keep: "),
        ("{keep: forever}", "runner.worktrees.keep: "),
        ("{name: '{{ work_item.title }}'}", "runner.worktrees.name: line 1: unknown variable"),
        ("{name: ../x}", "runner.worktrees.name: a worktree cannot be called '../x'"),
        ("{path: x}", "runner.worktrees.path: unknown key"),
    ],
)
def test_setting_that_does_not_work_is_named(site: Site, worktrees: str, problem: str) -> None:
    site.config_file.write_text(f"{CONFIG}runner: {{worktrees: {worktrees}}}\n")
    assert problem in site.refused("CONFIG_INVALID", "config", "validate")


def test_worker_removes_what_was_closed(site: Site) -> None:
    site.report(LABELED)
    _, folder = site.work()
    site.report(CLOSED)
    mandor = Path(sys.executable).parent / "mandor"
    command = [mandor, "--config", site.config_file, "worker", "run"]
    worker = subprocess.Popen(command, stderr=subprocess.PIPE, text=True)
    assert worker.stderr is not None
    entry: dict[str, Any] = {}
    while entry.get("event") != "worktree_removed":
        entry = json.loads(worker.stderr.readline())
    worker.terminate()
    worker.communicate(timeout=20)
    assert (entry["worktree"], folder.exists()) == ("app/1-export-fails", False)


def test_letters_of_a_name_make_no_difference(site: Site) -> None:
    site.config_file.write_text(CONFIG.replace("owner/app", "Owner/App"))
    first, second = site.report(LABELED, replace(LABELED, external_ref="Owner/App#1"))
    # The same work, so one after the other.
    assert [site.claimed(), site.claimed()] == [first, None]

    async def refer(uow: SqlUnitOfWork) -> list[str | None]:
        operation = await uow.operations.find(second)
        assert operation is not None
        item = await uow.work_items.find(operation.work_item_id or "")
        assert item is not None
        await uow.work_items.add_reference(item, "Owner/App#2")
        find = partial(uow.work_items.find_by_ref, item.project_id, "github")
        found = [await find(reference) for reference in ("owner/app#2", "OWNER/APP#2", "x/y#2")]
        return [item and item.title for item in found]

    assert site.read(refer) == ["Export fails", "Export fails", None]


def test_three_issues_run_together_and_a_failure_releases_only_its_worktree(site: Site):
    site.config_file.write_text(CONFIG + "worker: {parallel: 3}\n")
    first, second, other, last = site.report(
        LABELED,
        LABELED,
        replace(LABELED, external_ref="owner/app#2"),
        replace(LABELED, external_ref="owner/app#3"),
    )
    running = set()
    ready = asyncio.Event()
    released = asyncio.Event()
    stop = asyncio.Event()

    async def run(job, on_run, on_start, halt):
        if job.operation_id == second:
            assert running == {other, last}
            released.set()
            stop.set()
            return
        running.add(job.operation_id)
        if len(running) == 3:
            ready.set()
        if job.operation_id == first:
            await ready.wait()
            running.remove(first)
            raise MandorError(ErrorCode.RUNNER_EXECUTION_FAILED, "the first agent failed")
        await released.wait()

    async def work():
        async with Container(site.config_file).worker() as worker:
            site.monkeypatch.setattr(worker._engines["builtin"], "run", run)
            async with asyncio.timeout(15):
                await worker.run(stop)

    asyncio.run(work())
    assert "state: failed" in site.run("operation", "status", first)
    for op in (second, other, last):
        assert "state: succeeded" in site.run("operation", "status", op)
