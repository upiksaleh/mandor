import asyncio
from datetime import UTC, datetime, timedelta
from pathlib import Path
from unittest.mock import Mock

import pytest
from fake_github import TOKEN, Answer, FakeGitHub, example
from typer.testing import CliRunner

from mandor.app import Container
from mandor.cli.main import app
from mandor.sdk import IncomingEvent, MandorError, WorkItemContent

CONFIG = """version: 1
plugins: {settings: {github: {credential_ref: 'env://MANDOR_GITHUB_TOKEN'}}}
projects:
  example:
    operators: [github:ada]
    repositories:
      app:
        provider: github
        external_ref: owner/app
        role: public
        default_branch: main
        working_directory: clone
        merge:
          method: squash
          checks: all
          enter_when: [{approved_by: 1}, {label: ready, paths: ["docs/**"]}]
    agents:
      claude: {role: developer}
"""
REF = "owner/app"
ROOT = "/repos/owner/app"


@pytest.fixture
def site(tmp_path: Path, github: FakeGitHub, monkeypatch: pytest.MonkeyPatch) -> Container:
    monkeypatch.setenv("MANDOR_GITHUB_TOKEN", TOKEN)
    container = Container(tmp_path / "mandor.yaml")
    container.write_skeleton()
    container.config_path.write_text(CONFIG)
    asyncio.run(container.migrate_database())
    pr = {
        **example("pull-request"),
        "number": 1,
        "state": "open",
        "merged": False,
        "draft": False,
        "mergeable": True,
        "changed_files": 1,
        "base": {"repo": {"full_name": REF}, "ref": "main", "sha": "base"},
        "head": {"repo": {"full_name": REF}, "ref": "topic", "sha": "one"},
        "labels": [{"name": "ready"}],
    }
    pr.pop("merge_commit_sha", None)
    github.items[REF] = [pr]
    github.check_runs[REF, "one"] = [
        {"name": "unit", "status": "completed", "conclusion": "success"}
    ]
    github.answers["GET", ROOT + "/compare/base...one"] = Answer(200, {"behind_by": 0}, {})
    github.answers["GET", ROOT + "/pulls/1/files"] = Answer(
        200, [{"filename": "docs/file", "previous_filename": "code.py"}], {}
    )
    github.answers["GET", ROOT + "/issues/1/events"] = Answer(
        200,
        [
            {
                "event": "labeled",
                "actor": {"login": "ada"},
                "label": {"name": "ready"},
                "id": 1,
                "created_at": github.next_second(),
            }
        ],
        {},
    )
    github.answers["GET", ROOT + "/git/commits/one"] = Answer(
        200, {"tree": {"sha": "tree"}, "parents": []}, {}
    )
    github.answers["GET", ROOT + "/git/ref/heads/main"] = Answer(
        200, {"object": {"sha": "base"}}, {}
    )
    return container


def cli(site, *args, success=True):
    result = CliRunner().invoke(app, ["--config", str(site.config_path), *args])
    assert (result.exit_code == 0) == success, (result.output, result.exception)
    return result.output


@pytest.mark.parametrize(
    "setting",
    [
        "enter_when: [{}]",
        "enter_when: [{label: risk:low}]",
        "on_conflict: absent",
        "on_failure: absent",
    ],
)
def test_bad_conditions_and_workflow_references_are_refused(site, setting):
    original = 'enter_when: [{approved_by: 1}, {label: ready, paths: ["docs/**"]}]'
    site.config_path.write_text(
        CONFIG.replace(
            original,
            setting if setting.startswith("enter_when") else original + "\n          " + setting,
        )
    )
    assert "CONFIG_INVALID" in cli(site, "config", "validate", success=False)


def test_queue_commands_and_migration(site, github, migrate_down):
    migrate_down(site.load_config().database_path, "0019")
    assert "0020" in cli(site, "db", "migrate")
    assert "files outside" in cli(site, "merge", "list")
    assert "paused" in cli(site, "merge", "pause")
    result = cli(site, "merge", "add", "1")
    assert "waiting" in result
    assert "manual request" in cli(site, "audit", "show", result.split()[-1])
    listing = cli(site, "merge", "list")
    assert "(paused)" in listing and "manual request" in listing
    assert "removed" in cli(site, "merge", "remove", "1")
    assert "resumed" in cli(site, "merge", "pause", "--resume")
    github.items[REF][0]["draft"] = True
    assert "PUBLISH_POLICY_BLOCKED" in cli(site, "merge", "add", "1", success=False)


async def test_only_operator_comments_can_queue_a_pull_request(site):
    async with site.application() as app:
        for login in ("outsider", "ada"):
            incoming = IncomingEvent(
                event_type="github.issue_comment.created",
                delivery_id=login,
                repository_ref=REF,
                external_ref=REF + "#1",
                actor_ref=f"github:{login}",
                actor_is_trusted=True,
                author_ref="github:ada",
                author_is_trusted=True,
                occurred_at=datetime.now(UTC),
                payload=WorkItemContent(title="Hello", body="", url="url"),
                before=(),
                after=(),
                branch="topic",
                details={"comment": {"body": "/mandor merge"}},
            )
            await app.events.receive("github", incoming, login)
            event = await app.events.dispatch()
            assert bool(event.outcomes[0].operation_id) == (login == "ada")


async def test_new_review_makes_the_pull_request_eligible_on_the_next_poll(site, github):
    async with site.application() as app:
        queue = app.merges.queue("example", "app")
        await app.merges.discover(queue, site.caller)
        assert "outside" in (await app.merges.list(queue))[1][0]
        review = github.add_review(REF, 1, "looks good", by="ada", state="APPROVED")
        review["commit_id"] = "one"
        await app.merges.discover(queue, site.caller)
        assert "waiting" in (await app.merges.list(queue))[1][0]
        review["state"] = "DISMISSED"
        assert "need approvals" in (await app.merges.list(queue))[1][0]


def approve(github, number=1, head="one"):
    review = github.add_review(REF, number, "looks good", by="ada", state="APPROVED")
    review["commit_id"] = head
    return review


def behind(github, number, base, head):
    pr = github.items[REF][number - 1]
    github.answers["GET", ROOT + "/git/ref/heads/main"] = Answer(200, {"object": {"sha": base}}, {})
    pr["base"]["sha"] = base
    github.answers["GET", ROOT + f"/compare/{base}...{head}"] = Answer(200, {"behind_by": 1}, {})
    github.answers["GET", ROOT + f"/git/ref/pull/{number}/merge"] = Answer(
        200, {"object": {"sha": "trial"}}, {}
    )
    github.answers["GET", ROOT + "/git/commits/trial"] = Answer(
        200, {"tree": {"sha": "combined"}, "parents": [{"sha": base}, {"sha": head}]}, {}
    )
    github.answers["PUT", ROOT + f"/pulls/{number}/update-branch"] = Answer(
        202, {"message": "Updating"}, {}
    )


def update(github, number, head, new, tree="combined"):
    pr = github.items[REF][number - 1]
    base = pr["base"]["sha"]
    pr["head"]["sha"] = new
    github.answers["GET", ROOT + f"/compare/{base}...{new}"] = Answer(200, {"behind_by": 0}, {})
    github.answers["GET", ROOT + f"/git/commits/{new}"] = Answer(
        200, {"tree": {"sha": tree}, "parents": [{"sha": head}, {"sha": base}]}, {}
    )
    github.check_runs[REF, new] = [{"name": "unit", "status": "completed", "conclusion": "success"}]


def sent(github):
    return [(r.path.removeprefix(ROOT), r.body) for r in github.requests if r.method == "PUT"]


async def tick(site):
    async with site.application() as app:
        await app.merges.advance(app.merges.queues[0], site.caller)


@pytest.mark.parametrize("failure", [True, False])
async def test_queue_checks_each_pull_with_every_earlier_success(site, github, failure):
    first = github.items[REF][0]
    for number in (2, 3):
        github.items[REF].append(
            {
                **first,
                "number": number,
                "labels": [],
                "head": dict(first["head"]),
                "base": dict(first["base"]),
            }
        )
        github.answers["GET", ROOT + f"/pulls/{number}/files"] = Answer(200, [], {})
    for number in (1, 2, 3):
        approve(github, number)
        github.answers["PUT", ROOT + f"/pulls/{number}/merge"] = Answer(200, {"merged": True}, {})
    await tick(site)
    assert sent(github) == [
        (
            "/pulls/1/merge",
            {
                "sha": "one",
                "merge_method": "squash",
                "commit_title": first["title"],
                "commit_message": "",
            },
        )
    ]
    base = "after-first"
    for number in (2, 3):
        behind(github, number, base, "one")
        await tick(site)
        assert sent(github)[-1] == (f"/pulls/{number}/update-branch", {"expected_head_sha": "one"})
        head = f"updated-{number}"
        update(github, number, "one", head)
        if number == 2 and failure:
            github.check_runs[REF, head][0]["conclusion"] = "failure"
            await tick(site)
            assert "failed checks" in github.comments[REF, 2][0]["body"]
        else:
            await tick(site)
            assert sent(github)[-1][0] == f"/pulls/{number}/merge"
            assert sent(github)[-1][1]["sha"] == head
            base = "after-second"
    assert len(sent(github)) == (4 if failure else 5)


@pytest.mark.parametrize("change", ["tree", "dismiss", "base"])
async def test_changed_contents_or_review_or_base_prevent_merge(site, github, change):
    review = approve(github)
    behind(github, 1, "new", "one")
    await tick(site)
    update(github, 1, "one", "two", "forged" if change == "tree" else "combined")
    github.check_runs[REF, "two"] = []
    await tick(site)
    assert len(sent(github)) == 1
    github.check_runs[REF, "two"] = github.check_runs[REF, "one"]
    if change == "dismiss":
        review["state"] = "DISMISSED"
    if change == "base":
        behind(github, 1, "newer", "two")
    await tick(site)
    assert not any(path.endswith("/merge") for path, _ in sent(github))
    if change == "base":
        assert sent(github)[1] == ("/pulls/1/update-branch", {"expected_head_sha": "two"})


async def test_lost_merge_reply_is_reconciled_without_another_put(site, github):
    approve(github)
    route = ("PUT", ROOT + "/pulls/1/merge")
    github.answers[route] = Answer(200, {"merged": True}, {})
    github.after[route] = lambda: github.items[REF][0].update(state="closed", merged=True)
    github.lost.append(route)
    with pytest.raises(MandorError):
        await tick(site)
    await tick(site)
    assert len(sent(github)) == 1
    async with site.application() as app:
        _, lines = await app.merges.list(app.merges.queues[0])
        assert "merged" in lines[0]
        history = await app.operations.history(lines[0].split()[2], site.caller)
        assert "enter_when" in history.entries[-1].policy_decision


async def test_pause_and_check_timeout_survive_a_restart(site, github):
    approve(github)
    github.check_runs[REF, "one"] = []
    async with site.application() as app:
        await app.merges.pause(app.merges.queues[0], True, site.caller)
    await tick(site)
    assert not github.requests
    async with site.application() as app:
        await app.merges.pause(app.merges.queues[0], False, site.caller)
    await tick(site)
    site.clock = Mock(now=lambda: datetime.now(UTC) + timedelta(minutes=60))
    await tick(site)
    await tick(site)
    assert "60 minutes" in github.comments[REF, 1][0]["body"]
    assert not sent(github)


async def test_a_stale_pull_base_cannot_hide_a_push_to_main(site, github):
    approve(github)
    behind(github, 1, "current", "one")
    github.items[REF][0]["base"]["sha"] = "base"
    await tick(site)
    assert sent(github) == [("/pulls/1/update-branch", {"expected_head_sha": "one"})]


async def test_last_minute_push_to_main_is_seen_before_the_merge_put(site, github):
    approve(github)
    route = ("GET", ROOT + "/git/ref/heads/main")
    async with site.application() as app:
        queue = app.merges.queues[0]
        await app.merges.discover(queue, site.caller)

        def after_check():
            github.after[route] = lambda: github.answers.update(
                {route: Answer(200, {"object": {"sha": "changed"}}, {})}
            )

        github.after[route] = after_check
        await app.merges.advance(queue, site.caller)
        assert not sent(github)


async def test_failed_check_starts_one_repair_on_the_pull_branch(site, github):
    site.config_path.write_text(
        CONFIG.replace("checks: all", "checks: all\n          on_failure: fix-ci")
    )
    await asyncio.to_thread(cli, site, "agent", "register", "claude", "--client", "claude-code")
    approve(github)
    github.check_runs[REF, "one"] = []
    await tick(site)
    github.check_runs[REF, "one"] = [
        {"name": "unit", "status": "completed", "conclusion": "failure"}
    ]
    await tick(site)
    await tick(site)
    async with site.application() as app:
        [started] = await app.operations.list(site.caller)
        assert started.operation.workflow == "fix-ci"
        assert started.work_item.branch == "topic"
        prompt = await app.operations.prompt(started.operation.operation_id, site.caller)
        assert "failed checks: unit" in prompt.snapshot.prompt


def test_merge_guide_and_required_conflict_inputs(site):
    guide = Path("docs/operations/merge-queue.md").read_text()
    site.config_path.write_text("version: 1\n" + guide.split("```yaml\n")[1].split("```")[0])
    assert "valid" in cli(site, "config", "validate")
    cli(site, "agent", "register", "claude", "--client", "claude-code")
    run = ("workflow", "run", "resolve-conflict", "--project", "example")
    for missing in ("pull_request", "title", "default_branch"):
        options = [
            arg
            for key in ("pull_request", "title", "default_branch")
            if key != missing
            for arg in ("--input", f"{key}=value")
        ]
        assert f"input {missing} is required" in cli(site, *run, *options, success=False)


async def test_conflict_starts_once_and_a_fix_needs_a_fresh_review(site, github):
    site.config_path.write_text(
        CONFIG.replace("checks: all", "checks: all\n          on_conflict: resolve-conflict")
    )
    await asyncio.to_thread(cli, site, "agent", "register", "claude", "--client", "claude-code")
    approve(github)
    pr = github.items[REF][0]
    pr.update(mergeable=False)
    await tick(site)
    await tick(site)
    assert "conflict with main" in github.comments[REF, 1][0]["body"]
    async with site.application() as app:
        [started] = await app.operations.list(site.caller)
        assert started.operation.workflow == "resolve-conflict"
        assert started.work_item.branch == "topic"
        prompt = await app.operations.prompt(started.operation.operation_id, site.caller)
        assert "Base branch: main" in prompt.snapshot.prompt
    pr.update(mergeable=True)
    update(github, 1, "one", "fixed")
    async with site.application() as app:
        _, lines = await app.merges.list(app.merges.queues[0])
        assert "need approvals" in lines[0]
    await tick(site)
    assert not sent(github)
    approve(github, head="fixed")
    github.answers["PUT", ROOT + "/pulls/1/merge"] = Answer(200, {"merged": True}, {})
    await tick(site)
    assert sent(github)[0][1]["sha"] == "fixed"
