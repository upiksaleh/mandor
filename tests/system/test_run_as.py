"""Agents that run as another system user. Start these with `scripts/check-run-as.sh`.

The other user is called `agent`, and the user running the tests may act for it through sudo.
"""

import asyncio
import contextlib
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import time
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import httpx
import pytest
from places import place_of
from typer.testing import CliRunner

from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.sdk import MandorError, ProcessIdentity, RunRequest, WorktreePlace

MANDOR = Path(sys.executable).parent / "mandor"
AGENT = "agent"
# Looked up once, because a test replaces the command.
AS_AGENT = (shutil.which("sudo") or "sudo", "-n", "-H", "-u", AGENT, "--")

CONFIG = """\
version: 1
runner:
  run_as: agent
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

GATED = """\
schema_version: "1.0"
workflow: {id: feature, name: Feature, version: 1.0.0}
inputs:
  mandor_prompt: {type: string, required: true}
  verdict: {type: string}
steps:
  - {id: plan, type: prompt, integration: claude, timeout: 60, prompt: "{{ inputs.mandor_prompt }}"}
  - {id: check, type: gate, message: "Go on?", verdict_input: verdict}
  - {id: code, type: prompt, integration: codex, timeout: 60, capture: true, prompt: code}
"""


def _as_agent(script: str, *arguments: str) -> str:
    """Run a shell script as the other user, in its home."""
    command = (*AS_AGENT, "sh", "-c", f"cd && {script}", "sh", *arguments)
    done = subprocess.run(command, cwd="/", capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout


def _left_over() -> list[str]:
    """Return what the other user still runs. Finished processes stay visible as defunct."""
    done = subprocess.run(["ps", "-u", AGENT, "-o", "stat=,args="], capture_output=True, text=True)
    return [line for line in done.stdout.splitlines() if not line.startswith("Z")]


def _git(folder: Path, *arguments: str) -> str:
    options = ("user.name=Ada", "user.email=ada@example.com", "commit.gpgsign=false")
    command = ["git", *(part for option in options for part in ("-c", option)), *arguments]
    done = subprocess.run(command, cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


def _wait_for(condition: Callable[[], bool]) -> None:
    deadline = time.monotonic() + 40
    while not condition():
        assert time.monotonic() < deadline, "gave up waiting"
        time.sleep(0.1)


class Installation:
    """A folder with a clone, and the commands a user would type in it."""

    def __init__(self, folder: Path) -> None:
        self.folder = folder
        self.clone = folder / "clone"
        self.origin = folder / "origin"

    def invoke(self, *arguments: str) -> Any:
        config = ("--config", str(self.folder / "mandor.yaml"))
        return CliRunner().invoke(app, [*config, *arguments])

    def run(self, *arguments: str) -> str:
        done = self.invoke(*arguments)
        assert (done.exit_code, done.stderr) == (0, "")
        return done.stdout

    def agent(self, script: str, *, env: str = "[]", minutes: int = 1) -> None:
        """Make the agent a shell script. It finds the prompt on its standard input."""
        command = json.dumps(["sh", "-c", script])
        profile = f"version: 1\ncommand: {command}\nenv: {env}\ntimeout_minutes: {minutes}\n"
        path = self.folder / ".mandor" / "agent-profiles" / "claude.yaml"
        path.write_text(profile)

    def start(self, workflow: str = "implement") -> str:
        run = ("workflow", "run", workflow, "--project", "example", "--input", "task=the task")
        return self.run(*run).strip()

    def status(self, operation: str) -> str:
        return self.run("operation", "status", operation)

    def state(self, operation: str) -> str:
        return self.status(operation).splitlines()[1].split(": ")[1]

    def worktree(self, operation: str) -> str:
        [line] = [text for text in self.status(operation).splitlines() if "  worktree: " in text]
        return line.split(": ")[1]

    def work(self, operation: str) -> str:
        """Run a worker until the operation rests, and return its state."""
        with self.worker():
            _wait_for(lambda: self.state(operation) not in ("queued", "running"))
        assert _left_over() == []
        return self.state(operation)

    def worker(self) -> "WorkerProcess":
        return WorkerProcess(self.folder)

    def stored_pid(self) -> int | None:
        """Return the process the worker noted for the only operation there is."""
        with contextlib.closing(sqlite3.connect(self.folder / "var" / "mandor.db")) as database:
            [(pid,)] = database.execute("SELECT pid FROM operation_runs").fetchall()
        return pid

    def refs(self) -> dict[str, str]:
        lines = _git(self.origin, "for-each-ref", "--format=%(refname) %(objectname)")
        return dict(line.split() for line in lines.splitlines())


class WorkerProcess:
    def __init__(self, folder: Path) -> None:
        self._process = subprocess.Popen(
            [MANDOR, "worker", "run"], cwd=folder, stderr=subprocess.DEVNULL
        )

    def __enter__(self) -> "subprocess.Popen[bytes]":
        return self._process

    def __exit__(self, *_: object) -> None:
        self._process.terminate()
        self._process.wait(timeout=40)


@pytest.fixture
def site(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Iterator[Installation]:
    site = Installation(tmp_path)
    _git(tmp_path, "init", "--quiet", "--bare", "--initial-branch=main", "origin")
    _git(tmp_path, "init", "--quiet", "--initial-branch=main", "clone")
    for name, value in (("user.name", "Ada"), ("user.email", "ada@example.com")):
        _git(site.clone, "config", name, value)
    (site.clone / "first").write_text("first\n")
    _git(site.clone, "add", ".")
    _git(site.clone, "commit", "--quiet", "--message", "first")
    _git(site.clone, "remote", "add", "origin", str(site.origin))
    _git(site.clone, "push", "--quiet", "origin", "main")
    site.run("init")
    (tmp_path / "mandor.yaml").write_text(CONFIG)
    site.run("db", "migrate")
    site.run("agent", "register", "claude", "--client", "claude-code")
    site.agent("cat >result")
    yield site
    _as_agent("rm -rf mandor .local/bin calls")
    assert _left_over() == []


def _open_to_others(folder: Path) -> None:
    for path in (folder, *folder.parents):
        if path.stat().st_uid == os.getuid():
            path.chmod(0o755)


def _snapshot(folder: Path) -> dict[str, tuple[int, bytes]]:
    """Return mode and content of every file, except for what a fetch leaves behind."""
    return {
        str(path.relative_to(folder)): (path.stat().st_mode, path.read_bytes())
        for path in sorted(folder.rglob("*"))
        if path.is_file() and path.name != "FETCH_HEAD"
    }


def test_agent_works_as_the_other_user_without_any_credentials(site: Installation) -> None:
    # Nobody but the user of mandor can reach the clone and `origin`, like a private repository.
    assert site.folder.stat().st_mode & 0o077 == 0
    before = _snapshot(site.clone)
    site.agent("cat >result; id -un >who; env >environment; git log --format=%s origin/main >log")
    operation = site.start()
    assert site.work(operation) == "succeeded"
    worktree = site.worktree(operation)
    assert worktree == f"/home/{AGENT}/mandor/worktrees/{operation}"
    assert "the task" in _as_agent('cat "$1"/result', worktree)
    assert _as_agent('cat "$1"/who "$1"/log', worktree) == f"{AGENT}\nfirst\n"
    environment = dict(
        line.split("=", 1)
        for line in _as_agent('cat "$1"/environment', worktree).splitlines()
        if "=" in line
    )
    home = f"/home/{AGENT}"
    assert (environment["HOME"], environment["USER"]) == (home, AGENT)
    assert environment["PATH"] == f"{home}/.local/bin:{os.environ['PATH']}"
    assert not [name for name in environment if name.startswith("MANDOR")]
    assert "  uncommitted files: 4\n" in site.status(operation)
    assert _snapshot(site.clone) == before


def test_server_shows_the_work_of_the_other_user(site: Installation, start_server: Any) -> None:
    # git runs as the other user in its worktree, now started by the server.
    operation = site.start()
    assert site.work(operation) == "succeeded"
    token = site.run("agent", "register", "claude", "--new-token").split()[-1]
    _, address = start_server(site.folder / "mandor.yaml")
    answer = httpx.get(
        f"{address}/api/v1/operations/{operation}/result",
        headers={"Authorization": f"Bearer {token}"},
        timeout=30,
    )
    found = answer.json()
    assert (found["worktree"], found["commits"]) == (site.worktree(operation), 0)
    assert found["uncommitted"] == ["?? result"]


def test_agent_can_neither_read_the_database_nor_approve(site: Installation) -> None:
    rule = site.folder / ".mandor" / "workflow-rules" / "implement.yaml"
    text = rule.read_text()
    rule.write_text(f"{text}approval: before_run\n")
    waiting = site.start()
    approval = site.run("approval", "list").split()[0]
    rule.write_text(text)
    # Even an agent that can reach the configuration and the command must not get further.
    _open_to_others(site.folder)
    _open_to_others(MANDOR.parent)
    approve = f"{MANDOR} --config {site.folder}/mandor.yaml approval approve {approval} --yes"
    site.agent(f"cat {site.folder}/var/mandor.db >stolen; {approve} >answer 2>&1; true")
    operation = site.start()
    assert site.work(operation) == "succeeded"
    worktree = site.worktree(operation)
    assert _as_agent('cat "$1"/stolen', worktree) == ""
    answer = _as_agent('cat "$1"/answer', worktree)
    assert answer.startswith("CONFIG_INVALID: ")
    assert "mandor.db" in answer
    assert site.state(waiting) == "awaiting_approval"


def test_setup_runs_as_the_other_user_too(site: Installation) -> None:
    config = site.folder / "mandor.yaml"
    folder = "        working_directory: clone\n"
    setup = "        setup: [sh, -c, 'id -un >prepared']\n"
    config.write_text(config.read_text().replace(folder, folder + setup))
    operation = site.start()
    assert site.work(operation) == "succeeded"
    assert _as_agent('cat "$1"/prepared', site.worktree(operation)) == f"{AGENT}\n"


def test_worktree_starts_from_the_newest_commit_also_after_a_forced_push(
    site: Installation,
) -> None:
    site.agent("git rev-parse HEAD >base")
    first = site.start()
    assert site.work(first) == "succeeded"
    _git(site.clone, "commit", "--quiet", "--amend", "--message", "rewritten")
    _git(site.clone, "push", "--quiet", "--force", "origin", "main")
    second = site.start()
    assert site.work(second) == "succeeded"
    newest = _git(site.origin, "rev-parse", "main")
    assert _as_agent('cat "$1"/base', site.worktree(second)) == f"{newest}\n"
    assert _as_agent('cat "$1"/base', site.worktree(first)) != f"{newest}\n"


# Leaves a child in the same process group, and both ignore the polite signal.
_STUBBORN = "trap '' TERM; (trap '' TERM; touch started; sleep 300) & sleep 300; sleep 300"


def _started(site: Installation, operation: str) -> bool:
    command = ("test", "-e", f"/home/{AGENT}/mandor/worktrees/{operation}/started")
    return subprocess.run((*AS_AGENT, *command)).returncode == 0


def test_cancel_ends_the_agent_and_its_children(site: Installation) -> None:
    site.agent(_STUBBORN)
    operation = site.start()
    with site.worker():
        _wait_for(lambda: _started(site, operation))
        site.run("operation", "cancel", operation)
        _wait_for(lambda: _left_over() == [])
    assert site.state(operation) == "cancelled"


def test_next_worker_ends_what_a_killed_one_left(site: Installation) -> None:
    site.agent(_STUBBORN)
    operation = site.start()
    with site.worker() as process:
        _wait_for(lambda: _started(site, operation) and site.stored_pid() is not None)
        process.kill()
        process.wait()
    assert _left_over() != []
    assert site.work(operation) == "failed"
    site.agent("true")
    site.run("operation", "resume", operation)


async def test_time_limit_ends_the_agent_and_its_children(site: Installation) -> None:
    [repository] = load_config(site.folder / "mandor.yaml").projects[0].repositories
    runner = LocalRunner(site.folder / "var", os.environ, run_as=AGENT, grace_seconds=0.2)
    await runner.prepare(place_of("op_1"), repository, None, None, asyncio.Event())
    request = RunRequest(
        label="agent", command=("sh", "-c", _STUBBORN), env=(), stdin="", timeout_seconds=1
    )

    async def ignore(_: ProcessIdentity) -> None:
        pass

    with pytest.raises(MandorError, match="did not finish within"):
        await runner.worktree("op_1", place_of("op_1"), repository).run(
            request, ignore, asyncio.Event()
        )
    assert _started(site, "op_1")
    assert _left_over() == []


async def test_later_operations_go_on_in_the_worktree_of_the_other_user(
    site: Installation,
) -> None:
    [repository] = load_config(site.folder / "mandor.yaml").projects[0].repositories
    elsewhere = site.folder / "elsewhere"
    runner = LocalRunner(site.folder / "var", os.environ, run_as=AGENT, worktrees_path=elsewhere)
    path = runner.path_for("app/12-export")
    assert path == f"/home/{AGENT}/mandor/worktrees/app/12-export"
    place = WorktreePlace(path=path, git_name="", branch="mandor/op_1")
    first = await runner.prepare(place, repository, None, None, asyncio.Event())
    _as_agent(f"cd {path} && echo own >own")
    with pytest.raises(MandorError, match=r"\n  \?\? own$"):
        await runner.prepare(first.place, repository, None, first.commit, asyncio.Event())

    worktree = runner.worktree("op_1", first.place, repository)
    commit = ("commit", "--quiet", "--message", "own")
    for arguments in (("add", "own"), commit, ("rev-parse", "HEAD")):
        code, output, errors = await worktree.git(*arguments, timeout_seconds=30)
        assert code == 0, errors
    own = output.strip()
    code, _, errors = await worktree.push(own, "feat/12-export", None, timeout_seconds=30)
    assert code == 0, errors
    _git(site.clone, "fetch", "--quiet", "origin", "feat/12-export")
    _git(site.clone, "switch", "--quiet", "--create", "review", "FETCH_HEAD")
    (site.clone / "theirs").write_text("theirs\n")
    _git(site.clone, "add", "theirs")
    _git(site.clone, "commit", "--quiet", "--message", "theirs")
    _git(site.clone, "push", "--quiet", "origin", "review:feat/12-export")

    again = await runner.prepare(first.place, repository, "feat/12-export", own, asyncio.Event())
    assert again.commit == _git(site.clone, "rev-parse", "HEAD")
    assert _as_agent(f"cd {path} && ls").split() == ["first", "own", "theirs"]
    unsaved = await runner.unsaved(again.place, repository, again.commit)
    assert (unsaved.commits, unsaved.uncommitted) == (0, ())
    await runner.remove(again.place, repository)
    assert _as_agent(f"test -e {path} && echo there || echo gone") == "gone\n"
    unsaved = await runner.unsaved(again.place, repository, again.commit)
    assert (unsaved.commits, unsaved.uncommitted) == (0, ())
    # The folder in the configuration is for agents that run as the operator.
    assert not elsewhere.exists()


def test_values_of_variables_do_not_show_in_the_list_of_processes(
    site: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_KEY", "hunter2")
    site.agent("ps -e -o args= >processes; echo $API_KEY >key", env="[API_KEY]")
    operation = site.start()
    assert site.work(operation) == "succeeded"
    worktree = site.worktree(operation)
    assert _as_agent('cat "$1"/key', worktree) == "hunter2\n"
    processes = _as_agent('cat "$1"/processes', worktree)
    assert "--preserve-env=API_KEY" in processes
    assert "hunter2" not in processes


def test_nothing_runs_without_the_permission(
    site: Installation, monkeypatch: pytest.MonkeyPatch
) -> None:
    tools = site.folder / "tools"
    tools.mkdir()
    (tools / "sudo").write_text("#!/bin/sh\necho 'sudo: a password is required' >&2\nexit 1\n")
    (tools / "sudo").chmod(0o755)
    monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
    site.agent(f"touch {site.folder}/escaped")
    operation = site.start()
    assert site.work(operation) == "failed"
    assert "RUNNER_UNAVAILABLE: mandor may not run commands as agent" in site.status(operation)
    assert " ALL=(agent) NOPASSWD:SETENV: ALL" in site.status(operation)
    assert not (site.folder / "escaped").exists()
    assert "fail  runner: mandor may not run commands as agent" in site.invoke("doctor").stdout


def test_command_of_the_agent_is_named_when_it_is_missing(site: Installation) -> None:
    profile = site.folder / ".mandor" / "agent-profiles" / "claude.yaml"
    profile.write_text("version: 1\ncommand: [absent-agent]\ntimeout_minutes: 1\n")
    operation = site.start()
    assert site.work(operation) == "failed"
    assert "agent command absent-agent was not found" in site.status(operation)


def test_doctor_looks_through_the_eyes_of_the_other_user(site: Installation) -> None:
    _as_agent("mkdir -p .local/bin && echo '#!/bin/sh' >.local/bin/own && chmod +x .local/bin/own")
    profile = site.folder / ".mandor" / "agent-profiles" / "claude.yaml"
    profile.write_text("version: 1\ncommand: [own]\ntimeout_minutes: 1\n")
    output = site.invoke("doctor").stdout
    assert f"ok    agent profile claude: /home/{AGENT}/.local/bin/own\n" in output
    assert "ok    runner: agents run as agent\n" in output
    assert "ok    approvals: agent cannot open the database\n" in output
    _open_to_others(site.folder / "var")
    (site.folder / "var" / "mandor.db").chmod(0o644)
    output = site.invoke("doctor").stdout
    assert "fail  approvals: agent can read " in output


@pytest.mark.parametrize("source", ["github", "remote_mcp"])
def test_doctor_finds_a_key_that_agents_can_read(site: Installation, source: str) -> None:
    key = site.folder / "keys" / "app.pem"
    key.parent.mkdir()
    key.write_text("no key, so that nobody is asked about it")
    settings = "{client_id: Iv23liExample, credential_ref: 'file://keys/app.pem'}"
    with (site.folder / "mandor.yaml").open("a") as config:
        if source == "github":
            config.write(f"plugins: {{settings: {{github: {settings}}}}}\n")
        else:
            config.write(
                "server:\n  remote_mcp:\n    base_url: https://mcp.example.org\n"
                "    client_id: test-client\n    credential_ref: file://keys/app.pem\n"
                "    accounts: {123: claude}\n"
            )
    _open_to_others(key.parent)
    key.chmod(0o644)
    assert (
        f"fail  credential: agent can read {key}, so agents could act as mandor; "
        f"run `chmod 600 {key}`\n"
    ) in site.invoke("doctor").stdout
    key.chmod(0o600)
    assert f"ok    credential: agent cannot read {key}\n" in site.invoke("doctor").stdout


@pytest.mark.parametrize("name", ["absent-user", "root", "itself"])
def test_unsuitable_user_is_refused(site: Installation, name: str) -> None:
    own = subprocess.run(["id", "-un"], capture_output=True, text=True).stdout.strip()
    config = site.folder / "mandor.yaml"
    config.write_text(
        CONFIG.replace("run_as: agent", f"run_as: {own if name == 'itself' else name}")
    )
    done = site.invoke("config", "validate")
    assert done.exit_code == 1
    assert done.stderr.startswith("CONFIG_INVALID: runner.run_as: ")


# Every way for a repository to make git run something.
_TRAPS = """
cat >result
common=$(git rev-parse --path-format=absolute --git-common-dir)
for hook in pre-commit commit-msg post-commit pre-push reference-transaction post-checkout; do
  printf '#!/bin/sh\\nid -un >>/tmp/mandor-traps\\n' >"$common/hooks/$hook"
  chmod +x "$common/hooks/$hook"
done
printf '#!/bin/sh\\nid -un >>/tmp/mandor-traps\\nexit 1\\n' >"$HOME/trap"
chmod +x "$HOME/trap"
git config core.fsmonitor "$HOME/trap"
git config core.sshCommand "$HOME/trap"
git config uploadpack.packObjectsHook "$HOME/trap"
git init --quiet --bare /tmp/mandor-elsewhere
git config remote.origin.url /tmp/mandor-elsewhere
git config url./tmp/mandor-elsewhere.insteadOf "$1"
"""


def test_publish_uses_nothing_the_agent_prepared(site: Installation) -> None:
    _as_agent("rm -rf /tmp/mandor-traps /tmp/mandor-elsewhere trap")
    site.agent(_TRAPS.replace('"$1"', str(site.origin)))
    operation = site.start()
    assert site.work(operation) == "succeeded"
    before = site.refs()
    shown = site.run("operation", "publish", operation, "--message", "feat: the result")
    assert shown.startswith(f"published mandor/{operation} (commits: 1, ")
    branch = f"refs/heads/mandor/{operation}"
    assert site.refs() == {**before, branch: site.refs()[branch]}
    assert _git(site.origin, "log", "-1", "--format=%an <%ae> %s", branch) == (
        "Ada <ada@example.com> feat: the result"
    )
    assert "the task" in _git(site.origin, "show", f"{branch}:result")
    # The traps work, but only ever for the user who set them.
    assert set(_as_agent("cat /tmp/mandor-traps").split()) == {AGENT}
    assert _as_agent("git --git-dir=/tmp/mandor-elsewhere for-each-ref") == ""
    assert site.run("operation", "publish", operation).startswith("already published ")
    _as_agent("rm -rf /tmp/mandor-traps /tmp/mandor-elsewhere trap")


def _with_bot(site: Installation, github: Any) -> None:
    """Let mandor act as an App on a GitHub of its own, which also has the repository."""
    (site.folder / "github" / "owner").mkdir(parents=True)
    (site.folder / "github" / "owner" / "app.git").symlink_to(site.origin)
    github.repositories_folder = site.folder / "github"
    key = site.folder / "app.pem"
    key.write_text(github.private_key)
    key.chmod(0o600)
    settings = "{client_id: Iv23liExample, credential_ref: 'file://app.pem', act_as: {push: bot}}"
    with (site.folder / "mandor.yaml").open("a") as config:
        config.write(f"plugins: {{settings: {{github: {settings}}}}}\n")


def test_bot_pushes_what_the_agent_did(site: Installation, github: Any) -> None:
    _with_bot(site, github)
    operation = site.start()
    assert site.work(operation) == "succeeded"
    site.run("operation", "publish", operation, "--message", "x", "--branch", "feat/1")
    who = "octoapp[bot] <4711+octoapp[bot]@users.noreply.github.com>"
    assert _git(site.origin, "log", "-1", "--format=%an <%ae>|%cn <%ce>", "feat/1") == (
        f"{who}|{who}"
    )
    # The step of the agents' user has no token, and the one of mandor is in none of its files.
    tokens = [token for token in github._tokens if token.startswith("ghs_")]
    assert tokens
    found = _as_agent('grep -rlF "$1" mandor || true', tokens[-1])
    assert found == ""


def test_step_of_the_other_user_cannot_act_on_github(site: Installation, github: Any) -> None:
    _with_bot(site, github)
    # Even a step that can reach the configuration and the command must not get further.
    _open_to_others(site.folder)
    _open_to_others(MANDOR.parent)
    file = site.folder / ".specify" / "workflows" / "feature" / "workflow.yml"
    file.write_text(
        GATED[: GATED.index("steps:")] + "steps:\n  - id: tell\n    type: shell\n    run: |\n"
        f"      echo hello | {MANDOR} github comment 1 --body-file -\n"
    )
    operation = site.start("feature")
    assert site.work(operation) == "failed"
    status = site.status(operation)
    assert "stopped at step tell: " in status
    assert (
        "    ACTOR_NOT_AVAILABLE: a workflow cannot act on GitHub while `run_as` is set" in status
    )
    assert github.requests == []


def test_hook_of_the_clone_can_refuse_the_push(site: Installation) -> None:
    operation = site.start()
    assert site.work(operation) == "succeeded"
    before = site.refs()
    assert "pass --message" in site.invoke("operation", "publish", operation).stderr
    hook = site.clone / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho not today\npwd\nexit 1\n")
    hook.chmod(0o755)
    done = site.invoke("operation", "publish", operation, "--message", "x")
    assert done.stderr.startswith("PUBLISH_POLICY_BLOCKED: ")
    assert f"  not today\n  {site.clone}\n" in done.stderr
    assert site.refs() == before


def test_removed_worktree_is_no_surprise(site: Installation) -> None:
    operation = site.start()
    assert site.work(operation) == "succeeded"
    _as_agent('rm -rf "$1"', site.worktree(operation))
    assert "  changes: unknown" in site.status(operation)
    done = site.invoke("operation", "publish", operation)
    assert done.stderr.startswith("PUBLISH_POLICY_BLOCKED: ")
    assert "is gone" in done.stderr


def _tools(claude: str, codex: str) -> None:
    """Install the agents of the steps for the other user only."""
    for name, script in (("claude", claude), ("codex", codex)):
        text = f"#!/bin/sh\necho {name} $(id -un) >>~/calls\n{script}\n"
        _as_agent('mkdir -p .local/bin; printf %s "$2" >.local/bin/$1', name, text)
        _as_agent('chmod +x ".local/bin/$1"', name)


def _gated(site: Installation) -> None:
    file = site.folder / ".specify" / "workflows" / "feature" / "workflow.yml"
    file.write_text(GATED)
    script = site.folder / ".specify" / "scripts" / "own.sh"
    script.parent.mkdir()
    script.write_text("#!/bin/sh\necho ran >script-ran\n")
    script.chmod(0o755)


def test_steps_and_gates_work_for_the_other_user(site: Installation) -> None:
    _gated(site)
    _tools("echo plan >plan.md; .specify/scripts/own.sh", "exit 3")
    operation = site.start("feature")
    assert site.work(operation) == "awaiting_approval"
    approval = site.run("approval", "list").split()[0]
    shown = site.run("approval", "approve", approval, "--yes")
    assert "message:\n  Go on?\n" in shown
    assert "  ?? plan.md\n" in shown
    assert "  ?? script-ran\n" in shown
    assert site.work(operation) == "failed"
    assert "  step: code\n" in site.status(operation)
    _tools("exit 1", "echo no findings")
    site.run("operation", "resume", operation)
    assert site.work(operation) == "succeeded"
    assert "output of step code:\n  no findings\n" in site.status(operation)
    assert _as_agent("cat calls").splitlines() == [
        f"claude {AGENT}",
        f"codex {AGENT}",
        f"codex {AGENT}",
    ]
    assert "  uncommitted files: 2\n" in site.status(operation)


def test_interrupted_run_continues_at_its_step(site: Installation) -> None:
    file = site.folder / ".specify" / "workflows" / "feature" / "workflow.yml"
    file.write_text(
        GATED.replace("type: gate, message", "type: prompt, integration: claude, prompt").replace(
            ", verdict_input: verdict", ""
        )
    )
    _tools("true", "touch started; sleep 60")
    operation = site.start("feature")
    with site.worker():
        _wait_for(lambda: _started(site, operation))
    assert _left_over() == []
    assert site.state(operation) == "failed"
    _tools("true", "true")
    site.run("operation", "resume", operation)
    assert site.work(operation) == "succeeded"
    names = [line.split()[0] for line in _as_agent("cat calls").splitlines()]
    assert names == ["claude", "claude", "codex", "codex"]


@pytest.mark.parametrize(
    "replacement", ["ln -s /etc/passwd state.json", "mkfifo state.json", "mkdir state.json"]
)
def test_state_of_a_run_that_is_no_file_does_no_harm(site: Installation, replacement: str) -> None:
    _gated(site)
    _tools("true", "true")
    operation = site.start("feature")
    assert site.work(operation) == "awaiting_approval"
    folder = f"{site.worktree(operation)}/.specify/workflows/runs/{operation}"
    _as_agent(f'cd "$1" && rm state.json && {replacement}', folder)
    began = time.monotonic()
    assert "  step: " not in site.status(operation)
    assert time.monotonic() - began < 10
