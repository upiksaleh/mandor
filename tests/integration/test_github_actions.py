"""What `mandor github` does for a workflow and for an operator, and what is known about it."""

import asyncio
import os
import re
import sqlite3
import subprocess
from collections.abc import Callable
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest
from fake_github import CLIENT_ID, TOKEN, Access
from places import RULES, begin
from typer.testing import CliRunner

from mandor.app import current_os_user
from mandor.cli.main import app
from mandor.config.loader import load_config
from mandor.core.clock import SystemClock
from mandor.core.ids import RandomIdGenerator
from mandor.plugins.local_runner.runner import LocalRunner
from mandor.storage.database import open_engine
from mandor.storage.unit_of_work import SqlUnitOfWork
from mandor.worker.leases import OperationLeases

CONFIG = f"""\
version: 1
plugins:
  settings:
    github:
      client_id: {CLIENT_ID}
      credential_ref: file://app.pem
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

ISSUES = "/repos/owner/app/issues"
PULLS = "/repos/owner/app/pulls"
SECRET_WORDS = "words that belong to nobody else"


def _git(folder: Path, *arguments: str) -> str:
    done = subprocess.run(["git", *arguments], cwd=folder, capture_output=True, text=True)
    assert done.returncode == 0, done.stderr
    return done.stdout.strip()


class Site:
    """An installation whose repository is on a GitHub of its own, also for git."""

    def __init__(self, folder: Path, github: Any, monkeypatch: pytest.MonkeyPatch) -> None:
        self.folder = folder
        self.github = github
        self.clone = folder / "clone"
        self.origin = folder / "github" / "owner" / "app.git"
        self.config_file = folder / "mandor.yaml"
        self.monkeypatch = monkeypatch
        github.repositories_folder = folder / "github"
        _git(folder, "init", "--quiet", "--bare", "--initial-branch=main", str(self.origin))
        _git(folder, "init", "--quiet", "--initial-branch=main", "clone")
        for name, value in (
            ("user.name", "Ada"),
            ("user.email", "ada@example.com"),
            ("commit.gpgsign", "false"),
        ):
            _git(self.clone, "config", name, value)
        _git(self.clone, "commit", "--quiet", "--allow-empty", "--message", "first")
        _git(self.clone, "remote", "add", "origin", str(self.origin))
        _git(self.clone, "push", "--quiet", "origin", "main")
        (folder / "app.pem").write_text(github.private_key)
        tools = folder / "tools"
        tools.mkdir()
        (tools / "gh").write_text(f"#!/bin/sh\necho {TOKEN}\n")
        (tools / "gh").chmod(0o755)
        monkeypatch.setenv("PATH", f"{tools}:{os.environ['PATH']}")
        self.run("init")
        self.config_file.write_text(CONFIG)
        self.run("db", "migrate")
        self.run("agent", "register", "claude", "--client", "claude-code")

    def invoke(self, *arguments: str, stdin: str | None = None) -> Any:
        command = ["--config", str(self.config_file), *arguments]
        return CliRunner().invoke(app, command, input=stdin)

    def run(self, *arguments: str, stdin: str | None = None) -> str:
        result = self.invoke(*arguments, stdin=stdin)
        assert (result.exit_code, result.stderr) == (0, ""), result.output
        return result.stdout

    def refused(self, code: str, *arguments: str, stdin: str | None = None) -> str:
        result = self.invoke(*arguments, stdin=stdin)
        assert result.exit_code == 1, result.output
        assert result.stderr.startswith(f"{code}: "), result.stderr
        assert result.stdout == ""
        return result.stderr

    def configure(self, old: str, new: str) -> None:
        text = self.config_file.read_text()
        assert old in text
        self.config_file.write_text(text.replace(old, new))

    def enter_workflow(self) -> str:
        """Let the commands that follow run as steps of an operation, and return its ID."""
        run = ("workflow", "run", "implement", "--project", "example", "--input", "task=x")
        operation = self.run(*run).strip()

        async def start() -> None:
            config = load_config(self.config_file)
            engine = open_engine(config.database_path)
            runner = LocalRunner(config.data_path, os.environ)
            leases = OperationLeases(
                partial(SqlUnitOfWork, engine),
                SystemClock(),
                RandomIdGenerator(),
                requester="tester",
                runner=runner,
                rules=RULES,
            )
            await begin(leases, runner)
            await engine.dispose()

        asyncio.run(start())
        self.monkeypatch.setenv("MANDOR_OPERATION", operation)
        return operation

    def worktree(self, operation: str) -> Path:
        return self.folder / "var" / "worktrees" / operation

    def pr(self, *options: str, branch: str = "feat/1-export") -> str:
        given = ("--title", "feat: export", "--body-file", "-", "--branch", branch, *options)
        return self.run("github", "pr", *given, stdin="Done.").strip()

    def refs(self) -> dict[str, str]:
        lines = _git(self.origin, "for-each-ref", "--format=%(refname:short) %(objectname)")
        return dict(line.split() for line in lines.splitlines())

    def query(self, statement: str) -> list[Any]:
        path = self.folder / "var" / "mandor.db"
        with closing(sqlite3.connect(path)) as database, database:
            return database.execute(statement).fetchall()

    def steps(self, operation: str) -> list[tuple[str, str]]:
        """Return each step of the audit log with its actor."""
        audit = self.run("audit", "show", operation)
        found = re.findall(r"^\S+  (\w+ \w+), requested by \S+\n((?:    .*\n)*)", audit, re.M)
        actors = [re.search(r"actor: (.*)", details) for _, details in found]
        return [
            (step, actor[1] if actor else "")
            for (step, _), actor in zip(found, actors, strict=True)
        ]


@pytest.fixture
def site(tmp_path: Path, github: Any, monkeypatch: pytest.MonkeyPatch) -> Site:
    return Site(tmp_path, github, monkeypatch)


def _make(site: Site, kind: str, *options: str) -> str:
    """Make something with the title and text a step would give, and return its address."""
    if kind == "pr":
        title = ("--title", SECRET_WORDS, "--branch", "feat/1-export")
    else:
        title = ("--title", SECRET_WORDS) if kind == "issue" else ("1",)
    return site.run("github", kind, *title, "--body-file", "-", *options, stdin=SECRET_WORDS)


def _made(site: Site, kind: str) -> list[dict[str, Any]]:
    if kind == "comment":
        return site.github.comments.get(("owner/app", 1), [])
    items = site.github.items.get("owner/app", [])
    return [item for item in items[1:] if ("head" in item) == (kind == "pr")]


KINDS = ("issue", "comment", "pr")
PATHS = {"issue": ISSUES, "comment": f"{ISSUES}/1/comments", "pr": PULLS}


@pytest.fixture
def operation(site: Site) -> str:
    """An operation at work in a worktree with one new file, for the only issue there is."""
    site.github.add_issue("owner/app", Access("reporter"))
    operation = site.enter_workflow()
    (site.worktree(operation) / "new").write_text("new\n")
    return operation


# Who did it


@pytest.mark.parametrize("kind", KINDS)
@pytest.mark.parametrize("identity", ["bot", "user", "user-bot"])
def test_actor_in_the_audit_is_the_author_on_github(
    site: Site, operation: str, kind: str, identity: str
) -> None:
    if identity == "user-bot":
        shown = site.run("github", "login")
        assert shown.splitlines() == [
            f"Open {site.github.url}login/device and enter the code WDJB-MJHT",
            "logged in; user-bot acts as github:octocat via octoapp",
        ]
    _make(site, kind, "--as", identity)
    [made] = _made(site, kind)
    author = made["user"]["login"]
    # GitHub does not tell for a pull request.
    via = " via octoapp" if identity == "user-bot" else ""
    if kind != "pr" and via:
        assert made["performed_via_github_app"]["slug"] == "octoapp"
    name = "pull_request" if kind == "pr" else kind
    steps = site.steps(operation)
    assert (f"create_{name} started", f"github:{author}{via}") in steps
    assert steps[-1] == (f"create_{name} succeeded", f"github:{author}{via}")


@pytest.mark.parametrize("kind", KINDS)
def test_audit_tells_where_it_is_and_not_what_it_says(
    site: Site, operation: str, kind: str
) -> None:
    address = _make(site, kind).strip()
    audit = site.run("audit", "show", operation)
    assert f"summary: {address}\n" in audit
    assert "    agent: claude\n    runner: local\n" in audit
    assert "    policy: a step of its workflow asked for it\n" in audit
    assert SECRET_WORDS not in audit
    tables = [name for (name,) in site.query("SELECT name FROM sqlite_master WHERE type = 'table'")]
    found = [name for name in tables if SECRET_WORDS in str(site.query(f"SELECT * FROM {name}"))]
    # A pull request is a work item from now on, and those are known by their title.
    assert found == (["work_items"] if kind == "pr" else [])


def test_missing_login_stops_only_the_action_that_needs_it(site: Site, operation: str) -> None:
    arguments = ("github", "comment", "1", "--body-file", "-", "--as", "user-bot")
    message = site.refused("ACTOR_NOT_AVAILABLE", *arguments, stdin="On it.")
    assert "run `mandor github login`" in message
    assert _made(site, "comment") == []
    assert ("create_comment failed", "") in site.steps(operation)
    assert _make(site, "comment")


# Once, and only once


@pytest.mark.parametrize("kind", KINDS)
def test_answer_that_got_lost_leads_to_no_second_one(site: Site, operation: str, kind: str) -> None:
    site.github.lost = [("POST", PATHS[kind])]
    address = _make(site, kind).strip()
    assert site.github.lost == []
    [made] = _made(site, kind)
    assert made["html_url"] == address


@pytest.mark.parametrize("kind", KINDS)
def test_request_that_got_lost_is_sent_again(site: Site, operation: str, kind: str) -> None:
    site.github.answer("POST", PATHS[kind], 502)
    arrivals = 0

    def arrive() -> None:
        nonlocal arrivals
        arrivals += 1
        if arrivals == 3:
            del site.github.answers["POST", PATHS[kind]]
        site.github.before["POST", PATHS[kind]] = arrive

    site.github.before["POST", PATHS[kind]] = arrive
    _make(site, kind)
    assert (arrivals, len(_made(site, kind))) == (3, 1)


@pytest.mark.parametrize("kind", KINDS)
def test_step_that_is_repeated_gets_the_same_address(site: Site, operation: str, kind: str) -> None:
    first = _make(site, kind)
    before = len(site.github.requests)
    assert _make(site, kind) == first
    assert len(_made(site, kind)) == 1
    assert site.github.requests[before:] == []


@pytest.mark.parametrize("kind", KINDS)
def test_step_that_was_killed_finds_what_it_made(site: Site, operation: str, kind: str) -> None:
    """The process ends after GitHub has made it, and before mandor has stored that."""
    arguments = {
        "issue": ("--title", SECRET_WORDS),
        "comment": ("1",),
        "pr": ("--title", SECRET_WORDS, "--branch", "feat/1-export"),
    }[kind]
    command = ("--config", str(site.config_file), "github", kind, *arguments, "--body-file", "-")
    process = subprocess.Popen(
        site.github.command(*command), stdin=subprocess.PIPE, stdout=subprocess.PIPE
    )
    site.github.after["POST", PATHS[kind]] = process.kill
    output, _ = process.communicate(SECRET_WORDS.encode(), timeout=30)
    assert (process.returncode, output) == (-9, b"")
    [made] = _made(site, kind)
    assert _make(site, kind).strip() == made["html_url"]
    assert len(_made(site, kind)) == 1


def test_other_words_are_another_comment(site: Site, operation: str) -> None:
    for words in ("one", "two", "one"):
        site.run("github", "comment", "1", "--body-file", "-", stdin=words)
    bodies = [made["body"].splitlines()[0] for made in _made(site, "comment")]
    assert bodies == ["one", "two"]


def test_rate_limit_is_not_worth_waiting_for(site: Site, operation: str) -> None:
    limit = {"x_ratelimit_remaining": "0", "x_ratelimit_reset": "4000000000"}
    site.github.answer("POST", PATHS["comment"], 403, {"message": "limit"}, **limit)
    arguments = ("github", "comment", "1", "--body-file", "-")
    message = site.refused("RESOURCE_PROVIDER_UNAVAILABLE", *arguments, stdin="x")
    assert "2096-10-02T07:06:40+00:00" in message
    asked = [found for found in site.github.requests if found.path == PATHS["comment"]]
    assert len(asked) == 1


# Inside and outside of a workflow


def test_outside_a_workflow_the_project_has_to_be_named(site: Site) -> None:
    site.github.add_issue("owner/app", Access("reporter"))
    arguments = ("github", "comment", "1", "--body-file", "-")
    message = site.refused("PROJECT_CONTEXT_REQUIRED", *arguments, stdin="x")
    assert "--project" in message
    assert site.github.requests == []
    for _ in range(2):
        site.run(*arguments, "--project", "example", stdin="Hello")
    # An operator who asks twice wants it twice.
    first, second = _made(site, "comment")
    key = re.findall(r"<!-- mandor:(act_\w+) -->", second["body"])[0]
    assert key not in first["body"]
    audit = site.run("audit", "show", key)
    assert f"create_comment succeeded, requested by {current_os_user()}\n" in audit
    assert "    policy: asked for by an operator\n" in audit


def test_workflow_cannot_choose_another_repository(site: Site, operation: str) -> None:
    arguments = ("github", "comment", "1", "--body-file", "-", "--project", "example")
    result = site.invoke(*arguments, stdin="x")
    assert result.exit_code == 2
    assert "a workflow acts in the repository of its operation" in result.stderr
    assert _made(site, "comment") == []


def test_workflow_of_agents_with_a_user_of_their_own_cannot_act(site: Site, operation: str) -> None:
    site.configure("projects:", "runner: {run_as: nobody}\nprojects:")
    # As in such a workflow, where the database cannot be opened either.
    database = site.folder / "var" / "mandor.db"
    database.chmod(0)
    arguments = ("github", "comment", "1", "--body-file", "-")
    message = site.refused("ACTOR_NOT_AVAILABLE", *arguments, stdin="x")
    assert "`run_as`" in message
    database.chmod(0o600)
    site.monkeypatch.delenv("MANDOR_OPERATION")
    site.run(*arguments, "--project", "example", stdin="x")


@pytest.mark.parametrize("kind", KINDS)
def test_cancelled_operation_does_nothing_more(site: Site, operation: str, kind: str) -> None:
    before = site.refs()
    site.run("operation", "cancel", operation)
    number = ("1",) if kind == "comment" else ("--title", "x")
    arguments = ("github", kind, *number, "--body-file", "-")
    message = site.refused("PUBLISH_POLICY_BLOCKED", *arguments, stdin="x")
    assert f"operation {operation} is cancelled" in message
    assert _made(site, kind) == []
    assert site.refs() == before


def test_unknown_operation_is_reported(site: Site) -> None:
    site.monkeypatch.setenv("MANDOR_OPERATION", "op_absent")
    arguments = ("github", "comment", "1", "--body-file", "-")
    site.refused("OPERATION_NOT_FOUND", *arguments, stdin="x")


def test_empty_comment_and_unreadable_text_are_refused(site: Site, operation: str) -> None:
    result = site.invoke("github", "comment", "1", "--body-file", "-", stdin=" \n")
    assert (result.exit_code, "the comment is empty" in result.stderr) == (2, True)
    result = site.invoke("github", "comment", "1", "--body-file", "absent")
    assert (result.exit_code, "cannot read absent" in result.stderr) == (2, True)
    assert _made(site, "comment") == []


def test_issue_gets_its_labels(site: Site, operation: str) -> None:
    file = site.folder / "text"
    file.write_text("From a file.\n")
    options = ("--title", "Two labels", "--label", "bug", "--label", "ready-dev")
    address = site.run("github", "issue", *options, "--body-file", str(file))
    assert address == "https://github.com/owner/app/issues/2\n"
    [issue] = _made(site, "issue")
    assert [label["name"] for label in issue["labels"]] == ["bug", "ready-dev"]
    assert issue["body"].startswith("From a file.\n")


def test_review_is_printed_for_the_next_step(site: Site, operation: str) -> None:
    site.pr()
    site.refused("RESOURCE_NOT_FOUND", "github", "review", "2")
    site.github.add_review(
        "owner/app",
        2,
        "Please \x1b[31mlimit\x07 it.",
        {"path": "new", "line": 1, "body": "at most 3\nletters"},
        {"path": "README.md", "body": "say so"},
    )
    assert site.run("github", "review", "2") == (
        "Please [31mlimit it.\n\nnew:1: at most 3\nletters\n\nREADME.md: say so\n"
    )


# From the work of an operation to a pull request


def test_pull_request_holds_the_work_of_the_operation(site: Site, operation: str) -> None:
    before = site.refs()
    address = site.pr("--closes", "1")
    assert address == "https://github.com/owner/app/pull/2"
    commit = _git(site.worktree(operation), "rev-parse", "HEAD")
    assert site.refs() == {**before, "feat/1-export": commit}
    shown = _git(site.origin, "show", "--format=%an <%ae> %s", "--name-only", commit)
    assert shown.splitlines() == ["Ada <ada@example.com> feat: export", "", "new"]
    [pull] = _made(site, "pr")
    assert (pull["title"], pull["body"]) == ("feat: export", "Closes #1\n\nDone.")
    assert (pull["head"]["ref"], pull["base"]["ref"], pull["draft"]) == (
        "feat/1-export",
        "main",
        False,
    )
    assert f"  pull request: {address}\n" in site.run("operation", "status", operation)
    assert site.steps(operation)[-3:] == [
        ("publish_operation succeeded", f"the git credentials of {current_os_user()}"),
        ("create_pull_request started", "github:octoapp[bot]"),
        ("create_pull_request succeeded", "github:octoapp[bot]"),
    ]


@pytest.mark.parametrize("problem", ["no login", "no right"])
def test_nothing_is_pushed_for_a_pull_request_nobody_can_open(
    site: Site, operation: str, problem: str
) -> None:
    if problem == "no login":
        site.configure("projects:", "      act_as: {pull_request: user-bot}\nprojects:")
    else:
        site.github.permissions = {"issues": "write", "contents": "read"}
    before = site.refs()
    arguments = ("github", "pr", "--title", "x", "--body-file", "-", "--branch", "feat/1")
    site.refused("ACTOR_NOT_AVAILABLE", *arguments, stdin="x")
    assert site.refs() == before
    assert _git(site.worktree(operation), "status", "--porcelain") == "?? new"
    assert site.steps(operation)[-1] == ("create_pull_request failed", "")


def test_later_work_goes_to_the_same_pull_request(site: Site, operation: str) -> None:
    address = site.pr("--draft")
    (site.worktree(operation) / "more").write_text("more\n")
    assert site.pr("--draft") == address
    [pull] = _made(site, "pr")
    assert pull["draft"] is True
    assert _git(site.origin, "rev-list", "--count", "main..feat/1-export") == "2"


def test_pull_request_somebody_opened_is_used(site: Site, operation: str) -> None:
    fields = {"title": "theirs", "body": "", "base": "main", "draft": False}
    _git(site.clone, "push", "--quiet", "origin", "main:feat/1-export")
    theirs = site.github._add_pull(
        "owner/app", {**fields, "head": "feat/1-export"}, Access("somebody")
    )
    assert site.pr() == theirs["html_url"]
    assert len(_made(site, "pr")) == 1
    audit = site.run("audit", "show", operation)
    assert f"summary: {theirs['html_url']}, which was open already\n" in audit


def test_branch_is_named_after_the_operation_by_default(site: Site, operation: str) -> None:
    site.run("github", "pr", "--title", "x", "--body-file", "-", stdin="x")
    assert f"mandor/{operation}" in site.refs()


@pytest.mark.parametrize(
    ("branch", "reason"),
    [
        ("main", "main is the default branch of app"),
        ("MAIN", "MAIN is the default branch of app"),
        ("feat 1", "feat 1 is not a name for a branch"),
        ("-x", "-x is not a name for a branch"),
        ("a..b", "a..b is not a name for a branch"),
        ("@{-1}", "@{-1} is not a name for a branch"),
        ("x:main", "x:main is not a name for a branch"),
        ("theirs", "rejected"),
    ],
)
@pytest.mark.parametrize("command", ["pr", "publish"])
def test_branch_that_is_not_ours_to_use_is_refused(
    site: Site, operation: str, branch: str, reason: str, command: str
) -> None:
    other = site.folder / "other"
    _git(site.folder, "clone", "--quiet", str(site.origin), "other")
    who = ("-c", "user.name=t", "-c", "user.email=t@example.com", "-c", "commit.gpgsign=false")
    _git(other, *who, "commit", "--quiet", "--allow-empty", "--message", "by somebody else")
    _git(other, "push", "--quiet", "origin", "HEAD:refs/heads/theirs")
    before = site.refs()
    given = ("github", "pr", "--title", "x", "--body-file", "-", f"--branch={branch}")
    if command == "publish":
        _finish(site, operation)
        given = ("operation", "publish", operation, "--message", "x", f"--branch={branch}")
    assert reason in site.refused("PUBLISH_POLICY_BLOCKED", *given, stdin="x")
    assert site.refs() == before
    assert _made(site, "pr") == []
    assert site.steps(operation)[-1][0] == "publish_operation refused"


def _finish(site: Site, operation: str) -> None:
    """Let the operation succeed, the way a worker would."""
    site.monkeypatch.delenv("MANDOR_OPERATION")
    site.query("UPDATE operations SET state = 'succeeded'")
    site.query("UPDATE operation_runs SET lease_token = NULL")


def test_other_default_branch_makes_main_a_name_like_any_other(site: Site, operation: str) -> None:
    _git(site.origin, "branch", "trunk", "main")
    site.configure("default_branch: main", "default_branch: trunk")
    site.refused(
        "PUBLISH_POLICY_BLOCKED",
        *("github", "pr", "--title", "x", "--body-file", "-", "--branch", "trunk"),
        stdin="x",
    )
    site.pr(branch="main")
    assert _made(site, "pr")[0]["base"]["ref"] == "trunk"


def test_refusal_of_a_hook_is_shown(site: Site, operation: str) -> None:
    hook = site.clone / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text("#!/bin/sh\necho not today\nexit 1\n")
    hook.chmod(0o755)
    before = site.refs()
    arguments = ("github", "pr", "--title", "x", "--body-file", "-", "--branch", "feat/1")
    assert "  not today\n" in site.refused("PUBLISH_POLICY_BLOCKED", *arguments, stdin="x")
    assert (site.refs(), _made(site, "pr")) == (before, [])


def test_outside_a_workflow_the_branch_has_to_be_there(site: Site) -> None:
    given = ("github", "pr", "--project", "example", "--title", "x", "--body-file", "-")
    assert "name a branch" in site.refused("PUBLISH_POLICY_BLOCKED", *given, stdin="x")
    site.refused("PUBLISH_POLICY_BLOCKED", *given, "--branch", "main", stdin="x")
    message = site.refused("RESOURCE_SPEC_INVALID", *given, "--branch", "absent", stdin="x")
    assert "head: invalid" in message
    _git(site.clone, "push", "--quiet", "origin", "main:feat/2")
    address = site.run(*given, "--branch", "feat/2", stdin="x")
    assert address == "https://github.com/owner/app/pull/1\n"


# Commits and pushes of the bot


WATCHER = """\
#!/bin/sh
ps -e -o args= >{folder}/processes
env >{folder}/environment
"""


@pytest.fixture
def watched(site: Site) -> Callable[[], str]:
    """Return everything that somebody else on this computer could see of a push."""
    hook = site.clone / ".git" / "hooks" / "pre-push"
    hook.parent.mkdir(exist_ok=True)
    hook.write_text(WATCHER.format(folder=site.folder))
    hook.chmod(0o755)

    def seen() -> str:
        kept = [site.folder / "processes", *(site.clone / ".git").rglob("config*")]
        kept += (site.folder / "var" / "logs").glob("*")
        return "\n".join(file.read_text() for file in kept)

    return seen


def _tokens(site: Site) -> list[str]:
    return [token for token in site.github._tokens if token != TOKEN]


def test_bot_commits_and_pushes_without_showing_its_token(
    site: Site, operation: str, watched: Callable[[], str]
) -> None:
    site.configure("projects:", "      act_as: {push: bot}\nprojects:")
    # Everything here would let git push as the operator instead.
    _git(site.clone, "config", "url.ssh://nobody@127.0.0.1:1/.insteadOf", site.github.url)
    _git(site.clone, "config", "url.ssh://nobody@127.0.0.1:2/.pushInsteadOf", site.github.url)
    _git(site.clone, "config", "credential.helper", "!echo username=ada; echo password=x; :")
    _git(site.clone, "config", "author.email", "ada@example.com")
    _git(site.clone, "config", "commit.gpgsign", "true")
    address = site.pr()
    who = "octoapp[bot] <4711+octoapp[bot]@users.noreply.github.com>"
    shown = _git(site.origin, "show", "--no-patch", "--format=%an <%ae>|%cn <%ce>", "feat/1-export")
    assert shown == f"{who}|{who}"
    assert ("publish_operation succeeded", "github:octoapp[bot]") in site.steps(operation)
    seen = watched() + site.run("audit", "show", operation) + address
    assert "git" in seen, "the hook did not run"
    tokens = _tokens(site)
    assert any(token in (site.folder / "environment").read_text() for token in tokens)
    assert not any(token in seen for token in tokens)
    pushes = [found for found in site.github.requests if found.path.endswith("git-receive-pack")]
    assert len(pushes) == 1


def test_operator_pushes_through_the_app_with_commits_of_their_own(
    site: Site, operation: str, watched: Callable[[], str]
) -> None:
    site.run("github", "login")
    site.pr("--as", "user-bot")
    shown = _git(site.origin, "show", "--no-patch", "--format=%an|%cn", "feat/1-export")
    assert shown == "Ada|Ada"
    actor = "github:octocat via octoapp"
    assert ("publish_operation succeeded", actor) in site.steps(operation)
    assert not any(token in watched() for token in _tokens(site))


def test_publish_follows_the_settings_as_well(site: Site, operation: str) -> None:
    site.configure("projects:", "      act_as: {push: bot}\nprojects:")
    _finish(site, operation)
    shown = site.run("operation", "publish", operation, "--message", "x", "--branch", "feat/2")
    assert shown.startswith("published feat/2 (commits: 1, ")
    author = _git(site.origin, "show", "--no-patch", "--format=%an", "feat/2")
    assert author == "octoapp[bot]"
    assert ("publish_operation succeeded", "github:octoapp[bot]") in site.steps(operation)


def test_bot_without_the_right_to_push_changes_nothing(site: Site, operation: str) -> None:
    site.configure("projects:", "      act_as: {push: bot}\nprojects:")
    site.github.permissions = {"issues": "write", "pull_requests": "write", "contents": "read"}
    before = site.refs()
    arguments = ("github", "pr", "--title", "x", "--body-file", "-", "--branch", "feat/1")
    message = site.refused("ACTOR_NOT_AVAILABLE", *arguments, stdin="x")
    assert '"Contents", read and write' in message
    assert site.refs() == before
    assert _git(site.worktree(operation), "status", "--porcelain") == "?? new"


# Keeping the login


def test_login_and_logout_are_recorded_without_the_token(site: Site) -> None:
    site.run("github", "login")
    [token] = [token for token in site.github._tokens if token.startswith("ghu_")]
    assert site.run("github", "logout") == "logged out\n"
    assert site.run("github", "logout") == "nobody was logged in\n"
    found = site.query("SELECT command, result, effective_actor FROM audit_records")
    assert ("log_in", "succeeded", "github:octocat via octoapp") in found
    assert [command for command, *_ in found].count("log_out") == 1
    data = site.folder / "var"
    content = b"".join(file.read_bytes() for file in data.glob("mandor.db*"))
    assert token.encode() not in content


def test_opening_a_pull_request_can_also_ask_people_to_review(site: Site, operation: str) -> None:
    site.pr("--reviewers", "grace,alex")
    [request] = [r for r in site.github.requests if r.path.endswith("/requested_reviewers")]
    assert request.path == f"{PULLS}/2/requested_reviewers"
    assert request.body == {"reviewers": ["grace", "alex"]}


def test_repeated_review_steps_recover_lost_responses(site: Site, operation: str) -> None:
    github = site.github
    _git(site.clone, "push", "origin", "HEAD:refs/heads/fix")
    github.add_pull("owner/app", "fix", by="ada")
    github.lost.extend(
        [
            ("POST", "/repos/owner/app/pulls/2/requested_reviewers"),
            ("POST", "/repos/owner/app/pulls/2/reviews"),
        ]
    )
    github.permissions.pop("issues")
    review = '{"verdict":"request_changes","summary":"Fix it.","findings":[]}'
    for _ in range(2):
        site.run("github", "request-review", "2", "--reviewers", "grace,alex")
        site.run("github", "submit-review", "2", stdin=review)
    [sent] = github.reviews["owner/app", 2]
    assert sent["state"] == "CHANGES_REQUESTED"
    assert (
        len(
            [
                r
                for r in github.requests
                if r.method == "POST" and r.path.endswith("/requested_reviewers")
            ]
        )
        == 1
    )
    audit = site.run("audit", "show", operation)
    assert "create_review succeeded" in audit
    assert "github:octoapp[bot]" in audit
    assert "Fix it." not in audit


def test_risk_assessment_labels_a_pull_once(site: Site, operation: str) -> None:
    _git(site.clone, "push", "origin", "HEAD:refs/heads/topic")
    site.github.add_pull("owner/app", "topic")
    args = ("github", "risk", "2")
    answer = '{"level":"low","reasons":["docs only"]}'
    assert site.invoke(*args, stdin='{"level":"safe","reasons":[]}').exit_code == 2
    for _ in range(2):
        site.run(*args, stdin=answer)
    assert [
        r.body for r in site.github.requests if r.method == "POST" and r.path.endswith("/labels")
    ] == [{"labels": ["risk:low"]}]
    assert "create_risk_label succeeded" in site.run("audit", "show", operation)
