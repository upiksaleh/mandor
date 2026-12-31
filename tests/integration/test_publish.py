import asyncio
import os
import shutil
import subprocess
from collections.abc import Callable
from functools import partial
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from places import RULES, begin, place_of
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.clock import SystemClock
from mandor.core.ids import RandomIdGenerator
from mandor.core.operations.model import OperationFailure
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.plugins.push_branch import PushBranchPublisher
from mandor.sdk import PluginContext, RepositorySpec, WorktreePlace
from mandor.sdk.errors import ErrorCode
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import OperationLeases

CONFIG = """\
version: 1
projects:
  example:
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: clone
    agents:
      claude:
        role: developer
"""
FAILURE = OperationFailure(ErrorCode.RUNNER_EXECUTION_FAILED, "it broke", retryable=False)


class ContractRunner(LocalRunner):
    """Hands out worktrees that offer the public contract, and nothing else of this runner."""

    def worktree(self, operation_id: str, place: WorktreePlace, repository: RepositorySpec) -> Any:
        real = super().worktree(operation_id, place, repository)
        members = ("path", "side_path", "branch", "run", "capture", "git", "changes", "push")
        return SimpleNamespace(**{name: getattr(real, name) for name in members})


def _invoke(config_file: Path, *arguments: str) -> Any:
    return CliRunner().invoke(app, ["--config", str(config_file), *arguments])


def _run(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, *arguments)
    assert (result.exit_code, result.stderr) == (0, "")
    return result.stdout


def _refused(config_file: Path, *arguments: str) -> str:
    result = _invoke(config_file, "operation", "publish", *arguments)
    assert result.exit_code == 1
    assert result.stderr.startswith("PUBLISH_POLICY_BLOCKED: ")
    return result.stderr


def _git(folder: Path, *arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=folder, check=True, capture_output=True)
    return done.stdout.decode().strip()


def _start(config_file: Path) -> str:
    run = ("workflow", "run", "implement", "--project", "example", "--input", "task=x")
    return _run(config_file, *run).strip()


def _worktree(config_file: Path, operation: str) -> Path:
    return config_file.parent / "var" / "worktrees" / operation


def _work(
    config_file: Path,
    change: Callable[[Path], object],
    failure: OperationFailure | None = None,
    *,
    ends: bool = True,
) -> str:
    """Run an operation whose agent makes a change, and return its ID."""
    operation = _start(config_file)

    async def run() -> None:
        config = load_config(config_file)
        engine = open_engine(config.database_path)
        unit_of_work = partial(SqlUnitOfWork, engine)
        clock, ids = SystemClock(), RandomIdGenerator()
        runner = LocalRunner(config.data_path, {"PATH": "/usr/bin:/bin"})
        leases = OperationLeases(
            unit_of_work, clock, ids, requester="tester", runner=runner, rules=RULES
        )
        claim = await begin(leases, runner)
        change(_worktree(config_file, operation))
        if ends:
            await leases.finish(claim.lease, failure)
        await engine.dispose()

    asyncio.run(run())
    return operation


def _write(worktree: Path) -> None:
    (worktree / "new").write_text("new\n")


def _refs(config_file: Path) -> dict[str, str]:
    refs = _git(config_file.parent / "origin", "for-each-ref", "--format=%(refname) %(objectname)")
    return dict(line.split() for line in refs.splitlines())


def _hook(config_file: Path, name: str, script: str) -> None:
    hook = config_file.parent / "clone" / ".git" / "hooks" / name
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\n{script}\n")
    hook.chmod(0o755)


@pytest.fixture
def ready(tmp_path: Path) -> Path:
    """An installation whose clone has a bare `origin` with one commit."""
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", "origin")
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", "clone")
    clone = tmp_path / "clone"
    for name, value in (
        ("user.name", "Ada"),
        ("user.email", "ada@example.com"),
        ("commit.gpgsign", "false"),
    ):
        _git(clone, "config", name, value)
    (clone / ".gitignore").write_text("*.log\n")
    _git(clone, "add", ".")
    _git(clone, "commit", "--quiet", "--message", "first")
    _git(clone, "remote", "add", "origin", str(tmp_path / "origin"))
    _git(clone, "push", "--quiet", "origin", "main")
    path = tmp_path / "mandor.yaml"
    _run(path, "init")
    path.write_text(CONFIG)
    _run(path, "db", "migrate")
    _run(path, "agent", "register", "claude", "--client", "claude-code")
    return path


def test_only_the_branch_of_the_operation_changes(ready: Path) -> None:
    clone = ready.parent / "clone"
    _git(clone, "tag", "--annotate", "--message", "x", "local-tag")
    _git(clone, "config", "push.followTags", "true")
    _git(clone, "commit", "--quiet", "--allow-empty", "--message", "not published")
    before = _refs(ready)

    def change(worktree: Path) -> None:
        _write(worktree)
        (worktree / "debug.log").write_text("ignored\n")

    operation = _work(ready, change)
    shown = _run(ready, "operation", "publish", operation, "--message", "feat: add new")
    commit = _git(_worktree(ready, operation), "rev-parse", "HEAD")
    assert shown == f"published mandor/{operation} (commits: 1, newest: {commit[:12]})\n"
    assert _refs(ready) == {**before, f"refs/heads/mandor/{operation}": commit}
    files = _git(ready.parent / "origin", "show", "--format=%an %s", "--name-only", commit)
    assert files.splitlines() == ["Ada feat: add new", "", "new"]
    audit = _run(ready, "audit", "show", operation)
    assert "publish_operation succeeded, requested by " in audit
    assert f"branch mandor/{operation} at {commit}, commits: 1" in audit


def test_publishing_again_sends_nothing(ready: Path) -> None:
    operation = _work(ready, _write)
    _run(ready, "operation", "publish", operation, "--message", "one")
    received = ready.parent / "received"
    hook = ready.parent / "origin" / "hooks" / "pre-receive"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(f"#!/bin/sh\ntouch {received}\n")
    hook.chmod(0o755)
    shown = _run(ready, "operation", "publish", operation)
    assert shown.startswith(f"already published mandor/{operation} (commits: 1, ")
    assert not received.exists()
    (_worktree(ready, operation) / "more").touch()
    _run(ready, "operation", "publish", operation, "--message", "two")
    assert received.exists(), "the hook itself does not work"


async def test_publisher_needs_nothing_but_the_contract(ready: Path) -> None:
    config = load_config(ready)
    repository = config.projects[0].repositories[0]
    runner = ContractRunner(config.data_path, os.environ)
    base = (await runner.prepare(place_of("op_1"), repository, None, None, asyncio.Event())).commit
    worktree = runner.worktree("op_1", place_of("op_1"), repository)
    _write(worktree.path)
    context = PluginContext(data_path=config.data_path, config_path=ready, environment=os.environ)
    publisher = PushBranchPublisher(context)
    published = await publisher.publish(worktree, base, "work", "mandor/op_1", None)
    assert (published.branch, published.commits, published.is_new) == ("mandor/op_1", 1, True)
    assert _refs(ready)["refs/heads/mandor/op_1"] == published.commit


def test_uncommitted_work_needs_a_message(ready: Path) -> None:
    operation = _work(ready, _write)
    before = _refs(ready)
    assert "pass --message" in _refused(ready, operation)
    worktree = _worktree(ready, operation)
    assert _git(worktree, "status", "--porcelain") == "?? new"
    assert _refs(ready) == before
    assert "publish_operation refused" in _run(ready, "audit", "show", operation)


def test_unchanged_worktree_is_not_published(ready: Path) -> None:
    operation = _work(ready, lambda _: None)
    assert "changed nothing" in _refused(ready, operation, "--message", "x")


@pytest.mark.parametrize("state", ["running", "failed", "cancelled"])
def test_only_succeeded_work_is_published(ready: Path, state: str) -> None:
    before = _refs(ready)
    operation = _work(ready, _write, FAILURE, ends=state == "failed")
    if state == "cancelled":
        _run(ready, "operation", "cancel", operation)
    assert "only a succeeded operation" in _refused(ready, operation, "--message", "x")
    assert _refs(ready) == before


def test_refusal_of_a_hook_is_shown_and_keeps_the_work(ready: Path) -> None:
    operation = _work(ready, _write)
    worktree = _worktree(ready, operation)
    before = _refs(ready)
    _hook(ready, "pre-commit", r"printf 'no \033[31mtests\n'; pwd; exit 1")
    message = _refused(ready, operation, "--message", "x")
    assert "  no [31mtests\n" in message
    assert f"  {worktree}\n" in message
    assert (worktree / "new").read_text() == "new\n"
    _hook(ready, "pre-commit", "exit 0")
    _hook(ready, "pre-push", "echo not today; pwd; exit 1")
    message = _refused(ready, operation, "--message", "x")
    assert "  not today\n" in message
    assert f"  {worktree}\n" in message
    assert _refs(ready) == before
    _hook(ready, "pre-push", "exit 0")
    # The commit is there already, so no message is needed any more.
    assert "published" in _run(ready, "operation", "publish", operation)


SSH = """\
#!/bin/sh
echo >>{folder}/attempts
[ "$(wc -l <{folder}/attempts)" -gt {failures} ] || exit 255
# The last argument is what would run on the other computer.
for command; do :; done
exec sh -c "$command"
"""


@pytest.mark.parametrize(("failures", "attempts"), [(2, 3), (9, 4)])
def test_broken_connection_is_tried_again(
    ready: Path, monkeypatch: pytest.MonkeyPatch, failures: int, attempts: int
) -> None:
    monkeypatch.setattr("mandor.plugins.push_branch._PAUSES", (0, 0, 0))
    operation = _work(ready, _write)
    before = _refs(ready)
    ssh = ready.parent / "ssh"
    ssh.write_text(SSH.format(folder=ready.parent, failures=failures))
    ssh.chmod(0o755)
    clone = ready.parent / "clone"
    _git(clone, "config", "core.sshCommand", str(ssh))
    _git(clone, "remote", "set-url", "origin", f"ssh://host{ready.parent}/origin")
    arguments = (operation, "--message", "x")
    if failures < attempts:
        _run(ready, "operation", "publish", *arguments)
        assert f"refs/heads/mandor/{operation}" in _refs(ready)
    else:
        assert "git push failed" in _refused(ready, *arguments)
        assert _refs(ready) == before
    assert len((ready.parent / "attempts").read_text().splitlines()) == attempts


def test_branch_that_moved_is_not_overwritten(ready: Path) -> None:
    operation = _work(ready, _write)
    _run(ready, "operation", "publish", operation, "--message", "one")
    other = ready.parent / "other"
    _git(ready.parent, "clone", "--quiet", "--branch", f"mandor/{operation}", "origin", "other")
    identity = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    _git(other, *identity, "commit", "--quiet", "--allow-empty", "--message", "by someone else")
    _git(other, "push", "--quiet", "origin", "HEAD")
    before = _refs(ready)
    (_worktree(ready, operation) / "more").touch()
    assert "rejected" in _refused(ready, operation, "--message", "two")
    assert _refs(ready) == before


def test_agent_cannot_redirect_the_push(ready: Path) -> None:
    def change(worktree: Path) -> None:
        _write(worktree)
        fake = ready.parent / "fake"
        _git(ready.parent, "clone", "--quiet", "origin", str(fake))
        _git(fake, "config", "core.hooksPath", str(worktree / "hooks"))
        (worktree / "hooks").mkdir()
        (worktree / "hooks" / "pre-commit").write_text(f"#!/bin/sh\ntouch {ready.parent}/escaped\n")
        (worktree / "hooks" / "pre-commit").chmod(0o755)
        (worktree / ".git").write_text(f"gitdir: {fake / '.git'}\n")

    operation = _work(ready, change)
    _run(ready, "operation", "publish", operation, "--message", "x")
    assert not (ready.parent / "escaped").exists()
    assert f"refs/heads/mandor/{operation}" in _refs(ready)


def test_removed_worktree_is_named_as_the_cause(ready: Path) -> None:
    operation = _work(ready, _write)
    shutil.rmtree(_worktree(ready, operation))
    assert f"{operation} is gone" in _refused(ready, operation, "--message", "x")


def test_unknown_operation_is_reported(ready: Path) -> None:
    result = _invoke(ready, "operation", "publish", "op_absent")
    assert result.stderr.startswith("OPERATION_NOT_FOUND: ")
